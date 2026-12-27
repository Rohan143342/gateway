"""Batch API and file upload endpoints (OpenRouter-style)."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Any, List, Optional
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request

from app.config import get_settings
from app.deps import get_litellm_client, get_store, require_api_key
from app.schemas.api import BatchListResponse, BatchObject, BatchRequest, FileCreateRequest, FileObject
from app.schemas.openai import GatewayError
from app.services.ledger import PostgresLedgerStore
from app.services.litellm_client import LiteLLMClient, UsageBreakdown
from app.services.pricing import calculate_settlement_cost

router = APIRouter(prefix="/v1", tags=["batches"])


@router.post("/files", response_model=FileObject)
async def create_file(
    body: FileCreateRequest,
    request: Request,
    auth = Depends(require_api_key),
    store: PostgresLedgerStore = Depends(get_store),
) -> FileObject:
    settings = get_settings()
    content = body.content.encode("utf-8")
    if len(content) > settings.max_request_bytes:
        raise GatewayError(413, "File payload exceeds maximum allowed size", code="payload_too_large")
    created = await store.create_file(
        user_id=auth.user_id,
        filename=body.filename,
        purpose=body.purpose,
        content=content,
    )
    return FileObject(**created)


@router.get("/files/{file_id}", response_model=FileObject)
async def get_file(
    file_id: UUID,
    auth = Depends(require_api_key),
    store: PostgresLedgerStore = Depends(get_store),
) -> FileObject:
    row = await store.get_file(file_id)
    if not row or row["user_id"] != auth.user_id:
        raise GatewayError(404, "File not found", code="file_not_found")
    return FileObject(**row)


@router.delete("/files/{file_id}")
async def delete_file(
    file_id: UUID,
    auth = Depends(require_api_key),
    store: PostgresLedgerStore = Depends(get_store),
) -> dict[str, str]:
    deleted = await store.delete_file(file_id, auth.user_id)
    if not deleted:
        raise GatewayError(404, "File not found", code="file_not_found")
    return {"status": "deleted", "file_id": str(file_id)}


@router.post("/batches", response_model=BatchObject)
async def create_batch(
    body: BatchRequest,
    request: Request,
    auth = Depends(require_api_key),
    store: PostgresLedgerStore = Depends(get_store),
    litellm: LiteLLMClient = Depends(get_litellm_client),
) -> BatchObject:
    file_row = await store.get_file(body.input_file_id)
    if not file_row or file_row["user_id"] != auth.user_id:
        raise GatewayError(404, "Input file not found", code="file_not_found")

    content = file_row["content"]
    text = content.decode("utf-8") if isinstance(content, bytes) else str(content)
    lines = [line for line in text.splitlines() if line.strip()]
    for index, line in enumerate(lines):
        try:
            json.loads(line)
        except ValueError:
            await store.create_batch(
                user_id=auth.user_id,
                endpoint=body.endpoint,
                input_file_id=body.input_file_id,
                completion_window=body.completion_window,
                metadata=body.metadata,
                status="failed",
                errors={"line": index + 1, "message": "Invalid JSON"},
                request_counts={"completed": 0, "failed": 1, "total": len(lines)},
            )
            raise GatewayError(400, f"Invalid JSON on line {index + 1}", code="invalid_json")

    batch = await store.create_batch(
        user_id=auth.user_id,
        endpoint=body.endpoint,
        input_file_id=body.input_file_id,
        completion_window=body.completion_window,
        metadata=body.metadata,
        status="in_progress",
        request_counts={"completed": 0, "failed": 0, "total": len(lines)},
    )

    asyncio.create_task(
        _process_batch(
            app=request.app,
            store=store,
            litellm=litellm,
            batch_id=batch["id"],
            input_file_id=body.input_file_id,
            key_id=auth.key_id,
        )
    )
    return BatchObject(**batch)


@router.get("/batches/{batch_id}", response_model=BatchObject)
async def get_batch(
    batch_id: UUID,
    auth = Depends(require_api_key),
    store: PostgresLedgerStore = Depends(get_store),
) -> BatchObject:
    batch = await store.get_batch(batch_id)
    if not batch or batch["user_id"] != auth.user_id:
        raise GatewayError(404, "Batch not found", code="batch_not_found")
    return BatchObject(**batch)


@router.get("/batches", response_model=BatchListResponse)
async def list_batches(
    auth = Depends(require_api_key),
    store: PostgresLedgerStore = Depends(get_store),
    limit: int = 50,
    offset: int = 0,
) -> BatchListResponse:
    rows = await store.list_batches(user_id=auth.user_id, limit=limit, offset=offset)
    data = [BatchObject(**r) for r in rows]
    return BatchListResponse(
        data=data,
        first_id=data[0].id if data else None,
        last_id=data[-1].id if data else None,
        has_more=len(data) == limit,
    )


@router.post("/batches/{batch_id}/cancel")
async def cancel_batch(
    batch_id: UUID,
    auth = Depends(require_api_key),
    store: PostgresLedgerStore = Depends(get_store),
) -> dict[str, str]:
    cancelled = await store.cancel_batch(batch_id, auth.user_id)
    if not cancelled:
        raise GatewayError(404, "Batch not found or not cancellable", code="batch_not_found")
    return {"status": "cancelled", "batch_id": str(batch_id)}


async def _process_batch(
    app: Any,
    store: PostgresLedgerStore,
    litellm: LiteLLMClient,
    batch_id: UUID,
    input_file_id: UUID,
    key_id: UUID,
) -> None:
    settings = get_settings()
    now = lambda: datetime.now(timezone.utc)
    try:
        file_row = await store.get_file(input_file_id)
        content = file_row["content"]
        text = content.decode("utf-8") if isinstance(content, bytes) else str(content)
        lines = [line for line in text.splitlines() if line.strip()]

        completed = 0
        failed = 0
        output_lines: List[str] = []
        for index, line in enumerate(lines):
            custom_id = f"request-{index}"
            try:
                payload = json.loads(line)
                model = payload.get("model", "openai/gpt-5.4-mini")
                max_tokens = int(payload.get("max_tokens") or settings.default_max_tokens)
                price = await store.resolve_model_price(model)
                upstream_payload = {
                    "model": price.litellm_model_id,
                    "messages": payload.get("messages", [{"role": "user", "content": "hi"}]),
                    "max_tokens": max_tokens,
                }
                data, usage, _latency = await litellm.complete(
                    request_id=str(uuid4()),
                    payload=upstream_payload,
                    public_model_id=model,
                    timeout_seconds=settings.upstream_timeout_seconds,
                )
                cost_nano = calculate_settlement_cost(
                    UsageBreakdown(
                        prompt_tokens=usage.prompt_tokens,
                        cached_tokens=usage.cached_tokens,
                        completion_tokens=usage.completion_tokens,
                    ),
                    price,
                )
                await store.increment_key_spent(key_id, cost_nano)
                completed += 1
                output_lines.append(
                    json.dumps(
                        {
                            "id": custom_id,
                            "object": "batch.output",
                            "response": data,
                            "error": None,
                        }
                    )
                )
            except Exception:  # noqa: BLE001
                failed += 1
                output_lines.append(
                    json.dumps({"id": custom_id, "object": "batch.output", "response": None, "error": "upstream_error"})
                )

        output_file = await store.create_file(
            user_id=file_row["user_id"],
            filename=f"batch-{batch_id}.jsonl",
            purpose="batch",
            content=("\n".join(output_lines)).encode("utf-8"),
        )
        await store.set_batch_output_file(batch_id, output_file["id"])
        await store.update_batch_completion(
            batch_id,
            status="completed",
            completed_at=now(),
            request_counts={"completed": completed, "failed": failed, "total": len(lines)},
        )
    except Exception:  # noqa: BLE001
        await store.update_batch_completion(
            batch_id,
            status="failed",
            completed_at=now(),
            request_counts={"completed": 0, "failed": 0, "total": 0},
        )
