"""Phase 6: OpenRouter-style management API keys, per-key credit caps, and Batch API."""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from uuid import UUID

from conftest import InMemoryLedgerStore


def _admin_token(settings) -> str:
    return settings.admin_bootstrap_token


async def _create_user(client, token, email="dev@example.com", credit_nano=50_000_000):
    r = await client.post(
        "/v1/admin/users",
        headers={"X-Admin-Token": token},
        json={"email": email, "password": "strong-password-123", "initial_credit_nano": credit_nano},
    )
    assert r.status_code == 200, r.text
    return r.json()["user_id"]


async def _create_admin_key(client, token, user_id, name="key", credit_limit_nano=None, spend_limit_nano=None):
    body = {"user_id": user_id, "name": name}
    if credit_limit_nano is not None:
        body["credit_limit_nano"] = credit_limit_nano
    if spend_limit_nano is not None:
        body["spend_limit_nano"] = spend_limit_nano
    r = await client.post(
        "/v1/admin/keys",
        headers={"X-Admin-Token": token},
        json=body,
    )
    assert r.status_code == 200, r.text
    return r.json()["api_key"], r.json()["key_id"]


async def _create_management_key(client, token, user_id, name="mgmt-key", rate_limit_daily=None):
    body = {"user_id": user_id, "name": name}
    if rate_limit_daily is not None:
        body["rate_limit_daily"] = rate_limit_daily
    r = await client.post(
        "/v1/admin/management-keys",
        headers={"X-Admin-Token": token},
        json=body,
    )
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.asyncio
async def test_management_key_lifecycle_creates_lists_updates_deletes_inference_keys(gateway_env):
    client = gateway_env["client"]
    token = _admin_token(gateway_env["settings"])
    store: InMemoryLedgerStore = gateway_env["store"]

    user_id = await _create_user(client, token, email="mgmt-owner@example.com")

    # Admin bootstrap: create a management key (raw key returned once).
    mgmt = await _create_management_key(client, token, user_id, name="owner-mgmt-key")
    assert mgmt["management_key"].startswith("sk-gw-")
    assert UUID(mgmt["key_id"])
    assert mgmt["rate_limit_daily"] == 10000

    # List management keys (admin).
    listed = await client.get("/v1/admin/management-keys", headers={"X-Admin-Token": token})
    assert listed.status_code == 200, listed.text
    assert len(listed.json()) >= 1

    # Use the management key to create an inference API key with a credit cap.
    mk = mgmt["management_key"]
    created = await client.post(
        "/v1/management/keys",
        headers={"Authorization": f"Bearer {mk}"},
        json={"user_id": user_id, "name": "inference-key", "credit_limit_nano": 10_000_000},
    )
    assert created.status_code == 200, created.text
    key_id = created.json()["key_id"]
    api_key = created.json()["api_key"]
    assert created.json()["credit_limit_nano"] == 10_000_000

    # Management key lists the inference keys it created.
    listed_keys = await client.get(
        "/v1/management/keys", headers={"Authorization": f"Bearer {mk}"}
    )
    assert listed_keys.status_code == 200
    assert any(k["key_id"] == key_id for k in listed_keys.json())

    # An inference key cannot authenticate as a management key.
    bad = await client.get(
        "/v1/management/keys", headers={"Authorization": f"Bearer {api_key}"}
    )
    assert bad.status_code == 401

    # Update the inference key credit cap via management endpoint.
    upd = await client.patch(
        f"/v1/management/keys/{key_id}",
        headers={"Authorization": f"Bearer {mk}"},
        json={"credit_limit_nano": 5_000_000},
    )
    assert upd.status_code == 200, upd.text
    row = await store.get_api_key_by_id(UUID(key_id))
    assert row["credit_limit_nano"] == 5_000_000

    # Revoke the inference key via management endpoint.
    dele = await client.delete(
        f"/v1/management/keys/{key_id}", headers={"Authorization": f"Bearer {mk}"}
    )
    assert dele.status_code == 200, dele.text
    after = await client.get(
        "/v1/management/keys", headers={"Authorization": f"Bearer {mk}"}
    )
    revoked_row = next(k for k in after.json() if k["key_id"] == key_id)
    assert revoked_row["revoked_at"] is not None

    # Revoked management key can no longer manage.
    revoked = await client.delete(
        f"/v1/admin/management-keys/{mgmt['key_id']}", headers={"X-Admin-Token": token}
    )
    assert revoked.status_code == 200, revoked.text
    dead = await client.post(
        "/v1/management/keys",
        headers={"Authorization": f"Bearer {mk}"},
        json={"user_id": user_id, "name": "x"},
    )
    assert dead.status_code == 401
    assert dead.json()["error"]["code"] == "api_key_revoked"


@pytest.mark.asyncio
async def test_management_key_rate_limit_429(gateway_env):
    client = gateway_env["client"]
    token = _admin_token(gateway_env["settings"])
    user_id = await _create_user(client, token, email="ratelimit@example.com")

    mgmt = await _create_management_key(client, token, user_id, name="rl-key", rate_limit_daily=1)
    mk = mgmt["management_key"]

    first = await client.post(
        "/v1/management/keys",
        headers={"Authorization": f"Bearer {mk}"},
        json={"user_id": user_id, "name": "first"},
    )
    assert first.status_code == 200, first.text

    second = await client.post(
        "/v1/management/keys",
        headers={"Authorization": f"Bearer {mk}"},
        json={"user_id": user_id, "name": "second"},
    )
    assert second.status_code == 429, second.text
    assert second.json()["error"]["code"] == "rate_limit_exceeded"


@pytest.mark.asyncio
async def test_credit_cap_402_when_exhausted(gateway_env):
    client = gateway_env["client"]
    token = _admin_token(gateway_env["settings"])
    gateway_env["transport"].mode = "ok"

    user_id = await _create_user(client, token, email="credit@example.com", credit_nano=50_000_000)

    # Key with a tiny credit cap: even the worst-case hold exceeds it -> 402 immediately.
    tiny_key, _ = await _create_admin_key(
        client, token, user_id, name="tiny", credit_limit_nano=1
    )
    r = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {tiny_key}"},
        json={"model": "openai/gpt-5.4-mini", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 5},
    )
    assert r.status_code == 402, r.text
    assert r.json()["error"]["code"] == "key_credit_limit_exceeded"

    # Key with room for one small request: first succeeds, second is rejected once credit is exhausted.
    key, _ = await _create_admin_key(
        client, token, user_id, name="capped", credit_limit_nano=60_000
    )
    r1 = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": "openai/gpt-5.4-mini", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 5},
    )
    assert r1.status_code == 200, r1.text

    r2 = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": "openai/gpt-5.4-mini", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 5},
    )
    assert r2.status_code == 402, r2.text
    assert r2.json()["error"]["code"] == "key_credit_limit_exceeded"


@pytest.mark.asyncio
async def test_credit_cap_unset_means_unlimited_backward_compat(gateway_env):
    client = gateway_env["client"]
    token = _admin_token(gateway_env["settings"])
    gateway_env["transport"].mode = "ok"

    user_id = await _create_user(client, token, email="unlimited@example.com", credit_nano=50_000_000)
    key, _ = await _create_admin_key(client, token, user_id, name="unlimited")  # no credit cap

    r1 = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": "openai/gpt-5.4-mini", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 5},
    )
    assert r1.status_code == 200, r1.text
    r2 = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": "openai/gpt-5.4-mini", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 5},
    )
    assert r2.status_code == 200, r2.text


@pytest.mark.asyncio
async def test_batch_create_retrieve_list_cancel_and_files(gateway_env):
    client = gateway_env["client"]
    token = _admin_token(gateway_env["settings"])
    store: InMemoryLedgerStore = gateway_env["store"]
    gateway_env["transport"].mode = "ok"

    user_id = await _create_user(client, token, email="batch@example.com", credit_nano=50_000_000)
    api_key, _ = await _create_admin_key(client, token, user_id, name="batch-key")

    # Upload a JSONL file.
    jsonl = "\n".join(
        [
            json.dumps({"model": "openai/gpt-5.4-mini", "messages": [{"role": "user", "content": "hello one"}], "max_tokens": 5}),
            json.dumps({"model": "openai/gpt-5.4-mini", "messages": [{"role": "user", "content": "hello two"}], "max_tokens": 5}),
        ]
    )
    f_resp = await client.post(
        "/v1/files",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"filename": "batch.jsonl", "purpose": "batch", "content": jsonl},
    )
    assert f_resp.status_code == 200, f_resp.text
    file_id = f_resp.json()["id"]
    assert f_resp.json()["bytes"] == len(jsonl.encode("utf-8"))

    # Get file metadata (content not exposed).
    g_resp = await client.get(f"/v1/files/{file_id}", headers={"Authorization": f"Bearer {api_key}"})
    assert g_resp.status_code == 200
    assert g_resp.json()["filename"] == "batch.jsonl"

    # Create a batch.
    b_resp = await client.post(
        "/v1/batches",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"input_file_id": file_id},
    )
    assert b_resp.status_code == 200, b_resp.text
    batch = b_resp.json()
    batch_id = batch["id"]
    assert batch["object"] == "batch"
    assert batch["status"] == "in_progress"
    assert batch["request_counts"]["total"] == 2

    # Poll until the background processor completes the batch.
    completed = False
    for _ in range(100):
        got = await client.get(f"/v1/batches/{batch_id}", headers={"Authorization": f"Bearer {api_key}"})
        assert got.status_code == 200, got.text
        if got.json()["status"] == "completed":
            completed = True
            break
        await asyncio.sleep(0.05)
    assert completed, "batch did not complete in time"

    final = await client.get(f"/v1/batches/{batch_id}", headers={"Authorization": f"Bearer {api_key}"})
    assert final.json()["status"] == "completed"
    assert final.json()["request_counts"]["total"] == 2
    assert final.json()["request_counts"]["completed"] == 2
    assert final.json()["output_file_id"] is not None

    # Output file is retrievable.
    of_resp = await client.get(
        f"/v1/files/{final.json()['output_file_id']}", headers={"Authorization": f"Bearer {api_key}"}
    )
    assert of_resp.status_code == 200
    output_bytes = store.files[UUID(final.json()["output_file_id"])]["content"]
    output_lines = [json.loads(line) for line in output_bytes.decode().splitlines() if line.strip()]
    assert len(output_lines) == 2
    assert all(line["error"] is None for line in output_lines)

    # List batches includes the completed batch.
    list_resp = await client.get("/v1/batches", headers={"Authorization": f"Bearer {api_key}"})
    assert list_resp.status_code == 200
    assert any(b["id"] == batch_id for b in list_resp.json()["data"])

    # Not found cases.
    nf = await client.get("/v1/batches/00000000-0000-0000-0000-000000000000", headers={"Authorization": f"Bearer {api_key}"})
    assert nf.status_code == 404
    assert nf.json()["error"]["code"] == "batch_not_found"
    nf2 = await client.get("/v1/files/00000000-0000-0000-0000-000000000000", headers={"Authorization": f"Bearer {api_key}"})
    assert nf2.status_code == 404
    assert nf2.json()["error"]["code"] == "file_not_found"


@pytest.mark.asyncio
async def test_batch_cancel(gateway_env):
    client = gateway_env["client"]
    token = _admin_token(gateway_env["settings"])
    user_id = await _create_user(client, token, email="cancel@example.com", credit_nano=50_000_000)
    api_key, _ = await _create_admin_key(client, token, user_id, name="cancel-key")

    store: InMemoryLedgerStore = gateway_env["store"]
    batch = await store.create_batch(
        user_id=UUID(user_id),
        endpoint="/v1/chat/completions",
        input_file_id=UUID("00000000-0000-0000-0000-000000000001"),
        completion_window="24h",
        metadata=None,
        status="in_progress",
        request_counts={"completed": 0, "failed": 0, "total": 1},
    )

    c_resp = await client.post(
        f"/v1/batches/{batch['id']}/cancel",
        headers={"Authorization": f"Bearer {api_key}"},
    )
    assert c_resp.status_code == 200, c_resp.text
    assert c_resp.json()["status"] == "cancelled"

    got = await client.get(f"/v1/batches/{batch['id']}", headers={"Authorization": f"Bearer {api_key}"})
    assert got.json()["status"] == "cancelled"


@pytest.mark.asyncio
async def test_file_upload_delete_roundtrip(gateway_env):
    client = gateway_env["client"]
    token = _admin_token(gateway_env["settings"])
    user_id = await _create_user(client, token, email="files@example.com", credit_nano=50_000_000)
    api_key, _ = await _create_admin_key(client, token, user_id, name="files-key")

    content = '{"model":"openai/gpt-5.4-mini","messages":[{"role":"user","content":"x"}]}'
    f_resp = await client.post(
        "/v1/files",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"filename": "t.jsonl", "purpose": "batch", "content": content},
    )
    assert f_resp.status_code == 200, f_resp.text
    file_id = f_resp.json()["id"]

    g_resp = await client.get(f"/v1/files/{file_id}", headers={"Authorization": f"Bearer {api_key}"})
    assert g_resp.status_code == 200
    assert g_resp.json()["purpose"] == "batch"

    d_resp = await client.delete(f"/v1/files/{file_id}", headers={"Authorization": f"Bearer {api_key}"})
    assert d_resp.status_code == 200, d_resp.text
    assert d_resp.json()["status"] == "deleted"

    g_resp2 = await client.get(f"/v1/files/{file_id}", headers={"Authorization": f"Bearer {api_key}"})
    assert g_resp2.status_code == 404
    assert g_resp2.json()["error"]["code"] == "file_not_found"

    # Delete again -> not found.
    d_resp2 = await client.delete(f"/v1/files/{file_id}", headers={"Authorization": f"Bearer {api_key}"})
    assert d_resp2.status_code == 404
