from __future__ import annotations

import time
from typing import Any, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.config import Settings, get_settings
from app.deps import get_modality_client, get_provider_router, get_rate_limiter, get_store, read_bounded_body, require_api_key
from app.schemas.openai import (
    GatewayError,
    ImageData,
    ImageGenerationRequest,
    ImageGenerationResponse,
    ModelListResponse,
)
from app.services.ledger import AuthContext, PostgresLedgerStore
from app.services.limits import RateLimiter
from app.services.modality_clients import ModalityLiteLLMClient
from app.services.modality_router import ModalityRouter, bound_fixed_unit_cost, catalog_entries, parse_modality_body, upstream_base_url
from app.services.pricing import ModelPrice
from app.services.provider_router import ProviderRouter

router = APIRouter(prefix='/v1', tags=['images'])


@router.post('/images/generations', response_model=None)
async def create_image_generations(
    request: Request,
    auth: AuthContext = Depends(require_api_key),
    store: PostgresLedgerStore = Depends(get_store),
    rate_limiter: RateLimiter = Depends(get_rate_limiter),
    client: ModalityLiteLLMClient = Depends(get_modality_client),
    provider_router: ProviderRouter = Depends(get_provider_router),
) -> JSONResponse:
    settings = get_settings()
    raw_body = await read_bounded_body(request)
    req = parse_modality_body(raw_body, ImageGenerationRequest)

    modality_router = ModalityRouter(
        settings=settings,
        store=store,
        rate_limiter=rate_limiter,
        client=client,
        provider_router=provider_router,
    )
    price = await modality_router.resolve_price_for_modality(store, req.model, 'image_generation')

    bound = bound_fixed_unit_cost(req.n, price)
    request_id = uuid4()

    async def upstream_call():
        payload = {'model': price.litellm_model_id, 'prompt': req.prompt, 'n': req.n}
        if req.size is not None:
            payload['size'] = req.size
        if req.quality is not None:
            payload['quality'] = req.quality
        if req.style is not None:
            payload['style'] = req.style
        if req.response_format is not None:
            payload['response_format'] = req.response_format
        if req.user is not None:
            payload['user'] = req.user
        return await client.images_generations(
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

    created = int(payload.get('created') or time.time())
    data_list = payload.get('data') or []
    image_data = [
        ImageData(url=item.get('url'), b64_json=item.get('b64_json'), revised_prompt=item.get('revised_prompt'))
        for item in data_list
    ]
    return JSONResponse(
        status_code=200,
        content=ImageGenerationResponse(
            created=created,
            data=image_data,
            model=price.public_model_id,
        ).model_dump(),
        headers={'X-Request-ID': str(request_id)},
    )


@router.get('/images/models', response_model=ModelListResponse)
async def list_image_models(store: PostgresLedgerStore = Depends(get_store)) -> ModelListResponse:
    models = await store.list_active_models()
    return ModelListResponse(data=catalog_entries(models, 'image_generation'))
