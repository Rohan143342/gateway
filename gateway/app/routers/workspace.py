"""Session-authenticated workspace logs, presets, guardrails and routing."""

from __future__ import annotations

import csv
import io
import statistics
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.deps import (
    get_store,
    require_workspace_admin,
    require_workspace_context,
    require_session_user,
)
from app.schemas.openai import ChatCompletionRequest, GatewayError
from app.services.ledger import WorkspaceContext

router = APIRouter(prefix="/v1/workspace", tags=["workspace"])


def _status_matches(code: int, status: Optional[str]) -> bool:
    if status is None:
        return True
    if status == "2xx":
        return 200 <= code < 300
    if status == "4xx":
        return 400 <= code < 500
    if status == "5xx":
        return 500 <= code < 600
    return code == int(status)


class PresetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    model: str = Field(min_length=1, max_length=128)
    system_prompt: Optional[str] = Field(default=None, max_length=10000)
    parameters: Dict[str, Any] = Field(default_factory=dict)


class RoutingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    default_model: Optional[str] = None
    fallback_models: List[str] = Field(default_factory=list, max_length=10)
    allowed_models: List[str] = Field(default_factory=list, max_length=500)
    monthly_budget_nano: Optional[int] = Field(default=None, ge=0)
    store_content: Optional[bool] = None
    webhook_url: Optional[str] = None
    routing_sort: Optional[str] = Field(default=None, pattern="^(balanced|price|throughput|latency)$")
    default_service_tier: Optional[str] = Field(default=None, max_length=80)
    allowed_service_tiers: List[str] = Field(default_factory=list, max_length=20)


class AlertRuleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    metric: str = Field(pattern="^(success_rate_bps|error_count|latency_p95_ms|throughput_per_minute|cost_nano)$")
    comparator: str = Field(pattern="^(lt|gt|gte)$")
    threshold: int = Field(ge=0, le=9_223_372_036_854_775_807)
    window_minutes: int = Field(default=15, ge=15, le=1440)
    enabled: bool = True


class WorkspaceProfileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    data_retention_days: Optional[int] = Field(default=None, ge=0, le=3650)
    store_content: Optional[bool] = None


class WorkspaceCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)


class WorkspaceMemberRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=5, max_length=254)
    role: str = Field(pattern="^(admin|viewer)$")


class WorkspaceMemberRoleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str = Field(pattern="^(admin|viewer)$")


@router.get("/list")
async def list_workspaces(user=Depends(require_session_user), store=Depends(get_store)):
    return {"data": await store.list_workspaces(user.user_id)}


@router.post("/create")
async def create_workspace(
    body: WorkspaceCreateRequest,
    user=Depends(require_session_user),
    store=Depends(get_store),
):
    return await store.create_workspace(user.user_id, body.name.strip())


@router.get("/settings")
async def workspace_settings(
    workspace: WorkspaceContext = Depends(require_workspace_context),
    store=Depends(get_store),
):
    settings = await store.get_workspace_settings(workspace.workspace_id)
    return {**settings, "role": workspace.role}


@router.patch("/settings")
async def save_workspace_profile(
    body: WorkspaceProfileRequest,
    workspace: WorkspaceContext = Depends(require_workspace_admin),
    store=Depends(get_store),
):
    updated = await store.update_workspace_profile(
        workspace.workspace_id,
        name=body.name.strip() if body.name is not None else None,
        data_retention_days=body.data_retention_days,
        store_content=body.store_content,
    )
    return updated


@router.get("/members")
async def workspace_members(
    workspace: WorkspaceContext = Depends(require_workspace_context),
    store=Depends(get_store),
):
    return {"data": await store.list_workspace_members(workspace.workspace_id)}


@router.post("/members")
async def add_workspace_member(
    body: WorkspaceMemberRequest,
    workspace: WorkspaceContext = Depends(require_workspace_admin),
    store=Depends(get_store),
):
    return await store.add_workspace_member(workspace.workspace_id, body.email.strip().lower(), body.role)


@router.patch("/members/{member_id}")
async def change_workspace_member_role(
    member_id: str,
    body: WorkspaceMemberRoleRequest,
    workspace: WorkspaceContext = Depends(require_workspace_admin),
    store=Depends(get_store),
):
    try:
        member_uuid = UUID(member_id)
    except ValueError as exc:
        raise GatewayError(400, "Member ID must be a UUID", code="invalid_member_id") from exc
    if not await store.update_workspace_member_role(workspace.workspace_id, member_uuid, body.role):
        raise GatewayError(404, "Workspace member not found or is the owner", code="member_not_found")
    return {"updated": True}


@router.delete("/members/{member_id}")
async def remove_workspace_member(
    member_id: str,
    workspace: WorkspaceContext = Depends(require_workspace_admin),
    store=Depends(get_store),
):
    try:
        member_uuid = UUID(member_id)
    except ValueError as exc:
        raise GatewayError(400, "Member ID must be a UUID", code="invalid_member_id") from exc
    if not await store.remove_workspace_member(workspace.workspace_id, member_uuid):
        raise GatewayError(404, "Workspace member not found or is the owner", code="member_not_found")
    return {"removed": True}


@router.get("/presets")
async def list_presets(workspace: WorkspaceContext = Depends(require_workspace_context), store=Depends(get_store)):
    return {"data": await store.list_presets(workspace.user_id, workspace.workspace_id)}


@router.put("/presets/{name}")
async def save_preset(name: str, body: PresetRequest, workspace: WorkspaceContext = Depends(require_workspace_admin), store=Depends(get_store)):
    if name != body.name:
        raise GatewayError(400, "Preset name in path and body must match", code="invalid_preset")
    if "model" in body.parameters or "messages" in body.parameters:
        raise GatewayError(400, "Preset parameters cannot override model or messages", code="invalid_preset")
    try:
        ChatCompletionRequest.model_validate(
            {
                "model": body.model,
                "messages": [{"role": "user", "content": "validation"}],
                **body.parameters,
            }
        )
    except ValidationError as exc:
        raise GatewayError(400, "Preset contains unsupported request parameters", code="invalid_preset") from exc
    row = await store.create_or_update_preset(
        workspace.user_id, name, body.model, body.system_prompt, body.parameters, workspace.workspace_id
    )
    return row


@router.delete("/presets/{name}")
async def delete_preset(name: str, workspace: WorkspaceContext = Depends(require_workspace_admin), store=Depends(get_store)):
    return {"deleted": await store.delete_preset(workspace.user_id, name, workspace.workspace_id)}


@router.put("/routing")
async def save_routing(body: RoutingRequest, workspace: WorkspaceContext = Depends(require_workspace_admin), store=Depends(get_store)):
    return await store.update_workspace_settings(
        workspace.user_id,
        body.default_model,
        body.fallback_models,
        body.allowed_models,
        body.monthly_budget_nano,
        body.store_content,
        body.webhook_url,
        workspace.workspace_id,
        body.routing_sort,
        body.default_service_tier,
        body.allowed_service_tiers,
    )


@router.get("/logs")
async def logs(
    date: Optional[str] = Query(default=None),
    model: Optional[str] = Query(default=None),
    key: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=500),
    workspace: WorkspaceContext = Depends(require_workspace_context),
    store=Depends(get_store),
):
    date_filter = None
    if date:
        try:
            date_filter = datetime.strptime(date, "%Y-%m-%d")
        except ValueError as exc:
            raise GatewayError(400, "Date must use YYYY-MM-DD format", param="date", code="invalid_date") from exc
    if status and status not in {"2xx", "4xx", "5xx"} and not (status.isdigit() and 100 <= int(status) <= 599):
        raise GatewayError(400, "Status must be an HTTP code, 2xx, 4xx, or 5xx", param="status", code="invalid_status")
    if hasattr(store, "list_workspace_logs"):
        return await store.list_workspace_logs(
            workspace.user_id,
            workspace_id=workspace.workspace_id,
            date_filter=date_filter,
            model=model,
            key_prefix=key,
            status=status,
            limit=page_size,
            offset=(page - 1) * page_size,
        )

    rows = getattr(store, "request_logs", {})
    filtered = [
        r for r in rows.values()
        if r.get("workspace_id") == workspace.workspace_id
        and (model is None or r["public_model_id"] == model)
        and (key is None or r.get("key_prefix") == key)
        and _status_matches(r["status_code"], status)
    ]
    if date_filter:
        filtered = [r for r in filtered if r["created_at"].date() == date_filter.date()]
    filtered.sort(key=lambda r: r["created_at"], reverse=True)
    start = (page - 1) * page_size
    return {"data": filtered[start:start + page_size], "page": page, "page_size": page_size, "total": len(filtered)}


@router.get("/logs.csv")
async def logs_csv(
    date: Optional[str] = None,
    model: Optional[str] = None,
    key: Optional[str] = None,
    status: Optional[str] = None,
    workspace: WorkspaceContext = Depends(require_workspace_context),
    store=Depends(get_store),
):
    date_filter = None
    if date:
        try:
            date_filter = datetime.strptime(date, "%Y-%m-%d")
        except ValueError as exc:
            raise GatewayError(400, "Date must use YYYY-MM-DD format", param="date", code="invalid_date") from exc
    if status and status not in {"2xx", "4xx", "5xx"} and not (status.isdigit() and 100 <= int(status) <= 599):
        raise GatewayError(400, "Status must be an HTTP code, 2xx, 4xx, or 5xx", param="status", code="invalid_status")
    if hasattr(store, "list_workspace_logs"):
        result = await store.list_workspace_logs(
            workspace.user_id,
            workspace_id=workspace.workspace_id,
            date_filter=date_filter,
            model=model,
            key_prefix=key,
            status=status,
            limit=5000,
            offset=0,
        )
        rows = result["data"]
    else:
        rows = [
            r for r in getattr(store, "request_logs", {}).values()
            if r.get("workspace_id") == workspace.workspace_id
            and (model is None or r["public_model_id"] == model)
            and (key is None or r.get("key_prefix") == key)
            and (date_filter is None or r["created_at"].date() == date_filter.date())
            and _status_matches(r["status_code"], status)
        ]
    output = io.StringIO(newline="")
    fields = ["request_id", "created_at", "public_model_id", "key_prefix", "status_code", "latency_ms", "ttft_ms", "prompt_tokens", "completion_tokens", "cached_tokens", "cost_nano", "is_streaming", "error_code", "error_class"]
    writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return StreamingResponse(io.BytesIO(output.getvalue().encode("utf-8")), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=requests.csv"})


@router.get("/activity")
async def activity(
    days: int = Query(default=30, ge=1, le=365),
    workspace: WorkspaceContext = Depends(require_workspace_context),
    store=Depends(get_store),
):
    usage = await store.get_usage_by_day_and_model(
        workspace.user_id, days, workspace_id=workspace.workspace_id
    )
    rows = usage["series"]
    total_requests = sum(r["request_count"] for r in rows)
    total_tokens = sum(r["total_tokens"] for r in rows)
    cached_tokens = sum(r.get("cached_tokens", 0) for r in rows)
    total_cost = sum(r["cost_nano"] for r in rows)
    blended = (total_cost * 1_000_000 // total_tokens) if total_tokens else 0
    by_model = {}
    by_key = {}
    log_data = await store.list_workspace_logs(
        workspace.user_id, workspace_id=workspace.workspace_id, limit=5000, offset=0
    )
    for r in log_data["data"]:
        by_model[r["public_model_id"]] = by_model.get(r["public_model_id"], 0) + r["cost_nano"]
        by_key[r.get("key_prefix", "unknown")] = by_key.get(r.get("key_prefix", "unknown"), 0) + r["cost_nano"]
    now = datetime.now(timezone.utc)
    period_start = now - timedelta(days=days)
    prior_start = period_start - timedelta(days=days)
    prior_usage = await store.get_usage(
        workspace.user_id,
        prior_start,
        period_start,
        workspace_id=workspace.workspace_id,
    )
    prior_requests = sum(int(row["request_count"]) for row in prior_usage["by_model"])
    prior_tokens = sum(
        int(row["prompt_tokens"]) + int(row["completion_tokens"])
        for row in prior_usage["by_model"]
    )
    prior_cached_tokens = sum(int(row.get("cached_tokens", 0)) for row in prior_usage["by_model"])
    prior_cost = sum(int(row["cost_nano"]) for row in prior_usage["by_model"])
    return {
        "series": rows,
        "totals": {
            "requests": total_requests,
            "tokens": total_tokens,
            "cached_tokens": cached_tokens,
            "cache_share_bps": cached_tokens * 10000 // total_tokens if total_tokens else 0,
            "cost_nano": total_cost,
            "blended_nano_per_1m_tokens": blended,
        },
        "comparison": {
            "requests": prior_requests,
            "tokens": prior_tokens,
            "cached_tokens": prior_cached_tokens,
            "cache_share_bps": prior_cached_tokens * 10000 // prior_tokens if prior_tokens else 0,
            "cost_nano": prior_cost,
            "blended_nano_per_1m_tokens": prior_cost * 1_000_000 // prior_tokens if prior_tokens else 0,
        },
        "by_model": [{"model": k, "cost_nano": v} for k, v in by_model.items()],
        "by_key": [{"key_prefix": k, "cost_nano": v} for k, v in by_key.items()],
    }


def _percentile(values: List[int], percentile: float) -> int:
    if not values:
        return 0
    ordered = sorted(int(value) for value in values)
    index = max(0, min(len(ordered) - 1, int(round((percentile / 100.0) * (len(ordered) - 1)))))
    return ordered[index]


@router.get("/observability")
async def observability(
    window_minutes: int = Query(default=15, ge=15, le=1440),
    workspace: WorkspaceContext = Depends(require_workspace_context),
    store=Depends(get_store),
) -> Dict[str, Any]:
    """Return bounded, metadata-only live telemetry for one workspace."""
    now = datetime.now(timezone.utc)
    since = now - timedelta(minutes=window_minutes)
    if hasattr(store, "get_workspace_observability"):
        return await store.get_workspace_observability(
            workspace.workspace_id,
            since,
            now,
            window_minutes,
        )

    rows = [
        row
        for row in getattr(store, "request_logs", {}).values()
        if row.get("workspace_id") == workspace.workspace_id
        and row.get("created_at") is not None
        and row["created_at"] >= since
    ]
    return _observability_summary(rows, since, now, window_minutes)


def _observability_summary(
    rows: List[Dict[str, Any]],
    since: datetime,
    now: datetime,
    window_minutes: int,
) -> Dict[str, Any]:
    latencies = [max(0, int(row.get("latency_ms") or 0)) for row in rows]
    ttfts = [max(0, int(row["ttft_ms"])) for row in rows if row.get("ttft_ms") is not None]
    success_count = sum(200 <= int(row.get("status_code") or 0) < 400 for row in rows)
    errors: Dict[str, int] = {}
    by_model: Dict[str, Dict[str, int]] = {}
    for row in rows:
        code = str(row.get("error_code") or ("http_" + str(row.get("status_code") or 0) if int(row.get("status_code") or 0) >= 400 else "none"))
        if code != "none":
            errors[code] = errors.get(code, 0) + 1
        model = str(row.get("public_model_id") or "unknown")
        model_row = by_model.setdefault(model, {"requests": 0, "errors": 0, "cost_nano": 0})
        model_row["requests"] += 1
        if int(row.get("status_code") or 0) >= 400:
            model_row["errors"] += 1
        model_row["cost_nano"] += int(row.get("cost_nano") or 0)

    bucket_minutes = 1 if window_minutes <= 15 else 5 if window_minutes <= 60 else 60
    bucket_count = max(1, int(window_minutes / bucket_minutes))
    bucket_seconds = bucket_minutes * 60
    series: List[Dict[str, Any]] = []
    for index in range(bucket_count):
        bucket_start = since + timedelta(seconds=index * bucket_seconds)
        bucket_end = min(now, bucket_start + timedelta(seconds=bucket_seconds))
        bucket_rows = [
            row for row in rows
            if bucket_start <= row["created_at"] < bucket_end
        ]
        bucket_latencies = [max(0, int(row.get("latency_ms") or 0)) for row in bucket_rows]
        series.append({
            "bucket_start": bucket_start.isoformat(),
            "requests": len(bucket_rows),
            "success_count": sum(200 <= int(row.get("status_code") or 0) < 400 for row in bucket_rows),
            "error_count": sum(int(row.get("status_code") or 0) >= 400 for row in bucket_rows),
            "latency_p95_ms": _percentile(bucket_latencies, 95),
        })

    return {
        "generated_at": now.isoformat(),
        "window_minutes": window_minutes,
        "totals": {
            "requests": len(rows),
            "success_count": success_count,
            "error_count": len(rows) - success_count,
            "success_rate_bps": (success_count * 10000 // len(rows)) if rows else 10000,
            "throughput_per_minute": round(len(rows) / window_minutes, 3),
            "tokens": sum(int(row.get("prompt_tokens") or 0) + int(row.get("completion_tokens") or 0) for row in rows),
            "cost_nano": sum(int(row.get("cost_nano") or 0) for row in rows),
            "latency_p50_ms": _percentile(latencies, 50),
            "latency_p95_ms": _percentile(latencies, 95),
            "latency_max_ms": max(latencies, default=0),
            "ttft_p50_ms": _percentile(ttfts, 50),
            "ttft_p95_ms": _percentile(ttfts, 95),
        },
        "top_errors": [
            {"code": code, "count": count}
            for code, count in sorted(errors.items(), key=lambda item: (-item[1], item[0]))[:8]
        ],
        "by_model": [
            {"model": model, **values}
            for model, values in sorted(by_model.items(), key=lambda item: (-item[1]["requests"], item[0]))
        ],
        "series": series,
    }


@router.get("/alert-rules")
async def list_alert_rules(
    workspace: WorkspaceContext = Depends(require_workspace_context),
    store=Depends(get_store),
) -> Dict[str, Any]:
    if hasattr(store, "list_workspace_alert_rules"):
        return {"data": await store.list_workspace_alert_rules(workspace.workspace_id)}
    rules = getattr(store, "workspace_alert_rules", {})
    return {
        "data": [
            row for row in rules.values()
            if row["workspace_id"] == workspace.workspace_id
        ]
    }


@router.post("/alert-rules")
async def create_alert_rule(
    body: AlertRuleRequest,
    workspace: WorkspaceContext = Depends(require_workspace_admin),
    store=Depends(get_store),
) -> Dict[str, Any]:
    if hasattr(store, "create_workspace_alert_rule"):
        return await store.create_workspace_alert_rule(workspace.workspace_id, body.model_dump())
    rules = getattr(store, "workspace_alert_rules", None)
    if rules is None:
        raise GatewayError(503, "Alert rule storage is unavailable", code="alert_storage_unavailable")
    for row in rules.values():
        if row["workspace_id"] == workspace.workspace_id and row["name"].lower() == body.name.strip().lower():
            raise GatewayError(409, "An alert rule with this name already exists", code="alert_rule_duplicate")
    rule_id = uuid4()
    now = datetime.now(timezone.utc)
    row = {
        "id": rule_id,
        "workspace_id": workspace.workspace_id,
        **body.model_dump(),
        "name": body.name.strip(),
        "created_at": now,
        "updated_at": now,
    }
    rules[rule_id] = row
    return row


@router.patch("/alert-rules/{rule_id}")
async def update_alert_rule(
    rule_id: UUID,
    body: AlertRuleRequest,
    workspace: WorkspaceContext = Depends(require_workspace_admin),
    store=Depends(get_store),
) -> Dict[str, Any]:
    if hasattr(store, "update_workspace_alert_rule"):
        row = await store.update_workspace_alert_rule(workspace.workspace_id, rule_id, body.model_dump())
        if not row:
            raise GatewayError(404, "Alert rule was not found", code="alert_rule_not_found")
        return row
    rules = getattr(store, "workspace_alert_rules", {})
    row = rules.get(rule_id)
    if not row or row["workspace_id"] != workspace.workspace_id:
        raise GatewayError(404, "Alert rule was not found", code="alert_rule_not_found")
    for other_id, other in rules.items():
        if other_id != rule_id and other["workspace_id"] == workspace.workspace_id and other["name"].lower() == body.name.strip().lower():
            raise GatewayError(409, "An alert rule with this name already exists", code="alert_rule_duplicate")
    row.update(**body.model_dump(), name=body.name.strip(), updated_at=datetime.now(timezone.utc))
    return row


@router.delete("/alert-rules/{rule_id}")
async def delete_alert_rule(
    rule_id: UUID,
    workspace: WorkspaceContext = Depends(require_workspace_admin),
    store=Depends(get_store),
) -> Dict[str, bool]:
    if hasattr(store, "delete_workspace_alert_rule"):
        deleted = await store.delete_workspace_alert_rule(workspace.workspace_id, rule_id)
    else:
        rules = getattr(store, "workspace_alert_rules", {})
        row = rules.get(rule_id)
        deleted = bool(row and row["workspace_id"] == workspace.workspace_id)
        if deleted:
            del rules[rule_id]
    if not deleted:
        raise GatewayError(404, "Alert rule was not found", code="alert_rule_not_found")
    return {"deleted": True}


@router.get("/alerts")
async def active_alerts(
    workspace: WorkspaceContext = Depends(require_workspace_context),
    store=Depends(get_store),
) -> Dict[str, Any]:
    if hasattr(store, "list_workspace_alert_rules"):
        rules = await store.list_workspace_alert_rules(workspace.workspace_id)
    else:
        rules = [
            row for row in getattr(store, "workspace_alert_rules", {}).values()
            if row["workspace_id"] == workspace.workspace_id
        ]

    active: List[Dict[str, Any]] = []
    now = datetime.now(timezone.utc)
    for rule in rules:
        if not rule["enabled"]:
            continue
        window_minutes = int(rule["window_minutes"])
        telemetry = await observability(window_minutes, workspace, store)
        totals = telemetry["totals"]
        value = totals.get(rule["metric"])
        if value is None:
            continue
        comparator = rule["comparator"]
        threshold = int(rule["threshold"])
        triggered = (
            value < threshold if comparator == "lt"
            else value > threshold if comparator == "gt"
            else value >= threshold
        )
        if triggered:
            active.append({
                "rule_id": str(rule["id"]),
                "name": rule["name"],
                "metric": rule["metric"],
                "comparator": comparator,
                "threshold": threshold,
                "value": value,
                "window_minutes": window_minutes,
                "triggered_at": now.isoformat(),
            })
    return {"data": active, "generated_at": now.isoformat()}


@router.get("/alert-events")
async def alert_event_history(
    limit: int = Query(default=100, ge=1, le=500),
    workspace: WorkspaceContext = Depends(require_workspace_context),
    store=Depends(get_store),
) -> Dict[str, Any]:
    if hasattr(store, "list_workspace_alert_events"):
        events = await store.list_workspace_alert_events(workspace.workspace_id, limit)
    else:
        events = [
            row for row in getattr(store, "workspace_alert_events", {}).values()
            if row["workspace_id"] == workspace.workspace_id
        ]
        events.sort(key=lambda row: row["fired_at"], reverse=True)
        events = events[:limit]
    return {"data": events}
