"""GET /v1/balance and GET /v1/usage endpoints."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Query

from app.deps import get_store, require_api_key
from app.schemas.api import (
    BalanceResponse,
    KeySpendSummary,
    UsageLogItem,
    UsageModelBreakdown,
    UsageResponse,
)
from app.schemas.openai import GatewayError
from app.services.ledger import AuthContext, PostgresLedgerStore
from app.services.pricing import nano_to_usd_str

router = APIRouter(prefix="/v1", tags=["account"])


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@router.get("/balance", response_model=BalanceResponse)
async def get_balance(
    auth: AuthContext = Depends(require_api_key),
    store: PostgresLedgerStore = Depends(get_store),
) -> BalanceResponse:
    bal = await store.get_balance(auth)
    spend_limit = bal["spend_limit_nano"]
    spent = int(bal["spent_nano"])
    remaining = max(0, spend_limit - spent) if spend_limit is not None else None

    return BalanceResponse(
        currency=bal["currency"],
        available_nano=int(bal["available_nano"]),
        held_nano=int(bal["held_nano"]),
        deficit_nano=int(bal["deficit_nano"]),
        available_usd=nano_to_usd_str(int(bal["available_nano"])),
        held_usd=nano_to_usd_str(int(bal["held_nano"])),
        key=KeySpendSummary(
            key_id=auth.key_id,
            key_prefix=auth.key_prefix,
            name=auth.key_name,
            spend_limit_nano=spend_limit,
            spent_nano=spent,
            remaining_nano=remaining,
        ),
    )


@router.get("/usage", response_model=UsageResponse)
async def get_usage(
    from_utc: Optional[datetime] = Query(default=None),
    to_utc: Optional[datetime] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    auth: AuthContext = Depends(require_api_key),
    store: PostgresLedgerStore = Depends(get_store),
) -> UsageResponse:
    now = datetime.now(timezone.utc)
    end_dt = _ensure_utc(to_utc) if to_utc else now
    start_dt = _ensure_utc(from_utc) if from_utc else (end_dt - timedelta(days=30))
    if start_dt > end_dt:
        raise GatewayError(
            status_code=400,
            message="from_utc must be earlier than or equal to to_utc",
            param="from_utc",
            code="invalid_date_range",
        )

    raw = await store.get_usage(
        auth.user_id,
        start_dt,
        end_dt,
        limit=limit,
        workspace_id=auth.workspace_id,
    )
    by_model = [
        UsageModelBreakdown(
            public_model_id=row["public_model_id"],
            request_count=int(row["request_count"]),
            prompt_tokens=int(row["prompt_tokens"]),
            cached_tokens=int(row["cached_tokens"]),
            completion_tokens=int(row["completion_tokens"]),
            cost_nano=int(row["cost_nano"]),
            cost_usd=nano_to_usd_str(int(row["cost_nano"])),
        )
        for row in raw["by_model"]
    ]
    recent = [
        UsageLogItem(
            request_id=row["request_id"],
            public_model_id=row["public_model_id"],
            provider_name=row["provider_name"],
            status_code=int(row["status_code"]),
            is_streaming=bool(row["is_streaming"]),
            client_disconnected=bool(row["client_disconnected"]),
            prompt_tokens=int(row["prompt_tokens"]),
            cached_tokens=int(row["cached_tokens"]),
            completion_tokens=int(row["completion_tokens"]),
            reasoning_tokens=int(row["reasoning_tokens"]),
            cost_nano=int(row["cost_nano"]),
            cost_usd=nano_to_usd_str(int(row["cost_nano"])),
            latency_ms=int(row["latency_ms"]),
            created_at=row["created_at"],
        )
        for row in raw["recent_requests"]
    ]

    total_cost = sum(m.cost_nano for m in by_model)
    return UsageResponse(
        from_utc=start_dt,
        to_utc=end_dt,
        total_requests=sum(m.request_count for m in by_model),
        total_prompt_tokens=sum(m.prompt_tokens for m in by_model),
        total_cached_tokens=sum(m.cached_tokens for m in by_model),
        total_completion_tokens=sum(m.completion_tokens for m in by_model),
        total_cost_nano=total_cost,
        total_cost_usd=nano_to_usd_str(total_cost),
        by_model=by_model,
        recent_requests=recent,
    )
