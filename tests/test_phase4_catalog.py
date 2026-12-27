import pytest

from app.services.catalog_registry import build_discovery_candidates, chunked

def _discovery_payload(**overrides):
    model = {
        "provider_name": "anthropic",
        "upstream_model_id": "claude-sonnet-5-5",
        "litellm_model_id": "anthropic/claude-sonnet-5-5",
        "api_surface": "chat_completions",
        "display_name": "Claude Sonnet 5.5",
        "catalog_source_url": "https://platform.claude.com/docs/en/models/overview",
        "pricing_source_url": "https://platform.claude.com/docs/en/about-claude/pricing",
        "terms_source_url": "https://www.anthropic.com/legal/commercial-terms",
        "capabilities": {"tools": True, "context_window": 1000000},
    }
    model.update(overrides)
    return {"models": [model]}


@pytest.mark.asyncio
async def test_catalog_discovery_requires_admin_and_does_not_activate_models(gateway_env):
    client = gateway_env["client"]
    admin_token = gateway_env["settings"].admin_bootstrap_token

    unauthorized = await client.post(
        "/v1/admin/model-catalog/discoveries",
        json=_discovery_payload(),
    )
    assert unauthorized.status_code == 401

    ingested = await client.post(
        "/v1/admin/model-catalog/discoveries",
        headers={"X-Admin-Token": admin_token},
        json=_discovery_payload(),
    )
    assert ingested.status_code == 200
    assert ingested.json() == {"recorded": 1, "activated": 0}

    listed = await client.get(
        "/v1/admin/model-catalog/discoveries",
        headers={"X-Admin-Token": admin_token},
        params={"provider_name": "anthropic", "api_surface": "chat_completions"},
    )
    assert listed.status_code == 200
    assert len(listed.json()) == 1
    assert listed.json()[0]["review_status"] == "discovered"
    assert listed.json()[0]["upstream_model_id"] == "claude-sonnet-5-5"

    public_catalog = await client.get("/v1/catalog")
    assert public_catalog.status_code == 200
    pending = next(
        entry
        for entry in public_catalog.json()["data"]
        if entry["id"] == "anthropic/claude-sonnet-5-5"
    )
    assert pending["availability"] == "verification_pending"
    assert pending["pricing"] is None
    assert public_catalog.json()["available_count"] == 2

    active_models = await client.get("/v1/models")
    assert active_models.status_code == 200
    assert {model["id"] for model in active_models.json()["data"]} == {
        "openai/gpt-5.4",
        "openai/gpt-5.4-mini",
    }

    reviewed = await client.post(
        "/v1/admin/model-catalog/review",
        headers={"X-Admin-Token": admin_token},
        json={
            "provider_name": "anthropic",
            "litellm_model_id": "anthropic/claude-sonnet-5-5",
            "api_surface": "chat_completions",
            "review_status": "in_review",
            "review_notes": "Verify pricing and redistribution terms before activation.",
        },
    )
    assert reviewed.status_code == 200
    assert reviewed.json()["review_status"] == "in_review"


@pytest.mark.asyncio
async def test_catalog_discovery_rejects_non_https_sources_and_activation_fields(gateway_env):
    client = gateway_env["client"]
    admin_token = gateway_env["settings"].admin_bootstrap_token
    headers = {"X-Admin-Token": admin_token}

    insecure_source = await client.post(
        "/v1/admin/model-catalog/discoveries",
        headers=headers,
        json=_discovery_payload(catalog_source_url="http://provider.example/models"),
    )
    assert insecure_source.status_code == 400

    attempted_activation = _discovery_payload()
    attempted_activation["models"][0]["review_status"] = "active"
    rejected = await client.post(
        "/v1/admin/model-catalog/discoveries",
        headers=headers,
        json=attempted_activation,
    )
    assert rejected.status_code == 400


def test_litellm_registry_import_keeps_candidates_unpriced():
    registry = {
        "openai/gpt-example": {
            "litellm_provider": "openai",
            "mode": "chat",
            "max_input_tokens": 100000,
            "max_output_tokens": 4096,
            "input_cost_per_token": 0.00001,
            "output_cost_per_token": 0.00002,
            "source": "https://provider.example/pricing",
            "supports_function_calling": True,
        },
        "gemini/example-embed": {
            "litellm_provider": "gemini",
            "mode": "embedding",
            "input_cost_per_token": 0.000001,
        },
        "vertex_ai/example-chat": {
            "litellm_provider": "vertex_ai",
            "mode": "chat",
            "supports_vision": True,
            "input_cost_per_token": 0.00001,
        },
        "other/model": {
            "litellm_provider": "unconfigured_provider",
            "mode": "chat",
        },
        "anthropic/claude-latest": {
            "alias_of": "anthropic/claude-sonnet-5-5",
        },
        "anthropic/claude-sonnet-5-5": {
            "litellm_provider": "anthropic",
            "mode": "chat",
        },
        "fallback_generalizations": {},
    }

    candidates = build_discovery_candidates(registry, "1.114.0")
    assert len(candidates) == 6
    chat_model = next(item for item in candidates if item["provider_name"] == "openai")
    assert chat_model["api_surface"] == "chat_completions"
    assert chat_model["upstream_model_id"] == "gpt-example"
    assert chat_model["litellm_model_id"] == "openai/gpt-example"
    assert chat_model["catalog_source_url"].endswith(
        "/v1.114.0/model_prices_and_context_window.json"
    )
    assert chat_model["pricing_source_url"] is None
    assert "input_cost_per_token" not in chat_model["capabilities"]
    assert "output_cost_per_token" not in chat_model["capabilities"]
    assert next(item for item in candidates if item["provider_name"] == "gemini")["api_surface"] == "embeddings"
    vertex_model = next(item for item in candidates if item["provider_name"] == "vertex_ai")
    assert vertex_model["api_surface"] == "chat_completions"
    assert vertex_model["capabilities"]["supports_vision"] is True
    assert "input_cost_per_token" not in vertex_model["capabilities"]
    assert any(item["provider_name"] == "unconfigured_provider" for item in candidates)
    alias = next(item for item in candidates if item["litellm_model_id"] == "anthropic/claude-latest")
    assert alias["provider_name"] == "anthropic"
    assert alias["api_surface"] == "chat_completions"
    assert alias["capabilities"]["alias_of"] == "anthropic/claude-sonnet-5-5"


@pytest.mark.asyncio
async def test_catalog_accepts_registry_providers_outside_the_initial_launch_set(gateway_env):
    client = gateway_env["client"]
    response = await client.post(
        "/v1/admin/model-catalog/discoveries",
        headers={"X-Admin-Token": gateway_env["settings"].admin_bootstrap_token},
        json={
            "models": [
                {
                    "provider_name": "vertex_ai",
                    "upstream_model_id": "gemini/example",
                    "litellm_model_id": "gemini/example",
                    "api_surface": "chat_completions",
                    "display_name": "Gemini example",
                    "catalog_source_url": "https://github.com/BerriAI/litellm",
                    "capabilities": {"supports_vision": True},
                }
            ]
        },
    )
    assert response.status_code == 200
    public = await client.get("/v1/catalog?limit=1")
    assert public.json()["verification_pending_count"] == 1
    assert len(public.json()["data"]) <= 3
    next_page = await client.get("/v1/catalog?limit=1&offset=1")
    assert next_page.status_code == 200
    assert next_page.json()["total_discovered_count"] == 1
    assert next_page.json()["offset"] == 1


def test_registry_batches_are_bounded_and_preserve_order():
    batches = list(chunked([{"id": index} for index in range(5)], 2))
    assert [len(batch) for batch in batches] == [2, 2, 1]
    with pytest.raises(ValueError, match="positive"):
        list(chunked([], 0))
