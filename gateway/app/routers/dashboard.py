"""Session-authenticated developer dashboard endpoints (balance, keys, daily usage, top-ups, invoices)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.config import get_settings
from app.deps import get_store, require_session_user, require_workspace_admin, require_workspace_context
from app.schemas.api import ApiKeyListItem, CreateApiKeyResponse
from app.schemas.openai import GatewayError
from app.services.ledger import SessionUser, WorkspaceContext
from app.services.payments import BillingService
from app.services.pricing import nano_to_usd_str

router = APIRouter(prefix="/v1/dashboard", tags=["dashboard"])


class DashboardCreateKeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    spend_limit_nano: Optional[int] = Field(default=None, ge=0)
    expires_at: Optional[datetime] = None
    rpm_limit: Optional[int] = Field(default=None, ge=1)
    allowed_models: List[str] = Field(default_factory=list)


class DashboardCheckoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount_cents: int = Field(ge=100, le=1_000_000)


@router.get("/overview")
async def dashboard_overview(
    days: int = Query(default=30, ge=1, le=365),
    workspace: WorkspaceContext = Depends(require_workspace_context),
    store=Depends(get_store),
) -> Dict[str, Any]:
    bal = await store.get_user_balance_by_id(workspace.user_id)
    usage = await store.get_usage_by_day_and_model(
        workspace.user_id, days=days, workspace_id=workspace.workspace_id
    )
    keys = await store.list_api_keys(workspace.user_id, workspace.workspace_id)
    payments = await store.list_user_payments(workspace.user_id)
    now = datetime.now(timezone.utc)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month_usage = await store.get_usage(
        workspace.user_id, month_start, now, limit=1, workspace_id=workspace.workspace_id
    )
    today_usage = await store.get_usage(
        workspace.user_id, today_start, now, limit=1, workspace_id=workspace.workspace_id
    )

    return {
        "balance": {
            "currency": bal["currency"],
            "available_nano": int(bal["available_nano"]),
            "held_nano": int(bal["held_nano"]),
            "deficit_nano": int(bal["deficit_nano"]),
            "available_usd": nano_to_usd_str(int(bal["available_nano"])),
            "held_usd": nano_to_usd_str(int(bal["held_nano"])),
        },
        "usage_series": usage["series"],
        "month_spend_nano": sum(int(row["cost_nano"]) for row in month_usage["by_model"]),
        "requests_today": sum(int(row["request_count"]) for row in today_usage["by_model"]),
        "keys": [ApiKeyListItem(**k).model_dump() for k in keys],
        "payments": payments,
    }


@router.post("/keys", response_model=CreateApiKeyResponse)
async def create_dashboard_key(
    body: DashboardCreateKeyRequest,
    workspace: WorkspaceContext = Depends(require_workspace_admin),
    store=Depends(get_store),
) -> CreateApiKeyResponse:
    settings = get_settings()
    created = await store.create_api_key(
        user_id=workspace.user_id,
        name=body.name,
        pepper=settings.api_key_pepper,
        spend_limit_nano=body.spend_limit_nano,
        rpm_limit=body.rpm_limit or settings.default_rpm_limit,
        tpm_limit=settings.default_tpm_limit,
        max_concurrent=settings.default_max_concurrent,
        expires_at=body.expires_at,
        allowed_models=body.allowed_models,
        workspace_id=workspace.workspace_id,
    )
    return CreateApiKeyResponse(**created)


@router.delete("/keys/{key_id}")
async def revoke_dashboard_key(
    key_id: UUID,
    workspace: WorkspaceContext = Depends(require_workspace_admin),
    store=Depends(get_store),
) -> Dict[str, str]:
    revoked = await store.revoke_api_key(
        workspace.user_id, key_id, workspace.workspace_id
    )
    if not revoked:
        raise GatewayError(404, "API key not found or already revoked", param="key_id", code="key_not_found")
    return {"status": "revoked", "key_id": str(key_id)}


@router.post("/checkout")
async def create_dashboard_checkout(
    body: DashboardCheckoutRequest,
    request: Request,
    user: SessionUser = Depends(require_session_user),
) -> Dict[str, Any]:
    client_ip = request.client.host if request.client else "unknown"
    billing: BillingService = request.app.state.billing_service
    return await billing.create_topup_checkout(
        user_id=user.user_id,
        amount_cents=body.amount_cents,
        client_ip=client_ip,
        request_id=str(uuid4()),
    )
