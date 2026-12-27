from __future__ import annotations

import base64
import hashlib
import json
import time
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.routers.auth import _verify_google_id_token
from app.schemas.openai import GatewayError


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _signed_google_token(private_key, client_id: str, nonce: str) -> tuple[str, dict]:
    public_numbers = private_key.public_key().public_numbers()
    jwks = {
        "keys": [{
            "kid": "test-key",
            "kty": "RSA",
            "n": _b64url(public_numbers.n.to_bytes((public_numbers.n.bit_length() + 7) // 8, "big")),
            "e": _b64url(public_numbers.e.to_bytes((public_numbers.e.bit_length() + 7) // 8, "big")),
        }]
    }
    header = _b64url(json.dumps({"alg": "RS256", "kid": "test-key"}).encode())
    claims = _b64url(
        json.dumps({
            "iss": "https://accounts.google.com",
            "aud": client_id,
            "sub": "google-user-123",
            "email": "google@example.com",
            "email_verified": True,
            "iat": int(time.time()),
            "exp": int(time.time()) + 300,
            "nonce": nonce,
        }).encode()
    )
    signing_input = f"{header}.{claims}".encode("ascii")
    signature = private_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{header}.{claims}.{_b64url(signature)}", jwks


def test_google_id_token_signature_and_claims_are_verified():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token, jwks = _signed_google_token(private_key, "gateway-client", "expected-nonce")

    claims = _verify_google_id_token(token, jwks, "gateway-client", "expected-nonce")
    assert claims["sub"] == "google-user-123"

    with pytest.raises(GatewayError) as invalid_nonce:
        _verify_google_id_token(token, jwks, "gateway-client", "wrong-nonce")
    assert invalid_nonce.value.code == "google_token_invalid"

    with pytest.raises(GatewayError):
        _verify_google_id_token(token, jwks, "another-client", "expected-nonce")


@pytest.mark.asyncio
async def test_google_oauth_pkce_state_and_session(gateway_env, monkeypatch):
    client = gateway_env["client"]
    settings = gateway_env["settings"]
    settings.public_web_url = "https://gateway.example.test"
    settings.google_client_id = "gateway-client"
    settings.google_client_secret = "server-only-secret"

    status = await client.get("/v1/auth/google/status")
    assert status.json() == {"enabled": True}

    start = await client.get("/v1/auth/google")
    assert start.status_code == 302
    authorize_url = urlparse(start.headers["location"])
    query = parse_qs(authorize_url.query)
    assert authorize_url.netloc == "accounts.google.com"
    assert query["client_id"] == ["gateway-client"]
    assert query["code_challenge_method"] == ["S256"]
    assert query["redirect_uri"] == ["https://gateway.example.test/v1/auth/google/callback"]
    state = query["state"][0]
    nonce = query["nonce"][0]
    verifier = gateway_env["client"].cookies.get("gw_google_verifier")
    assert verifier
    expected_challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    assert query["code_challenge"] == [expected_challenge]

    async def fake_exchange(_request, code, code_verifier, expected_nonce):
        assert code == "authorization-code"
        assert code_verifier == verifier
        assert expected_nonce == nonce
        return {
            "sub": "google-sub-123",
            "email": "new-google@example.com",
            "email_verified": True,
        }

    monkeypatch.setattr("app.routers.auth._exchange_google_code", fake_exchange)
    callback = await client.get(
        "/v1/auth/google/callback",
        params={"code": "authorization-code", "state": state},
    )
    assert callback.status_code == 303
    assert callback.headers["location"] == "https://gateway.example.test/dashboard"
    assert "httponly" in callback.headers["set-cookie"].lower()
    profile = await client.get("/v1/auth/me")
    assert profile.status_code == 200
    assert profile.json()["email"] == "new-google@example.com"

    users = list(gateway_env["store"].users.values())
    assert len(users) == 1
    assert users[0]["google_sub"] == "google-sub-123"
    assert users[0]["email_verified_at"] is not None


@pytest.mark.asyncio
async def test_google_oauth_rejects_state_mismatch(gateway_env):
    settings = gateway_env["settings"]
    settings.google_client_id = "gateway-client"
    settings.google_client_secret = "server-only-secret"

    start = await gateway_env["client"].get("/v1/auth/google")
    assert start.status_code == 302
    callback = await gateway_env["client"].get(
        "/v1/auth/google/callback",
        params={"code": "authorization-code", "state": "not-the-cookie-state"},
    )
    assert callback.status_code == 303
    assert "google_state_invalid" in callback.headers["location"]
    profile = await gateway_env["client"].get("/v1/auth/me")
    assert profile.status_code == 401
