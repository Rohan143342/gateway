"""Phase 2 Money tests: 100 parallel requests, crash hold recovery, signed/idempotent Stripe webhooks, refunds, disputes, fraud limits, and reconciliation."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest


def _sign_stripe_payload(payload_bytes: bytes, secret: str) -> str:
    ts = int(time.time())
    signed_payload = f"{ts}.".encode("utf-8") + payload_bytes
    sig = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


async def _provision_user(client, admin_tok: str, email: str, credit_nano: int = 0, rpm: int = 1000, conc: int = 200):
    u = await client.post(
        "/v1/admin/users",
        headers={"X-Admin-Token": admin_tok},
        json={"email": email, "password": "strong-password-123", "initial_credit_nano": credit_nano},
    )
    assert u.status_code == 200
    uid = u.json()["user_id"]
    k = await client.post(
        "/v1/admin/keys",
        headers={"X-Admin-Token": admin_tok},
        json={"user_id": uid, "name": "money-key", "rpm_limit": rpm, "tpm_limit": 10_000_000, "max_concurrent": conc},
    )
    assert k.status_code == 200
    return uid, k.json()["api_key"], k.json()["key_id"]


@pytest.mark.asyncio
async def test_100_parallel_requests_small_balance_no_overspend(gateway_env):
    client = gateway_env["client"]
    admin_tok = gateway_env["settings"].admin_bootstrap_token

    # A $0.005 balance only permits one worst-case 1,000-token completion hold at a time.
    _, api_key, _ = await _provision_user(
        client, admin_tok, "100par@example.com", credit_nano=5_000_000, rpm=1000, conc=200
    )

    responses = await asyncio.gather(
        *[
            client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json={"model": "openai/gpt-5.4-mini", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 1000},
            )
            for _ in range(100)
        ]
    )
    statuses = [r.status_code for r in responses]
    assert 200 in statuses
    assert 402 in statuses

    bal = (await client.get("/v1/balance", headers={"Authorization": f"Bearer {api_key}"})).json()
    assert bal["available_nano"] >= 0
    assert bal["held_nano"] == 0
    assert bal["deficit_nano"] == 0


@pytest.mark.asyncio
async def test_crash_recovery_releases_expired_hold(gateway_env):
    client = gateway_env["client"]
    store = gateway_env["store"]
    admin_tok = gateway_env["settings"].admin_bootstrap_token

    uid_str, api_key, key_id_str = await _provision_user(client, admin_tok, "crash@example.com", credit_nano=5_000_000)

    # Simulate an orphaned hold left behind by a crashed worker whose expires_at is in the past
    from uuid import UUID

    uid = UUID(uid_str)
    kid = UUID(key_id_str)
    req_id = uuid4()
    price = store.models[0]
    auth = await store.authenticate_api_key(api_key, gateway_env["settings"].api_key_pepper)
    await store.acquire_hold(
        request_id=req_id,
        auth=auth,
        price=price,
        hold_nano=2_000_000,
        gateway_instance_id="crashed-pod-1",
        expires_at=datetime.now(timezone.utc) - timedelta(seconds=10),
    )

    mid_bal = (await client.get("/v1/balance", headers={"Authorization": f"Bearer {api_key}"})).json()
    assert mid_bal["available_nano"] == 3_000_000
    assert mid_bal["held_nano"] == 2_000_000

    rec_resp = await client.post("/v1/admin/recovery/run", headers={"X-Admin-Token": admin_tok})
    assert rec_resp.status_code == 200
    assert rec_resp.json()["recovered_holds"] == 1

    after_bal = (await client.get("/v1/balance", headers={"Authorization": f"Bearer {api_key}"})).json()
    assert after_bal["available_nano"] == 5_000_000
    assert after_bal["held_nano"] == 0
    assert after_bal["key"]["spent_nano"] == 0


@pytest.mark.asyncio
async def test_stripe_checkout_5x_idempotent_webhook_refunds_disputes_and_fraud(gateway_env):
    client = gateway_env["client"]
    admin_tok = gateway_env["settings"].admin_bootstrap_token
    wh_secret = gateway_env["settings"].stripe_webhook_secret

    _, api_key, _ = await _provision_user(client, admin_tok, "buyer@example.com", credit_nano=0)

    # 1. Request $20.00 in credits; the 5% fee is added to the Checkout charge.
    chk = await client.post(
        "/v1/billing/checkout",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"amount_cents": 2000},
    )
    assert chk.status_code == 200, chk.text
    session_id = chk.json()["checkout_session_id"]
    assert chk.json()["credit_nano"] == 20_000_000_000
    assert chk.json()["credit_cents"] == 2000
    assert chk.json()["fee_cents"] == 100
    assert chk.json()["gross_cents"] == 2100

    # Verify Stripe Tax & tax_id_collection were requested
    stripe_params = gateway_env["stripe_mock"].created_sessions[0]
    assert stripe_params["automatic_tax"]["enabled"] is True
    assert stripe_params["tax_id_collection"]["enabled"] is True
    assert [item["price_data"]["unit_amount"] for item in stripe_params["line_items"]] == [2000, 100]

    # 2. Invalid webhook signature rejected
    bad_wh = await client.post(
        "/v1/webhooks/stripe",
        headers={"Stripe-Signature": "t=123,v1=deadbeef"},
        content=b"{}",
    )
    assert bad_wh.status_code == 400
    assert bad_wh.json()["error"]["code"] == "invalid_webhook_signature"

    # 3. Same checkout.session.completed webhook sent 5 times -> credited exactly ONCE
    evt_payload = json.dumps(
        {
            "id": "evt_topup_1",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": session_id,
                    "payment_status": "paid",
                    "payment_intent": "pi_test_1",
                    "total_details": {"amount_tax": 378},
                    "customer_details": {"address": {"country": "IN"}, "tax_exempt": "none"},
                    "invoice": "in_test_1",
                }
            },
        }
    ).encode("utf-8")

    for idx in range(5):
        sig = _sign_stripe_payload(evt_payload, wh_secret)
        r = await client.post("/v1/webhooks/stripe", headers={"Stripe-Signature": sig}, content=evt_payload)
        assert r.status_code == 200
        if idx == 0:
            assert r.json()["status"] == "credited"
        else:
            assert r.json()["status"] == "duplicate"

    bal1 = (await client.get("/v1/balance", headers={"Authorization": f"Bearer {api_key}"})).json()
    assert bal1["available_nano"] == 20_000_000_000

    # 4. Partial refund ($12.40 of $24.78) proportionally debits credited principal.
    ref_payload = json.dumps(
        {
            "id": "evt_refund_1",
            "type": "charge.refunded",
            "data": {
                "object": {
                    "id": "ch_test_1",
                    "payment_intent": "pi_test_1",
                    "amount": 2478,
                    "amount_refunded": 1240,
                }
            },
        }
    ).encode("utf-8")
    r_ref = await client.post(
        "/v1/webhooks/stripe",
        headers={"Stripe-Signature": _sign_stripe_payload(ref_payload, wh_secret)},
        content=ref_payload,
    )
    assert r_ref.status_code == 200
    assert r_ref.json()["status"] == "partially_refunded"
    bal2 = (await client.get("/v1/balance", headers={"Authorization": f"Bearer {api_key}"})).json()
    refunded_nano = (20_000_000_000 * 1240) // 2478
    assert bal2["available_nano"] == 20_000_000_000 - refunded_nano

    # 5. Dispute created -> debits remaining balance & suspends account
    disp_create_payload = json.dumps(
        {
            "id": "evt_disp_1",
            "type": "charge.dispute.created",
            "data": {
                "object": {
                    "id": "dp_test_1",
                    "charge": "ch_test_1",
                    "payment_intent": "pi_test_1",
                    "amount": 2478,
                    "status": "needs_response",
                    "reason": "fraudulent",
                }
            },
        }
    ).encode("utf-8")
    r_dc = await client.post(
        "/v1/webhooks/stripe",
        headers={"Stripe-Signature": _sign_stripe_payload(disp_create_payload, wh_secret)},
        content=disp_create_payload,
    )
    assert r_dc.status_code == 200
    assert r_dc.json()["status"] == "dispute_debited"

    duplicate_dispute_payload = json.loads(disp_create_payload)
    duplicate_dispute_payload["id"] = "evt_disp_1_duplicate"
    duplicate_dispute = json.dumps(duplicate_dispute_payload).encode("utf-8")
    r_dc_duplicate = await client.post(
        "/v1/webhooks/stripe",
        headers={"Stripe-Signature": _sign_stripe_payload(duplicate_dispute, wh_secret)},
        content=duplicate_dispute,
    )
    assert r_dc_duplicate.status_code == 200
    assert r_dc_duplicate.json()["status"] == "already_processed"

    # Suspended user cannot call API
    blocked = await client.get("/v1/balance", headers={"Authorization": f"Bearer {api_key}"})
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "account_suspended"

    # 6. Dispute won -> reverses debit and reactivates user
    disp_won_payload = json.dumps(
        {
            "id": "evt_disp_won_1",
            "type": "charge.dispute.closed",
            "data": {
                "object": {
                    "id": "dp_test_1",
                    "charge": "ch_test_1",
                    "status": "won",
                }
            },
        }
    ).encode("utf-8")
    r_dw = await client.post(
        "/v1/webhooks/stripe",
        headers={"Stripe-Signature": _sign_stripe_payload(disp_won_payload, wh_secret)},
        content=disp_won_payload,
    )
    assert r_dw.status_code == 200
    assert r_dw.json()["status"] == "dispute_won_reversed"

    duplicate_close_payload = json.loads(disp_won_payload)
    duplicate_close_payload["id"] = "evt_disp_won_1_duplicate"
    duplicate_close = json.dumps(duplicate_close_payload).encode("utf-8")
    r_dw_duplicate = await client.post(
        "/v1/webhooks/stripe",
        headers={"Stripe-Signature": _sign_stripe_payload(duplicate_close, wh_secret)},
        content=duplicate_close,
    )
    assert r_dw_duplicate.status_code == 200
    assert r_dw_duplicate.json()["status"] == "already_processed"

    bal3 = (await client.get("/v1/balance", headers={"Authorization": f"Bearer {api_key}"})).json()
    assert bal3["available_nano"] == 20_000_000_000 - refunded_nano

    # 7. Anti-card-testing velocity limit blocks excessive checkout attempts
    for _ in range(4):
        ok_chk = await client.post(
            "/v1/billing/checkout",
            headers={"Authorization": f"Bearer {api_key}"},
            json={"amount_cents": 1000},
        )
        assert ok_chk.status_code == 200
    rate_limited_chk = await client.post(
        "/v1/billing/checkout",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"amount_cents": 1000},
    )
    assert rate_limited_chk.status_code == 429
    assert rate_limited_chk.json()["error"]["code"] == "checkout_rate_limited"


@pytest.mark.asyncio
async def test_topup_fee_rounding_and_webhook_retry_before_payment_record(gateway_env):
    client = gateway_env["client"]
    admin_tok = gateway_env["settings"].admin_bootstrap_token
    wh_secret = gateway_env["settings"].stripe_webhook_secret
    store = gateway_env["store"]

    _, api_key, _ = await _provision_user(client, admin_tok, "retry@example.com", credit_nano=0)
    checkout = await client.post(
        "/v1/billing/checkout",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"amount_cents": 501},
    )
    assert checkout.status_code == 200
    session_id = checkout.json()["checkout_session_id"]
    assert checkout.json()["credit_nano"] == 5_010_000_000
    assert checkout.json()["fee_cents"] == 26
    assert checkout.json()["gross_cents"] == 527

    event_id = "evt_payment_record_race"
    payload = json.dumps(
        {
            "id": event_id,
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": session_id,
                    "payment_status": "paid",
                    "payment_intent": "pi_race",
                }
            },
        }
    ).encode("utf-8")
    pending_payment = store.stripe_payments.pop(session_id)

    first = await client.post(
        "/v1/webhooks/stripe",
        headers={"Stripe-Signature": _sign_stripe_payload(payload, wh_secret)},
        content=payload,
    )
    assert first.status_code == 503
    assert first.json()["error"]["code"] == "webhook_processing_retry"
    assert event_id not in store.stripe_webhook_events

    store.stripe_payments[session_id] = pending_payment
    retry = await client.post(
        "/v1/webhooks/stripe",
        headers={"Stripe-Signature": _sign_stripe_payload(payload, wh_secret)},
        content=payload,
    )
    assert retry.status_code == 200
    assert retry.json()["status"] == "credited"
    balance = (await client.get("/v1/balance", headers={"Authorization": f"Bearer {api_key}"})).json()
    assert balance["available_nano"] == 5_010_000_000


@pytest.mark.asyncio
async def test_daily_reconciliation_matched_and_discrepancy(gateway_env):
    client = gateway_env["client"]
    admin_tok = gateway_env["settings"].admin_bootstrap_token

    _, api_key, _ = await _provision_user(client, admin_tok, "recon@example.com", credit_nano=100_000_000)
    resp = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"model": "openai/gpt-5.4-mini", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 50},
    )
    assert resp.status_code == 200
    # Mock ok: prompt=20*750=15,000, completion=10*4,500=45,000 -> 60,000 nano_usd.
    today_str = datetime.now(timezone.utc).date().isoformat()

    # Exact match within tolerance
    r_ok = await client.post(
        "/v1/admin/reconciliation/run",
        headers={"X-Admin-Token": admin_tok},
        json={"report_date": today_str, "provider_invoices_nano": {"openai": 60_000}},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()[0]["status"] == "matched"
    assert r_ok.json()[0]["delta_nano"] == 0

    # Discrepancy ($0.05 off > $0.01 tolerance)
    r_bad = await client.post(
        "/v1/admin/reconciliation/run",
        headers={"X-Admin-Token": admin_tok},
        json={"report_date": today_str, "provider_invoices_nano": {"openai": 50_060_000}},
    )
    assert r_bad.status_code == 200
    assert r_bad.json()[0]["status"] == "discrepancy"
    assert r_bad.json()[0]["delta_nano"] == 50_000_000


@pytest.mark.asyncio
async def test_reconciliation_uses_long_context_pricing(gateway_env):
    store = gateway_env["store"]
    request_id = uuid4()
    store.request_logs[request_id] = {
        "request_id": request_id,
        "provider_name": "openai",
        "public_model_id": "openai/gpt-5.4",
        "created_at": datetime.now(timezone.utc),
        "prompt_tokens": 300_000,
        "cached_tokens": 200_000,
        "cache_write_tokens": 0,
        "completion_tokens": 1_000,
        "cost_nano": 622_500_000,
    }

    costs = await store.get_daily_provider_costs(datetime.now(timezone.utc).date())
    assert costs[0]["gateway_base_cost_nano"] == 622_500_000
