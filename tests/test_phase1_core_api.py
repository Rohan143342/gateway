"""Phase 1 Core API integration and unit tests."""

from __future__ import annotations

import asyncio
import json

import pytest

import httpx
from typing import Any, Dict, List

from contextlib import asynccontextmanager
from uuid import UUID

from app.config import Settings
from app.main import create_app
import fakeredis.aioredis as fakeredis

from conftest import InMemoryLedgerStore, MockStripeCheckoutGateway, RecordingEmailSender

from app.schemas.openai import ChatCompletionRequest
from app.services.litellm_client import StreamMetrics, parse_usage_dict
from app.services.pricing import ModelPrice, UsageBreakdown, bound_request_cost, calculate_settlement_cost


async def _create_user_and_key(
    client,
    admin_token: str,
    email: str = "dev@example.com",
    credit_nano: int = 10_000_000,
    spend_limit_nano: int | None = None,
    rpm_limit: int = 100,
    max_concurrent: int = 20,
):
    u_resp = await client.post(
        "/v1/admin/users",
        headers={"X-Admin-Token": admin_token},
        json={"email": email, "password": "strong-password-123", "initial_credit_nano": credit_nano},
    )
    assert u_resp.status_code == 200, u_resp.text
    user_id = u_resp.json()["user_id"]

    k_resp = await client.post(
        "/v1/admin/keys",
        headers={"X-Admin-Token": admin_token},
        json={
            "user_id": user_id,
            "name": "primary-key",
            "spend_limit_nano": spend_limit_nano,
            "rpm_limit": rpm_limit,
            "max_concurrent": max_concurrent,
        },
    )
    assert k_resp.status_code == 200, k_resp.text
    return user_id, k_resp.json()["api_key"], k_resp.json()["key_id"]


def test_long_context_and_cached_pricing_math():
    price = ModelPrice(
        price_version_id="11111111-1111-1111-1111-111111111111",
        version_tag="v2026-12-17-openai",
        created=1797465600,
        public_model_id="openai/gpt-5.4",
        display_name="GPT-5.4",
        provider_name="openai",
        upstream_model_id="gpt-5.4-2026-03-05",
        litellm_model_id="openai-gpt-5.4",
        context_window=1_050_000,
        max_input_tokens=922_000,
        max_output_tokens=128_000,
        long_context_threshold=272_000,
        input_nano_per_tok=2500,
        output_nano_per_tok=15_000,
        cached_read_nano_per_tok=250,
        cache_write_5m_nano_per_tok=0,
        cache_write_1h_nano_per_tok=0,
        long_input_nano_per_tok=5000,
        long_output_nano_per_tok=22_500,
        long_cached_read_nano_per_tok=500,
        markup_bps=0,
        supports_tools=True,
        supports_json_mode=True,
        supports_caching=True,
    )

    # Short context: 200*2500 + 800*250 + 100*15000 = 2,200,000 nano-USD.
    short_cost = calculate_settlement_cost(
        UsageBreakdown(prompt_tokens=1000, cached_tokens=800, completion_tokens=100),
        price,
    )
    assert short_cost == 2_200_000

    # Long context (>272k): uses long_input (5000), long_cached (500), long_output (22500).
    long_cost = calculate_settlement_cost(
        UsageBreakdown(prompt_tokens=300_000, cached_tokens=200_000, completion_tokens=1000),
        price,
    )
    # (100,000*5000) + (200,000*500) + (1,000*22,500) = 622,500,000.
    assert long_cost == 622_500_000

    # Cost bound on small request
    req = ChatCompletionRequest(model="openai/gpt-5.4", messages=[{"role": "user", "content": "hi"}], max_tokens=100)
    bound = bound_request_cost(req, price, default_max_tokens=4096)
    assert bound.worst_case_nano > 0


def test_cache_write_tiers_are_parsed_priced_and_held_conservatively():
    price = ModelPrice(
        price_version_id="11111111-1111-1111-1111-111111111111",
        version_tag="v-cache-tiers",
        created=1797465600,
        public_model_id="test/cache",
        display_name="Cache tier test",
        provider_name="test",
        upstream_model_id="cache",
        litellm_model_id="test-cache",
        context_window=10000,
        max_input_tokens=9000,
        max_output_tokens=1000,
        long_context_threshold=None,
        input_nano_per_tok=100,
        output_nano_per_tok=200,
        cached_read_nano_per_tok=10,
        cache_write_5m_nano_per_tok=300,
        cache_write_1h_nano_per_tok=600,
        long_input_nano_per_tok=None,
        long_output_nano_per_tok=None,
        long_cached_read_nano_per_tok=None,
        markup_bps=0,
        supports_tools=True,
        supports_json_mode=True,
        supports_caching=True,
    )
    usage_data = parse_usage_dict({
        "prompt_tokens": 20,
        "completion_tokens": 0,
        "prompt_tokens_details": {"cached_tokens": 0},
        "cache_creation": {
            "ephemeral_5m_input_tokens": 4,
            "ephemeral_1h_input_tokens": 6,
        },
        "cache_creation_input_tokens": 10,
    })
    assert usage_data is not None
    assert usage_data.cache_write_5m_tokens == 4
    assert usage_data.cache_write_1h_tokens == 6
    assert calculate_settlement_cost(usage_data, price) == 5800

    conservative = calculate_settlement_cost(
        UsageBreakdown(prompt_tokens=20, cache_write_tokens=10),
        price,
    )
    assert conservative == 6000

    request = ChatCompletionRequest(
        model="test/cache",
        messages=[{"role": "user", "content": "hello"}],
        max_tokens=10,
    )
    bound = bound_request_cost(request, price, default_max_tokens=10)
    bounded_usage = UsageBreakdown(
        prompt_tokens=bound.prompt_tokens_bound,
        cache_write_tokens=bound.prompt_tokens_bound,
        cache_write_1h_tokens=bound.prompt_tokens_bound,
    )
    assert bound.worst_case_nano >= calculate_settlement_cost(bounded_usage, price)


def test_stream_disconnect_without_usage_bills_conservative_prompt_bound():
    metrics = StreamMetrics()
    usage = metrics.extract_usage_or_fallback(prompt_tokens_bound=123, completion_tokens_bound=50)
    assert usage.prompt_tokens == 123
    assert usage.completion_tokens == 0

    metrics.emitted_chunks = ["partial output"]
    metrics.has_output = True
    partial = metrics.extract_usage_or_fallback(prompt_tokens_bound=123, completion_tokens_bound=2)
    assert partial.prompt_tokens == 123
    assert partial.completion_tokens <= 2


@pytest.mark.asyncio
async def test_models_balance_usage_and_keys_lifecycle(gateway_env):
    client = gateway_env["client"]
    admin_tok = gateway_env["settings"].admin_bootstrap_token

    # 1. Public /v1/models
    m_resp = await client.get("/v1/models")
    assert m_resp.status_code == 200
    models_data = m_resp.json()
    assert models_data["object"] == "list"
    ids = {m["id"] for m in models_data["data"]}
    assert ids == {"openai/gpt-5.4", "openai/gpt-5.4-mini"}
    assert models_data["data"][0]["pricing"]["markup_bps"] == 0
    gpt_54_price = next(model["pricing"] for model in models_data["data"] if model["id"] == "openai/gpt-5.4")
    assert gpt_54_price["long_input_usd_per_1m"] == "5"
    assert gpt_54_price["long_cached_read_usd_per_1m"] == "0.5"

    # 2. User + API key creation (raw key returned once, hashed in store)
    user_id, api_key, key_id = await _create_user_and_key(client, admin_tok, credit_nano=50_000_000)
    assert api_key.startswith("sk-gw-")
    stored_key = gateway_env["store"].api_keys[gateway_env["store"].api_keys.keys().__iter__().__next__()]
    assert api_key.encode() not in stored_key["key_hash"]

    # 3. Balance check
    b_resp = await client.get("/v1/balance", headers={"Authorization": f"Bearer {api_key}"})
    assert b_resp.status_code == 200
    assert b_resp.json()["available_nano"] == 50_000_000
    assert b_resp.json()["available_usd"] == "0.05"

    # 4. Non-streaming chat completion with cached token pricing
    gateway_env["transport"].mode = "cached"
    c_resp = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"model": "openai/gpt-5.4-mini", "messages": [{"role": "user", "content": "ping"}], "max_tokens": 64},
    )
    assert c_resp.status_code == 200, c_resp.text
    assert c_resp.json()["model"] == "openai/gpt-5.4-mini"
    assert gateway_env["transport"].recorded_requests[-1]["body"]["model"] == "openai-gpt-5.4-mini"

    # Verify cost: non_cached=20*750=15000, cached=80*75=6000, out=10*4500=45000.
    b2 = (await client.get("/v1/balance", headers={"Authorization": f"Bearer {api_key}"})).json()
    assert b2["held_nano"] == 0
    assert b2["available_nano"] == 50_000_000 - 66_000

    # 5. Usage endpoint
    u_resp = await client.get("/v1/usage", headers={"Authorization": f"Bearer {api_key}"})
    assert u_resp.status_code == 200
    assert u_resp.json()["total_requests"] == 1
    assert u_resp.json()["total_cached_tokens"] == 80
    assert u_resp.json()["total_cost_nano"] == 66_000

    # 6. Revoke key -> 401 OpenAI error
    del_resp = await client.delete(f"/v1/keys/{key_id}", headers={"Authorization": f"Bearer {api_key}"})
    assert del_resp.status_code == 200
    bad_resp = await client.get("/v1/balance", headers={"Authorization": f"Bearer {api_key}"})
    assert bad_resp.status_code == 401
    assert bad_resp.json()["error"]["code"] == "api_key_revoked"


@pytest.mark.asyncio
async def test_streaming_tools_and_json_output(gateway_env):
    client = gateway_env["client"]
    admin_tok = gateway_env["settings"].admin_bootstrap_token
    _, api_key, _ = await _create_user_and_key(client, admin_tok, email="stream@example.com", credit_nano=50_000_000)

    # 1. Streaming SSE
    async with client.stream(
        "POST",
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"model": "openai/gpt-5.4-mini", "messages": [{"role": "user", "content": "hi"}], "stream": True, "max_tokens": 50},
    ) as resp:
        assert resp.status_code == 200
        body = (await resp.aread()).decode("utf-8")
    assert "Hello" in body and "data: [DONE]" in body
    # Stream cost: non_cached=6*750=4500, cached=4*75=300, out=4*4500=18000.
    bal1 = (await client.get("/v1/balance", headers={"Authorization": f"Bearer {api_key}"})).json()
    assert bal1["available_nano"] == 50_000_000 - 22_800
    assert bal1["held_nano"] == 0

    # 2. Tool calls
    gateway_env["transport"].mode = "tools"
    t_resp = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "model": "openai/gpt-5.4-mini",
            "messages": [{"role": "user", "content": "Weather in Mumbai?"}],
            "tools": [
                {
                    "type": "function",
                    "function": {"name": "get_weather", "parameters": {"type": "object", "properties": {"city": {"type": "string"}}}},
                }
            ],
            "tool_choice": "auto",
            "max_tokens": 64,
        },
    )
    assert t_resp.status_code == 200
    assert t_resp.json()["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "get_weather"

    # 3. JSON output mode
    gateway_env["transport"].mode = "json"
    j_resp = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "model": "openai/gpt-5.4-mini",
            "messages": [{"role": "user", "content": "Return ok"}],
            "response_format": {"type": "json_object"},
            "max_tokens": 64,
        },
    )
    assert j_resp.status_code == 200
    assert json.loads(j_resp.json()["choices"][0]["message"]["content"]) == {"ok": True}


@pytest.mark.asyncio
async def test_security_rejects_injected_params_and_unbounded_cost(gateway_env):
    client = gateway_env["client"]
    admin_tok = gateway_env["settings"].admin_bootstrap_token
    _, api_key, _ = await _create_user_and_key(client, admin_tok, email="sec@example.com", credit_nano=50_000_000)

    # Injected api_base / api_key / callbacks / unknown field must be rejected and NEVER reach LiteLLM
    for bad_field in [
        {"api_base": "https://evil.attacker.example/v1"},
        {"api_key": "sk-stolen-or-override"},
        {"callbacks": ["evil"]},
        {"unknown_param": 123},
    ]:
        r = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={"model": "openai/gpt-5.4-mini", "messages": [{"role": "user", "content": "hi"}], **bad_field},
        )
        assert r.status_code == 400
        err = r.json()["error"]
        assert err["type"] == "invalid_request_error"
        assert err["code"] == "unsupported_parameter"

    assert len(gateway_env["transport"].recorded_requests) == 0

    # Unbounded max_tokens > model max_output_tokens rejected
    r_big = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"model": "openai/gpt-5.4-mini", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 999999},
    )
    assert r_big.status_code == 400
    assert r_big.json()["error"]["code"] == "context_length_exceeded"

    r_conflicting_limits = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "model": "openai/gpt-5.4-mini",
            "messages": [{"role": "user", "content": "hi"}],
            "max_tokens": 10,
            "max_completion_tokens": 10,
        },
    )
    assert r_conflicting_limits.status_code == 400
    assert r_conflicting_limits.json()["error"]["code"] == "invalid_parameter"
    assert len(gateway_env["transport"].recorded_requests) == 0


@pytest.mark.asyncio
async def test_missing_upstream_usage_releases_hold_without_returning_unpriced_output(gateway_env):
    client = gateway_env["client"]
    admin_tok = gateway_env["settings"].admin_bootstrap_token
    _, api_key, _ = await _create_user_and_key(
        client, admin_tok, email="missing-usage@example.com", credit_nano=1_000_000
    )
    gateway_env["transport"].mode = "missing_usage"

    response = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "model": "openai/gpt-5.4-mini",
            "messages": [{"role": "user", "content": "hi"}],
            "max_tokens": 10,
        },
    )

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "upstream_usage_missing"
    balance = (await client.get("/v1/balance", headers={"Authorization": f"Bearer {api_key}"})).json()
    assert balance["available_nano"] == 1_000_000
    assert balance["held_nano"] == 0


def test_image_input_reserves_entire_model_input_budget():
    price = ModelPrice(
        price_version_id="11111111-1111-1111-1111-111111111111",
        version_tag="v2026-12-17-openai",
        created=1797465600,
        public_model_id="openai/gpt-5.4-mini",
        display_name="GPT-5.4 mini",
        provider_name="openai",
        upstream_model_id="gpt-5.4-mini-2026-03-17",
        litellm_model_id="openai-gpt-5.4-mini",
        context_window=400_000,
        max_input_tokens=272_000,
        max_output_tokens=128_000,
        long_context_threshold=None,
        input_nano_per_tok=750,
        output_nano_per_tok=4500,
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
    )
    req = ChatCompletionRequest(
        model="openai/gpt-5.4-mini",
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Describe this"},
                    {"type": "image_url", "image_url": {"url": "https://example.com/image.jpg"}},
                ],
            }
        ],
        max_tokens=100,
    )

    bound = bound_request_cost(req, price, default_max_tokens=4096)

    assert bound.prompt_tokens_bound == price.max_input_tokens


@pytest.mark.asyncio
async def test_spend_limit_parallel_holds_failure_release_and_disconnect(gateway_env):
    client = gateway_env["client"]
    admin_tok = gateway_env["settings"].admin_bootstrap_token

    # 1. Per-key spend limit enforcement
    _, limited_key, _ = await _create_user_and_key(
        client, admin_tok, email="limit@example.com", credit_nano=100_000_000, spend_limit_nano=20_000
    )
    r_lim = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {limited_key}"},
        json={"model": "openai/gpt-5.4-mini", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100},
    )
    assert r_lim.status_code == 403
    assert r_lim.json()["error"]["code"] == "key_spend_limit_exceeded"

    # 2. Upstream 500 -> full hold release (0 cost)
    _, ok_key, ok_key_id = await _create_user_and_key(client, admin_tok, email="rel@example.com", credit_nano=1_000_000)
    gateway_env["transport"].mode = "error_500"
    r_err = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {ok_key}"},
        json={"model": "openai/gpt-5.4-mini", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 50},
    )
    assert r_err.status_code == 502
    bal = (await client.get("/v1/balance", headers={"Authorization": f"Bearer {ok_key}"})).json()
    assert bal["available_nano"] == 1_000_000
    assert bal["held_nano"] == 0

    # 3. Parallel requests on small balance -> no overspend
    gateway_env["transport"].mode = "ok"
    # Balance 1,000,000; worst-case hold per req with max_tokens=500 -> ~333k nano, so <= 3 fit concurrently/sequentially
    _, small_key, _ = await _create_user_and_key(
        client, admin_tok, email="par@example.com", credit_nano=1_000_000, rpm_limit=500, max_concurrent=100
    )
    # Use a small enough balance that the 1,000-token worst-case hold only permits one request at a time.
    _, tight_key, _ = await _create_user_and_key(
        client, admin_tok, email="tight@example.com", credit_nano=5_000_000, rpm_limit=500, max_concurrent=100
    )
    results = await asyncio.gather(
        *[
            client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {tight_key}"},
                json={"model": "openai/gpt-5.4-mini", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 1000},
            )
            for _ in range(25)
        ]
    )
    statuses = [r.status_code for r in results]
    assert 200 in statuses
    tight_bal = (await client.get("/v1/balance", headers={"Authorization": f"Bearer {tight_key}"})).json()
    assert tight_bal["available_nano"] >= 0
    assert tight_bal["held_nano"] == 0
    assert tight_bal["deficit_nano"] == 0

    # 4. Mid-stream disconnect: still billed once, hold cleared
    gateway_env["transport"].mode = "slow_stream"
    async with client.stream(
        "POST",
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {ok_key}"},
        json={"model": "openai/gpt-5.4-mini", "messages": [{"role": "user", "content": "hi"}], "stream": True, "max_tokens": 50},
    ) as resp:
        assert resp.status_code == 200
        async for chunk in resp.aiter_bytes():
            if b"Hello" in chunk:
                break  # Simulate abrupt client disconnect after first chunk
    # Allow pending disconnect settlement task to complete
    if gateway_env["app"].state.pending_settlements:
        await asyncio.gather(*list(gateway_env["app"].state.pending_settlements))

    bal_after_disc = (await client.get("/v1/balance", headers={"Authorization": f"Bearer {ok_key}"})).json()
    assert bal_after_disc["held_nano"] == 0
    assert bal_after_disc["available_nano"] < 1_000_000  # Billed for partial output!

    billed_log = next(
        row for row in gateway_env["store"].request_logs.values()
        if str(row["api_key_id"]) == ok_key_id and row["cost_nano"] > 0 and row["prompt_tokens"] > 0
    )
    assert billed_log["prompt_tokens"] > 0
    assert billed_log["cost_nano"] > 0



class _SSEStream(httpx.AsyncByteStream):
    def __init__(self, chunks: List[bytes]) -> None:
        self._chunks = chunks

    async def __aiter__(self):
        for ch in self._chunks:
            yield ch


class _FailoverTransport(httpx.AsyncBaseTransport):
    """Transport that fails requests to listed URL fragments and answers OK otherwise."""

    def __init__(self, fail_urls=(), fail_status=500) -> None:
        self.fail_urls = set(fail_urls)
        self.fail_status = fail_status
        self.recorded_requests: List[Dict[str, Any]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        self.recorded_requests.append({"url": str(request.url), "body": body})
        url = str(request.url)
        if any(fragment in url for fragment in self.fail_urls):
            return httpx.Response(self.fail_status, json={"error": {"message": "provider failure", "type": "api_error"}})
        if body.get("stream"):
            chunks = [
                b"data: {\"id\":\"chatcmpl-1\",\"object\":\"chat.completion.chunk\",\"created\":1765929600,\"model\":\"m\",\"choices\":[{\"index\":0,\"delta\":{\"role\":\"assistant\",\"content\":\"Hello\"},\"finish_reason\":null}]}\n\n",
                b"data: {\"id\":\"chatcmpl-1\",\"object\":\"chat.completion.chunk\",\"created\":1765929600,\"model\":\"m\",\"choices\":[{\"index\":0,\"delta\":{\"content\":\" world\"},\"finish_reason\":null}]}\n\n",
                b"data: {\"id\":\"chatcmpl-1\",\"object\":\"chat.completion.chunk\",\"created\":1765929600,\"model\":\"m\",\"choices\":[{\"index\":0,\"delta\":{},\"finish_reason\":\"stop\",\"usage\":{\"prompt_tokens\":20,\"completion_tokens\":10,\"total_tokens\":30,\"prompt_tokens_details\":{\"cached_tokens\":4}}}]}\n\n",
                b"data: [DONE]\n\n",
            ]
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_SSEStream(chunks))
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-ok",
                "object": "chat.completion",
                "created": 1,
                "model": body.get("model", "m"),
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
            },
        )


async def _create_user_and_key_direct(store, settings, email="rt@example.com", credit_nano=50_000_000):
    user_row = await store.create_user(email=email, password="strong-password-123", initial_credit_nano=credit_nano)
    key_row = await store.create_api_key(
        user_row["user_id"], "rk", settings.api_key_pepper, None, 100, settings.default_tpm_limit, 20
    )
    return user_row["user_id"], key_row["api_key"]


@asynccontextmanager
async def _routing_gateway(transport, extra_models=(), monkeypatch=None):
    settings = Settings(
        app_env="test",
        api_key_pepper="test-pepper-32-bytes-minimum-12345678",
        admin_bootstrap_token="test-admin-secret",
        litellm_base_url="http://default-litellm:4000",
        litellm_master_key="sk-test-master",
        default_max_tokens=512,
        run_migrations_on_startup=False,
        provider_endpoints={"provider-a": "http://provider-a", "provider-b": "http://provider-b"},
    )
    if monkeypatch is not None:
        for target in ("app.config.get_settings", "app.deps.get_settings", "app.routers.chat.get_settings"):
            monkeypatch.setattr(target, lambda: settings)
    store = InMemoryLedgerStore()
    for m in extra_models:
        store.models.append(m)
    redis = fakeredis.FakeRedis(decode_responses=False)
    http_client = httpx.AsyncClient(transport=transport)
    stripe_mock = MockStripeCheckoutGateway()
    email_sender = RecordingEmailSender()
    app = create_app(
        settings=settings,
        redis_client=redis,
        http_client=http_client,
        store_override=store,
        stripe_gateway_override=stripe_mock,
        email_sender_override=email_sender,
        enable_reaper=False,
    )
    async with app.router.lifespan_context(app):
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
        try:
            yield {"app": app, "client": client, "store": store, "transport": transport, "settings": settings}
        finally:
            await client.aclose()
            await http_client.aclose()
            await redis.aclose()


_ROUTING_PV_ID = UUID("11111111-1111-1111-1111-111111111111")


def _routing_price(provider_name: str, input_nano: int = 750, output_nano: int = 4500) -> ModelPrice:
    return ModelPrice(
        price_version_id=_ROUTING_PV_ID,
        version_tag="v-routing",
        created=1797465600,
        public_model_id="openai/gpt-5.4-route",
        display_name="Routing test",
        provider_name=provider_name,
        upstream_model_id="route",
        litellm_model_id="openai-route",
        context_window=4000,
        max_input_tokens=272000,
        max_output_tokens=1000,
        long_context_threshold=None,
        input_nano_per_tok=input_nano,
        output_nano_per_tok=output_nano,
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
        provider_fallbacks=["provider-b"],
    )




@pytest.mark.asyncio
async def test_provider_fallback_on_500_then_success(monkeypatch):
    transport = _FailoverTransport(fail_urls={"http://provider-a"})
    async with _routing_gateway(transport, extra_models=[_routing_price("provider-a")], monkeypatch=monkeypatch) as env:
        _, api_key = await _create_user_and_key_direct(env["store"], env["settings"])
        resp = await env["client"].post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={"model": "openai/gpt-5.4-route", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 10},
        )
        assert resp.status_code == 200, resp.text
        urls = [r["url"] for r in transport.recorded_requests]
        assert len(urls) == 2
        assert "http://provider-a" in urls[0]
        assert "http://provider-b" in urls[1]
        bal = (await env["client"].get("/v1/balance", headers={"Authorization": f"Bearer {api_key}"})).json()
        assert bal["available_nano"] == 50_000_000 - 60_000
        assert bal["held_nano"] == 0


@pytest.mark.asyncio
async def test_provider_fallback_all_fail_returns_last_error(monkeypatch):
    transport = _FailoverTransport(fail_urls={"http://provider-a", "http://provider-b"})
    async with _routing_gateway(transport, extra_models=[_routing_price("provider-a")], monkeypatch=monkeypatch) as env:
        _, api_key = await _create_user_and_key_direct(env["store"], env["settings"])
        resp = await env["client"].post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={"model": "openai/gpt-5.4-route", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 10},
        )
        assert resp.status_code == 502
        urls = [r["url"] for r in transport.recorded_requests]
        assert len(urls) == 2


@pytest.mark.asyncio
async def test_provider_selection_only(monkeypatch):
    transport = _FailoverTransport(fail_urls={"http://provider-a"})
    async with _routing_gateway(transport, extra_models=[_routing_price("provider-a")], monkeypatch=monkeypatch) as env:
        _, api_key = await _create_user_and_key_direct(env["store"], env["settings"])
        resp = await env["client"].post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={"model": "openai/gpt-5.4-route", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 10, "only": ["provider-b"]},
        )
        assert resp.status_code == 200, resp.text
        urls = [r["url"] for r in transport.recorded_requests]
        assert len(urls) == 1
        assert "http://provider-b" in urls[0]


@pytest.mark.asyncio
async def test_provider_selection_only_none_eligible(monkeypatch):
    transport = _FailoverTransport()
    async with _routing_gateway(transport, extra_models=[_routing_price("provider-a")], monkeypatch=monkeypatch) as env:
        _, api_key = await _create_user_and_key_direct(env["store"], env["settings"])
        resp = await env["client"].post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={"model": "openai/gpt-5.4-route", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 10, "only": ["provider-z"]},
        )
        assert resp.status_code == 400
        assert resp.json()["error"]["code"] == "no_eligible_provider"
        assert len(transport.recorded_requests) == 0


@pytest.mark.asyncio
async def test_provider_selection_ignore(monkeypatch):
    transport = _FailoverTransport(fail_urls={"http://provider-a"})
    async with _routing_gateway(transport, extra_models=[_routing_price("provider-a")], monkeypatch=monkeypatch) as env:
        _, api_key = await _create_user_and_key_direct(env["store"], env["settings"])
        resp = await env["client"].post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={"model": "openai/gpt-5.4-route", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 10, "ignore": ["provider-a"]},
        )
        assert resp.status_code == 200, resp.text
        urls = [r["url"] for r in transport.recorded_requests]
        assert len(urls) == 1
        assert "http://provider-b" in urls[0]


@pytest.mark.asyncio
async def test_provider_selection_order(monkeypatch):
    transport = _FailoverTransport(fail_urls={"http://provider-a"})
    async with _routing_gateway(transport, extra_models=[_routing_price("provider-a")], monkeypatch=monkeypatch) as env:
        _, api_key = await _create_user_and_key_direct(env["store"], env["settings"])
        resp = await env["client"].post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={"model": "openai/gpt-5.4-route", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 10, "order": ["provider-b", "provider-a"]},
        )
        assert resp.status_code == 200, resp.text
        urls = [r["url"] for r in transport.recorded_requests]
        assert len(urls) == 1
        assert "http://provider-b" in urls[0]


@pytest.mark.asyncio
async def test_no_provider_selection_params_keeps_single_attempt(monkeypatch):
    transport = _FailoverTransport()
    async with _routing_gateway(transport, extra_models=[], monkeypatch=monkeypatch) as env:
        _, api_key = await _create_user_and_key_direct(env["store"], env["settings"])
        resp = await env["client"].post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={"model": "openai/gpt-5.4-mini", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 10},
        )
        assert resp.status_code == 200, resp.text
        assert len(transport.recorded_requests) == 1

