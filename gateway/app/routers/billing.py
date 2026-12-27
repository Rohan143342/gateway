"""Billing, Stripe Checkout, signed webhooks, crash recovery, and provider reconciliation routes."""

from __future__ import annotations

from datetime import date
from typing import Any, Dict, List, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, ConfigDict, Field

from app.config import get_settings
from app.deps import get_store, read_bounded_body, require_admin_token, require_api_key
from app.services.ledger import AuthContext
from app.services.payments import BillingService
from app.services.reconciliation import run_daily_reconciliation

router = APIRouter(tags=["billing"])


class CheckoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount_cents: int = Field(
        ge=100,
        le=1_000_000,
        description="USD credit amount in cents; the applicable platform fee is charged on top.",
    )


class ReconciliationRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    report_date: date
    provider_invoices_nano: Dict[str, int]


def get_billing_service(request: Request) -> BillingService:
    return request.app.state.billing_service


@router.post("/v1/billing/checkout")
async def create_checkout(
    body: CheckoutRequest,
    request: Request,
    auth: AuthContext = Depends(require_api_key),
    billing: BillingService = Depends(get_billing_service),
) -> Dict[str, Any]:
    client_ip = request.client.host if request.client else "unknown"
    return await billing.create_topup_checkout(
        user_id=auth.user_id,
        amount_cents=body.amount_cents,
        client_ip=client_ip,
        request_id=str(uuid4()),
    )


@router.get("/v1/billing/payments")
async def list_payments(
    auth: AuthContext = Depends(require_api_key),
    store=Depends(get_store),
) -> List[Dict[str, Any]]:
    return await store.list_user_payments(auth.user_id)


@router.post("/v1/webhooks/stripe")
async def stripe_webhook(
    request: Request,
    stripe_signature: Optional[str] = Header(default=None, alias="Stripe-Signature"),
    billing: BillingService = Depends(get_billing_service),
) -> Dict[str, Any]:
    raw_body = await read_bounded_body(request)
    return await billing.process_signed_webhook(raw_body, stripe_signature)


@router.post("/v1/admin/recovery/run", dependencies=[Depends(require_admin_token)])
async def trigger_hold_recovery(store=Depends(get_store)) -> Dict[str, int]:
    recovered = await store.recover_expired_holds(limit=500)
    return {"recovered_holds": recovered}


@router.post("/v1/admin/reconciliation/run", dependencies=[Depends(require_admin_token)])
async def trigger_reconciliation(
    body: ReconciliationRunRequest,
    store=Depends(get_store),
) -> List[Dict[str, Any]]:
    settings = get_settings()
    return await run_daily_reconciliation(
        store=store,
        report_date=body.report_date,
        provider_invoices_nano=body.provider_invoices_nano,
        tolerance_nano=settings.reconciliation_tolerance_nano,
    )


@router.get("/v1/admin/reconciliation", dependencies=[Depends(require_admin_token)])
async def get_reconciliation_reports(store=Depends(get_store)) -> List[Dict[str, Any]]:
    return await store.list_reconciliation_reports(limit=60)
