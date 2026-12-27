"""FastAPI dependencies for auth, store access, and bounded request parsing."""

from __future__ import annotations

import asyncio
import hmac
import time
from dataclasses import dataclass
from typing import Dict, List, Optional
from uuid import UUID

from fastapi import Depends, Header, Request

from app.config import Settings, get_settings
from app.schemas.openai import GatewayError
from app.services.ledger import AuthContext, ManagementKeyContext, PostgresLedgerStore, SessionUser, WorkspaceContext
from app.services.limits import RateLimiter
from app.services.litellm_client import LiteLLMClient
from app.services.modality_clients import ModalityLiteLLMClient
from app.services.provider_router import ProviderRouter


def get_store(request: Request) -> PostgresLedgerStore:
    return request.app.state.store


def get_rate_limiter(request: Request) -> RateLimiter:
    return request.app.state.rate_limiter


def get_litellm_client(request: Request) -> LiteLLMClient:
    return request.app.state.litellm_client


def get_provider_router(request: Request) -> ProviderRouter:
    return request.app.state.provider_router


def get_management_rate_limiter(request: Request):
    return request.app.state.management_rate_limiter


def _extract_bearer_token(authorization: Optional[str]) -> str:
    if not authorization:
        raise GatewayError(
            status_code=401,
            message="Missing Authorization header",
            error_type="authentication_error",
            code="missing_api_key",
        )
    parts = authorization.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise GatewayError(
            status_code=401,
            message="Authorization header must use Bearer <api_key>",
            error_type="authentication_error",
            code="invalid_auth_header",
        )
    return parts[1].strip()


async def require_api_key(
    request: Request,
    authorization: Optional[str] = Header(default=None),
) -> AuthContext:
    settings: Settings = get_settings()
    raw_key = _extract_bearer_token(authorization)
    store = get_store(request)
    return await store.authenticate_api_key(raw_key, settings.api_key_pepper)


async def require_session_user(
    request: Request,
    x_session_token: Optional[str] = Header(default=None),
) -> SessionUser:
    raw_token = x_session_token or request.cookies.get("gw_session")
    if not raw_token:
        auth_hdr = request.headers.get("authorization", "")
        if auth_hdr.lower().startswith("bearer ") and not auth_hdr[7:].strip().startswith("sk-gw-"):
            raw_token = auth_hdr[7:].strip()
    if not raw_token:
        raise GatewayError(
            status_code=401,
            message="Authentication required",
            error_type="authentication_error",
            code="missing_session",
        )
    store = get_store(request)
    return await store.authenticate_session(raw_token)


async def require_workspace_context(
    user: SessionUser = Depends(require_session_user),
    store: PostgresLedgerStore = Depends(get_store),
    x_workspace_id: Optional[UUID] = Header(default=None, alias="X-Workspace-ID"),
) -> WorkspaceContext:
    return await store.resolve_workspace(user.user_id, x_workspace_id)


async def require_workspace_admin(
    workspace: WorkspaceContext = Depends(require_workspace_context),
) -> WorkspaceContext:
    if workspace.role not in {"owner", "admin"}:
        raise GatewayError(403, "Workspace admin role required", error_type="permission_error", code="workspace_role_required")
    return workspace


async def require_workspace_owner(
    workspace: WorkspaceContext = Depends(require_workspace_context),
) -> WorkspaceContext:
    if workspace.role != "owner":
        raise GatewayError(403, "Workspace owner role required", error_type="permission_error", code="workspace_role_required")
    return workspace


async def require_admin_token(
    x_admin_token: Optional[str] = Header(default=None),
) -> None:
    settings: Settings = get_settings()
    if not x_admin_token or not hmac.compare_digest(
        x_admin_token.encode("utf-8"),
        settings.admin_bootstrap_token.encode("utf-8"),
    ):
        raise GatewayError(
            status_code=401,
            message="Invalid or missing admin token",
            error_type="authentication_error",
            code="invalid_admin_token",
        )


@dataclass(frozen=True)
class ManagementKeyContext:
    key_id: UUID
    user_id: UUID
    name: str
    key_prefix: str
    rate_limit_daily: int


class ManagementKeyRateLimiter:
    """In-memory sliding-window rate limiter for management keys (default 10k/day)."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._windows: Dict[str, List[float]] = {}

    async def check(self, key_id: str, limit: int) -> int:
        now = time.time()
        window_start = now - 86400.0
        async with self._lock:
            stamps = [t for t in self._windows.get(key_id, ()) if t > window_start]
            if len(stamps) >= limit:
                raise GatewayError(
                    status_code=429,
                    message="Management key rate limit exceeded",
                    error_type="rate_limit_error",
                    code="rate_limit_exceeded",
                )
            stamps.append(now)
            self._windows[key_id] = stamps
            return limit - len(stamps)


async def require_management_key(
    request: Request,
    authorization: Optional[str] = Header(default=None),
) -> ManagementKeyContext:
    settings: Settings = get_settings()
    raw_token = _extract_bearer_token(authorization)
    store = get_store(request)
    context = await store.authenticate_management_key(raw_token, settings.api_key_pepper)
    rate_limiter = get_management_rate_limiter(request)
    await rate_limiter.check(context.key_id, context.rate_limit_daily)
    return context


async def read_bounded_body(request: Request) -> bytes:
    """Read request body while strictly enforcing max_request_bytes before JSON parsing."""
    settings = get_settings()
    max_bytes = settings.max_request_bytes

    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > max_bytes:
                raise GatewayError(
                    status_code=413,
                    message=f"Request payload exceeds maximum allowed size of {max_bytes} bytes",
                    error_type="invalid_request_error",
                    code="payload_too_large",
                )
        except ValueError:
            raise GatewayError(
                status_code=400,
                message="Invalid Content-Length header",
                error_type="invalid_request_error",
                code="invalid_header",
            )

    chunks = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise GatewayError(
                status_code=413,
                message=f"Request payload exceeds maximum allowed size of {max_bytes} bytes",
                error_type="invalid_request_error",
                code="payload_too_large",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def get_modality_client(request: Request) -> ModalityLiteLLMClient:
    return request.app.state.modality_client
