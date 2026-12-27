from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, List, Optional, Tuple, Type, TypeVar

from pydantic import BaseModel, ValidationError

from app.config import Settings
from app.schemas.openai import GatewayError, ModelPricingSummary, OpenAIModelObject
from app.services.ledger import AuthContext, PostgresLedgerStore
from app.services.limits import RateLimiter
from app.services.modality_clients import ModalityLiteLLMClient
from app.services.pricing import (
    CostBound,
    ModelPrice,
    UsageBreakdown,
    _apply_markup_ceil,
    calculate_settlement_cost,
    count_tokens_exact,
    per_tok_nano_to_per_1m_usd_str,
)
from app.services.provider_router import ProviderRouter

SQ = chr(39)
ModalityUpstream = Callable[[], Awaitable[Tuple[Any, Optional[UsageBreakdown], int]]]
T = TypeVar('T', bound=BaseModel)

MODALITY_SURFACES = {
    'embeddings': 'embeddings',
    'image_generation': 'image_generation',
    'audio_speech': 'audio_speech',
    'audio_transcription': 'audio_transcription',
    'rerank': 'rerank',
    'video': 'video',
}


def parse_modality_body(raw_body: bytes, model_cls: Type[T]) -> T:
    try:
        payload = json.loads(raw_body)
    except ValueError as exc:
        raise GatewayError(
            status_code=400,
            message='Request body must be valid JSON',
            error_type='invalid_request_error',
            code='invalid_json',
        ) from exc
    if not isinstance(payload, dict):
        raise GatewayError(
            status_code=400,
            message='Request body must be a JSON object',
            code='invalid_json',
        )
    try:
        return model_cls.model_validate(payload)
    except ValidationError as exc:
        first_err = exc.errors()[0]
        loc = '.'.join(str(x) for x in first_err.get('loc', ())) or None
        if first_err.get('type') == 'extra_forbidden':
            msg = 'Unsupported or forbidden parameter ' + SQ + loc + SQ + ' in request body'
            code = 'unsupported_parameter'
        else:
            msg = 'Invalid request parameter ' + SQ + loc + SQ + ': ' + str(first_err.get('msg'))
            code = 'invalid_parameter'
        raise GatewayError(
            status_code=400,
            message=msg,
            error_type='invalid_request_error',
            param=loc,
            code=code,
        ) from exc


def upstream_base_url(settings: Settings, price: ModelPrice) -> str:
    return settings.provider_endpoints.get(price.provider_name) or price.provider_base_url or settings.litellm_base_url


def pricing_summary(m: ModelPrice) -> ModelPricingSummary:
    return ModelPricingSummary(
        price_version=m.version_tag,
        provider=m.provider_name,
        context_window=m.context_window,
        max_output_tokens=m.max_output_tokens,
        long_context_threshold=m.long_context_threshold,
        input_usd_per_1m=per_tok_nano_to_per_1m_usd_str(m.input_nano_per_tok),
        output_usd_per_1m=per_tok_nano_to_per_1m_usd_str(m.output_nano_per_tok),
        cached_read_usd_per_1m=per_tok_nano_to_per_1m_usd_str(m.cached_read_nano_per_tok),
        cache_write_5m_usd_per_1m=(
            per_tok_nano_to_per_1m_usd_str(m.cache_write_5m_nano_per_tok)
            if m.cache_write_5m_nano_per_tok
            else None
        ),
        cache_write_1h_usd_per_1m=(
            per_tok_nano_to_per_1m_usd_str(m.cache_write_1h_nano_per_tok)
            if m.cache_write_1h_nano_per_tok
            else None
        ),
        long_input_usd_per_1m=(
            per_tok_nano_to_per_1m_usd_str(m.long_input_nano_per_tok)
            if m.long_input_nano_per_tok is not None
            else None
        ),
        long_output_usd_per_1m=(
            per_tok_nano_to_per_1m_usd_str(m.long_output_nano_per_tok)
            if m.long_output_nano_per_tok is not None
            else None
        ),
        long_cached_read_usd_per_1m=(
            per_tok_nano_to_per_1m_usd_str(m.long_cached_read_nano_per_tok)
            if m.long_cached_read_nano_per_tok is not None
            else None
        ),
        markup_bps=m.markup_bps,
        supports_tools=m.supports_tools,
        supports_json_mode=m.supports_json_mode,
        supports_caching=m.supports_caching,
        supports_vision=m.supports_vision,
        supports_reasoning=m.supports_reasoning,
    )


def catalog_entries(models: List[ModelPrice], surface: str) -> List[OpenAIModelObject]:
    return [
        OpenAIModelObject(
            id=m.public_model_id,
            owned_by=m.provider_name,
            created=m.created,
            pricing=pricing_summary(m),
        )
        for m in models
        if surface in (m.api_surfaces or ['chat_completions'])
    ]


def bound_embeddings_cost(inputs: List[str], price: ModelPrice) -> CostBound:
    tokens = sum(count_tokens_exact(text) for text in inputs)
    worst_base = tokens * price.input_nano_per_tok
    return CostBound(
        prompt_tokens_bound=tokens,
        effective_max_output_tokens=0,
        worst_case_nano=_apply_markup_ceil(worst_base, price.markup_bps),
    )


def bound_fixed_unit_cost(units: int, price: ModelPrice) -> CostBound:
    rate = price.output_nano_per_tok or price.input_nano_per_tok or 1
    worst_base = max(0, units) * rate
    return CostBound(
        prompt_tokens_bound=max(0, units),
        effective_max_output_tokens=0,
        worst_case_nano=_apply_markup_ceil(worst_base, price.markup_bps),
    )


class ModalityRouter:
    def __init__(
        self,
        *,
        settings: Settings,
        store: PostgresLedgerStore,
        rate_limiter: RateLimiter,
        client: ModalityLiteLLMClient,
        provider_router: ProviderRouter,
    ) -> None:
        self.settings = settings
        self.store = store
        self.rate_limiter = rate_limiter
        self.client = client
        self.provider_router = provider_router

    async def resolve_price_for_modality(
        self, store: PostgresLedgerStore, model_name: str, modality: str
    ) -> ModelPrice:
        if modality not in (self.settings.modality_enabled or []):
            raise GatewayError(
                status_code=404,
                message='Modality ' + SQ + modality + SQ + ' is not enabled',
                code='modality_not_enabled',
            )
        price = await store.resolve_model_price(model_name)
        surfaces = list(price.api_surfaces or ['chat_completions'])
        if modality not in surfaces:
            raise GatewayError(
                status_code=400,
                message='Model ' + SQ + model_name + SQ + ' does not support the ' + SQ + modality + SQ + ' modality',
                param='model',
                code='modality_not_supported',
            )
        return price

    async def _settle_hold(
        self,
        request_id,
        actual_cost_nano: int,
        status_code: int,
        latency_ms: int,
        error_code: Optional[str] = None,
        usage: Optional[UsageBreakdown] = None,
    ) -> None:
        await self.store.settle_hold(
            request_id=request_id,
            actual_cost_nano=actual_cost_nano,
            status_code=status_code,
            is_streaming=False,
            client_disconnected=False,
            prompt_tokens=usage.prompt_tokens if usage else 0,
            cached_tokens=usage.cached_tokens if usage else 0,
            cache_write_tokens=usage.cache_write_tokens if usage else 0,
            completion_tokens=usage.completion_tokens if usage else 0,
            reasoning_tokens=usage.reasoning_tokens if usage else 0,
            latency_ms=latency_ms,
            ttft_ms=None,
            error_code=error_code,
            cache_write_5m_tokens=usage.cache_write_5m_tokens if usage else 0,
            cache_write_1h_tokens=usage.cache_write_1h_tokens if usage else 0,
        )

    async def execute(
        self,
        *,
        request_id,
        auth: AuthContext,
        price: ModelPrice,
        hold_nano: int,
        estimated_tokens: int,
        upstream_call: ModalityUpstream,
        fixed_cost_nano: int = 0,
    ) -> Tuple[Any, Optional[UsageBreakdown], int]:
        settings = self.settings
        started = time.monotonic()
        await self.rate_limiter.check_rpm_and_tpm(
            key_id=str(auth.key_id),
            request_id=str(request_id),
            rpm_limit=auth.rpm_limit,
            tpm_limit=auth.tpm_limit,
            estimated_tokens=estimated_tokens,
        )
        conc_cm = self.rate_limiter.acquire_concurrency(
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
            key_row = await self.store.get_api_key_by_id(auth.key_id)
            credit_limit_nano = key_row.get("credit_limit_nano") if key_row else None
            if credit_limit_nano is not None and int(key_row.get("spent_nano", 0)) + hold_nano > credit_limit_nano:
                raise GatewayError(402, "Key credit limit exceeded", code="key_credit_limit_exceeded")

            await self.store.acquire_hold(
                request_id=request_id,
                auth=auth,
                price=price,
                hold_nano=hold_nano,
                gateway_instance_id=settings.gateway_instance_id,
                expires_at=expires_at,
            )
            hold_acquired = True
            try:
                payload, usage, latency_ms = await upstream_call()
            except GatewayError as exc:
                latency_ms = int((time.monotonic() - started) * 1000)
                self.provider_router.record_metrics(
                    price.provider_name, price.public_model_id, latency_ms, 0, exc.status_code, 0
                )
                await self._settle_hold(request_id, 0, exc.status_code, latency_ms, error_code=exc.code)
                raise
            except Exception as exc:
                latency_ms = int((time.monotonic() - started) * 1000)
                self.provider_router.record_metrics(
                    price.provider_name, price.public_model_id, latency_ms, 0, 502, 0
                )
                await self._settle_hold(request_id, 0, 502, latency_ms, error_code='internal_error')
                raise GatewayError(502, 'Internal gateway error', error_type='api_error') from exc

            if usage is not None:
                actual_nano = calculate_settlement_cost(usage, price)
            else:
                actual_nano = fixed_cost_nano
            self.provider_router.record_metrics(
                price.provider_name,
                price.public_model_id,
                latency_ms,
                latency_ms,
                200,
                usage.completion_tokens if usage else 0,
            )
            await self._settle_hold(request_id, actual_nano, 200, latency_ms, usage=usage)
            return payload, usage, latency_ms
        finally:
            await conc_cm.__aexit__(None, None, None)
