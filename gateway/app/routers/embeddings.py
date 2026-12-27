from __future__ import annotations

from typing import Any, Optional, Tuple
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.config import Settings, get_settings
from app.deps import get_modality_client, get_provider_router, get_rate_limiter, get_store, read_bounded_body, require_api_key
from app.schemas.openai import (
    EmbeddingObject,
    EmbeddingRequest,
    EmbeddingResponse,
    EmbeddingUsage,
    GatewayError,
    ModelListResponse,
)
from app.services.ledger import AuthContext, PostgresLedgerStore
from app.services.limits import RateLimiter
from app.services.modality_clients import ModalityLiteLLMClient
from app.services.modality_router import ModalityRouter, bound_embeddings_cost, catalog_entries, parse_modality_body, upstream_base_url
from app.services.pricing import ModelPrice, UsageBreakdown
from app.services.provider_router import ProviderRouter

router = APIRouter(prefix='/v1', tags=['embeddings'])


@router.post('/embeddings', response_model=None)
async def create_embeddings(
    request: Request,
    auth: AuthContext = Depends(require_api_key),
    store: PostgresLedgerStore = Depends(get_store),
    rate_limiter: RateLimiter = Depends(get_rate_limiter),
    client: ModalityLiteLLMClient = Depends(get_modality_client),
    provider_router: ProviderRouter = Depends(get_provider_router),
) -> JSONResponse:
    settings = get_settings()
    raw_body = await read_bounded_body(request)
    req = parse_modality_body(raw_body, EmbeddingRequest)

    modality_router = ModalityRouter(
        settings=settings,
        store=store,
        rate_limiter=rate_limiter,
        client=client,
        provider_router=provider_router,
    )
    price = await modality_router.resolve_price_for_modality(store, req.model, 'embeddings')

    inputs = [req.input] if isinstance(req.input, str) else list(req.input)
    bound = bound_embeddings_cost(inputs, price)

    request_id = uuid4()

    async def upstream_call() -> Tuple[Any, Optional[UsageBreakdown], int]:
        payload = {'model': price.litellm_model_id, 'input': inputs}
        if req.encoding_format is not None:
            payload['encoding_format'] = req.encoding_format
        if req.user is not None:
            payload['user'] = req.user
        return await client.embeddings(
            str(request_id),
            payload,
            price.public_model_id,
            settings.upstream_timeout_seconds,
            upstream_base_url(settings, price),
        )

    payload, usage, _latency_ms = await modality_router.execute(
        request_id=request_id,
        auth=auth,
        price=price,
        hold_nano=bound.worst_case_nano,
        estimated_tokens=bound.prompt_tokens_bound,
        upstream_call=upstream_call,
    )

    data_list = payload.get('data') or []
    embedding_data = [
        EmbeddingObject(
            object='embedding',
            embedding=list(item.get('embedding') or []),
            index=int(item.get('index', idx)),
        )
        for idx, item in enumerate(data_list)
    ]
    usage_dict = payload.get('usage') or {}
    prompt_tokens = usage.prompt_tokens if usage is not None else int(usage_dict.get('prompt_tokens', 0) or 0)
    total_tokens = int(usage_dict.get('total_tokens', prompt_tokens) or prompt_tokens)
    return JSONResponse(
        status_code=200,
        content=EmbeddingResponse(
            object='list',
            data=embedding_data,
            model=price.public_model_id,
            usage=EmbeddingUsage(
                prompt_tokens=prompt_tokens,
                total_tokens=total_tokens,
                completion_tokens=max(0, total_tokens - prompt_tokens),
            ),
        ).model_dump(),
        headers={'X-Request-ID': str(request_id)},
    )


@router.get('/embeddings/models', response_model=ModelListResponse)
async def list_embedding_models(store: PostgresLedgerStore = Depends(get_store)) -> ModelListResponse:
    models = await store.list_active_models()
    return ModelListResponse(data=catalog_entries(models, 'embeddings'))
