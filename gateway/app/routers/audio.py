from __future__ import annotations

import base64
import json
import time
from typing import Any, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from app.config import Settings, get_settings
from app.deps import get_modality_client, get_provider_router, get_rate_limiter, get_store, read_bounded_body, require_api_key
from app.schemas.openai import (
    GatewayError,
    ModelListResponse,
    TTSRequest,
    TranscriptionRequest,
    TranscriptionResponse,
)
from app.services.ledger import AuthContext, PostgresLedgerStore
from app.services.limits import RateLimiter
from app.services.modality_clients import ModalityLiteLLMClient
from app.services.modality_router import ModalityRouter, bound_fixed_unit_cost, catalog_entries, parse_modality_body, upstream_base_url
from app.services.pricing import ModelPrice
from app.services.provider_router import ProviderRouter
from pydantic import ValidationError

SQ = chr(39)

router = APIRouter(prefix='/v1', tags=['audio'])


@router.post('/audio/speech', response_model=None)
async def text_to_speech(
    request: Request,
    auth: AuthContext = Depends(require_api_key),
    store: PostgresLedgerStore = Depends(get_store),
    rate_limiter: RateLimiter = Depends(get_rate_limiter),
    client: ModalityLiteLLMClient = Depends(get_modality_client),
    provider_router: ProviderRouter = Depends(get_provider_router),
) -> Response:
    settings = get_settings()
    raw_body = await read_bounded_body(request)
    req = parse_modality_body(raw_body, TTSRequest)

    modality_router = ModalityRouter(
        settings=settings,
        store=store,
        rate_limiter=rate_limiter,
        client=client,
        provider_router=provider_router,
    )
    price = await modality_router.resolve_price_for_modality(store, req.model, 'audio_speech')

    bound = bound_fixed_unit_cost(1, price)
    request_id = uuid4()

    async def upstream_call():
        payload = {'model': price.litellm_model_id, 'input': req.input, 'voice': req.voice}
        if req.response_format is not None:
            payload['response_format'] = req.response_format
        if req.speed is not None:
            payload['speed'] = req.speed
        if req.user is not None:
            payload['user'] = req.user
        return await client.audio_speech(
            str(request_id),
            payload,
            price.public_model_id,
            settings.upstream_timeout_seconds,
            upstream_base_url(settings, price),
        )

    content, _usage, _latency_ms = await modality_router.execute(
        request_id=request_id,
        auth=auth,
        price=price,
        hold_nano=bound.worst_case_nano,
        estimated_tokens=bound.prompt_tokens_bound,
        upstream_call=upstream_call,
        fixed_cost_nano=bound.worst_case_nano,
    )

    media_type = 'audio/mpeg' if req.response_format == 'mp3' else 'audio/' + req.response_format
    return Response(
        content=content,
        media_type=media_type,
        headers={'X-Request-ID': str(request_id)},
    )


@router.post('/audio/transcriptions', response_model=None)
async def create_transcriptions(
    request: Request,
    auth: AuthContext = Depends(require_api_key),
    store: PostgresLedgerStore = Depends(get_store),
    rate_limiter: RateLimiter = Depends(get_rate_limiter),
    client: ModalityLiteLLMClient = Depends(get_modality_client),
    provider_router: ProviderRouter = Depends(get_provider_router),
) -> JSONResponse:
    settings = get_settings()
    content_type = request.headers.get('content-type') or ''
    audio_b64: Optional[str] = None

    if 'application/json' in content_type.lower():
        raw_body = await read_bounded_body(request)
        try:
            payload = json.loads(raw_body)
        except ValueError:
            raise GatewayError(
                status_code=400,
                message='Request body must be valid JSON',
                error_type='invalid_request_error',
                code='invalid_json',
            )
        if not isinstance(payload, dict):
            raise GatewayError(
                status_code=400,
                message='Request body must be a JSON object',
                code='invalid_json',
            )
        audio_value = payload.get('audio')
        if isinstance(audio_value, str):
            audio_b64 = audio_value
            payload = {key: value for key, value in payload.items() if key != 'audio'}
        try:
            req = TranscriptionRequest.model_validate(payload)
        except ValidationError as exc:
            first_err = exc.errors()[0]
            loc = '.'.join(str(x) for x in first_err.get('loc', ())) or None
            msg = 'Invalid request parameter ' + SQ + loc + SQ + ': ' + str(first_err.get('msg'))
            raise GatewayError(
                status_code=400,
                message=msg,
                error_type='invalid_request_error',
                param=loc,
                code='invalid_parameter',
            ) from exc
    else:
        form = await request.form()
        upload = form.get('file')
        if upload is None:
            raise GatewayError(
                status_code=400,
                message='An audio file is required (form field file or JSON audio)',
                param='file',
                code='invalid_parameter',
            )
        data = await upload.read()
        audio_b64 = base64.b64encode(data).decode('ascii') if data else None
        form_dict = {}
        for key in ('model', 'language', 'prompt', 'response_format', 'user'):
            value = form.get(key)
            if value is not None:
                form_dict[key] = value
        temperature = form.get('temperature')
        if temperature is not None:
            form_dict['temperature'] = temperature
        granularities = form.getlist('timestamp_granularities')
        if granularities:
            form_dict['timestamp_granularities'] = granularities
        try:
            req = TranscriptionRequest.model_validate(form_dict)
        except ValidationError as exc:
            first_err = exc.errors()[0]
            loc = '.'.join(str(x) for x in first_err.get('loc', ())) or None
            msg = 'Invalid request parameter ' + SQ + loc + SQ + ': ' + str(first_err.get('msg'))
            raise GatewayError(
                status_code=400,
                message=msg,
                error_type='invalid_request_error',
                param=loc,
                code='invalid_parameter',
            ) from exc

    modality_router = ModalityRouter(
        settings=settings,
        store=store,
        rate_limiter=rate_limiter,
        client=client,
        provider_router=provider_router,
    )
    price = await modality_router.resolve_price_for_modality(store, req.model, 'audio_transcription')

    bound = bound_fixed_unit_cost(1, price)
    request_id = uuid4()

    async def upstream_call():
        payload = {'model': price.litellm_model_id}
        if audio_b64 is not None:
            payload['audio'] = audio_b64
        if req.language is not None:
            payload['language'] = req.language
        if req.prompt is not None:
            payload['prompt'] = req.prompt
        if req.response_format is not None:
            payload['response_format'] = req.response_format
        if req.temperature is not None:
            payload['temperature'] = req.temperature
        if req.timestamp_granularities is not None:
            payload['timestamp_granularities'] = req.timestamp_granularities
        if req.user is not None:
            payload['user'] = req.user
        return await client.audio_transcriptions(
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

    text = str(payload.get('text') or '')
    if req.response_format == 'verbose_json':
        return JSONResponse(
            status_code=200,
            content=TranscriptionResponse(
                text=text,
                language=payload.get('language'),
                duration=payload.get('duration'),
                segments=payload.get('segments'),
            ).model_dump(),
            headers={'X-Request-ID': str(request_id)},
        )
    return JSONResponse(
        status_code=200,
        content=TranscriptionResponse(text=text).model_dump(),
        headers={'X-Request-ID': str(request_id)},
    )


@router.get('/audio/speech/models', response_model=ModelListResponse)
async def list_speech_models(store: PostgresLedgerStore = Depends(get_store)) -> ModelListResponse:
    models = await store.list_active_models()
    return ModelListResponse(data=catalog_entries(models, 'audio_speech'))


@router.get('/audio/transcriptions/models', response_model=ModelListResponse)
async def list_transcription_models(store: PostgresLedgerStore = Depends(get_store)) -> ModelListResponse:
    models = await store.list_active_models()
    return ModelListResponse(data=catalog_entries(models, 'audio_transcription'))
