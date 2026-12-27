"""Public auth routes: signup with verified email, login, logout, password reset, GDPR export/delete."""

from __future__ import annotations

import hashlib
import base64
import hmac
import json
import secrets
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional
from uuid import uuid4
from urllib.parse import urlencode

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from app.config import get_settings
from app.deps import get_rate_limiter, get_store, require_session_user
from app.schemas.openai import GatewayError
from app.services.email_service import is_disposable_email
from app.services.ledger import SessionUser
from app.services.limits import RateLimiter

router = APIRouter(prefix="/v1", tags=["auth"])

_GOOGLE_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
_GOOGLE_JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
_GOOGLE_OAUTH_COOKIE_PATH = "/v1/auth/google/callback"


class SignupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=5, max_length=254)
    password: str = Field(min_length=10, max_length=128)
    country_code: Optional[str] = Field(default=None, min_length=2, max_length=2)


class VerifyEmailRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=10, max_length=256)


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=5, max_length=254)
    password: str = Field(min_length=1, max_length=128)


class ForgotPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=5, max_length=254)


class ResetPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=10, max_length=256)
    new_password: str = Field(min_length=10, max_length=128)


class AccountSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data_retention_days: Optional[int] = Field(default=None, ge=0, le=3650)
    log_prompts: Optional[bool] = None
    default_routing_policy: Optional[str] = Field(default=None, pattern="^(cheapest|fastest|reliable)$")


def _google_redirect_uri() -> str:
    settings = get_settings()
    return settings.google_redirect_uri.strip() or (
        f"{settings.public_web_url.rstrip('/')}/v1/auth/google/callback"
    )


def _google_error_redirect(error_code: str) -> RedirectResponse:
    settings = get_settings()
    response = RedirectResponse(
        f"{settings.public_web_url.rstrip('/')}/auth?error={error_code}",
        status_code=303,
    )
    for cookie_name in ("gw_google_state", "gw_google_nonce", "gw_google_verifier"):
        response.delete_cookie(cookie_name, path=_GOOGLE_OAUTH_COOKIE_PATH)
    response.headers["Cache-Control"] = "no-store"
    return response


def _decode_b64url(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _verify_google_id_token(
    token: str,
    jwks: Dict[str, Any],
    client_id: str,
    expected_nonce: str,
) -> Dict[str, Any]:
    try:
        encoded_header, encoded_claims, encoded_signature = token.split(".")
        header = json.loads(_decode_b64url(encoded_header))
        claims = json.loads(_decode_b64url(encoded_claims))
        if (
            not isinstance(header, dict)
            or not isinstance(claims, dict)
            or header.get("alg") != "RS256"
            or not isinstance(header.get("kid"), str)
        ):
            raise ValueError("Unsupported Google ID token signature")
        key = next(
            item for item in jwks.get("keys", [])
            if isinstance(item, dict)
            and item.get("kid") == header["kid"]
            and item.get("kty") == "RSA"
        )
        public_key = rsa.RSAPublicNumbers(
            int.from_bytes(_decode_b64url(key["e"]), "big"),
            int.from_bytes(_decode_b64url(key["n"]), "big"),
        ).public_key()
        public_key.verify(
            _decode_b64url(encoded_signature),
            f"{encoded_header}.{encoded_claims}".encode("ascii"),
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
    except (InvalidSignature, KeyError, StopIteration, TypeError, ValueError) as exc:
        raise GatewayError(
            401, "Google sign-in could not be verified",
            error_type="authentication_error", code="google_token_invalid",
        ) from exc

    now = datetime.now(timezone.utc).timestamp()
    audience = claims.get("aud")
    audiences = audience if isinstance(audience, list) else [audience]
    if (
        claims.get("iss") not in {"accounts.google.com", "https://accounts.google.com"}
        or client_id not in audiences
        or (len(audiences) > 1 and claims.get("azp") != client_id)
        or type(claims.get("exp")) not in (int, float)
        or claims["exp"] <= now
        or type(claims.get("iat")) not in (int, float)
        or claims["iat"] > now + 60
        or not isinstance(claims.get("sub"), str)
        or not claims["sub"]
        or not isinstance(claims.get("email"), str)
        or claims.get("email_verified") is not True
        or not isinstance(claims.get("nonce"), str)
        or not hmac.compare_digest(claims["nonce"], expected_nonce)
    ):
        raise GatewayError(
            401, "Google sign-in could not be verified",
            error_type="authentication_error", code="google_token_invalid",
        )
    return claims


async def _exchange_google_code(
    request: Request,
    code: str,
    code_verifier: str,
    nonce: str,
) -> Dict[str, Any]:
    settings = get_settings()
    redirect_uri = _google_redirect_uri()
    try:
        token_response = await request.app.state.http_client.post(
            _GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
                "code_verifier": code_verifier,
            },
            timeout=10.0,
        )
        token_response.raise_for_status()
        token_data = token_response.json()
        if not isinstance(token_data, dict):
            raise ValueError("Google token response was invalid")
        id_token = token_data.get("id_token")
        if not isinstance(id_token, str):
            raise ValueError("Google token response did not contain an ID token")
        jwks_response = await request.app.state.http_client.get(_GOOGLE_JWKS_URL, timeout=10.0)
        jwks_response.raise_for_status()
        jwks = jwks_response.json()
        if not isinstance(jwks, dict):
            raise ValueError("Google signing keys response was invalid")
        return _verify_google_id_token(
            id_token,
            jwks,
            settings.google_client_id,
            nonce,
        )
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        raise GatewayError(
            502, "Google sign-in is temporarily unavailable",
            error_type="api_error", code="google_provider_unavailable",
        ) from exc


async def _check_auth_rate_limits(
    limiter: RateLimiter,
    client_ip: str,
    email: str,
    ip_limit: int,
    email_limit: int,
    error_code: str,
) -> None:
    now_ms = int(time.time() * 1000)
    window_ms = 3_600_000
    email_hash = hashlib.sha256(email.encode("utf-8")).hexdigest()
    request_id = str(uuid4())

    ip_ok = await limiter._sliding_window(
        f"auth:{error_code}:ip:{client_ip}", now_ms, window_ms, ip_limit, 1, request_id
    )
    email_ok = await limiter._sliding_window(
        f"auth:{error_code}:email:{email_hash}", now_ms, window_ms, email_limit, 1, request_id
    )
    if ip_ok == 0 or email_ok == 0:
        raise GatewayError(
            429,
            "Too many authentication attempts; try again later",
            error_type="rate_limit_error",
            code=error_code,
        )


@router.get("/auth/google/status")
async def google_auth_status() -> Dict[str, bool]:
    settings = get_settings()
    return {
        "enabled": bool(settings.google_client_id.strip() and settings.google_client_secret.strip())
    }


@router.get("/auth/google")
async def google_auth_start(
    request: Request,
    limiter: RateLimiter = Depends(get_rate_limiter),
) -> RedirectResponse:
    settings = get_settings()
    if not settings.google_client_id.strip() or not settings.google_client_secret.strip():
        raise GatewayError(
            503, "Google sign-in is not configured",
            error_type="api_error", code="google_auth_not_configured",
        )

    client_ip = request.client.host if request.client else "unknown"
    allowed = await limiter._sliding_window(
        f"auth:google:ip:{client_ip}",
        int(time.time() * 1000),
        3_600_000,
        30,
        1,
        str(uuid4()),
    )
    if allowed == 0:
        raise GatewayError(
            429, "Too many Google sign-in attempts; try again later",
            error_type="rate_limit_error", code="google_auth_rate_limited",
        )

    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    query = urlencode(
        {
            "client_id": settings.google_client_id,
            "redirect_uri": _google_redirect_uri(),
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    response = RedirectResponse(f"{_GOOGLE_AUTHORIZE_URL}?{query}", status_code=302)
    for cookie_name, value in (
        ("gw_google_state", state),
        ("gw_google_nonce", nonce),
        ("gw_google_verifier", verifier),
    ):
        response.set_cookie(
            cookie_name,
            value,
            httponly=True,
            secure=settings.cookie_secure,
            samesite="lax",
            max_age=600,
            path=_GOOGLE_OAUTH_COOKIE_PATH,
        )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/auth/google/callback")
async def google_auth_callback(request: Request, store=Depends(get_store)) -> RedirectResponse:
    settings = get_settings()
    if not settings.google_client_id.strip() or not settings.google_client_secret.strip():
        return _google_error_redirect("google_not_configured")

    if request.query_params.get("error"):
        return _google_error_redirect("google_access_denied")

    code = request.query_params.get("code")
    returned_state = request.query_params.get("state")
    expected_state = request.cookies.get("gw_google_state")
    nonce = request.cookies.get("gw_google_nonce")
    verifier = request.cookies.get("gw_google_verifier")
    if (
        not code
        or not returned_state
        or not expected_state
        or not hmac.compare_digest(returned_state, expected_state)
        or not nonce
        or not verifier
    ):
        return _google_error_redirect("google_state_invalid")

    try:
        claims = await _exchange_google_code(request, code, verifier, nonce)
        user_id = await store.get_or_create_google_user(claims["email"], claims["sub"])
        await store.ensure_default_workspace(user_id)
    except GatewayError as exc:
        error_code = (
            "google_identity_conflict"
            if exc.code == "oauth_identity_conflict"
            else "google_account_unavailable"
            if exc.code == "account_inactive"
            else "google_auth_failed"
        )
        return _google_error_redirect(error_code)

    session_token = await store.create_session(user_id, ttl_hours=settings.session_ttl_hours)
    response = RedirectResponse(f"{settings.public_web_url.rstrip('/')}/dashboard", status_code=303)
    for cookie_name in ("gw_google_state", "gw_google_nonce", "gw_google_verifier"):
        response.delete_cookie(cookie_name, path=_GOOGLE_OAUTH_COOKIE_PATH)
    response.set_cookie(
        key="gw_session",
        value=session_token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        max_age=settings.session_ttl_hours * 3600,
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/auth/signup")
async def signup(
    body: SignupRequest,
    request: Request,
    store=Depends(get_store),
    limiter: RateLimiter = Depends(get_rate_limiter),
) -> Dict[str, Any]:
    if is_disposable_email(body.email):
        raise GatewayError(
            status_code=400,
            message="Disposable email domains are not permitted",
            param="email",
            code="disposable_email_blocked",
        )

    client_ip = request.client.host if request.client else "unknown"
    ok = await limiter._sliding_window(
        f"fraud:signup:{client_ip}", int(time.time() * 1000), 3_600_000, 10, 1, str(uuid4())
    )
    if ok == 0:
        raise GatewayError(429, "Too many signups from this IP", error_type="rate_limit_error", code="signup_rate_limited")

    created = await store.create_user(
        email=body.email.strip().lower(),
        password=body.password,
        initial_credit_nano=0,
        country_code=body.country_code,
        verified=False,
    )
    verify_token = await store.create_email_token(created["user_id"], "verify_email", ttl_hours=24)
    settings = get_settings()
    verify_url = f"{settings.public_web_url.rstrip('/')}/auth#verify_token={verify_token}"
    await request.app.state.email_sender.send(
        to_email=created["email"],
        subject="Verify your LLM Gateway account",
        text_body=f"Verify your email address by visiting:\n{verify_url}\n\nThis link expires in 24 hours.",
    )
    return {
        "user_id": str(created["user_id"]),
        "email": created["email"],
        "verification_required": True,
    }


@router.post("/auth/verify-email")
async def verify_email(body: VerifyEmailRequest, store=Depends(get_store)) -> Dict[str, str]:
    user_id = await store.verify_email_with_token(body.token)
    return {"status": "verified", "user_id": str(user_id)}


@router.post("/auth/login")
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    store=Depends(get_store),
    limiter: RateLimiter = Depends(get_rate_limiter),
) -> Dict[str, Any]:
    settings = get_settings()
    email = body.email.strip().lower()
    client_ip = request.client.host if request.client else "unknown"
    await _check_auth_rate_limits(
        limiter=limiter,
        client_ip=client_ip,
        email=email,
        ip_limit=settings.auth_login_attempts_per_hour_ip,
        email_limit=settings.auth_login_attempts_per_hour_email,
        error_code="login_rate_limited",
    )
    user = await store.authenticate_user_password(email, body.password)
    if not user.email_verified:
        raise GatewayError(
            status_code=403,
            message="Please verify your email address before logging in",
            error_type="permission_error",
            code="email_not_verified",
        )
    await store.ensure_default_workspace(user.user_id)
    session_token = await store.create_session(user.user_id, ttl_hours=settings.session_ttl_hours)
    response.set_cookie(
        key="gw_session",
        value=session_token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
        max_age=settings.session_ttl_hours * 3600,
        path="/",
    )
    return {
        "user": {
            "user_id": str(user.user_id),
            "email": user.email,
            "role": user.role,
            "email_verified": user.email_verified,
        },
    }


@router.post("/auth/logout")
async def logout(request: Request, response: Response, store=Depends(get_store)) -> Dict[str, str]:
    raw_token = request.headers.get("x-session-token") or request.cookies.get("gw_session")
    if raw_token:
        await store.revoke_session(raw_token)
    response.delete_cookie("gw_session", path="/")
    return {"status": "logged_out"}


@router.post("/auth/forgot-password")
async def forgot_password(
    body: ForgotPasswordRequest,
    request: Request,
    store=Depends(get_store),
    limiter: RateLimiter = Depends(get_rate_limiter),
) -> Dict[str, str]:
    email = body.email.strip().lower()
    settings = get_settings()
    client_ip = request.client.host if request.client else "unknown"
    await _check_auth_rate_limits(
        limiter=limiter,
        client_ip=client_ip,
        email=email,
        ip_limit=settings.password_reset_attempts_per_hour_ip,
        email_limit=settings.password_reset_attempts_per_hour_email,
        error_code="password_reset_rate_limited",
    )
    reset_token = await store.create_password_reset_token_for_email(email, ttl_hours=1)
    if reset_token:
        reset_url = f"{settings.public_web_url.rstrip('/')}/auth#reset_token={reset_token}"
        await request.app.state.email_sender.send(
            to_email=email,
            subject="Reset your LLM Gateway password",
            text_body=f"Reset your password here (expires in 1 hour):\n{reset_url}",
        )
    # Always return 200 to prevent account enumeration
    return {"status": "if_account_exists_email_sent"}


@router.post("/auth/reset-password")
async def reset_password(body: ResetPasswordRequest, store=Depends(get_store)) -> Dict[str, str]:
    await store.reset_password_with_token(body.token, body.new_password)
    return {"status": "password_reset"}


@router.get("/auth/me")
async def get_me(user: SessionUser = Depends(require_session_user)) -> Dict[str, Any]:
    return {
        "user_id": str(user.user_id),
        "email": user.email,
        "role": user.role,
        "email_verified": user.email_verified,
        "default_routing_policy": user.default_routing_policy,
        "data_retention_days": user.data_retention_days,
        "log_prompts": user.log_prompts,
        "country_code": user.country_code,
    }


@router.patch("/account/settings")
async def update_settings(
    body: AccountSettingsRequest,
    user: SessionUser = Depends(require_session_user),
    store=Depends(get_store),
) -> Dict[str, Any]:
    updated = await store.update_account_settings(
        user_id=user.user_id,
        data_retention_days=body.data_retention_days,
        log_prompts=body.log_prompts,
        default_routing_policy=body.default_routing_policy,
    )
    return {
        "data_retention_days": updated.data_retention_days,
        "log_prompts": updated.log_prompts,
        "default_routing_policy": updated.default_routing_policy,
    }


@router.get("/account/gdpr-export")
async def gdpr_export(
    user: SessionUser = Depends(require_session_user),
    store=Depends(get_store),
) -> Dict[str, Any]:
    return await store.export_user_gdpr_data(user.user_id)


@router.delete("/account")
async def delete_account(
    response: Response,
    user: SessionUser = Depends(require_session_user),
    store=Depends(get_store),
) -> Dict[str, str]:
    await store.delete_user_gdpr(user.user_id)
    response.delete_cookie("gw_session")
    return {"status": "account_deleted"}
