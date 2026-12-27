import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app.schemas.openai import GatewayError


@pytest.mark.asyncio
async def test_preset_expands_allowlist_and_cross_user_isolation(gateway_env):
    client = gateway_env["client"]
    store = gateway_env["store"]
    admin = gateway_env["settings"].admin_bootstrap_token

    u1 = await store.create_user("preset-a@example.com", "strong-password-123", initial_credit_nano=100_000_000)
    u2 = await store.create_user("preset-b@example.com", "strong-password-123", initial_credit_nano=100_000_000)
    k1 = await store.create_api_key(u1["user_id"], "key-a", gateway_env["settings"].api_key_pepper, None, 100, 100_000, 20)
    k2 = await store.create_api_key(u2["user_id"], "key-b", gateway_env["settings"].api_key_pepper, None, 100, 100_000, 20)

    await store.create_or_update_preset(
        u1["user_id"],
        "safe",
        "openai/gpt-5.4-mini",
        "You are concise.",
        {"temperature": 0.2, "max_tokens": 32},
    )

    response = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {k1['api_key']}"},
        json={"model": "@preset/safe", "messages": [{"role": "user", "content": "hello"}], "api_base": "https://evil.example"},
    )
    assert response.status_code == 400

    valid = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {k1['api_key']}"},
        json={"model": "@preset/safe", "messages": [{"role": "user", "content": "hello"}]},
    )
    assert valid.status_code == 200

    forbidden = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {k2['api_key']}"},
        json={"model": "@preset/safe", "messages": [{"role": "user", "content": "hello"}]},
    )
    assert forbidden.status_code == 404


@pytest.mark.asyncio
async def test_allowlist_and_monthly_budget_hold_races(gateway_env):
    store = gateway_env["store"]
    user = await store.create_user("guardrails@example.com", "strong-password-123", initial_credit_nano=5_000_000)
    key = await store.create_api_key(
        user["user_id"],
        "guarded",
        gateway_env["settings"].api_key_pepper,
        5_000_000,
        100,
        100_000,
        100,
        allowed_models=["openai/gpt-5.4-mini"],
    )
    auth = await store.authenticate_api_key(key["api_key"], gateway_env["settings"].api_key_pepper)
    mini = await store.resolve_model_price("openai/gpt-5.4-mini")

    await store.acquire_hold(
        request_id=__import__("uuid").uuid4(),
        auth=auth,
        price=mini,
        hold_nano=100_000,
        gateway_instance_id="test",
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=30),
    )

    store.users[user["user_id"]]["allowed_models"] = ["openai/gpt-5.4"]
    full = await store.resolve_model_price("openai/gpt-5.4")
    with pytest.raises(GatewayError) as exc:
        await store.acquire_hold(
            request_id=__import__("uuid").uuid4(),
            auth=auth,
            price=full,
            hold_nano=100_000,
            gateway_instance_id="test",
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=30),
        )
    assert exc.value.code == "model_not_allowed"

    race_user = await store.create_user("budget-race@example.com", "strong-password-123", initial_credit_nano=5_000_000)
    race_key = await store.create_api_key(
        race_user["user_id"],
        "race-key",
        gateway_env["settings"].api_key_pepper,
        5_000_000,
        100,
        100_000,
        100,
    )
    race_auth = await store.authenticate_api_key(race_key["api_key"], gateway_env["settings"].api_key_pepper)
    race_workspace_id = race_user["default_workspace_id"]
    store.workspaces[race_workspace_id]["allowed_models"] = ["openai/gpt-5.4-mini"]
    tasks = [
        store.acquire_hold(
            request_id=__import__("uuid").uuid4(),
            auth=race_auth,
            price=full,
            hold_nano=100_000,
            gateway_instance_id="test",
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=30),
        )
        for _ in range(100)
    ]
    allowlist_results = await asyncio.gather(*tasks, return_exceptions=True)
    assert not any(not isinstance(result, Exception) for result in allowlist_results)
    assert all(getattr(result, "code", None) == "model_not_allowed" for result in allowlist_results)

    store.workspaces[race_workspace_id]["allowed_models"] = []
    store.workspaces[race_workspace_id]["monthly_budget_nano"] = 150_000
    budget_tasks = [
        store.acquire_hold(
            request_id=__import__("uuid").uuid4(),
            auth=race_auth,
            price=mini,
            hold_nano=100_000,
            gateway_instance_id="test",
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=30),
        )
        for _ in range(100)
    ]
    budget_results = await asyncio.gather(*budget_tasks, return_exceptions=True)
    budget_successes = sum(not isinstance(result, Exception) for result in budget_results)
    assert budget_successes == 1
