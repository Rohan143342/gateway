"""Unit tests for the OpenRouter-style provider router."""

from __future__ import annotations

import random
from unittest.mock import patch

import pytest

from app.config import Settings
from app.services.provider_router import ProviderMetrics, ProviderRouter, ProviderSelection
from app.services.pricing import ModelPrice


def _settings() -> Settings:
    return Settings(
        app_env="test",
        api_key_pepper="test-pepper-32-bytes-minimum-12345678",
        admin_bootstrap_token="test-admin-secret",
        litellm_base_url="http://default-litellm:4000",
        litellm_master_key="sk-test-master",
        default_max_tokens=512,
        run_migrations_on_startup=False,
        default_provider_sort="balanced",
        routing_epsilon=0.0,
        provider_metrics_ttl_seconds=3600,
        provider_endpoints={},
    )


def _price(provider: str, input_nano: int = 1000, output_nano: int = 1000) -> ModelPrice:
    return ModelPrice(
        price_version_id="11111111-1111-1111-1111-111111111111",
        version_tag="t",
        created=1,
        public_model_id=provider + "/model",
        display_name=provider,
        provider_name=provider,
        upstream_model_id="m",
        litellm_model_id="m",
        context_window=4000,
        max_input_tokens=4000,
        max_output_tokens=1000,
        long_context_threshold=None,
        input_nano_per_tok=input_nano,
        output_nano_per_tok=output_nano,
        cached_read_nano_per_tok=0,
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


def test_should_fallback():
    router = ProviderRouter(settings=_settings())
    assert router.should_fallback(500) is True
    assert router.should_fallback(503) is True
    assert router.should_fallback(429) is True
    assert router.should_fallback(200) is False
    assert router.should_fallback(400) is False
    assert router.should_fallback(401) is False


def test_record_and_get_metrics():
    router = ProviderRouter(settings=_settings())
    router.record_metrics("openai", "m", 100, 20, 200, 50)
    router.record_metrics("openai", "m", 200, 40, 500, 0)
    m = router.get_provider_metrics("openai", "m")
    assert m.request_count == 2
    assert m.success_count == 1
    assert m.error_5xx_count == 1
    assert m.total_latency_ms == 300
    assert m.total_output_tokens == 50
    unknown = router.get_provider_metrics("other", "m")
    assert unknown.request_count == 0


def test_rank_providers_only():
    router = ProviderRouter(settings=_settings(), epsilon=0.0)
    pa = _price("a")
    pb = _price("b")
    ranked = router.rank_providers([pa, pb], ProviderSelection(only=["b"]))
    assert [c.provider_name for c in ranked] == ["b"]


def test_rank_providers_only_none_eligible():
    router = ProviderRouter(settings=_settings(), epsilon=0.0)
    ranked = router.rank_providers([_price("a")], ProviderSelection(only=["zzz"]))
    assert ranked == []



def test_rank_providers_ignore():
    router = ProviderRouter(settings=_settings(), epsilon=0.0)
    pa = _price("a")
    pb = _price("b")
    ranked = router.rank_providers([pa, pb], ProviderSelection(ignore=["a"]))
    assert [c.provider_name for c in ranked] == ["b"]


def test_rank_providers_order():
    router = ProviderRouter(settings=_settings(), epsilon=0.0)
    pa = _price("a")
    pb = _price("b")
    ranked = router.rank_providers([pa, pb], ProviderSelection(order=["b", "a"]))
    assert [c.provider_name for c in ranked] == ["b", "a"]


def test_rank_providers_max_price():
    router = ProviderRouter(settings=_settings(), epsilon=0.0)
    expensive = _price("a", input_nano=2000)
    cheap = _price("b", input_nano=100)
    ranked = router.rank_providers(
        [expensive, cheap], ProviderSelection(max_price={"prompt": 0.5})
    )
    assert [c.provider_name for c in ranked] == ["b"]


def test_select_provider_default_routing():
    router = ProviderRouter(settings=_settings(), epsilon=0.0)
    cheap = _price("a", input_nano=100)
    pricey = _price("b", input_nano=2000)
    chosen = router.select_provider([pricey, cheap], ProviderSelection())
    assert chosen.provider_name == "a"


def test_epsilon_exploration_is_deterministic():
    pa = _price("a")
    pb = _price("b")
    router = ProviderRouter(settings=_settings(), epsilon=1.0, ttl_seconds=0)
    random.seed(42)
    random.random()
    expected = [pa, pb]
    random.shuffle(expected)
    ranked = router.rank_providers([pa, pb], ProviderSelection())
    assert ranked == expected



def test_metrics_ttl_resets_stale_window():
    settings = _settings()
    router = ProviderRouter(settings=settings, ttl_seconds=100)
    with patch("app.services.provider_router.time.monotonic") as mocked:
        mocked.return_value = 1000.0
        router.record_metrics("a", "m", 10, 5, 200, 3)
        mocked.return_value = 2000.0
        router.record_metrics("a", "m", 10, 5, 200, 3)
    assert router.get_provider_metrics("a", "m").request_count == 1


def test_provider_selection_result_schema():
    from app.schemas.openai import ProviderSelectionResult

    result = ProviderSelectionResult(
        provider="openai",
        model="openai/gpt-5.4",
        base_url="http://openai:4000",
        selected_by="fallback",
    )
    assert result.provider == "openai"
    assert result.selected_by == "fallback"
    dumped = result.model_dump()
    assert dumped["base_url"] == "http://openai:4000"


def test_chat_request_provider_fields():
    from app.schemas.openai import ChatCompletionRequest

    req = ChatCompletionRequest(
        model="m",
        messages=[{"role": "user", "content": "hi"}],
        sort={"price": "asc", "latency": "desc"},
        only=["a", "b"],
        ignore=["c"],
        order=["b", "a"],
        max_price={"prompt": 1.5, "completion": 3.0},
        preferred_min_throughput=10.0,
        preferred_max_latency=200.0,
    )
    assert req.sort == {"price": "asc", "latency": "desc"}
    d = req.model_dump(exclude_none=True)
    assert d["max_price"] == {"prompt": 1.5, "completion": 3.0}
    assert d["preferred_min_throughput"] == 10.0


def test_chat_request_rejects_unknown_params():
    from pydantic import ValidationError

    from app.schemas.openai import ChatCompletionRequest

    with pytest.raises(ValidationError):
        ChatCompletionRequest(
            model="m",
            messages=[{"role": "user", "content": "hi"}],
            api_base="http://evil.example/v1",
        )

