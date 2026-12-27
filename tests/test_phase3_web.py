"""Phase 3 Web & Auth tests: signup/verify/login/password-reset, dashboard endpoints, retention, GDPR export/delete."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from app.config import Settings

@pytest.mark.asyncio
async def test_signup_verify_login_password_reset_and_gdpr(gateway_env):
    client = gateway_env["client"]
    store = gateway_env["store"]
    emails = gateway_env["email_sender"].sent
    settings = gateway_env["settings"]
    settings.auth_login_attempts_per_hour_email = 3
    settings.password_reset_attempts_per_hour_email = 1

    # 1. Disposable email blocked
    bad_signup = await client.post(
        "/v1/auth/signup",
        json={"email": "farmer@mailinator.com", "password": "strong-password-123"},
    )
    assert bad_signup.status_code == 400
    assert bad_signup.json()["error"]["code"] == "disposable_email_blocked"

    # 2. Valid signup -> verification email recorded
    s_resp = await client.post(
        "/v1/auth/signup",
        json={"email": "Alice@Example.com", "password": "strong-password-123", "country_code": "IN"},
    )
    assert s_resp.status_code == 200
    assert s_resp.json()["verification_required"] is True
    assert store.workspaces == {}
    assert len(emails) == 1
    m = re.search(r"verify_token=([A-Za-z0-9_-]+)", emails[-1]["body"])
    assert m is not None
    verify_token = m.group(1)

    # 3. Login blocked until verified
    unverified_login = await client.post(
        "/v1/auth/login",
        json={"email": "alice@example.com", "password": "strong-password-123"},
    )
    assert unverified_login.status_code == 403
    assert unverified_login.json()["error"]["code"] == "email_not_verified"
    assert store.workspaces == {}

    # 4. Verify email -> login succeeds
    v_resp = await client.post("/v1/auth/verify-email", json={"token": verify_token})
    assert v_resp.status_code == 200
    l_resp = await client.post(
        "/v1/auth/login",
        json={"email": "alice@example.com", "password": "strong-password-123"},
    )
    assert l_resp.status_code == 200
    assert len(store.workspaces) == 1
    assert "session_token" not in l_resp.json()
    assert "httponly" in l_resp.headers["set-cookie"].lower()
    sess_headers = {}

    # 5. Dashboard key create & overview
    dk = await client.post(
        "/v1/dashboard/keys",
        headers=sess_headers,
        json={"name": "web-key", "spend_limit_nano": 5_000_000_000},
    )
    assert dk.status_code == 200
    assert dk.json()["api_key"].startswith("sk-gw-")

    ov = await client.get("/v1/dashboard/overview", headers=sess_headers)
    assert ov.status_code == 200
    assert len(ov.json()["keys"]) == 1
    assert ov.json()["balance"]["available_nano"] == 0

    # 6. Dashboard Stripe checkout
    chk = await client.post("/v1/dashboard/checkout", headers=sess_headers, json={"amount_cents": 2500})
    assert chk.status_code == 200
    assert chk.json()["credit_nano"] == 25_000_000_000

    # 7. Forgot password -> reset password -> old session revoked, new password works
    fp = await client.post("/v1/auth/forgot-password", json={"email": "alice@example.com"})
    assert fp.status_code == 200
    m2 = re.search(r"reset_token=([A-Za-z0-9_-]+)", emails[-1]["body"])
    assert m2 is not None
    reset_token = m2.group(1)
    fp_limited = await client.post("/v1/auth/forgot-password", json={"email": "alice@example.com"})
    assert fp_limited.status_code == 429
    assert fp_limited.json()["error"]["code"] == "password_reset_rate_limited"

    rp = await client.post(
        "/v1/auth/reset-password",
        json={"token": reset_token, "new_password": "new-strong-password-456"},
    )
    assert rp.status_code == 200

    # Old session must be revoked
    old_me = await client.get("/v1/auth/me", headers=sess_headers)
    assert old_me.status_code == 401

    new_login = await client.post(
        "/v1/auth/login",
        json={"email": "alice@example.com", "password": "new-strong-password-456"},
    )
    assert new_login.status_code == 200
    assert "session_token" not in new_login.json()
    new_headers = {}
    login_limited = await client.post(
        "/v1/auth/login",
        json={"email": "alice@example.com", "password": "new-strong-password-456"},
    )
    assert login_limited.status_code == 429
    assert login_limited.json()["error"]["code"] == "login_rate_limited"

    # 8. Retention settings + GDPR export + GDPR delete
    upd = await client.patch(
        "/v1/account/settings",
        headers=new_headers,
        json={"data_retention_days": 30, "default_routing_policy": "cheapest"},
    )
    assert upd.status_code == 200
    assert upd.json()["data_retention_days"] == 30
    assert upd.json()["default_routing_policy"] == "cheapest"

    exp = await client.get("/v1/account/gdpr-export", headers=new_headers)
    assert exp.status_code == 200
    assert exp.json()["profile"]["email"] == "alice@example.com"
    assert "password_hash" not in exp.json()["profile"]

    dele = await client.delete("/v1/account", headers=new_headers)
    assert dele.status_code == 200
    after_del = await client.get("/v1/auth/me", headers=new_headers)
    assert after_del.status_code == 401


@pytest.mark.asyncio
async def test_user_request_log_retention(gateway_env):
    store = gateway_env["store"]
    user = await store.create_user("retention@example.com", "strong-password-123", verified=True)
    user_id = user["user_id"]
    store.users[user_id]["data_retention_days"] = 30
    now = datetime.now(timezone.utc)
    expired_id = uuid4()
    retained_id = uuid4()
    store.request_logs[expired_id] = {
        "user_id": user_id,
        "created_at": now - timedelta(days=31),
    }
    store.request_logs[retained_id] = {
        "user_id": user_id,
        "created_at": now - timedelta(days=29),
    }

    assert await store.purge_expired_request_logs() == 1
    assert expired_id not in store.request_logs
    assert retained_id in store.request_logs


def test_production_settings_require_secure_cookie_and_email():
    with pytest.raises(ValueError, match="COOKIE_SECURE"):
        Settings(
            app_env="production",
            cookie_secure=False,
            smtp_host="smtp.example.com",
            public_web_url="https://gateway.example.com",
        )
    with pytest.raises(ValueError, match="SMTP_HOST"):
        Settings(
            app_env="production",
            cookie_secure=True,
            smtp_host="",
            public_web_url="https://gateway.example.com",
        )


def test_production_settings_require_explicit_non_placeholder_admin_token():
    common = {
        "app_env": "production",
        "cookie_secure": True,
        "smtp_host": "smtp.example.com",
        "public_web_url": "https://gateway.example.com",
    }
    with pytest.raises(ValueError, match="ADMIN_BOOTSTRAP_TOKEN"):
        Settings(**common)
    with pytest.raises(ValueError, match="ADMIN_BOOTSTRAP_TOKEN"):
        Settings(**common, admin_bootstrap_token="dev-admin-token-change-me")
    with pytest.raises(ValueError, match="ADMIN_BOOTSTRAP_TOKEN"):
        Settings(**common, admin_bootstrap_token="short")

    Settings(**common, admin_bootstrap_token="a" * 48)


@pytest.mark.asyncio
async def test_security_headers_origin_protection_and_request_ids(gateway_env):
    client = gateway_env["client"]
    settings = gateway_env["settings"]
    allowed_origin = settings.public_web_url.rstrip("/")

    catalog = await client.get(
        "/v1/catalog",
        headers={"X-Request-ID": "security-regression-request"},
    )
    assert catalog.status_code == 200
    assert catalog.headers["X-Request-ID"] == "security-regression-request"
    assert catalog.headers["X-Content-Type-Options"] == "nosniff"
    assert catalog.headers["X-Frame-Options"] == "DENY"
    assert catalog.headers["Cache-Control"] == "no-store"
    assert "frame-ancestors 'none'" in catalog.headers["Content-Security-Policy"]

    cross_origin = await client.post(
        "/v1/auth/signup",
        headers={"Origin": "https://evil.example"},
        json={"email": "security-origin@example.com", "password": "strong-password-123"},
    )
    assert cross_origin.status_code == 403
    assert cross_origin.json()["error"]["code"] == "invalid_origin"

    same_origin = await client.post(
        "/v1/auth/signup",
        headers={"Origin": allowed_origin},
        json={"email": "security-origin@example.com", "password": "strong-password-123"},
    )
    assert same_origin.status_code == 200
