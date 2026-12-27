from cryptography.fernet import Fernet
from datetime import datetime, timedelta, timezone
from uuid import uuid4
import pytest


async def _login(client, email, password="strong-password-123"):
    response = await client.post("/v1/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200
    return response


@pytest.mark.asyncio
async def test_workspace_admin_role_and_cross_workspace_isolation(gateway_env):
    client = gateway_env["client"]
    store = gateway_env["store"]
    owner = await store.create_user("workspace-owner@example.com", "strong-password-123")
    viewer = await store.create_user("workspace-viewer@example.com", "strong-password-123")
    await store.add_workspace_member(
        owner["default_workspace_id"], "workspace-viewer@example.com", "viewer"
    )

    await _login(client, "workspace-viewer@example.com")
    denied = await client.post(
        "/v1/dashboard/keys",
        headers={"X-Workspace-ID": str(owner["default_workspace_id"])},
        json={"name": "not-allowed"},
    )
    assert denied.status_code == 403

    await _login(client, "workspace-owner@example.com")
    created = await client.put(
        "/v1/workspace/presets/owner-only",
        json={"name": "owner-only", "model": "openai/gpt-5.4-mini", "parameters": {}},
    )
    assert created.status_code == 200

    foreign_workspace = await client.get(
        "/v1/workspace/logs",
        headers={"X-Workspace-ID": str(viewer["default_workspace_id"])},
    )
    assert foreign_workspace.status_code == 404

    await _login(client, "workspace-viewer@example.com")
    viewer_presets = await client.get(
        "/v1/workspace/presets",
        headers={"X-Workspace-ID": str(owner["default_workspace_id"])},
    )
    assert viewer_presets.status_code == 200
    assert viewer_presets.json()["data"][0]["name"] == "owner-only"

    await _login(client, "workspace-owner@example.com")
    cross_workspace_presets = await client.get(
        "/v1/workspace/presets",
        headers={"X-Workspace-ID": str(viewer["default_workspace_id"])},
    )
    assert cross_workspace_presets.status_code == 404


@pytest.mark.asyncio
async def test_workspace_guardrails_preset_validation_and_disabled_tools(gateway_env):
    client = gateway_env["client"]
    user = await gateway_env["store"].create_user("workspace-controls@example.com", "strong-password-123")
    await _login(client, "workspace-controls@example.com")
    headers = {"X-Workspace-ID": str(user["default_workspace_id"])}

    bad_guardrail = await client.put(
        "/v1/workspace/guardrails",
        headers=headers,
        json={"allowed_models": ["openai/gpt-5.4-mini"], "monthly_budget_nano": 50, "api_base": "https://evil.example"},
    )
    assert bad_guardrail.status_code == 400

    valid_guardrail = await client.put(
        "/v1/workspace/guardrails",
        headers=headers,
        json={"allowed_models": ["openai/gpt-5.4-mini"], "monthly_budget_nano": 50},
    )
    assert valid_guardrail.status_code == 200
    assert valid_guardrail.json()["allowed_models"] == ["openai/gpt-5.4-mini"]

    injected_preset = await client.put(
        "/v1/workspace/presets/injected",
        headers=headers,
        json={
            "name": "injected",
            "model": "openai/gpt-5.4-mini",
            "parameters": {"api_base": "https://evil.example"},
        },
    )
    assert injected_preset.status_code == 400

    enabled_tool = await client.patch(
        "/v1/workspace/tools/web_search",
        headers=headers,
        json={"enabled": True},
    )
    assert enabled_tool.status_code == 409


@pytest.mark.asyncio
async def test_calculator_hosted_tool_is_bounded_and_workspace_scoped(gateway_env):
    client = gateway_env["client"]
    user = await gateway_env["store"].create_user("workspace-calculator@example.com", "strong-password-123")
    await _login(client, "workspace-calculator@example.com")
    headers = {"X-Workspace-ID": str(user["default_workspace_id"])}

    disabled = await client.post(
        "/v1/workspace/tools/calculator/execute",
        headers=headers,
        json={"expression": "(12 + 8) * 2"},
    )
    assert disabled.status_code == 409

    enabled = await client.patch(
        "/v1/workspace/tools/calculator",
        headers=headers,
        json={"enabled": True},
    )
    assert enabled.status_code == 200
    assert enabled.json()["enabled"] is True

    executed = await client.post(
        "/v1/workspace/tools/calculator/execute",
        headers=headers,
        json={"expression": "(12 + 8) * 2"},
    )
    assert executed.status_code == 200
    assert executed.json()["result"] == 40

    unsafe = await client.post(
        "/v1/workspace/tools/calculator/execute",
        headers=headers,
        json={"expression": "__import__('os').system('echo unsafe')"},
    )
    assert unsafe.status_code == 400


@pytest.mark.asyncio
async def test_allowlisted_plugin_framework(gateway_env):
    client = gateway_env["client"]
    user = await gateway_env["store"].create_user("workspace-plugin@example.com", "strong-password-123")
    await _login(client, "workspace-plugin@example.com")
    headers = {"X-Workspace-ID": str(user["default_workspace_id"])}

    listed = await client.get("/v1/workspace/plugins", headers=headers)
    assert listed.status_code == 200
    assert {item["plugin_id"] for item in listed.json()["data"]} == {"text_upper", "json_format"}

    disabled = await client.post(
        "/v1/workspace/plugins/text_upper/execute",
        headers=headers,
        json={"input": {"text": "hello"}},
    )
    assert disabled.status_code == 409

    enabled = await client.put(
        "/v1/workspace/plugins/text_upper",
        headers=headers,
        json={"enabled": True},
    )
    assert enabled.status_code == 200
    assert enabled.json()["enabled"] is True

    executed = await client.post(
        "/v1/workspace/plugins/text_upper/execute",
        headers=headers,
        json={"input": {"text": "hello"}},
    )
    assert executed.status_code == 200
    assert executed.json()["output"]["text"] == "HELLO"


@pytest.mark.asyncio
async def test_byok_ciphertext_is_never_returned(gateway_env, monkeypatch):
    import app.routers.workspace_console as workspace_console

    settings = gateway_env["settings"]
    settings.byok_encryption_key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(workspace_console, "get_settings", lambda: settings)
    user = await gateway_env["store"].create_user("workspace-byok@example.com", "strong-password-123")
    await _login(gateway_env["client"], "workspace-byok@example.com")
    headers = {"X-Workspace-ID": str(user["default_workspace_id"])}
    response = await gateway_env["client"].put(
        "/v1/workspace/byok/openai",
        headers=headers,
        json={"api_key": "sk-provider-secret-value"},
    )
    assert response.status_code == 200
    assert "api_key" not in response.text
    assert "secret_ciphertext" not in response.text

    stored = gateway_env["store"].workspace_byok_keys[(user["default_workspace_id"], "openai")]
    assert stored["secret_ciphertext"] != b"sk-provider-secret-value"
    listed = await gateway_env["client"].get("/v1/workspace/byok", headers=headers)
    assert listed.status_code == 200
    assert "sk-provider-secret-value" not in listed.text
    assert stored["secret_ciphertext"].decode("ascii") not in listed.text


@pytest.mark.asyncio
async def test_byok_routing_can_be_enabled(gateway_env, monkeypatch):
    import app.routers.workspace_console as workspace_console

    settings = gateway_env["settings"]
    settings.byok_encryption_key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(workspace_console, "get_settings", lambda: settings)
    user = await gateway_env["store"].create_user("workspace-byok-routing@example.com", "strong-password-123")
    await _login(gateway_env["client"], "workspace-byok-routing@example.com")
    headers = {"X-Workspace-ID": str(user["default_workspace_id"])}

    disabled = await gateway_env["client"].get("/v1/workspace/byok", headers=headers)
    assert disabled.status_code == 200
    assert disabled.json()["routing_enabled"] is False

    saved = await gateway_env["client"].put(
        "/v1/workspace/byok/openai",
        headers=headers,
        json={"api_key": "sk-provider-secret-value"},
    )
    assert saved.status_code == 200

    enabled = await gateway_env["client"].put(
        "/v1/workspace/byok/routing",
        headers=headers,
        json={"enabled": True},
    )
    assert enabled.status_code == 200
    assert enabled.json()["routing_enabled"] is True


@pytest.mark.asyncio
async def test_byok_chat_routes_with_workspace_key_and_records_usage(gateway_env, monkeypatch):
    import app.routers.workspace_console as workspace_console

    settings = gateway_env["settings"]
    settings.byok_encryption_key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(workspace_console, "get_settings", lambda: settings)
    store = gateway_env["store"]
    user = await store.create_user(
        "workspace-byok-chat@example.com",
        "strong-password-123",
        initial_credit_nano=100_000_000,
    )
    key = await store.create_api_key(
        user["user_id"],
        "byok-chat",
        settings.api_key_pepper,
        None,
        60,
        100_000,
        10,
        workspace_id=user["default_workspace_id"],
    )
    await _login(gateway_env["client"], "workspace-byok-chat@example.com")
    headers = {"X-Workspace-ID": str(user["default_workspace_id"])}

    saved = await gateway_env["client"].put(
        "/v1/workspace/byok/openai",
        headers=headers,
        json={"api_key": "sk-provider-secret-value"},
    )
    assert saved.status_code == 200
    enabled = await gateway_env["client"].put(
        "/v1/workspace/byok/routing",
        headers=headers,
        json={"enabled": True},
    )
    assert enabled.status_code == 200

    gateway_env["transport"].recorded_requests.clear()
    response = await gateway_env["client"].post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {key['api_key']}"},
        json={"model": "openai/gpt-5.4-mini", "messages": [{"role": "user", "content": "hello"}]},
    )
    assert response.status_code == 200
    assert response.headers["X-Gateway-BYOK"] == "true"
    outbound = gateway_env["transport"].recorded_requests[-1]
    assert outbound["headers"]["authorization"] == "Bearer sk-provider-secret-value"
    assert "sk-provider-secret-value" not in response.text

    request_log = list(store.request_logs.values())[-1]
    assert request_log["used_byok"] is True


@pytest.mark.asyncio
async def test_live_workspace_observability_is_metadata_only_and_workspace_scoped(gateway_env):
    client = gateway_env["client"]
    store = gateway_env["store"]
    owner = await store.create_user("workspace-observability@example.com", "strong-password-123")
    other = await store.create_user("workspace-observability-other@example.com", "strong-password-123")
    await _login(client, "workspace-observability@example.com")
    headers = {"X-Workspace-ID": str(owner["default_workspace_id"])}
    now = datetime.now(timezone.utc)

    store.request_logs[uuid4()] = {
        "workspace_id": owner["default_workspace_id"],
        "user_id": owner["user_id"],
        "created_at": now - timedelta(minutes=2),
        "public_model_id": "openai/gpt-5.4-mini",
        "status_code": 200,
        "latency_ms": 120,
        "ttft_ms": 40,
        "prompt_tokens": 100,
        "completion_tokens": 20,
        "cost_nano": 500,
        "error_code": None,
    }
    store.request_logs[uuid4()] = {
        "workspace_id": owner["default_workspace_id"],
        "user_id": owner["user_id"],
        "created_at": now - timedelta(minutes=1),
        "public_model_id": "openai/gpt-5.4-mini",
        "status_code": 429,
        "latency_ms": 350,
        "ttft_ms": None,
        "prompt_tokens": 50,
        "completion_tokens": 0,
        "cost_nano": 0,
        "error_code": "rate_limit_exceeded",
    }
    store.request_logs[uuid4()] = {
        "workspace_id": other["default_workspace_id"],
        "user_id": other["user_id"],
        "created_at": now,
        "public_model_id": "openai/gpt-5.4",
        "status_code": 200,
        "latency_ms": 20,
        "ttft_ms": 5,
        "prompt_tokens": 999,
        "completion_tokens": 999,
        "cost_nano": 999,
        "error_code": None,
    }

    response = await client.get(
        "/v1/workspace/observability?window_minutes=15",
        headers=headers,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["totals"]["requests"] == 2
    assert body["totals"]["success_count"] == 1
    assert body["totals"]["error_count"] == 1
    assert body["totals"]["success_rate_bps"] == 5000
    assert body["totals"]["latency_p95_ms"] >= 350
    assert body["totals"]["tokens"] == 170
    assert body["top_errors"] == [{"code": "rate_limit_exceeded", "count": 1}]
    assert body["by_model"][0]["model"] == "openai/gpt-5.4-mini"
    assert "messages" not in response.text
    assert "999" not in response.text


@pytest.mark.asyncio
async def test_workspace_alert_rules_create_evaluate_and_delete(gateway_env):
    client = gateway_env["client"]
    store = gateway_env["store"]
    owner = await store.create_user("workspace-alerts@example.com", "strong-password-123")
    await _login(client, "workspace-alerts@example.com")
    headers = {"X-Workspace-ID": str(owner["default_workspace_id"])}
    now = datetime.now(timezone.utc)

    store.request_logs[uuid4()] = {
        "workspace_id": owner["default_workspace_id"],
        "user_id": owner["user_id"],
        "created_at": now - timedelta(minutes=2),
        "public_model_id": "openai/gpt-5.4-mini",
        "status_code": 429,
        "latency_ms": 900,
        "ttft_ms": 300,
        "prompt_tokens": 10,
        "completion_tokens": 0,
        "cost_nano": 0,
        "error_code": "rate_limit_exceeded",
    }

    created = await client.post(
        "/v1/workspace/alert-rules",
        headers=headers,
        json={
            "name": "High latency",
            "metric": "latency_p95_ms",
            "comparator": "gt",
            "threshold": 500,
            "window_minutes": 15,
            "enabled": True,
        },
    )
    assert created.status_code == 200
    rule_id = str(created.json()["id"])

    listed = await client.get("/v1/workspace/alert-rules", headers=headers)
    assert listed.status_code == 200
    assert len(listed.json()["data"]) == 1

    alerts = await client.get("/v1/workspace/alerts", headers=headers)
    assert alerts.status_code == 200
    assert alerts.json()["data"][0]["rule_id"] == rule_id
    assert alerts.json()["data"][0]["value"] == 900

    deleted = await client.delete(
        f"/v1/workspace/alert-rules/{rule_id}",
        headers=headers,
    )
    assert deleted.status_code == 200


@pytest.mark.asyncio
async def test_alert_delivery_deduplicates_and_records_history(gateway_env):
    import asyncio
    from app.services.email_service import RecordingEmailSender
    from app.services.recovery import run_alert_delivery_loop

    client = gateway_env["client"]
    store = gateway_env["store"]
    owner = await store.create_user("workspace-alert-delivery@example.com", "strong-password-123")
    await _login(client, "workspace-alert-delivery@example.com")
    headers = {"X-Workspace-ID": str(owner["default_workspace_id"])}
    now = datetime.now(timezone.utc)

    store.request_logs[uuid4()] = {
        "workspace_id": owner["default_workspace_id"],
        "user_id": owner["user_id"],
        "created_at": now - timedelta(minutes=2),
        "public_model_id": "openai/gpt-5.4-mini",
        "status_code": 500,
        "latency_ms": 200,
        "ttft_ms": None,
        "prompt_tokens": 10,
        "completion_tokens": 0,
        "cost_nano": 0,
        "error_code": "upstream_error",
    }
    await store.create_workspace_alert_rule(
        owner["default_workspace_id"],
        {
            "name": "Delivery test",
            "metric": "error_count",
            "comparator": "gte",
            "threshold": 1,
            "window_minutes": 15,
            "enabled": True,
        },
    )

    sender = RecordingEmailSender()
    stop = asyncio.Event()
    worker = asyncio.create_task(run_alert_delivery_loop(store, sender, 0.01, stop))
    await asyncio.sleep(0.05)
    stop.set()
    await asyncio.gather(worker)

    assert len(sender.sent) == 1
    assert sender.sent[0]["to"] == "workspace-alert-delivery@example.com"

    first_events = await store.evaluate_workspace_alert_rules(datetime.now(timezone.utc))
    assert first_events == []

    history = await client.get("/v1/workspace/alert-events", headers=headers)
    assert history.status_code == 200
    assert len(history.json()["data"]) == 1
    assert history.json()["data"][0]["delivered_at"] is not None
