"""GET /v1/models endpoint serving active versioned models and pricing metadata."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.deps import get_store
from app.schemas.openai import ModelListResponse, ModelPricingSummary, OpenAIModelObject
from app.services.ledger import PostgresLedgerStore
from app.services.pricing import per_tok_nano_to_per_1m_usd_str

router = APIRouter(prefix="/v1", tags=["models"])


@router.get("/models", response_model=ModelListResponse)
async def list_models(store: PostgresLedgerStore = Depends(get_store)) -> ModelListResponse:
    models = await store.list_active_models()
    data = [
        OpenAIModelObject(
            id=m.public_model_id,
            owned_by=m.provider_name,
            created=m.created,
            pricing=ModelPricingSummary(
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
                long_cached_read_usd_per_1m=(
                    per_tok_nano_to_per_1m_usd_str(m.long_cached_read_nano_per_tok)
                    if m.long_cached_read_nano_per_tok is not None
                    else None
                ),
                long_output_usd_per_1m=(
                    per_tok_nano_to_per_1m_usd_str(m.long_output_nano_per_tok)
                    if m.long_output_nano_per_tok is not None
                    else None
                ),
                markup_bps=m.markup_bps,
                supports_tools=m.supports_tools,
                supports_json_mode=m.supports_json_mode,
                supports_caching=m.supports_caching,
                supports_vision=m.supports_vision,
                supports_reasoning=m.supports_reasoning,
            ),
        )
        for m in models
    ]
    return ModelListResponse(data=data)
