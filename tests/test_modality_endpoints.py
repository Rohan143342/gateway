from __future__ import annotations

import base64
from uuid import UUID

import pytest

from app.services.pricing import ModelPrice
from conftest import InMemoryLedgerStore

_MODALITY_PV_ID = UUID('22222222-2222-2222-2222-222222222222')


def _modality_price(
    public_model_id: str,
    provider_name: str,
    litellm_model_id: str,
    api_surfaces: list,
    input_nano_per_tok: int = 750,
    output_nano_per_tok: int = 4500,
) -> ModelPrice:
    return ModelPrice(
        price_version_id=_MODALITY_PV_ID,
        version_tag='v-modality-test',
        created=1797465600,
        public_model_id=public_model_id,
        display_name=public_model_id,
        provider_name=provider_name,
        upstream_model_id=public_model_id,
        litellm_model_id=litellm_model_id,
        context_window=4000,
        max_input_tokens=272000,
        max_output_tokens=128000,
        long_context_threshold=None,
        input_nano_per_tok=input_nano_per_tok,
        output_nano_per_tok=output_nano_per_tok,
        cached_read_nano_per_tok=75,
        cache_write_5m_nano_per_tok=0,
        cache_write_1h_nano_per_tok=0,
        long_input_nano_per_tok=None,
        long_output_nano_per_tok=None,
        long_cached_read_nano_per_tok=None,
        markup_bps=0,
        supports_tools=True,
        supports_json_mode=True,
        supports_caching=True,
        api_surfaces=list(api_surfaces),
    )


def _seed_modality_models(store: InMemoryLedgerStore) -> None:
    store.models.append(_modality_price('openai/text-embedding-3-small', 'openai', 'openai-text-embedding-3-small', ['embeddings']))
    store.models.append(_modality_price('openai/dall-e-3', 'openai', 'openai-dall-e-3', ['image_generation']))
    store.models.append(_modality_price('openai/tts-1', 'openai', 'openai-tts-1', ['audio_speech']))
    store.models.append(_modality_price('openai/whisper-1', 'openai', 'openai-whisper-1', ['audio_transcription']))
    store.models.append(_modality_price('cohere/rerank-v3.5', 'cohere', 'cohere-rerank-v3.5', ['rerank']))
    store.models.append(_modality_price('runway/gen-2', 'runway', 'runway-gen-2', ['video']))


def _patch_modality_settings(monkeypatch, settings) -> None:
    for module in (
        'app.routers.embeddings',
        'app.routers.images',
        'app.routers.audio',
        'app.routers.rerank',
        'app.routers.videos',
    ):
        monkeypatch.setattr(module + '.get_settings', lambda: settings)


async def _create_user_and_key(client, admin_token, email='user@example.com', credit_nano=50_000_000):
    u_resp = await client.post(
        '/v1/admin/users',
        headers={'X-Admin-Token': admin_token},
        json={'email': email, 'password': 'strong-password-123', 'initial_credit_nano': credit_nano},
    )
    assert u_resp.status_code == 200, u_resp.text
    user_id = u_resp.json()['user_id']
    k_resp = await client.post(
        '/v1/admin/keys',
        headers={'X-Admin-Token': admin_token},
        json={'user_id': user_id, 'name': 'primary-key', 'rpm_limit': 600, 'max_concurrent': 20},
    )
    assert k_resp.status_code == 200, k_resp.text
    return user_id, k_resp.json()['api_key']


@pytest.mark.asyncio
async def test_embeddings_text_input(gateway_env, monkeypatch):
    env = gateway_env
    _patch_modality_settings(monkeypatch, env['settings'])
    _seed_modality_models(env['store'])
    env['transport'].mode = 'ok'
    _, api_key = await _create_user_and_key(env['client'], env['settings'].admin_bootstrap_token)
    resp = await env['client'].post(
        '/v1/embeddings',
        headers={'Authorization': 'Bearer ' + api_key},
        json={'model': 'openai/text-embedding-3-small', 'input': 'hello world'},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body['object'] == 'list'
    assert len(body['data']) == 1
    assert body['data'][0]['object'] == 'embedding'
    assert body['data'][0]['embedding'] == [0.1, -0.2, 0.3]
    assert body['data'][0]['index'] == 0
    assert body['model'] == 'openai/text-embedding-3-small'
    assert body['usage']['prompt_tokens'] == 7
    assert body['usage']['total_tokens'] == 7
    assert env['transport'].recorded_requests[-1]['body']['model'] == 'openai-text-embedding-3-small'
    bal = (await env['client'].get('/v1/balance', headers={'Authorization': 'Bearer ' + api_key})).json()
    assert bal['held_nano'] == 0
    assert bal['available_nano'] == 50_000_000 - 5250


@pytest.mark.asyncio
async def test_embeddings_array_input(gateway_env, monkeypatch):
    env = gateway_env
    _patch_modality_settings(monkeypatch, env['settings'])
    _seed_modality_models(env['store'])
    env['transport'].mode = 'ok'
    _, api_key = await _create_user_and_key(env['client'], env['settings'].admin_bootstrap_token)
    resp = await env['client'].post(
        '/v1/embeddings',
        headers={'Authorization': 'Bearer ' + api_key},
        json={'model': 'openai/text-embedding-3-small', 'input': ['one', 'two']},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body['object'] == 'list'
    assert len(body['data']) == 1
    assert body['usage']['prompt_tokens'] == 7


@pytest.mark.asyncio
async def test_embeddings_rejects_unsupported_model(gateway_env, monkeypatch):
    env = gateway_env
    _patch_modality_settings(monkeypatch, env['settings'])
    env['transport'].mode = 'ok'
    _, api_key = await _create_user_and_key(env['client'], env['settings'].admin_bootstrap_token)
    resp = await env['client'].post(
        '/v1/embeddings',
        headers={'Authorization': 'Bearer ' + api_key},
        json={'model': 'openai/gpt-5.4-mini', 'input': 'hello'},
    )
    assert resp.status_code == 400, resp.text
    assert resp.json()['error']['code'] == 'modality_not_supported'


@pytest.mark.asyncio
async def test_embeddings_upstream_error_settles_hold(gateway_env, monkeypatch):
    env = gateway_env
    _patch_modality_settings(monkeypatch, env['settings'])
    _seed_modality_models(env['store'])
    env['transport'].mode = 'error_500'
    _, api_key = await _create_user_and_key(env['client'], env['settings'].admin_bootstrap_token)
    resp = await env['client'].post(
        '/v1/embeddings',
        headers={'Authorization': 'Bearer ' + api_key},
        json={'model': 'openai/text-embedding-3-small', 'input': 'hello world'},
    )
    assert resp.status_code == 502, resp.text
    bal = (await env['client'].get('/v1/balance', headers={'Authorization': 'Bearer ' + api_key})).json()
    assert bal['available_nano'] == 50_000_000
    assert bal['held_nano'] == 0


@pytest.mark.asyncio
async def test_images_generations_url(gateway_env, monkeypatch):
    env = gateway_env
    _patch_modality_settings(monkeypatch, env['settings'])
    _seed_modality_models(env['store'])
    env['transport'].mode = 'ok'
    _, api_key = await _create_user_and_key(env['client'], env['settings'].admin_bootstrap_token)
    resp = await env['client'].post(
        '/v1/images/generations',
        headers={'Authorization': 'Bearer ' + api_key},
        json={'model': 'openai/dall-e-3', 'prompt': 'a cat', 'n': 1},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert len(body['data']) == 1
    assert body['data'][0]['url'] == 'https://placeholder.test/generated.png'
    assert body['model'] == 'openai/dall-e-3'
    bal = (await env['client'].get('/v1/balance', headers={'Authorization': 'Bearer ' + api_key})).json()
    assert bal['held_nano'] == 0
    assert bal['available_nano'] == 50_000_000 - 4500


@pytest.mark.asyncio
async def test_images_generations_b64_json(gateway_env, monkeypatch):
    env = gateway_env
    _patch_modality_settings(monkeypatch, env['settings'])
    _seed_modality_models(env['store'])
    env['transport'].mode = 'ok'
    _, api_key = await _create_user_and_key(env['client'], env['settings'].admin_bootstrap_token)
    resp = await env['client'].post(
        '/v1/images/generations',
        headers={'Authorization': 'Bearer ' + api_key},
        json={'model': 'openai/dall-e-3', 'prompt': 'a cat', 'n': 2, 'response_format': 'b64_json'},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert len(body['data']) == 2
    assert body['data'][0]['b64_json'] == 'base64-placeholder-image'
    bal = (await env['client'].get('/v1/balance', headers={'Authorization': 'Bearer ' + api_key})).json()
    assert bal['held_nano'] == 0
    assert bal['available_nano'] == 50_000_000 - 9000


@pytest.mark.asyncio
async def test_audio_speech(gateway_env, monkeypatch):
    env = gateway_env
    _patch_modality_settings(monkeypatch, env['settings'])
    _seed_modality_models(env['store'])
    env['transport'].mode = 'ok'
    _, api_key = await _create_user_and_key(env['client'], env['settings'].admin_bootstrap_token)
    resp = await env['client'].post(
        '/v1/audio/speech',
        headers={'Authorization': 'Bearer ' + api_key},
        json={'model': 'openai/tts-1', 'input': 'hello', 'voice': 'alloy'},
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers['content-type'] == 'audio/mpeg'
    assert resp.content == b'fake-speech-audio'
    bal = (await env['client'].get('/v1/balance', headers={'Authorization': 'Bearer ' + api_key})).json()
    assert bal['held_nano'] == 0
    assert bal['available_nano'] == 50_000_000 - 4500


@pytest.mark.asyncio
async def test_audio_transcriptions_json(gateway_env, monkeypatch):
    env = gateway_env
    _patch_modality_settings(monkeypatch, env['settings'])
    _seed_modality_models(env['store'])
    env['transport'].mode = 'ok'
    _, api_key = await _create_user_and_key(env['client'], env['settings'].admin_bootstrap_token)
    audio_b64 = base64.b64encode(b'fake audio bytes').decode('ascii')
    resp = await env['client'].post(
        '/v1/audio/transcriptions',
        headers={'Authorization': 'Bearer ' + api_key},
        json={'model': 'openai/whisper-1', 'audio': audio_b64, 'response_format': 'text'},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()['text'] == 'hello world'


@pytest.mark.asyncio
async def test_audio_transcriptions_verbose_json(gateway_env, monkeypatch):
    env = gateway_env
    _patch_modality_settings(monkeypatch, env['settings'])
    _seed_modality_models(env['store'])
    env['transport'].mode = 'ok'
    _, api_key = await _create_user_and_key(env['client'], env['settings'].admin_bootstrap_token)
    resp = await env['client'].post(
        '/v1/audio/transcriptions',
        headers={'Authorization': 'Bearer ' + api_key},
        json={'model': 'openai/whisper-1', 'audio': base64.b64encode(b'x').decode('ascii'), 'response_format': 'verbose_json'},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body['text'] == 'hello world'
    assert body['language'] == 'en'


@pytest.mark.asyncio
async def test_rerank(gateway_env, monkeypatch):
    env = gateway_env
    _patch_modality_settings(monkeypatch, env['settings'])
    _seed_modality_models(env['store'])
    env['transport'].mode = 'ok'
    _, api_key = await _create_user_and_key(env['client'], env['settings'].admin_bootstrap_token)
    resp = await env['client'].post(
        '/v1/rerank',
        headers={'Authorization': 'Bearer ' + api_key},
        json={'model': 'cohere/rerank-v3.5', 'query': 'what is cats', 'documents': ['cats are pets', 'dogs are pets', 'birds fly']},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body['model'] == 'cohere/rerank-v3.5'
    assert len(body['results']) == 3
    assert body['results'][0]['index'] == 0
    assert 0.0 <= body['results'][0]['relevance_score'] <= 1.0
    assert body['results'][0]['document']['text'] == 'cats are pets'
    bal = (await env['client'].get('/v1/balance', headers={'Authorization': 'Bearer ' + api_key})).json()
    assert bal['held_nano'] == 0
    assert bal['available_nano'] == 50_000_000 - 13500


@pytest.mark.asyncio
async def test_videos(gateway_env, monkeypatch):
    env = gateway_env
    _patch_modality_settings(monkeypatch, env['settings'])
    _seed_modality_models(env['store'])
    env['transport'].mode = 'ok'
    _, api_key = await _create_user_and_key(env['client'], env['settings'].admin_bootstrap_token)
    resp = await env['client'].post(
        '/v1/videos',
        headers={'Authorization': 'Bearer ' + api_key},
        json={'model': 'runway/gen-2', 'prompt': 'a video of cats'},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body['id'] == 'vid_abc_123'
    assert body['status'] == 'queued'
    bal = (await env['client'].get('/v1/balance', headers={'Authorization': 'Bearer ' + api_key})).json()
    assert bal['held_nano'] == 0
    assert bal['available_nano'] == 50_000_000 - 4500


@pytest.mark.asyncio
async def test_modality_catalogs(gateway_env, monkeypatch):
    env = gateway_env
    _patch_modality_settings(monkeypatch, env['settings'])
    _seed_modality_models(env['store'])
    catalogs = [
        ('/v1/embeddings/models', {'openai/text-embedding-3-small'}),
        ('/v1/images/models', {'openai/dall-e-3'}),
        ('/v1/audio/speech/models', {'openai/tts-1'}),
        ('/v1/audio/transcriptions/models', {'openai/whisper-1'}),
        ('/v1/rerank/models', {'cohere/rerank-v3.5'}),
        ('/v1/videos/models', {'runway/gen-2'}),
    ]
    for url, want_ids in catalogs:
        resp = await env['client'].get(url)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body['object'] == 'list'
        got = {m['id'] for m in body['data']}
        assert got == want_ids, (url, got)
        for m in body['data']:
            assert m['pricing']['markup_bps'] == 0
    m_resp = await env['client'].get('/v1/models')
    assert m_resp.status_code == 200
    ids = {m['id'] for m in m_resp.json()['data']}
    assert ids == {
        'openai/gpt-5.4', 'openai/gpt-5.4-mini',
        'openai/text-embedding-3-small', 'openai/dall-e-3', 'openai/tts-1',
        'openai/whisper-1', 'cohere/rerank-v3.5', 'runway/gen-2',
    }


@pytest.mark.asyncio
async def test_modality_requires_auth(gateway_env, monkeypatch):
    env = gateway_env
    _patch_modality_settings(monkeypatch, env['settings'])
    _seed_modality_models(env['store'])
    resp = await env['client'].post('/v1/embeddings', json={'model': 'openai/text-embedding-3-small', 'input': 'hi'})
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_modality_unknown_model(gateway_env, monkeypatch):
    env = gateway_env
    _patch_modality_settings(monkeypatch, env['settings'])
    _, api_key = await _create_user_and_key(env['client'], env['settings'].admin_bootstrap_token)
    resp = await env['client'].post(
        '/v1/embeddings',
        headers={'Authorization': 'Bearer ' + api_key},
        json={'model': 'no/such-model', 'input': 'hi'},
    )
    assert resp.status_code == 404
    assert resp.json()['error']['code'] == 'model_not_found'
