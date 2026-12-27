from __future__ import annotations

from typing import Any, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.config import Settings, get_settings
from app.deps import get_modality_client, get_provider_router, get_rate_limiter, get_store, read_bounded_body, require_api_key
from app.schemas.openai import (
    GatewayError,
    ModelListResponse,
    RerankRequest,
    RerankResponse,
    RerankResult,
)
from app.services.ledger import AuthContext, PostgresLedgerStore
from app.services.limits import RateLimiter
from app.services.modality_clients import ModalityLiteLLMClient
from app.services.modality_router import ModalityRouter, bound_fixed_unit_cost, catalog_entries, parse_modality_body, upstream_base_url
from app.services.pricing import ModelPrice
from app.services.provider_router import ProviderRouter

router = APIRouter(prefix='/v1', tags=['rerank'])


@router.post('/rerank', response_model=None)
async def create_rerank(
    request: Request,
    auth: AuthContext = Depends(require_api_key),
    store: PostgresLedgerStore = Depends(get_store),
    rate_limiter: RateLimiter = Depends(get_rate_limiter),
    client: ModalityLiteLLMClient = Depends(get_modality_client),
    provider_router: ProviderRouter = Depends(get_provider_router),
) -> JSONResponse:
    settings = get_settings()
    raw_body = await read_bounded_body(request)
    req = parse_modality_body(raw_body, RerankRequest)

    modality_router = ModalityRouter(
        settings=settings,
        store=store,
        rate_limiter=rate_limiter,
        client=client,
        provider_router=provider_router,
    )
    price = await modality_router.resolve_price_for_modality(store, req.model, 'rerank')

    bound = bound_fixed_unit_cost(max(1, len(req.documents)), price)
    request_id = uuid4()

    async def upstream_call():
        payload = {'model': price.litellm_model_id, 'query': req.query, 'documents': req.documents}
        if req.top_n is not None:
            payload['top_n'] = req.top_n
        if req.return_documents:
            payload['return_documents'] = True
        if req.user is not None:
            payload['user'] = req.user
        return await client.rerank(
            str(request_id),
            payload,
            price.public_model_id,
            settings.upstream_timeout_seconds,
            upstream_base_url(settings, price),
        )

    payload, _usage, _latency_ms = await modality_router.execute(
        request_id=request_id,
        auth=auth,
        price=price,
        hold_nano=bound.worst_case_nano,
        estimated_tokens=bound.prompt_tokens_bound,
        upstream_call=upstream_call,
        fixed_cost_nano=bound.worst_case_nano,
    )

    results_list = payload.get('results') or []
    results = [
        RerankResult(
            index=int(item.get('index', idx)),
            relevance_score=float(item.get('relevance_score', 0.0)),
            document=item.get('document'),
        )
        for idx, item in enumerate(results_list)
    ]
    if req.top_n is not None:
        results = results[: req.top_n]
    return JSONResponse(
        status_code=200,
        content=RerankResponse(model=price.public_model_id, results=results).model_dump(),
        headers={'X-Request-ID': str(request_id)},
    )


@router.get('/rerank/models', response_model=ModelListResponse)
async def list_rerank_models(store: PostgresLedgerStore = Depends(get_store)) -> ModelListResponse:
    models = await store.list_active_models()
    return ModelListResponse(data=catalog_entries(models, 'rerank'))
