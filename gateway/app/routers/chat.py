"""POST /v1/chat/completions endpoint with strict allowlist, atomic hold, and disconnect-safe streaming."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import AsyncIterator, Dict, List, Optional, Set, Tuple
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import ValidationError
from cryptography.fernet import Fernet, InvalidToken

from app.config import Settings, get_settings
from app.deps import (
    get_litellm_client,
    get_provider_router,
    get_rate_limiter,
    get_store,
    read_bounded_body,
    require_api_key,
)
from app.schemas.openai import ChatCompletionRequest, GatewayError

from app.services.ledger import AuthContext, PostgresLedgerStore
from app.services.intelligence_router import AUTO_MODEL_ID, IntelligenceRouter
from app.services.limits import RateLimiter
from app.services.litellm_client import LiteLLMClient, StreamMetrics, build_upstream_payload
from app.services.pricing import ModelPrice, bound_request_cost, calculate_settlement_cost
from app.services.provider_router import ProviderRouter, ProviderSelection

router = APIRouter(prefix="/v1", tags=["chat"])
SQ = chr(39)


def _parse_and_validate_request(raw_body: bytes) -> ChatCompletionRequest:
    try:
        payload = json.loads(raw_body)
    except ValueError as exc:
        raise GatewayError(
            status_code=400,
            message="Request body must be valid JSON",
            error_type="invalid_request_error",
            code="invalid_json",
        ) from exc

    if not isinstance(payload, dict):
        raise GatewayError(
            status_code=400,
            message="Request body must be a JSON object",
            error_type="invalid_request_error",
            code="invalid_json",
        )

    try:
        return ChatCompletionRequest.model_validate(payload)
    except ValidationError as exc:
        first_err = exc.errors()[0]
        loc = ".".join(str(x) for x in first_err.get("loc", ())) or None
        if first_err.get("type") == "extra_forbidden":
            msg = f"Unsupported or forbidden parameter {SQ}{loc}{SQ} in request body"
            code = "unsupported_parameter"
        else:
            msg = f"Invalid request parameter {SQ}{loc}{SQ}: {first_err.get('msg')}"
            code = "invalid_parameter"
        raise GatewayError(
            status_code=400,
            message=msg,
            error_type="invalid_request_error",
            param=loc,
            code=code,
        ) from exc


@router.post("/chat/completions", response_model=None)
async def chat_completions(
    request: Request,
    auth: AuthContext = Depends(require_api_key),
    store: PostgresLedgerStore = Depends(get_store),
    rate_limiter: RateLimiter = Depends(get_rate_limiter),
    litellm: LiteLLMClient = Depends(get_litellm_client),
    provider_router: ProviderRouter = Depends(get_provider_router),
) -> JSONResponse | StreamingResponse:
    settings = get_settings()
    raw_body = await read_bounded_body(request)
    payload = json.loads(raw_body)
    if not isinstance(payload, dict):
        raise GatewayError(400, "Request body must be a JSON object", code="invalid_json")

    model_name = payload.get("model")
    if isinstance(model_name, str) and model_name.startswith("@preset/"):
        preset_name = model_name[len("@preset/"):]
        preset = await store.get_preset(auth.user_id, preset_name, auth.workspace_id)
        if preset is None:
            raise GatewayError(404, "Preset not found", param="model", code="preset_not_found")
        preset_payload = dict(preset["parameters"])
        preset_payload.update(payload)
        preset_payload["model"] = preset["model"]
        system_prompt = preset.get("system_prompt")
        if system_prompt:
            messages = preset_payload.get("messages")
            if not isinstance(messages, list):
                raise GatewayError(400, "Preset requires messages", code="invalid_preset")
            preset_payload["messages"] = [{"role": "system", "content": system_prompt}, *messages]
        raw_body = json.dumps(preset_payload).encode("utf-8")
    req = _parse_and_validate_request(raw_body)

    routing = await store.get_account_routing(auth.user_id, auth.workspace_id)
    if provider_router.historical_metrics_stale():
        observations = await store.get_model_routing_performance(days=14)
        provider_router.load_historical_metrics(observations)
    if req.model is None:
        req.model = routing.get("default_model") or AUTO_MODEL_ID

    auto_decision = None
    if req.model == AUTO_MODEL_ID:
        auto_decision = await IntelligenceRouter().route_chat(
            req,
            auth=auth,
            routing=routing,
            store=store,
            provider_router=provider_router,
            default_max_tokens=settings.default_max_tokens,
        )
        price = auto_decision.price
        req.model = price.public_model_id
    else:
        candidates = [req.model, *routing.get("fallback_models", [])]
        price = None
        for candidate in candidates:
            try:
                price = await store.resolve_model_price(candidate)
                req.model = candidate
                break
            except GatewayError:
                continue
        if price is None:
            raise GatewayError(404, f"Model {SQ}{req.model}{SQ} does not exist or has no healthy provider", param="model", code="model_not_found")



    # OpenRouter-style provider routing: resolve candidate providers from the model price row.
    provider_names: List[str] = [price.provider_name, *(price.provider_fallbacks or [])]
    seen: set[str] = set()
    provider_names = [p for p in provider_names if p and not (p in seen or seen.add(p))]
    candidate_prices = [replace(price, provider_name=name) for name in provider_names]

    selection = ProviderSelection(
        sort=req.sort or routing.get("routing_sort") or "balanced",
        only=req.only,
        ignore=req.ignore,
        order=req.order,
        max_price=req.max_price,
        preferred_min_throughput=req.preferred_min_throughput,
        preferred_max_latency=req.preferred_max_latency,
    )
    ranked = provider_router.rank_providers(candidate_prices, selection)
    if not ranked:
        raise GatewayError(400, "No eligible provider matches selection", param="model", code="no_eligible_provider")
    provider_entries = [
        (
            cand,
            settings.provider_endpoints.get(cand.provider_name)
            or cand.provider_base_url
            or settings.litellm_base_url,
        )
        for cand in ranked
    ]

    byok_keys: Dict[str, str] = {}
    workspace_settings = await store.get_workspace_settings(auth.workspace_id)
    byok_only = bool(workspace_settings.get("byok_only", False))
    if byok_only:
        encryption_key = settings.byok_encryption_key.strip()
        if encryption_key:
            try:
                fernet = Fernet(encryption_key.encode("ascii"))
            except (ValueError, UnicodeEncodeError):
                fernet = None
            if fernet is not None:
                for cand, _base_url in provider_entries:
                    ciphertext = await store.get_workspace_byok_secret(auth.workspace_id, cand.provider_name)
                    if ciphertext:
                        try:
                            byok_keys[cand.provider_name] = fernet.decrypt(bytes(ciphertext)).decode("utf-8")
                        except (InvalidToken, UnicodeDecodeError):
                            continue
    if byok_only:
        provider_entries = [
            entry for entry in provider_entries
            if entry[0].provider_name in byok_keys
        ]
        if not provider_entries:
            raise GatewayError(
                400,
                "BYOK-only routing requires a configured key for every eligible provider",
                code="byok_key_required",
            )

    route_headers = {
        "X-Gateway-Selected-Model": price.public_model_id,
        "X-Gateway-Route": "auto" if auto_decision else "explicit",
    }
    if byok_only:
        route_headers["X-Gateway-BYOK"] = "true"
    if auto_decision:
        route_headers["X-Gateway-Route-Strategy"] = auto_decision.strategy
        route_headers["X-Gateway-Eligible-Models"] = str(auto_decision.eligible_models)
        route_headers["X-Gateway-Route-Reasons"] = ",".join(auto_decision.reasons)

    bound = bound_request_cost(req, price, settings.default_max_tokens)

    key_row = await store.get_api_key_by_id(auth.key_id)
    credit_limit_nano = key_row.get("credit_limit_nano") if key_row else None
    if credit_limit_nano is not None and int(key_row.get("spent_nano", 0)) + bound.worst_case_nano > credit_limit_nano:
        raise GatewayError(402, "Key credit limit exceeded", code="key_credit_limit_exceeded")

    request_id = uuid4()
    await rate_limiter.check_rpm_and_tpm(
        key_id=str(auth.key_id),
        request_id=str(request_id),
        rpm_limit=auth.rpm_limit,
        tpm_limit=auth.tpm_limit,
        estimated_tokens=bound.prompt_tokens_bound,
    )

    conc_cm = rate_limiter.acquire_concurrency(
        key_id=str(auth.key_id),
        max_concurrent=auth.max_concurrent,
        ttl_seconds=int(settings.upstream_timeout_seconds) + settings.hold_grace_seconds,
    )
    await conc_cm.__aenter__()

    hold_acquired = False
    try:
        expires_at = datetime.now(timezone.utc) + timedelta(
            seconds=settings.upstream_timeout_seconds + settings.hold_grace_seconds
        )
        await store.acquire_hold(
            request_id=request_id,
            auth=auth,
            price=price,
            hold_nano=bound.worst_case_nano,
            gateway_instance_id=settings.gateway_instance_id,
            expires_at=expires_at,
        )
        hold_acquired = True

        upstream_payload = build_upstream_payload(req, price, bound.effective_max_output_tokens)

        if not req.stream:
            return await _handle_non_streaming(
                request_id=request_id,
                upstream_payload=upstream_payload,
                price=price,
                litellm=litellm,
                store=store,
                timeout_seconds=settings.upstream_timeout_seconds,
                provider_entries=provider_entries,
                provider_router=provider_router,
                route_headers=route_headers,
                byok_keys=byok_keys,
            )

        return await _handle_streaming(
            request=request,
            request_id=request_id,
            upstream_payload=upstream_payload,
            price=price,
            prompt_tokens_bound=bound.prompt_tokens_bound,
            effective_max_output_tokens=bound.effective_max_output_tokens,
            litellm=litellm,
            store=store,
            conc_cm=conc_cm,
            timeout_seconds=settings.upstream_timeout_seconds,
            provider_entries=provider_entries,
            provider_router=provider_router,
            route_headers=route_headers,
            byok_keys=byok_keys,
        )
    except BaseException:
        if not req.stream or not hold_acquired:
            await conc_cm.__aexit__(None, None, None)
        raise



async def _handle_non_streaming(
    request_id,
    upstream_payload,
    price,
    litellm: LiteLLMClient,
    store: PostgresLedgerStore,
    timeout_seconds: float,
    provider_entries: List[Tuple[ModelPrice, str]],
    provider_router: ProviderRouter,
    route_headers: Dict[str, str],
    byok_keys: Dict[str, str],
) -> JSONResponse:
    started = time.monotonic()
    last_error: Optional[GatewayError] = None
    for cand, base_url in provider_entries:
        attempt_started = time.monotonic()
        try:
            data, usage, latency_ms = await litellm.complete(
                request_id=str(request_id),
                payload=upstream_payload,
                public_model_id=price.public_model_id,
                timeout_seconds=timeout_seconds,
                provider_base_url=base_url,
                provider_api_key=byok_keys.get(cand.provider_name),
            )
            cost_nano = calculate_settlement_cost(usage, price)
            provider_router.record_metrics(
                cand.provider_name, cand.public_model_id, latency_ms, latency_ms, 200, usage.completion_tokens
            )
            await store.settle_hold(
                request_id=request_id,
                actual_cost_nano=cost_nano,
                status_code=200,
                is_streaming=False,
                client_disconnected=False,
                prompt_tokens=usage.prompt_tokens,
                cached_tokens=usage.cached_tokens,
                cache_write_tokens=usage.cache_write_tokens,
                completion_tokens=usage.completion_tokens,
                reasoning_tokens=usage.reasoning_tokens,
                latency_ms=latency_ms,
                ttft_ms=latency_ms,
                cache_write_5m_tokens=usage.cache_write_5m_tokens,
                cache_write_1h_tokens=usage.cache_write_1h_tokens,
                used_byok=cand.provider_name in byok_keys,
            )
            return JSONResponse(
                status_code=200,
                content=data,
                headers={"X-Request-ID": str(request_id), **route_headers},
            )
        except GatewayError as exc:
            latency_ms = int((time.monotonic() - attempt_started) * 1000)
            provider_router.record_metrics(cand.provider_name, cand.public_model_id, latency_ms, 0, exc.status_code, 0)
            last_error = exc
            if not provider_router.should_fallback(exc.status_code):
                await store.settle_hold(
                    request_id=request_id,
                    actual_cost_nano=0,
                    status_code=exc.status_code,
                    is_streaming=False,
                    client_disconnected=False,
                    prompt_tokens=0,
                    cached_tokens=0,
                    cache_write_tokens=0,
                    completion_tokens=0,
                    reasoning_tokens=0,
                    latency_ms=latency_ms,
                    ttft_ms=None,
                    error_code=exc.code,
                    used_byok=cand.provider_name in byok_keys,
                )
                raise
            continue
        except Exception as exc:
            latency_ms = int((time.monotonic() - attempt_started) * 1000)
            provider_router.record_metrics(cand.provider_name, cand.public_model_id, latency_ms, 0, 502, 0)
            last_error = GatewayError(status_code=502, message="Internal gateway error", error_type="api_error")
            continue
    assert last_error is not None
    await store.settle_hold(
        request_id=request_id,
        actual_cost_nano=0,
        status_code=last_error.status_code,
        is_streaming=False,
        client_disconnected=False,
        prompt_tokens=0,
        cached_tokens=0,
        cache_write_tokens=0,
        completion_tokens=0,
        reasoning_tokens=0,
        latency_ms=int((time.monotonic() - started) * 1000),
        ttft_ms=None,
        error_code=last_error.code,
        used_byok=bool(last_error and provider_entries and provider_entries[-1][0].provider_name in byok_keys),
    )
    raise last_error



async def _handle_streaming(
    request: Request,
    request_id,
    upstream_payload,
    price,
    prompt_tokens_bound: int,
    effective_max_output_tokens: int,
    litellm: LiteLLMClient,
    store: PostgresLedgerStore,
    conc_cm,
    timeout_seconds: float,
    provider_entries: List[Tuple[ModelPrice, str]],
    provider_router: ProviderRouter,
    route_headers: Dict[str, str],
    byok_keys: Dict[str, str],
) -> StreamingResponse:
    metrics = StreamMetrics()
    last_error: Optional[GatewayError] = None
    stream_iter = None
    first_chunk = None
    chosen = None
    for cand, base_url in provider_entries:
        cand_stream = litellm.stream_events(
            request_id=str(request_id),
            payload=upstream_payload,
            public_model_id=price.public_model_id,
            timeout_seconds=timeout_seconds,
            metrics=metrics,
            provider_base_url=base_url,
            provider_api_key=byok_keys.get(cand.provider_name),
        )
        try:
            first_chunk = await cand_stream.__anext__()
            chosen = cand
            stream_iter = cand_stream
            break
        except StopAsyncIteration:
            first_chunk = b"data: [DONE]\n\n"
            chosen = cand
            stream_iter = cand_stream
            break
        except GatewayError as exc:
            await cand_stream.aclose()
            latency_ms = int((time.monotonic() - metrics.started_at) * 1000)
            provider_router.record_metrics(cand.provider_name, cand.public_model_id, latency_ms, 0, exc.status_code, 0)
            last_error = exc
            if not provider_router.should_fallback(exc.status_code):
                await conc_cm.__aexit__(None, None, None)
                await store.settle_hold(
                    request_id=request_id,
                    actual_cost_nano=0,
                    status_code=exc.status_code,
                    is_streaming=True,
                    client_disconnected=False,
                    prompt_tokens=0,
                    cached_tokens=0,
                    cache_write_tokens=0,
                    completion_tokens=0,
                    reasoning_tokens=0,
                    latency_ms=latency_ms,
                    ttft_ms=None,
                    error_code=exc.code,
                )
                raise
            continue
        except Exception as exc:
            await cand_stream.aclose()
            latency_ms = int((time.monotonic() - metrics.started_at) * 1000)
            provider_router.record_metrics(cand.provider_name, cand.public_model_id, latency_ms, 0, 502, 0)
            last_error = GatewayError(status_code=502, message="Upstream stream failed", error_type="api_error")
            continue
    if chosen is None:
        assert last_error is not None
        await conc_cm.__aexit__(None, None, None)
        await store.settle_hold(
            request_id=request_id,
            actual_cost_nano=0,
            status_code=last_error.status_code,
            is_streaming=True,
            client_disconnected=False,
            prompt_tokens=0,
            cached_tokens=0,
            cache_write_tokens=0,
            completion_tokens=0,
            reasoning_tokens=0,
            latency_ms=int((time.monotonic() - metrics.started_at) * 1000),
            ttft_ms=None,
            error_code=last_error.code,
            used_byok=bool(provider_entries and provider_entries[-1][0].provider_name in byok_keys),
        )
        raise last_error



    pending_tasks: Set[asyncio.Task] = request.app.state.pending_settlements

    async def _finalize(disconnected: bool) -> None:
        latency_ms = int((time.monotonic() - metrics.started_at) * 1000)
        usage = metrics.extract_usage_or_fallback(
            prompt_tokens_bound,
            effective_max_output_tokens,
        )
        actual_cost = calculate_settlement_cost(usage, price)
        if chosen is not None:
            provider_router.record_metrics(
                chosen.provider_name,
                chosen.public_model_id,
                latency_ms,
                metrics.ttft_ms or 0,
                metrics.status_code,
                usage.completion_tokens,
            )
        try:
            await store.settle_hold(
                request_id=request_id,
                actual_cost_nano=actual_cost,
                status_code=metrics.status_code,
                is_streaming=True,
                client_disconnected=disconnected,
                prompt_tokens=usage.prompt_tokens,
                cached_tokens=usage.cached_tokens,
                cache_write_tokens=usage.cache_write_tokens,
                completion_tokens=usage.completion_tokens,
                reasoning_tokens=usage.reasoning_tokens,
                latency_ms=latency_ms,
                ttft_ms=metrics.ttft_ms,
                error_code=metrics.error_code,
                cache_write_5m_tokens=usage.cache_write_5m_tokens,
                cache_write_1h_tokens=usage.cache_write_1h_tokens,
                used_byok=bool(chosen is not None and chosen.provider_name in byok_keys),
            )
        finally:
            await conc_cm.__aexit__(None, None, None)

    async def sse_generator() -> AsyncIterator[bytes]:
        completed_cleanly = False
        disconnected = False
        try:
            yield first_chunk
            async for chunk in stream_iter:
                if await request.is_disconnected():
                    disconnected = True
                    break
                yield chunk
            else:
                completed_cleanly = True
        except (asyncio.CancelledError, GeneratorExit):
            disconnected = True
            raise
        except GatewayError as exc:
            err_payload = {
                "error": {
                    "message": exc.message,
                    "type": exc.error_type,
                    "param": exc.param,
                    "code": exc.code,
                }
            }
            yield f"data: {json.dumps(err_payload)}\n\ndata: [DONE]\n\n".encode("utf-8")
            completed_cleanly = True
        finally:
            try:
                await stream_iter.aclose()
            except Exception:
                pass
            if completed_cleanly and not disconnected:
                await _finalize(False)
            else:
                task = asyncio.create_task(_finalize(True))
                pending_tasks.add(task)
                task.add_done_callback(pending_tasks.discard)

    return StreamingResponse(
        sse_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "X-Request-ID": str(request_id),
            **route_headers,
        },
    )

