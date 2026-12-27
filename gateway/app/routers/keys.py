"""User & hashed API key management endpoints (Phase 1 admin bootstrap + key listing/revocation)."""

from __future__ import annotations

from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends

from app.config import get_settings
from app.deps import get_store, require_admin_token, require_api_key, require_management_key
from app.schemas.api import (
    ApiKeyListItem,
    CreateApiKeyRequest,
    CreateApiKeyResponse,
    CreateManagementKeyRequest,
    CreateManagementKeyResponse,
    CreateUserRequest,
    CreateUserResponse,
    CreditCapRequest,
    ManagementKeyListItem,
)
from app.schemas.openai import GatewayError
from app.services.ledger import AuthContext, ManagementKeyContext, PostgresLedgerStore

router = APIRouter(prefix="/v1", tags=["keys"])


@router.post("/admin/users", response_model=CreateUserResponse, dependencies=[Depends(require_admin_token)])
async def create_user_admin(
    body: CreateUserRequest,
    store: PostgresLedgerStore = Depends(get_store),
) -> CreateUserResponse:
    created = await store.create_user(
        email=body.email,
        password=body.password,
        initial_credit_nano=body.initial_credit_nano,
        country_code=body.country_code,
    )
    return CreateUserResponse(**created)


@router.post("/admin/keys", response_model=CreateApiKeyResponse, dependencies=[Depends(require_admin_token)])
async def create_api_key_admin(
    body: CreateApiKeyRequest,
    store: PostgresLedgerStore = Depends(get_store),
) -> CreateApiKeyResponse:
    settings = get_settings()
    created = await store.create_api_key(
        user_id=body.user_id,
        name=body.name,
        pepper=settings.api_key_pepper,
        spend_limit_nano=body.spend_limit_nano,
        credit_limit_nano=body.credit_limit_nano,
        rpm_limit=body.rpm_limit or settings.default_rpm_limit,
        tpm_limit=body.tpm_limit or settings.default_tpm_limit,
        max_concurrent=body.max_concurrent or settings.default_max_concurrent,
        expires_at=body.expires_at,
    )
    return CreateApiKeyResponse(**created)


@router.get("/keys", response_model=List[ApiKeyListItem])
async def list_keys(
    auth: AuthContext = Depends(require_api_key),
    store: PostgresLedgerStore = Depends(get_store),
) -> List[ApiKeyListItem]:
    rows = await store.list_api_keys(auth.user_id)
    return [ApiKeyListItem(**r) for r in rows]


@router.delete("/keys/{key_id}")
async def revoke_key(
    key_id: UUID,
    auth: AuthContext = Depends(require_api_key),
    store: PostgresLedgerStore = Depends(get_store),
) -> dict[str, str]:
    revoked = await store.revoke_api_key(auth.user_id, key_id)
    if not revoked:
        raise GatewayError(
            status_code=404,
            message="API key not found or already revoked",
            param="key_id",
            code="key_not_found",
        )
    return {"status": "revoked", "key_id": str(key_id)}


# --- OpenRouter-style management API key endpoints ---
# Authenticated with a management key; used to create/update/delete inference API keys.


@router.post("/management/keys", response_model=CreateApiKeyResponse, dependencies=[Depends(require_management_key)])
async def management_create_key(
    body: CreateApiKeyRequest,
    auth: ManagementKeyContext = Depends(require_management_key),
    store: PostgresLedgerStore = Depends(get_store),
) -> CreateApiKeyResponse:
    settings = get_settings()
    created = await store.create_api_key(
        user_id=auth.user_id,
        name=body.name,
        pepper=settings.api_key_pepper,
        spend_limit_nano=body.spend_limit_nano,
        credit_limit_nano=body.credit_limit_nano,
        rpm_limit=body.rpm_limit or settings.default_rpm_limit,
        tpm_limit=body.tpm_limit or settings.default_tpm_limit,
        max_concurrent=body.max_concurrent or settings.default_max_concurrent,
        expires_at=body.expires_at,
    )
    return CreateApiKeyResponse(**created)


@router.get("/management/keys", response_model=List[ApiKeyListItem], dependencies=[Depends(require_management_key)])
async def management_list_keys(
    auth: ManagementKeyContext = Depends(require_management_key),
    store: PostgresLedgerStore = Depends(get_store),
) -> List[ApiKeyListItem]:
    rows = await store.list_api_keys(auth.user_id)
    return [ApiKeyListItem(**r) for r in rows]


@router.patch("/management/keys/{key_id}", dependencies=[Depends(require_management_key)])
async def management_update_key(
    key_id: UUID,
    body: CreditCapRequest,
    auth: ManagementKeyContext = Depends(require_management_key),
    store: PostgresLedgerStore = Depends(get_store),
) -> dict[str, str]:
    updated = await store.update_api_key(
        key_id=key_id,
        user_id=auth.user_id,
        credit_limit_nano=body.credit_limit_nano,
    )
    if not updated:
        raise GatewayError(status_code=404, message="API key not found", param="key_id", code="key_not_found")
    return {"status": "updated", "key_id": str(key_id)}


@router.delete("/management/keys/{key_id}", dependencies=[Depends(require_management_key)])
async def management_delete_key(
    key_id: UUID,
    auth: ManagementKeyContext = Depends(require_management_key),
    store: PostgresLedgerStore = Depends(get_store),
) -> dict[str, str]:
    revoked = await store.revoke_api_key(auth.user_id, key_id)
    if not revoked:
        raise GatewayError(
            status_code=404,
            message="API key not found or already revoked",
            param="key_id",
            code="key_not_found",
        )
    return {"status": "revoked", "key_id": str(key_id)}


# --- Management key lifecycle (admin bootstrap) ---


@router.post("/admin/management-keys", response_model=CreateManagementKeyResponse, dependencies=[Depends(require_admin_token)])
async def create_management_key_admin(
    body: CreateManagementKeyRequest,
    store: PostgresLedgerStore = Depends(get_store),
) -> CreateManagementKeyResponse:
    settings = get_settings()
    created = await store.create_management_key(
        user_id=body.user_id,
        name=body.name,
        pepper=settings.api_key_pepper,
        rate_limit_daily=body.rate_limit_daily or settings.management_key_rate_limit_daily,
        expires_at=body.expires_at,
    )
    return CreateManagementKeyResponse(**created)


@router.get("/admin/management-keys", response_model=List[ManagementKeyListItem], dependencies=[Depends(require_admin_token)])
async def list_management_keys_admin(
    user_id: Optional[UUID] = None,
    store: PostgresLedgerStore = Depends(get_store),
) -> List[ManagementKeyListItem]:
    rows = await store.list_management_keys(user_id=user_id)
    return [ManagementKeyListItem(**r) for r in rows]


@router.delete("/admin/management-keys/{key_id}", dependencies=[Depends(require_admin_token)])
async def revoke_management_key_admin(
    key_id: UUID,
    store: PostgresLedgerStore = Depends(get_store),
) -> dict[str, str]:
    revoked = await store.revoke_management_key(key_id)
    if not revoked:
        raise GatewayError(status_code=404, message="Management key not found or already revoked", param="key_id", code="key_not_found")
    return {"status": "revoked", "key_id": str(key_id)}
