"""Test fixtures supporting both real Postgres/Redis (when env vars set) and faithful in-memory/FakeRedis doubles."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4

import fakeredis.aioredis
import httpx
import pytest
import pytest_asyncio

GATEWAY_DIR = Path(__file__).resolve().parents[1] / "gateway"
if str(GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(GATEWAY_DIR))

from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.schemas.openai import GatewayError  # noqa: E402
from app.security import (  # noqa: E402
    constant_time_compare,
    extract_key_prefix,
    generate_api_key,
    generate_opaque_token,
    hash_api_key,
    hash_opaque_token,
    hash_password,
    verify_password,
)
from app.services.email_service import RecordingEmailSender  # noqa: E402
from app.services.ledger import AuthContext, ManagementKeyContext, SessionUser, WorkspaceContext  # noqa: E402
from app.services.pricing import ModelPrice, nano_to_usd_str  # noqa: E402


class InMemoryLedgerStore:
    """Faithful in-memory double of PostgresLedgerStore for fast unit/integration tests without Docker."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self.users: Dict[UUID, Dict[str, Any]] = {}
        self.workspaces: Dict[UUID, Dict[str, Any]] = {}
        self.workspace_members: Dict[tuple[UUID, UUID], Dict[str, Any]] = {}
        self.workspace_byok_keys: Dict[tuple[UUID, str], Dict[str, Any]] = {}
        self.workspace_files: Dict[UUID, Dict[str, Any]] = {}
        self.workspace_classifier_rules: Dict[tuple[UUID, str], Dict[str, Any]] = {}
        self.workspace_tool_flags: Dict[tuple[UUID, str], Dict[str, Any]] = {}
        self.monthly_usage_counters: Dict[tuple[str, UUID, date], Dict[str, int]] = {}
        self.balances: Dict[UUID, Dict[str, Any]] = {}
        self.api_keys: Dict[UUID, Dict[str, Any]] = {}
        self.management_keys: Dict[UUID, Dict[str, Any]] = {}
        self.batches: Dict[UUID, Dict[str, Any]] = {}
        self.files: Dict[UUID, Dict[str, Any]] = {}
        self.ledger_entries: List[Dict[str, Any]] = []
        self.idempotency_keys: set[str] = set()
        self.usage_holds: Dict[UUID, Dict[str, Any]] = {}
        self.request_logs: Dict[UUID, Dict[str, Any]] = {}
        self.stripe_payments: Dict[str, Dict[str, Any]] = {}
        self.stripe_webhook_events: set[str] = set()
        self.stripe_disputes: Dict[str, Dict[str, Any]] = {}
        self.reconciliation_reports: Dict[tuple[str, date], Dict[str, Any]] = {}
        self.catalog_discoveries: Dict[tuple[str, str, str], Dict[str, Any]] = {}
        self.email_tokens: Dict[bytes, Dict[str, Any]] = {}
        self.user_sessions: Dict[bytes, Dict[str, Any]] = {}
        self.presets: Dict[tuple[UUID, str], Dict[str, Any]] = {}
        self.usage_webhooks: Dict[UUID, Dict[str, Any]] = {}
        self.usage_webhook_fires: List[Dict[str, Any]] = {}
        self.workspace_alert_rules: Dict[UUID, Dict[str, Any]] = {}
        self.workspace_alert_events: Dict[UUID, Dict[str, Any]] = {}

        pv_id = UUID("11111111-1111-1111-1111-111111111111")
        self.models: List[ModelPrice] = [
            ModelPrice(
                price_version_id=pv_id,
                version_tag="v2026-12-17-openai",
                created=1797465600,
                public_model_id="openai/gpt-5.4-mini",
                display_name="GPT-5.4 mini",
                provider_name="openai",
                upstream_model_id="gpt-5.4-mini-2026-03-17",
                litellm_model_id="openai-gpt-5.4-mini",
                context_window=400000,
                max_input_tokens=272000,
                max_output_tokens=128000,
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
            ),
            ModelPrice(
                price_version_id=pv_id,
                version_tag="v2026-12-17-openai",
                created=1797465600,
                public_model_id="openai/gpt-5.4",
                display_name="GPT-5.4",
                provider_name="openai",
                upstream_model_id="gpt-5.4-2026-03-05",
                litellm_model_id="openai-gpt-5.4",
                context_window=1050000,
                max_input_tokens=922000,
                max_output_tokens=128000,
                long_context_threshold=272000,
                input_nano_per_tok=2500,
                output_nano_per_tok=15000,
                cached_read_nano_per_tok=250,
                cache_write_5m_nano_per_tok=0,
                cache_write_1h_nano_per_tok=0,
                long_input_nano_per_tok=5000,
                long_output_nano_per_tok=22500,
                long_cached_read_nano_per_tok=500,
                markup_bps=0,
                supports_tools=True,
                supports_json_mode=True,
                supports_caching=True,
            ),
        ]

    async def create_user(
        self,
        email: str,
        password: str,
        initial_credit_nano: int = 0,
        country_code: Optional[str] = None,
        verified: bool = True,
    ) -> Dict[str, Any]:
        async with self._lock:
            for u in self.users.values():
                if u["email"].lower() == email.lower():
                    raise GatewayError(409, "A user with this email already exists", param="email", code="duplicate_email")
            uid = uuid4()
            workspace_id = uuid4() if verified else None
            self.users[uid] = {
                "id": uid,
                "default_workspace_id": workspace_id,
                "email": email,
                "email_verified_at": datetime.now(timezone.utc) if verified else None,
                "password_hash": hash_password(password),
                "google_sub": None,
                "role": "user",
                "status": "active",
                "trust_tier": "new",
                "default_routing_policy": "reliable",
                "data_retention_days": 90,
                "log_prompts": False,
                "store_content": False,
                "default_model": None,
                "fallback_models": [],
                "monthly_budget_nano": None,
                "budget_alert_sent_month": None,
                "allowed_models": [],
                "webhook_url": None,
                "webhook_secret": None,
                "country_code": country_code,
                "created_at": datetime.now(timezone.utc),
            }
            if workspace_id is not None:
                self.workspaces[workspace_id] = {
                    "workspace_id": workspace_id,
                    "name": "Default Workspace",
                    "created_by": uid,
                    "default_model": None,
                    "fallback_models": [],
                    "allowed_models": [],
                    "monthly_budget_nano": None,
                    "store_content": False,
                    "data_retention_days": 90,
                    "routing_sort": "balanced",
                    "default_service_tier": None,
                    "allowed_service_tiers": [],
                    "byok_only": False,
                }
                self.workspace_members[(workspace_id, uid)] = {"role": "owner", "created_at": datetime.now(timezone.utc)}
            self.balances[uid] = {
                "available_nano": initial_credit_nano,
                "held_nano": 0,
                "deficit_nano": 0,
                "currency": "USD",
            }
            if initial_credit_nano > 0:
                idem = f"init-credit:{uid}"
                self.idempotency_keys.add(idem)
                self.ledger_entries.append(
                    {
                        "id": uuid4(),
                        "user_id": uid,
                        "entry_type": "TOPUP",
                        "amount_nano": initial_credit_nano,
                        "balance_after_nano": initial_credit_nano,
                        "idempotency_key": idem,
                    }
                )
            return {
                "user_id": uid,
                "email": email,
                "available_nano": initial_credit_nano,
                "default_workspace_id": workspace_id,
            }

    async def ensure_default_workspace(self, user_id: UUID) -> UUID:
        async with self._lock:
            user = self.users.get(user_id)
            if not user or user["status"] != "active":
                raise GatewayError(403, "Account is suspended or unavailable", code="account_inactive")
            workspace_id = user.get("default_workspace_id")
            if workspace_id is None:
                workspace_id = uuid4()
                user["default_workspace_id"] = workspace_id
                self.workspaces[workspace_id] = {
                    "workspace_id": workspace_id,
                    "name": "Default Workspace",
                    "created_by": user_id,
                    "default_model": None,
                    "fallback_models": [],
                    "allowed_models": [],
                    "monthly_budget_nano": None,
                    "store_content": False,
                    "data_retention_days": 90,
                    "routing_sort": "balanced",
                    "default_service_tier": None,
                    "allowed_service_tiers": [],
                    "byok_only": False,
                }
                self.workspace_members[(workspace_id, user_id)] = {
                    "role": "owner",
                    "created_at": datetime.now(timezone.utc),
                }
            return workspace_id

    async def get_or_create_google_user(self, email: str, google_sub: str) -> UUID:
        normalized_email = email.strip().lower()
        async with self._lock:
            for user in self.users.values():
                if user.get("google_sub") == google_sub:
                    if user["status"] != "active":
                        raise GatewayError(403, "Account is suspended or deleted", code="account_inactive")
                    return user["id"]
                if user["email"].lower() == normalized_email:
                    if user.get("google_sub") not in (None, google_sub):
                        raise GatewayError(409, "This email is linked to another Google account", code="oauth_identity_conflict")
                    if user["status"] != "active":
                        raise GatewayError(403, "Account is suspended or deleted", code="account_inactive")
                    user["google_sub"] = google_sub
                    user["email_verified_at"] = user["email_verified_at"] or datetime.now(timezone.utc)
                    return user["id"]
        created = await self.create_user(normalized_email, uuid4().hex * 2, verified=True)
        async with self._lock:
            self.users[created["user_id"]]["google_sub"] = google_sub
        return created["user_id"]

    async def create_api_key(
        self,
        user_id: UUID,
        name: str,
        pepper: str,
        spend_limit_nano: Optional[int],
        rpm_limit: int,
        tpm_limit: int,
        max_concurrent: int,
        credit_limit_nano: Optional[int] = None,
        expires_at: Optional[datetime] = None,
        allowed_models: Optional[List[str]] = None,
        workspace_id: Optional[UUID] = None,
    ) -> Dict[str, Any]:
        async with self._lock:
            user = self.users.get(user_id)
            if not user or user["status"] != "active":
                raise GatewayError(404, "Active user not found", param="user_id", code="user_not_found")
            workspace_id = workspace_id or user["default_workspace_id"]
            if (workspace_id, user_id) not in self.workspace_members:
                raise GatewayError(403, "User is not a member of this workspace", code="workspace_access_denied")
            raw_key, prefix, key_hash = generate_api_key(pepper)
            kid = uuid4()
            self.api_keys[kid] = {
                "key_id": kid,
                "user_id": user_id,
                "workspace_id": workspace_id,
                "name": name,
                "key_prefix": prefix,
                "key_hash": key_hash,
                "spend_limit_nano": spend_limit_nano,
                "credit_limit_nano": credit_limit_nano,
                "spent_nano": 0,
                "rpm_limit": rpm_limit,
                "tpm_limit": tpm_limit,
                "max_concurrent": max_concurrent,
                "expires_at": expires_at,
                "allowed_models": list(allowed_models or []),
                "revoked_at": None,
                "last_used_at": None,
                "created_at": datetime.now(timezone.utc),
            }
            return {
                "key_id": kid,
                "user_id": user_id,
                "name": name,
                "key_prefix": prefix,
                "api_key": raw_key,
                "spend_limit_nano": spend_limit_nano,
                "credit_limit_nano": credit_limit_nano,
                "rpm_limit": rpm_limit,
                "tpm_limit": tpm_limit,
                "max_concurrent": max_concurrent,
            }

    async def list_api_keys(self, user_id: UUID, workspace_id: Optional[UUID] = None) -> List[Dict[str, Any]]:
        return [
            {k: v for k, v in row.items() if k != "key_hash" and k != "user_id"}
            for row in self.api_keys.values()
            if (row["workspace_id"] == workspace_id if workspace_id is not None else row["user_id"] == user_id)
        ]

    async def revoke_api_key(self, user_id: UUID, key_id: UUID, workspace_id: Optional[UUID] = None) -> bool:
        async with self._lock:
            row = self.api_keys.get(key_id)
            owns_scope = row and (
                row["workspace_id"] == workspace_id if workspace_id is not None else row["user_id"] == user_id
            )
            if not row or not owns_scope or row["revoked_at"] is not None:
                return False
            row["revoked_at"] = datetime.now(timezone.utc)
            return True
    async def get_api_key_by_id(self, key_id: UUID) -> Optional[Dict[str, Any]]:
        async with self._lock:
            row = self.api_keys.get(key_id)
            return dict(row) if row else None

    async def update_api_key(
        self,
        key_id: UUID,
        user_id: UUID,
        spend_limit_nano: Optional[int] = None,
        credit_limit_nano: Optional[int] = None,
        allowed_models: Optional[List[str]] = None,
        expires_at: Optional[datetime] = None,
        revoked: bool = False,
    ) -> bool:
        async with self._lock:
            row = self.api_keys.get(key_id)
            if not row or row["user_id"] != user_id:
                return False
            if spend_limit_nano is not None:
                row["spend_limit_nano"] = spend_limit_nano
            if credit_limit_nano is not None:
                row["credit_limit_nano"] = credit_limit_nano
            if allowed_models is not None:
                row["allowed_models"] = list(allowed_models)
            if expires_at is not None:
                row["expires_at"] = expires_at
            if revoked:
                row["revoked_at"] = datetime.now(timezone.utc)
            return True

    async def create_management_key(
        self,
        user_id: UUID,
        name: str,
        pepper: str,
        rate_limit_daily: int = 10000,
        expires_at: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        async with self._lock:
            user = self.users.get(user_id)
            if not user or user["status"] != "active":
                raise GatewayError(404, "Active user not found", param="user_id", code="user_not_found")
            raw_key, prefix, key_hash = generate_api_key(pepper)
            kid = uuid4()
            self.management_keys[kid] = {
                "key_id": kid,
                "user_id": user_id,
                "name": name,
                "key_prefix": prefix,
                "key_hash": key_hash,
                "rate_limit_daily": rate_limit_daily,
                "expires_at": expires_at,
                "revoked_at": None,
                "last_used_at": None,
                "created_at": datetime.now(timezone.utc),
            }
        return {
            "key_id": kid,
            "user_id": user_id,
            "name": name,
            "key_prefix": prefix,
            "management_key": raw_key,
            "rate_limit_daily": rate_limit_daily,
            "expires_at": expires_at,
        }

    async def authenticate_management_key(self, raw_key: str, pepper: str) -> ManagementKeyContext:
        if not raw_key.startswith("sk-gw-") or len(raw_key) < 20:
            raise GatewayError(401, "Invalid API key format", error_type="authentication_error", code="invalid_api_key")
        prefix = extract_key_prefix(raw_key)
        cand = hash_api_key(raw_key, pepper)
        now = datetime.now(timezone.utc)
        matched = None
        for row in self.management_keys.values():
            if row["key_prefix"] == prefix and constant_time_compare(cand, row["key_hash"]):
                matched = row
                break
        if matched is None:
            raise GatewayError(401, "Incorrect API key provided", error_type="authentication_error", code="invalid_api_key")
        if matched["revoked_at"] is not None:
            raise GatewayError(401, "This management key has been revoked", error_type="authentication_error", code="api_key_revoked")
        if matched["expires_at"] is not None and matched["expires_at"] <= now:
            raise GatewayError(401, "This management key has expired", error_type="authentication_error", code="api_key_expired")
        matched["last_used_at"] = now
        return ManagementKeyContext(
            key_id=matched["key_id"],
            user_id=matched["user_id"],
            name=matched["name"],
            key_prefix=matched["key_prefix"],
            rate_limit_daily=int(matched["rate_limit_daily"]),
        )

    async def list_management_keys(self, user_id: Optional[UUID] = None) -> List[Dict[str, Any]]:
        async with self._lock:
            result = []
            for row in self.management_keys.values():
                if user_id is not None and row["user_id"] != user_id:
                    continue
                result.append({k: v for k, v in row.items() if k != "key_hash"})
            return result

    async def revoke_management_key(self, key_id: UUID, user_id: Optional[UUID] = None) -> bool:
        async with self._lock:
            row = self.management_keys.get(key_id)
            if not row or row["revoked_at"] is not None:
                return False
            if user_id is not None and row["user_id"] != user_id:
                return False
            row["revoked_at"] = datetime.now(timezone.utc)
            return True

    async def increment_key_spent(self, key_id: UUID, cost: int) -> int:
        async with self._lock:
            row = self.api_keys.get(key_id)
            if not row:
                return 0
            row["spent_nano"] = int(row.get("spent_nano", 0)) + cost
            return row["spent_nano"]

    async def create_batch(
        self,
        user_id: UUID,
        endpoint: str,
        input_file_id: UUID,
        completion_window: str,
        metadata: Optional[Dict[str, Any]],
        status: str = "validating",
        request_counts: Optional[Dict[str, int]] = None,
        errors: Optional[Dict[str, Any]] = None,
        output_file_id: Optional[UUID] = None,
    ) -> Dict[str, Any]:
        async with self._lock:
            batch_id = uuid4()
            now = datetime.now(timezone.utc)
            row = {
                "id": batch_id,
                "user_id": user_id,
                "endpoint": endpoint,
                "input_file_id": input_file_id,
                "completion_window": completion_window,
                "status": status,
                "created_at": now,
                "completed_at": None,
                "request_counts": request_counts or {"completed": 0, "failed": 0, "total": 0},
                "output_file_id": output_file_id,
                "errors": errors,
                "metadata": metadata or {},
            }
            self.batches[batch_id] = row
            return {k: v for k, v in row.items() if k != "user_id"}

    async def get_batch(self, batch_id: UUID) -> Optional[Dict[str, Any]]:
        async with self._lock:
            row = self.batches.get(batch_id)
            return dict(row) if row else None

    async def list_batches(
        self, user_id: UUID, limit: int = 50, offset: int = 0
    ) -> List[Dict[str, Any]]:
        async with self._lock:
            rows = [r for r in self.batches.values() if r["user_id"] == user_id]
            rows.sort(key=lambda r: r["created_at"], reverse=True)
            return [dict(r) for r in rows[offset:offset + limit]]

    async def cancel_batch(self, batch_id: UUID, user_id: UUID) -> bool:
        async with self._lock:
            row = self.batches.get(batch_id)
            if not row or row["user_id"] != user_id or row["status"] not in ("validating", "in_progress"):
                return False
            row["status"] = "cancelled"
            return True

    async def set_batch_output_file(self, batch_id: UUID, output_file_id: UUID) -> None:
        async with self._lock:
            row = self.batches[batch_id]
            row["output_file_id"] = output_file_id

    async def update_batch_completion(
        self,
        batch_id: UUID,
        status: str,
        completed_at: datetime,
        request_counts: Dict[str, int],
    ) -> None:
        async with self._lock:
            row = self.batches[batch_id]
            row["status"] = status
            row["completed_at"] = completed_at
            row["request_counts"] = request_counts

    async def create_file(
        self,
        user_id: UUID,
        filename: str,
        purpose: str,
        content: bytes,
    ) -> Dict[str, Any]:
        async with self._lock:
            file_id = uuid4()
            now = datetime.now(timezone.utc)
            row = {
                "id": file_id,
                "user_id": user_id,
                "filename": filename,
                "purpose": purpose,
                "content": content,
                "bytes": len(content),
                "created_at": now,
            }
            self.files[file_id] = row
            return {k: v for k, v in row.items() if k not in ("user_id", "content")}

    async def get_file(self, file_id: UUID) -> Optional[Dict[str, Any]]:
        async with self._lock:
            return dict(self.files[file_id]) if file_id in self.files else None

    async def delete_file(self, file_id: UUID, user_id: UUID) -> bool:
        async with self._lock:
            row = self.files.get(file_id)
            if not row or row["user_id"] != user_id:
                return False
            del self.files[file_id]
            return True

    async def authenticate_api_key(self, raw_key: str, pepper: str) -> AuthContext:
        if not raw_key.startswith("sk-gw-") or len(raw_key) < 20:
            raise GatewayError(401, "Invalid API key format", error_type="authentication_error", code="invalid_api_key")
        prefix = extract_key_prefix(raw_key)
        cand = hash_api_key(raw_key, pepper)
        now = datetime.now(timezone.utc)

        matched = None
        for row in self.api_keys.values():
            if row["key_prefix"] == prefix and constant_time_compare(cand, row["key_hash"]):
                matched = row
                break
        if matched is None:
            raise GatewayError(401, "Incorrect API key provided", error_type="authentication_error", code="invalid_api_key")
        if matched["revoked_at"] is not None:
            raise GatewayError(401, "This API key has been revoked", error_type="authentication_error", code="api_key_revoked")
        if matched["expires_at"] is not None and matched["expires_at"] <= now:
            raise GatewayError(401, "This API key has expired", error_type="authentication_error", code="api_key_expired")
        user = self.users[matched["user_id"]]
        if user["status"] != "active":
            raise GatewayError(403, "Account is suspended or inactive", error_type="permission_error", code="account_suspended")
        matched["last_used_at"] = now
        return AuthContext(
            user_id=user["id"],
            email=user["email"],
            user_status=user["status"],
            key_id=matched["key_id"],
            key_prefix=matched["key_prefix"],
            key_name=matched["name"],
            spend_limit_nano=matched["spend_limit_nano"],
            credit_limit_nano=matched["credit_limit_nano"],
            spent_nano=matched["spent_nano"],
            rpm_limit=matched["rpm_limit"],
            tpm_limit=matched["tpm_limit"],
            max_concurrent=matched["max_concurrent"],
            expires_at=matched["expires_at"],
            allowed_models=matched.get("allowed_models", []),
            workspace_id=matched["workspace_id"],
        )

    async def list_active_models(self) -> List[ModelPrice]:
        return list(self.models)

    async def record_model_discoveries(self, models: List[Dict[str, Any]]) -> Dict[str, int]:
        now = datetime.now(timezone.utc)
        for model in models:
            key = (
                model["provider_name"],
                model["litellm_model_id"],
                model["api_surface"],
            )
            previous = self.catalog_discoveries.get(key, {})
            self.catalog_discoveries[key] = {
                **model,
                "review_status": previous.get("review_status", "discovered"),
                "review_notes": previous.get("review_notes"),
                "first_seen_at": previous.get("first_seen_at", now),
                "last_seen_at": now,
                "reviewed_at": previous.get("reviewed_at"),
            }
        return {"recorded": len(models), "activated": 0}

    async def get_model_routing_performance(self, days: int = 14) -> List[Dict[str, Any]]:
        window_days = max(1, min(int(days), 90))
        cutoff = datetime.now(timezone.utc) - timedelta(days=window_days)
        observations: Dict[tuple[str, str], Dict[str, int]] = {}
        for log in self.request_logs.values():
            created_at = log.get("created_at")
            if created_at is not None and created_at.tzinfo is not None:
                if created_at < cutoff:
                    continue
            provider_name = log.get("provider_name")
            public_model_id = log.get("public_model_id")
            if not provider_name or not public_model_id:
                continue
            key = (str(provider_name), str(public_model_id))
            row = observations.setdefault(
                key,
                {
                    "request_count": 0,
                    "success_count": 0,
                    "error_429_count": 0,
                    "error_5xx_count": 0,
                    "total_latency_ms": 0,
                    "total_ttft_ms": 0,
                    "ttft_sample_count": 0,
                    "total_output_tokens": 0,
                },
            )
            row["request_count"] += 1
            status_code = int(log.get("status_code") or 0)
            if 200 <= status_code <= 299:
                row["success_count"] += 1
            if status_code == 429:
                row["error_429_count"] += 1
            if status_code >= 500:
                row["error_5xx_count"] += 1
            row["total_latency_ms"] += max(0, int(log.get("latency_ms") or 0))
            ttft_ms = log.get("ttft_ms")
            if ttft_ms is not None:
                row["total_ttft_ms"] += max(0, int(ttft_ms))
                row["ttft_sample_count"] += 1
            row["total_output_tokens"] += max(0, int(log.get("completion_tokens") or 0))
        return [
            {"provider_name": key[0], "public_model_id": key[1], **row}
            for key, row in observations.items()
        ]

    async def evaluate_workspace_alert_rules(self, now: datetime) -> List[Dict[str, Any]]:
        new_events: List[Dict[str, Any]] = []
        bucket = int(now.timestamp()) // 900
        for rule in self.workspace_alert_rules.values():
            if not rule["enabled"]:
                continue
            workspace_id = rule["workspace_id"]
            since = now - timedelta(minutes=int(rule["window_minutes"]))
            rows = [
                row for row in self.request_logs.values()
                if row.get("workspace_id") == workspace_id
                and row.get("created_at") is not None
                and row["created_at"] >= since
                and row["created_at"] <= now
            ]
            requests = len(rows)
            success_count = sum(200 <= int(row.get("status_code") or 0) < 400 for row in rows)
            error_count = sum(int(row.get("status_code") or 0) >= 400 for row in rows)
            latencies = [max(0, int(row.get("latency_ms") or 0)) for row in rows]
            latencies.sort()
            latency_p95 = latencies[int(round(0.95 * (len(latencies) - 1)))] if latencies else 0
            cost_nano = sum(int(row.get("cost_nano") or 0) for row in rows)
            values = {
                "success_rate_bps": (success_count * 10000 // requests) if requests else 10000,
                "error_count": error_count,
                "latency_p95_ms": latency_p95,
                "throughput_per_minute": round(requests / int(rule["window_minutes"]), 3),
                "cost_nano": cost_nano,
            }
            observed = int(values[rule["metric"]])
            threshold = int(rule["threshold"])
            comparator = rule["comparator"]
            triggered = (
                observed < threshold if comparator == "lt"
                else observed > threshold if comparator == "gt"
                else observed >= threshold
            )
            if not triggered:
                continue
            dedupe_key = str(bucket)
            if any(
                event["rule_id"] == rule["id"] and event["dedupe_key"] == dedupe_key
                for event in self.workspace_alert_events.values()
            ):
                continue
            workspace = self.workspaces.get(workspace_id)
            owner_id = workspace["created_by"] if workspace else None
            owner = self.users.get(owner_id) if owner_id else None
            event_id = uuid4()
            event = {
                "id": event_id,
                "workspace_id": workspace_id,
                "rule_id": rule["id"],
                "dedupe_key": dedupe_key,
                "metric": rule["metric"],
                "comparator": comparator,
                "threshold": threshold,
                "observed_value": observed,
                "to_email": owner["email"] if owner else None,
                "fired_at": now,
                "delivered_at": None,
            }
            self.workspace_alert_events[event_id] = event
            new_events.append(dict(event))
        return new_events

    async def mark_workspace_alert_delivered(self, event_id: UUID, now: datetime) -> bool:
        event = self.workspace_alert_events.get(event_id)
        if not event or event["delivered_at"] is not None:
            return False
        event["delivered_at"] = now
        return True

    async def list_workspace_alert_rules(self, workspace_id: UUID) -> List[Dict[str, Any]]:
        return [
            dict(row)
            for row in self.workspace_alert_rules.values()
            if row["workspace_id"] == workspace_id
        ]

    async def create_workspace_alert_rule(self, workspace_id: UUID, values: Dict[str, Any]) -> Dict[str, Any]:
        for row in self.workspace_alert_rules.values():
            if row["workspace_id"] == workspace_id and row["name"].lower() == values["name"].strip().lower():
                raise GatewayError(409, "An alert rule with this name already exists", code="alert_rule_duplicate")
        now = datetime.now(timezone.utc)
        rule_id = uuid4()
        row = {
            "id": rule_id,
            "workspace_id": workspace_id,
            **values,
            "name": values["name"].strip(),
            "created_at": now,
            "updated_at": now,
        }
        self.workspace_alert_rules[rule_id] = row
        return dict(row)

    async def update_workspace_alert_rule(
        self,
        workspace_id: UUID,
        rule_id: UUID,
        values: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        row = self.workspace_alert_rules.get(rule_id)
        if not row or row["workspace_id"] != workspace_id:
            return None
        for other_id, other in self.workspace_alert_rules.items():
            if other_id != rule_id and other["workspace_id"] == workspace_id and other["name"].lower() == values["name"].strip().lower():
                raise GatewayError(409, "An alert rule with this name already exists", code="alert_rule_duplicate")
        row.update(**values, name=values["name"].strip(), updated_at=datetime.now(timezone.utc))
        return dict(row)

    async def list_workspace_alert_events(self, workspace_id: UUID, limit: int = 100) -> List[Dict[str, Any]]:
        rows = [
            dict(row)
            for row in self.workspace_alert_events.values()
            if row["workspace_id"] == workspace_id
        ]
        rows.sort(key=lambda row: row["fired_at"], reverse=True)
        return rows[:limit]

    async def delete_workspace_alert_rule(self, workspace_id: UUID, rule_id: UUID) -> bool:
        row = self.workspace_alert_rules.get(rule_id)
        if not row or row["workspace_id"] != workspace_id:
            return False
        del self.workspace_alert_rules[rule_id]
        return True

    async def list_model_discoveries(
        self,
        provider_name: Optional[str],
        api_surface: Optional[str],
        review_status: Optional[str],
        limit: int,
        offset: int,
    ) -> List[Dict[str, Any]]:
        rows = [
            row
            for row in self.catalog_discoveries.values()
            if (provider_name is None or row["provider_name"] == provider_name)
            and (api_surface is None or row["api_surface"] == api_surface)
            and (review_status is None or row["review_status"] == review_status)
        ]
        rows.sort(key=lambda row: (row["provider_name"], row["api_surface"], row["litellm_model_id"]))
        return rows[offset : offset + limit]

    async def list_public_model_discoveries(
        self, limit: int = 2000, offset: int = 0
    ) -> List[Dict[str, Any]]:
        rows = [
            row
            for row in self.catalog_discoveries.values()
            if row["review_status"] in {"discovered", "in_review"}
        ]
        rows.sort(key=lambda row: (row["provider_name"], row["api_surface"], row["upstream_model_id"]))
        return rows[offset : offset + limit]

    async def count_public_model_discoveries(self) -> int:
        return sum(
            row["review_status"] in {"discovered", "in_review"}
            for row in self.catalog_discoveries.values()
        )

    async def review_model_discovery(
        self,
        provider_name: str,
        litellm_model_id: str,
        api_surface: str,
        review_status: str,
        review_notes: str,
    ) -> Dict[str, Any]:
        key = (provider_name, litellm_model_id, api_surface)
        if key not in self.catalog_discoveries:
            raise GatewayError(404, "Discovered model was not found", code="catalog_discovery_not_found")
        self.catalog_discoveries[key].update(
            review_status=review_status,
            review_notes=review_notes,
            reviewed_at=datetime.now(timezone.utc),
        )
        return {
            "provider_name": provider_name,
            "upstream_model_id": self.catalog_discoveries[key]["upstream_model_id"],
            "litellm_model_id": litellm_model_id,
            "api_surface": api_surface,
            "review_status": review_status,
        }

    async def get_account_routing(
        self, user_id: UUID, workspace_id: Optional[UUID] = None
    ) -> Dict[str, Any]:
        u = self.users[user_id]
        if workspace_id is not None:
            row = self.workspaces[workspace_id]
            return {
                "default_model": row.get("default_model"),
                "fallback_models": row.get("fallback_models", []),
                "allowed_models": row.get("allowed_models", []),
            }
        return {
            "default_model": u.get("default_model"),
            "fallback_models": u.get("fallback_models", []),
            "allowed_models": u.get("allowed_models", []),
        }

    async def get_preset(
        self, user_id: UUID, name: str, workspace_id: Optional[UUID] = None
    ) -> Optional[Dict[str, Any]]:
        if not hasattr(self, "presets"):
            self.presets = {}
        workspace_id = workspace_id or self.users[user_id]["default_workspace_id"]
        return self.presets.get((workspace_id, name))

    async def create_or_update_preset(
        self,
        user_id: UUID,
        name: str,
        model: str,
        system_prompt: Optional[str],
        parameters: Dict[str, Any],
        workspace_id: Optional[UUID] = None,
    ) -> Dict[str, Any]:
        if not hasattr(self, "presets"):
            self.presets = {}
        row = {"name": name, "model": model, "system_prompt": system_prompt, "parameters": parameters}
        workspace_id = workspace_id or self.users[user_id]["default_workspace_id"]
        self.presets[(workspace_id, name)] = row
        return row

    async def list_presets(self, user_id: UUID, workspace_id: Optional[UUID] = None) -> List[Dict[str, Any]]:
        if not hasattr(self, "presets"):
            self.presets = {}
        workspace_id = workspace_id or self.users[user_id]["default_workspace_id"]
        return [dict(r) for (wid, _), r in self.presets.items() if wid == workspace_id]

    async def delete_preset(self, user_id: UUID, name: str, workspace_id: Optional[UUID] = None) -> bool:
        if not hasattr(self, "presets"):
            return False
        workspace_id = workspace_id or self.users[user_id]["default_workspace_id"]
        return self.presets.pop((workspace_id, name), None) is not None

    async def update_workspace_settings(
        self,
        user_id: UUID,
        default_model: Optional[str],
        fallback_models: List[str],
        allowed_models: List[str],
        monthly_budget_nano: Optional[int],
        store_content: Optional[bool],
        webhook_url: Optional[str],
        workspace_id: Optional[UUID] = None,
        routing_sort: Optional[str] = None,
        default_service_tier: Optional[str] = None,
        allowed_service_tiers: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        workspace_id = workspace_id or self.users[user_id]["default_workspace_id"]
        workspace = self.workspaces[workspace_id]
        if default_model is not None:
            workspace["default_model"] = default_model
        workspace["fallback_models"] = list(fallback_models)
        workspace["allowed_models"] = list(allowed_models)
        if monthly_budget_nano is not None:
            workspace["monthly_budget_nano"] = monthly_budget_nano
        if store_content is not None:
            workspace["store_content"] = store_content
        workspace["webhook_url"] = webhook_url
        if routing_sort is not None:
            workspace["routing_sort"] = routing_sort
        if default_service_tier is not None:
            workspace["default_service_tier"] = default_service_tier
        workspace["allowed_service_tiers"] = list(allowed_service_tiers or [])
        return await self.get_account_routing(user_id, workspace_id)

    async def resolve_model_price(self, public_model_id: str) -> ModelPrice:
        for m in self.models:
            if m.public_model_id == public_model_id:
                return m
        raise GatewayError(
            404,
            f"Model '{public_model_id}' does not exist or has no healthy provider",
            param="model",
            code="model_not_found",
        )

    async def acquire_hold(
        self,
        request_id: UUID,
        auth: AuthContext,
        price: ModelPrice,
        hold_nano: int,
        gateway_instance_id: str,
        expires_at: datetime,
    ) -> None:
        async with self._lock:
            bal = self.balances[auth.user_id]
            if bal["available_nano"] < hold_nano:
                raise GatewayError(
                    402,
                    "Insufficient USD credit balance to cover worst-case request cost",
                    error_type="insufficient_quota",
                    code="insufficient_balance",
                )
            key_row = self.api_keys[auth.key_id]
            workspace_id = key_row["workspace_id"]
            workspace = self.workspaces[workspace_id]
            key_allowed = key_row.get("allowed_models") or []
            account_allowed = self.users[auth.user_id].get("allowed_models") or []
            workspace_allowed = workspace.get("allowed_models") or []
            if key_allowed and price.public_model_id not in key_allowed:
                raise GatewayError(403, "Model is not allowed for this API key", code="model_not_allowed")
            if account_allowed and price.public_model_id not in account_allowed:
                raise GatewayError(403, "Model is not allowed for this account", code="model_not_allowed")
            if workspace_allowed and price.public_model_id not in workspace_allowed:
                raise GatewayError(403, "Model is not allowed for this workspace", code="model_not_allowed")
            if key_row["spend_limit_nano"] is not None and key_row["spent_nano"] + hold_nano > key_row["spend_limit_nano"]:
                raise GatewayError(
                    403,
                    "API key spend limit exceeded",
                    error_type="insufficient_quota",
                    code="key_spend_limit_exceeded",
                )
            month_start = datetime.now(timezone.utc).date().replace(day=1)
            budget_counters = []
            for scope_type, scope_id, budget_nano, code in (
                ("account", auth.user_id, self.users[auth.user_id].get("monthly_budget_nano"), "monthly_budget_exceeded"),
                ("workspace", workspace_id, workspace.get("monthly_budget_nano"), "workspace_budget_exceeded"),
            ):
                counter = self.monthly_usage_counters.setdefault(
                    (scope_type, scope_id, month_start), {"held_nano": 0, "spent_nano": 0}
                )
                if budget_nano is not None and counter["held_nano"] + counter["spent_nano"] + hold_nano > budget_nano:
                    message = "Workspace monthly budget exceeded" if scope_type == "workspace" else "Monthly account budget exceeded"
                    raise GatewayError(402, message, code=code)
                budget_counters.append(counter)
            for counter in budget_counters:
                counter["held_nano"] += hold_nano
            bal["available_nano"] -= hold_nano
            bal["held_nano"] += hold_nano
            key_row["spent_nano"] += hold_nano
            self.usage_holds[request_id] = {
                "request_id": request_id,
                "user_id": auth.user_id,
                "workspace_id": workspace_id,
                "api_key_id": auth.key_id,
                "public_model_id": price.public_model_id,
                "provider_name": price.provider_name,
                "price_version_id": price.price_version_id,
                "hold_nano": hold_nano,
                "settled_nano": None,
                "status": "HELD",
                "expires_at": expires_at,
                "created_at": datetime.now(timezone.utc),
            }
            idem = f"hold:{request_id}"
            self.idempotency_keys.add(idem)
            self.ledger_entries.append(
                {
                    "id": uuid4(),
                    "user_id": auth.user_id,
                    "entry_type": "HOLD",
                    "amount_nano": -hold_nano,
                    "balance_after_nano": bal["available_nano"],
                    "idempotency_key": idem,
                }
            )

    async def settle_hold(
        self,
        request_id: UUID,
        actual_cost_nano: int,
        status_code: int,
        is_streaming: bool,
        client_disconnected: bool,
        prompt_tokens: int,
        cached_tokens: int,
        cache_write_tokens: int,
        completion_tokens: int,
        reasoning_tokens: int,
        latency_ms: int,
        ttft_ms: Optional[int],
        error_code: Optional[str] = None,
        cache_write_5m_tokens: int = 0,
        cache_write_1h_tokens: int = 0,
        used_byok: bool = False,
    ) -> bool:
        async with self._lock:
            hold = self.usage_holds.get(request_id)
            if not hold or hold["status"] != "HELD":
                return False

            hold_nano = hold["hold_nano"]
            actual_nano = max(0, actual_cost_nano)
            hold["status"] = "RELEASED" if actual_nano == 0 else "SETTLED"
            hold["settled_nano"] = actual_nano
            month_start = hold["created_at"].date().replace(day=1)
            for scope_type, scope_id in (
                ("account", hold["user_id"]),
                ("workspace", hold["workspace_id"]),
            ):
                counter = self.monthly_usage_counters.setdefault(
                    (scope_type, scope_id, month_start), {"held_nano": 0, "spent_nano": 0}
                )
                counter["held_nano"] = max(0, counter["held_nano"] - hold_nano)
                counter["spent_nano"] += actual_nano

            bal = self.balances[hold["user_id"]]
            bal["held_nano"] = max(0, bal["held_nano"] - hold_nano)
            if actual_nano <= hold_nano:
                bal["available_nano"] += hold_nano - actual_nano
            else:
                overage = actual_nano - hold_nano
                if bal["available_nano"] >= overage:
                    bal["available_nano"] -= overage
                else:
                    bal["deficit_nano"] += overage - bal["available_nano"]
                    bal["available_nano"] = 0

            key_row = self.api_keys[hold["api_key_id"]]
            key_row["spent_nano"] = max(0, key_row["spent_nano"] - hold_nano + actual_nano)

            idem = f"release:{request_id}" if actual_nano == 0 else f"settle:{request_id}"
            if idem not in self.idempotency_keys:
                self.idempotency_keys.add(idem)
                self.ledger_entries.append(
                    {
                        "id": uuid4(),
                        "user_id": hold["user_id"],
                        "entry_type": "HOLD_RELEASE" if actual_nano == 0 else "CHARGE",
                        "amount_nano": hold_nano if actual_nano == 0 else (hold_nano - actual_nano),
                        "balance_after_nano": bal["available_nano"],
                        "idempotency_key": idem,
                    }
                )

            if request_id not in self.request_logs:
                self.request_logs[request_id] = {
                    "request_id": request_id,
                    "user_id": hold["user_id"],
                    "workspace_id": hold["workspace_id"],
                    "api_key_id": hold["api_key_id"],
                    "public_model_id": hold["public_model_id"],
                    "provider_name": hold["provider_name"],
                    "status_code": status_code,
                    "is_streaming": is_streaming,
                    "client_disconnected": client_disconnected,
                    "prompt_tokens": prompt_tokens,
                    "cached_tokens": cached_tokens,
                    "cache_write_tokens": cache_write_tokens,
                    "cache_write_5m_tokens": cache_write_5m_tokens,
                    "cache_write_1h_tokens": cache_write_1h_tokens,
                    "completion_tokens": completion_tokens,
                    "reasoning_tokens": reasoning_tokens,
                    "cost_nano": actual_nano,
                    "latency_ms": latency_ms,
                    "ttft_ms": ttft_ms,
                    "key_prefix": key_row["key_prefix"],
                    "served_model": hold["public_model_id"],
                    "error_code": error_code,
                    "error_class": "client_error" if 400 <= status_code < 500 else "gateway_error" if status_code >= 500 else None,
                    "used_byok": used_byok,
                    "created_at": datetime.now(timezone.utc),
                }
            return True

    async def get_balance(self, auth: AuthContext) -> Dict[str, Any]:
        bal = self.balances[auth.user_id]
        key = self.api_keys[auth.key_id]
        return {**bal, "spend_limit_nano": key["spend_limit_nano"], "spent_nano": key["spent_nano"]}

    async def get_usage(
        self,
        user_id: UUID,
        from_utc: datetime,
        to_utc: datetime,
        limit: int = 50,
        workspace_id: Optional[UUID] = None,
    ) -> Dict[str, Any]:
        logs = [
            r
            for r in self.request_logs.values()
            if (
                r.get("workspace_id") == workspace_id if workspace_id is not None else r["user_id"] == user_id
            )
            and from_utc <= r["created_at"] <= to_utc
        ]
        logs.sort(key=lambda r: r["created_at"], reverse=True)
        grouped: Dict[str, Dict[str, Any]] = {}
        for r in logs:
            m = r["public_model_id"]
            g = grouped.setdefault(
                m,
                {
                    "public_model_id": m,
                    "request_count": 0,
                    "prompt_tokens": 0,
                    "cached_tokens": 0,
                    "completion_tokens": 0,
                    "cost_nano": 0,
                },
            )
            g["request_count"] += 1
            g["prompt_tokens"] += r["prompt_tokens"]
            g["cached_tokens"] += r["cached_tokens"]
            g["completion_tokens"] += r["completion_tokens"]
            g["cost_nano"] += r["cost_nano"]
        return {"by_model": list(grouped.values()), "recent_requests": logs[:limit]}

    async def recover_expired_holds(self, limit: int = 100) -> int:
        async with self._lock:
            now = datetime.now(timezone.utc)
            recovered = 0
            for req_id, hold in list(self.usage_holds.items()):
                if recovered >= limit:
                    break
                if hold["status"] == "HELD" and hold["expires_at"] < now:
                    hold_nano = hold["hold_nano"]
                    month_start = hold["created_at"].date().replace(day=1)
                    for scope_type, scope_id in (
                        ("account", hold["user_id"]),
                        ("workspace", hold["workspace_id"]),
                    ):
                        counter = self.monthly_usage_counters.setdefault(
                            (scope_type, scope_id, month_start), {"held_nano": 0, "spent_nano": 0}
                        )
                        counter["held_nano"] = max(0, counter["held_nano"] - hold_nano)
                    bal = self.balances[hold["user_id"]]
                    bal["available_nano"] += hold_nano
                    bal["held_nano"] = max(0, bal["held_nano"] - hold_nano)
                    key = self.api_keys[hold["api_key_id"]]
                    key["spent_nano"] = max(0, key["spent_nano"] - hold_nano)
                    hold["status"] = "EXPIRED_RECOVERY"
                    hold["settled_nano"] = 0
                    idem = f"expire-release:{req_id}"
                    if idem not in self.idempotency_keys:
                        self.idempotency_keys.add(idem)
                        self.ledger_entries.append(
                            {
                                "id": uuid4(),
                                "user_id": hold["user_id"],
                                "entry_type": "HOLD_EXPIRE_RELEASE",
                                "amount_nano": hold_nano,
                                "balance_after_nano": bal["available_nano"],
                                "idempotency_key": idem,
                            }
                        )
                    recovered += 1
            return recovered

    async def get_user_billing_profile(self, user_id: UUID) -> Dict[str, Any]:
        u = self.users.get(user_id)
        if not u:
            raise GatewayError(404, "User not found", code="user_not_found")
        return {**u, "topup_fee_bps": 500, "topup_flat_nano": 0}

    async def create_pending_payment(
        self,
        user_id: UUID,
        checkout_session_id: str,
        gross_cents: int,
        fee_cents: int,
        credit_nano: int,
        country_code: Optional[str],
    ) -> None:
        async with self._lock:
            self.stripe_payments[checkout_session_id] = {
                "id": uuid4(),
                "user_id": user_id,
                "checkout_session_id": checkout_session_id,
                "payment_intent_id": None,
                "charge_id": None,
                "gross_cents": gross_cents,
                "tax_cents": 0,
                "fee_cents": fee_cents,
                "credit_nano": credit_nano,
                "refunded_nano": 0,
                "currency": "USD",
                "status": "pending",
                "country_code": country_code,
                "invoice_id": None,
                "created_at": datetime.now(timezone.utc),
            }

    async def list_user_payments(self, user_id: UUID) -> List[Dict[str, Any]]:
        return [p for p in self.stripe_payments.values() if p["user_id"] == user_id]

    async def apply_stripe_event(
        self, event_id: str, event_type: str, payload_hash: str, data_obj: Dict[str, Any]
    ) -> Dict[str, Any]:
        async with self._lock:
            if event_id in self.stripe_webhook_events:
                return {"status": "duplicate", "event_id": event_id}
            self.stripe_webhook_events.add(event_id)

            if event_type == "checkout.session.completed":
                sid = data_obj["id"]
                pay = self.stripe_payments.get(sid)
                if not pay:
                    self.stripe_webhook_events.discard(event_id)
                    return {"status": "retry", "event_id": event_id}
                if pay["status"] != "pending":
                    return {"status": "already_processed", "session_id": sid}
                if data_obj.get("payment_status") != "paid":
                    self.stripe_webhook_events.discard(event_id)
                    return {"status": "retry", "event_id": event_id}
                credit_nano = pay["credit_nano"]
                bal = self.balances[pay["user_id"]]
                bal["available_nano"] += credit_nano
                self.users[pay["user_id"]]["trust_tier"] = "verified_payer"
                pay["status"] = "completed"
                pay["payment_intent_id"] = data_obj.get("payment_intent")
                pay["tax_cents"] = int((data_obj.get("total_details") or {}).get("amount_tax") or 0)
                addr = (data_obj.get("customer_details") or {}).get("address") or {}
                pay["country_code"] = addr.get("country") or pay["country_code"]
                pay["invoice_id"] = data_obj.get("invoice")
                idem = f"stripe-topup:{sid}"
                self.idempotency_keys.add(idem)
                self.ledger_entries.append(
                    {
                        "id": uuid4(),
                        "user_id": pay["user_id"],
                        "entry_type": "TOPUP",
                        "amount_nano": credit_nano,
                        "balance_after_nano": bal["available_nano"],
                        "idempotency_key": idem,
                    }
                )
                return {"status": "credited", "credit_nano": credit_nano, "session_id": sid}

            if event_type == "charge.refunded":
                cid = data_obj["id"]
                pi_id = data_obj.get("payment_intent")
                pay = next(
                    (p for p in self.stripe_payments.values() if p["charge_id"] == cid or p["payment_intent_id"] == pi_id),
                    None,
                )
                if not pay:
                    self.stripe_webhook_events.discard(event_id)
                    return {"status": "retry", "event_id": event_id}
                total_cents = max(1, int(data_obj.get("amount") or pay["gross_cents"]))
                ref_cents = max(0, int(data_obj.get("amount_refunded") or 0))
                target = min(pay["credit_nano"], (pay["credit_nano"] * ref_cents) // total_cents)
                delta = max(0, target - pay["refunded_nano"])
                if delta == 0:
                    return {"status": "no_refund_delta", "charge_id": cid}
                bal = self.balances[pay["user_id"]]
                if bal["available_nano"] >= delta:
                    bal["available_nano"] -= delta
                else:
                    bal["deficit_nano"] += delta - bal["available_nano"]
                    bal["available_nano"] = 0
                pay["charge_id"] = pay["charge_id"] or cid
                pay["refunded_nano"] = target
                pay["status"] = "refunded" if target >= pay["credit_nano"] else "partially_refunded"
                idem = f"stripe-refund:{cid}:{target}"
                self.idempotency_keys.add(idem)
                self.ledger_entries.append(
                    {
                        "id": uuid4(),
                        "user_id": pay["user_id"],
                        "entry_type": "REFUND",
                        "amount_nano": -delta,
                        "balance_after_nano": bal["available_nano"],
                        "idempotency_key": idem,
                    }
                )
                return {"status": pay["status"], "debited_nano": delta, "charge_id": cid}

            if event_type == "charge.dispute.created":
                did = data_obj["id"]
                cid = data_obj.get("charge")
                pi_id = data_obj.get("payment_intent")
                pay = next(
                    (
                        p
                        for p in self.stripe_payments.values()
                        if p["charge_id"] == cid or (pi_id and p["payment_intent_id"] == pi_id)
                    ),
                    None,
                )
                if not pay:
                    self.stripe_webhook_events.discard(event_id)
                    return {"status": "retry", "event_id": event_id}
                if did in self.stripe_disputes:
                    return {"status": "already_processed", "dispute_id": did}
                remaining = max(0, pay["credit_nano"] - pay["refunded_nano"])
                gross_total = max(1, pay["gross_cents"] + pay["tax_cents"])
                disp_cents = int(data_obj.get("amount") or gross_total)
                disp_nano = min(remaining, (pay["credit_nano"] * disp_cents) // gross_total)
                self.stripe_disputes[did] = {
                    "stripe_dispute_id": did,
                    "charge_id": cid or "",
                    "user_id": pay["user_id"],
                    "amount_nano": disp_nano,
                    "status": data_obj.get("status") or "needs_response",
                    "tax_cents_unreversed": pay["tax_cents"],
                    "closed_at": None,
                }
                bal = self.balances[pay["user_id"]]
                if bal["available_nano"] >= disp_nano:
                    bal["available_nano"] -= disp_nano
                else:
                    bal["deficit_nano"] += disp_nano - bal["available_nano"]
                    bal["available_nano"] = 0
                self.users[pay["user_id"]]["status"] = "suspended"
                pay["charge_id"] = pay["charge_id"] or cid
                pay["status"] = "disputed"
                idem = f"stripe-dispute-created:{did}"
                self.idempotency_keys.add(idem)
                self.ledger_entries.append(
                    {
                        "id": uuid4(),
                        "user_id": pay["user_id"],
                        "entry_type": "DISPUTE_DEBIT",
                        "amount_nano": -disp_nano,
                        "balance_after_nano": bal["available_nano"],
                        "idempotency_key": idem,
                    }
                )
                return {"status": "dispute_debited", "dispute_id": did, "debited_nano": disp_nano}

            if event_type == "charge.dispute.closed":
                did = data_obj["id"]
                outcome = data_obj.get("status")
                disp = self.stripe_disputes.get(did)
                if not disp:
                    self.stripe_webhook_events.discard(event_id)
                    return {"status": "retry", "event_id": event_id}
                if disp["closed_at"] is not None:
                    return {"status": "already_processed", "dispute_id": did}
                disp["status"] = outcome
                disp["closed_at"] = datetime.now(timezone.utc)
                if outcome == "won":
                    amt = disp["amount_nano"]
                    bal = self.balances[disp["user_id"]]
                    if bal["deficit_nano"] >= amt:
                        bal["deficit_nano"] -= amt
                    else:
                        bal["available_nano"] += amt - bal["deficit_nano"]
                        bal["deficit_nano"] = 0
                    self.users[disp["user_id"]]["status"] = "active"
                    idem = f"stripe-dispute-won:{did}"
                    self.idempotency_keys.add(idem)
                    self.ledger_entries.append(
                        {
                            "id": uuid4(),
                            "user_id": disp["user_id"],
                            "entry_type": "DISPUTE_REVERSAL",
                            "amount_nano": amt,
                            "balance_after_nano": bal["available_nano"],
                            "idempotency_key": idem,
                        }
                    )
                    return {"status": "dispute_won_reversed", "dispute_id": did, "reversed_nano": amt}
                return {
                    "status": f"dispute_closed_{outcome}",
                    "dispute_id": did,
                    "tax_cents_unreversed": disp["tax_cents_unreversed"],
                }

            return {"status": "ignored", "event_id": event_id, "event_type": event_type}

    async def get_daily_provider_costs(self, report_date: date) -> List[Dict[str, Any]]:
        grouped: Dict[str, Dict[str, Any]] = {}
        for r in self.request_logs.values():
            if r["created_at"].date() != report_date:
                continue
            p = r["provider_name"]
            price = next(m for m in self.models if m.provider_name == p and m.public_model_id == r["public_model_id"])
            prompt_tokens = max(0, r["prompt_tokens"])
            cached_tokens = min(max(0, r["cached_tokens"]), prompt_tokens)
            cache_write_tokens = min(max(0, r["cache_write_tokens"]), prompt_tokens - cached_tokens)
            is_long = (
                price.long_context_threshold is not None
                and prompt_tokens > price.long_context_threshold
            )
            input_rate = (
                price.long_input_nano_per_tok
                if is_long and price.long_input_nano_per_tok is not None
                else price.input_nano_per_tok
            )
            cached_rate = (
                price.long_cached_read_nano_per_tok
                if is_long and price.long_cached_read_nano_per_tok is not None
                else price.cached_read_nano_per_tok
            )
            output_rate = (
                price.long_output_nano_per_tok
                if is_long and price.long_output_nano_per_tok is not None
                else price.output_nano_per_tok
            )
            write_5m_rate = price.cache_write_5m_nano_per_tok or input_rate
            write_1h_rate = price.cache_write_1h_nano_per_tok or input_rate
            write_5m_tokens = min(max(0, r.get("cache_write_5m_tokens", 0)), prompt_tokens - cached_tokens)
            write_1h_tokens = min(
                max(0, r.get("cache_write_1h_tokens", 0)),
                prompt_tokens - cached_tokens - write_5m_tokens,
            )
            unclassified_tokens = min(
                max(0, cache_write_tokens - write_5m_tokens - write_1h_tokens),
                prompt_tokens - cached_tokens - write_5m_tokens - write_1h_tokens,
            )
            unclassified_rate = max(write_5m_rate, write_1h_rate)
            base = (
                (prompt_tokens - cached_tokens - write_5m_tokens - write_1h_tokens - unclassified_tokens) * input_rate
                + cached_tokens * cached_rate
                + write_5m_tokens * write_5m_rate
                + write_1h_tokens * write_1h_rate
                + unclassified_tokens * unclassified_rate
                + max(0, r["completion_tokens"]) * output_rate
            )
            g = grouped.setdefault(
                p, {"provider_name": p, "request_count": 0, "gateway_base_cost_nano": 0, "gateway_billed_nano": 0}
            )
            g["request_count"] += 1
            g["gateway_base_cost_nano"] += base
            g["gateway_billed_nano"] += r["cost_nano"]
        return list(grouped.values())

    async def upsert_reconciliation_report(
        self,
        provider_name: str,
        report_date: date,
        gateway_base_cost_nano: int,
        gateway_billed_nano: int,
        provider_invoice_nano: int,
        delta_nano: int,
        status: str,
        details: Dict[str, Any],
    ) -> Dict[str, Any]:
        row = {
            "id": str(uuid4()),
            "provider_name": provider_name,
            "report_date": report_date.isoformat(),
            "gateway_base_cost_nano": gateway_base_cost_nano,
            "gateway_billed_nano": gateway_billed_nano,
            "provider_invoice_nano": provider_invoice_nano,
            "delta_nano": delta_nano,
            "status": status,
            "details": details,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        self.reconciliation_reports[(provider_name, report_date)] = row
        return row

    async def list_reconciliation_reports(self, limit: int = 30) -> List[Dict[str, Any]]:
        return list(self.reconciliation_reports.values())[:limit]

    async def create_email_token(self, user_id: UUID, purpose: str, ttl_hours: int) -> str:
        raw, thash = generate_opaque_token()
        self.email_tokens[thash] = {
            "user_id": user_id,
            "purpose": purpose,
            "expires_at": datetime.now(timezone.utc) + timedelta(hours=ttl_hours),
            "used_at": None,
        }
        return raw

    async def create_password_reset_token_for_email(self, email: str, ttl_hours: int = 1) -> Optional[str]:
        u = next((u for u in self.users.values() if u["email"].lower() == email.lower() and u["status"] == "active"), None)
        if not u:
            return None
        return await self.create_email_token(u["id"], "reset_password", ttl_hours=ttl_hours)

    async def verify_email_with_token(self, raw_token: str) -> UUID:
        thash = hash_opaque_token(raw_token)
        tok = self.email_tokens.get(thash)
        now = datetime.now(timezone.utc)
        if not tok or tok["purpose"] != "verify_email" or tok["used_at"] is not None or tok["expires_at"] <= now:
            raise GatewayError(400, "Invalid or expired verification token", code="invalid_token")
        tok["used_at"] = now
        self.users[tok["user_id"]]["email_verified_at"] = now
        return tok["user_id"]

    async def reset_password_with_token(self, raw_token: str, new_password: str) -> UUID:
        thash = hash_opaque_token(raw_token)
        tok = self.email_tokens.get(thash)
        now = datetime.now(timezone.utc)
        if not tok or tok["purpose"] != "reset_password" or tok["used_at"] is not None or tok["expires_at"] <= now:
            raise GatewayError(400, "Invalid or expired password reset token", code="invalid_token")
        tok["used_at"] = now
        self.users[tok["user_id"]]["password_hash"] = hash_password(new_password)
        for s in self.user_sessions.values():
            if s["user_id"] == tok["user_id"] and s["revoked_at"] is None:
                s["revoked_at"] = now
        return tok["user_id"]

    async def list_workspaces(self, user_id: UUID) -> List[Dict[str, Any]]:
        result = []
        for (workspace_id, member_id), membership in self.workspace_members.items():
            if member_id == user_id:
                row = self.workspaces[workspace_id]
                result.append(
                    {
                        "workspace_id": workspace_id,
                        "name": row["name"],
                        "role": membership["role"],
                        "is_default": self.users[user_id]["default_workspace_id"] == workspace_id,
                    }
                )
        return result

    async def create_workspace(self, user_id: UUID, name: str) -> Dict[str, Any]:
        if any(row["created_by"] == user_id and row["name"] == name for row in self.workspaces.values()):
            raise GatewayError(409, "A workspace with that name already exists", code="workspace_name_taken")
        workspace_id = uuid4()
        self.workspaces[workspace_id] = {
            "workspace_id": workspace_id,
            "name": name,
            "created_by": user_id,
            "default_model": None,
            "fallback_models": [],
            "allowed_models": [],
            "monthly_budget_nano": None,
            "store_content": False,
            "data_retention_days": 90,
            "routing_sort": "balanced",
            "default_service_tier": None,
            "allowed_service_tiers": [],
            "byok_only": False,
        }
        self.workspace_members[(workspace_id, user_id)] = {"role": "owner", "created_at": datetime.now(timezone.utc)}
        return {"workspace_id": workspace_id, "name": name, "role": "owner", "is_default": False}

    async def list_workspace_byok(self, workspace_id: UUID) -> List[Dict[str, Any]]:
        return [
            {"provider_name": provider, "created_at": row["created_at"], "updated_at": row["updated_at"]}
            for (wid, provider), row in self.workspace_byok_keys.items()
            if wid == workspace_id
        ]

    async def get_workspace_byok_secret(
        self, workspace_id: UUID, provider_name: str
    ) -> Optional[bytes]:
        row = self.workspace_byok_keys.get((workspace_id, provider_name))
        return row["secret_ciphertext"] if row else None

    async def update_workspace_byok_only(
        self, workspace_id: UUID, enabled: bool
    ) -> Dict[str, Any]:
        row = self.workspaces.get(workspace_id)
        if not row:
            raise GatewayError(404, "Workspace not found", code="workspace_not_found")
        row["byok_only"] = enabled
        return dict(row)

    async def save_workspace_byok(
        self, workspace_id: UUID, provider_name: str, secret_ciphertext: bytes
    ) -> Dict[str, Any]:
        now = datetime.now(timezone.utc)
        previous = self.workspace_byok_keys.get((workspace_id, provider_name))
        self.workspace_byok_keys[(workspace_id, provider_name)] = {
            "secret_ciphertext": secret_ciphertext,
            "created_at": previous["created_at"] if previous else now,
            "updated_at": now,
        }
        return {"provider_name": provider_name, "created_at": now, "updated_at": now}

    async def delete_workspace_byok(self, workspace_id: UUID, provider_name: str) -> bool:
        return self.workspace_byok_keys.pop((workspace_id, provider_name), None) is not None

    async def list_workspace_files(self, workspace_id: UUID) -> List[Dict[str, Any]]:
        return [
            {key: value for key, value in row.items() if key != "object_key"}
            for row in self.workspace_files.values()
            if row["workspace_id"] == workspace_id and row["status"] == "available"
        ]

    async def reserve_workspace_file(
        self,
        workspace_id: UUID,
        uploaded_by: UUID,
        object_key: str,
        filename: str,
        content_type: str,
        size_bytes: int,
        quota_bytes: int,
    ) -> Dict[str, Any]:
        async with self._lock:
            used = sum(
                row["size_bytes"] for row in self.workspace_files.values()
                if row["workspace_id"] == workspace_id and row["status"] in {"uploading", "available"}
            )
            if used + size_bytes > quota_bytes:
                raise GatewayError(413, "Workspace file quota exceeded", code="file_quota_exceeded")
            file_id = uuid4()
            row = {
                "id": file_id,
                "workspace_id": workspace_id,
                "uploaded_by": uploaded_by,
                "object_key": object_key,
                "filename": filename,
                "content_type": content_type,
                "size_bytes": size_bytes,
                "status": "uploading",
                "created_at": datetime.now(timezone.utc),
            }
            self.workspace_files[file_id] = row
            return {key: row[key] for key in ("id", "filename", "content_type", "size_bytes", "status", "created_at")}

    async def mark_workspace_file_available(self, workspace_id: UUID, file_id: UUID) -> bool:
        row = self.workspace_files.get(file_id)
        if not row or row["workspace_id"] != workspace_id or row["status"] != "uploading":
            return False
        row["status"] = "available"
        return True

    async def get_workspace_file(self, workspace_id: UUID, file_id: UUID) -> Optional[Dict[str, Any]]:
        row = self.workspace_files.get(file_id)
        if not row or row["workspace_id"] != workspace_id:
            return None
        return dict(row)

    async def delete_workspace_file(self, workspace_id: UUID, file_id: UUID) -> bool:
        row = self.workspace_files.get(file_id)
        if not row or row["workspace_id"] != workspace_id:
            return False
        del self.workspace_files[file_id]
        return True

    async def list_workspace_classifier_rules(self, workspace_id: UUID) -> List[Dict[str, Any]]:
        return [
            dict(row) for (wid, _name), row in self.workspace_classifier_rules.items()
            if wid == workspace_id
        ]

    async def save_workspace_classifier_rule(
        self, workspace_id: UUID, name: str, rule: Dict[str, Any], tags: List[str]
    ) -> Dict[str, Any]:
        now = datetime.now(timezone.utc)
        previous = self.workspace_classifier_rules.get((workspace_id, name), {})
        row = {
            "id": previous.get("id", uuid4()),
            "name": name,
            "rule": dict(rule),
            "tags": list(tags),
            "enabled": False,
            "created_at": previous.get("created_at", now),
            "updated_at": now,
        }
        self.workspace_classifier_rules[(workspace_id, name)] = row
        return dict(row)

    async def delete_workspace_classifier_rule(self, workspace_id: UUID, rule_id: UUID) -> bool:
        key = next(
            (key for key, row in self.workspace_classifier_rules.items()
             if key[0] == workspace_id and row["id"] == rule_id),
            None,
        )
        return self.workspace_classifier_rules.pop(key, None) is not None if key else False

    async def list_workspace_tool_flags(self, workspace_id: UUID) -> List[Dict[str, Any]]:
        return [
            dict(row) for (wid, _tool), row in self.workspace_tool_flags.items()
            if wid == workspace_id
        ]

    async def set_workspace_tool_flag(
        self, workspace_id: UUID, tool_id: str, enabled: bool
    ) -> Dict[str, Any]:
        if tool_id != "calculator" and not tool_id.startswith("plugin:") and enabled:
            raise GatewayError(409, "Hosted tool execution is not available", code="tool_execution_unavailable")
        row = {"tool_id": tool_id, "enabled": enabled, "updated_at": datetime.now(timezone.utc)}
        self.workspace_tool_flags[(workspace_id, tool_id)] = row
        return dict(row)

    async def record_workspace_tool_execution(
        self,
        workspace_id: UUID,
        tool_id: str,
        status: str,
        duration_ms: int,
    ) -> None:
        return None

    async def resolve_workspace(self, user_id: UUID, workspace_id: Optional[UUID] = None) -> WorkspaceContext:
        user = self.users.get(user_id)
        resolved_id = workspace_id or (user and user.get("default_workspace_id"))
        membership = self.workspace_members.get((resolved_id, user_id)) if resolved_id else None
        if not user or not membership or user["status"] != "active":
            raise GatewayError(404, "Workspace not found", code="workspace_not_found")
        return WorkspaceContext(
            workspace_id=resolved_id,
            user_id=user_id,
            role=membership["role"],
            name=self.workspaces[resolved_id]["name"],
        )

    async def get_workspace_settings(self, workspace_id: UUID) -> Dict[str, Any]:
        row = self.workspaces.get(workspace_id)
        if not row:
            raise GatewayError(404, "Workspace not found", code="workspace_not_found")
        return dict(row)

    async def update_workspace_guardrails(
        self,
        workspace_id: UUID,
        allowed_models: List[str],
        monthly_budget_nano: Optional[int],
    ) -> Dict[str, Any]:
        row = self.workspaces.get(workspace_id)
        if not row:
            raise GatewayError(404, "Workspace not found", code="workspace_not_found")
        row["allowed_models"] = list(allowed_models)
        row["monthly_budget_nano"] = monthly_budget_nano
        return {
            "allowed_models": list(row["allowed_models"]),
            "monthly_budget_nano": row["monthly_budget_nano"],
        }

    async def update_workspace_profile(
        self,
        workspace_id: UUID,
        *,
        name: Optional[str] = None,
        data_retention_days: Optional[int] = None,
        store_content: Optional[bool] = None,
    ) -> Dict[str, Any]:
        row = self.workspaces.get(workspace_id)
        if not row:
            raise GatewayError(404, "Workspace not found", code="workspace_not_found")
        if name is not None:
            row["name"] = name
        if data_retention_days is not None:
            row["data_retention_days"] = data_retention_days
        if store_content is not None:
            row["store_content"] = store_content
        return {key: row[key] for key in ("workspace_id", "name", "data_retention_days", "store_content")}

    async def list_workspace_members(self, workspace_id: UUID) -> List[Dict[str, Any]]:
        result = []
        for (wid, uid), membership in self.workspace_members.items():
            if wid == workspace_id:
                result.append(
                    {
                        "user_id": uid,
                        "email": self.users[uid]["email"],
                        "role": membership["role"],
                        "created_at": membership["created_at"],
                    }
                )
        return result

    async def add_workspace_member(self, workspace_id: UUID, email: str, role: str) -> Dict[str, Any]:
        user = next((u for u in self.users.values() if u["email"].lower() == email.lower() and u["status"] == "active"), None)
        if not user:
            raise GatewayError(404, "An active account with that email was not found", code="member_not_found")
        now = datetime.now(timezone.utc)
        self.workspace_members[(workspace_id, user["id"])] = {"role": role, "created_at": now}
        return {
            "workspace_id": workspace_id,
            "user_id": user["id"],
            "email": user["email"],
            "role": role,
            "created_at": now,
        }

    async def update_workspace_member_role(self, workspace_id: UUID, user_id: UUID, role: str) -> bool:
        membership = self.workspace_members.get((workspace_id, user_id))
        if not membership or membership["role"] == "owner":
            return False
        membership["role"] = role
        return True

    async def remove_workspace_member(self, workspace_id: UUID, user_id: UUID) -> bool:
        membership = self.workspace_members.get((workspace_id, user_id))
        if not membership or membership["role"] == "owner":
            return False
        del self.workspace_members[(workspace_id, user_id)]
        return True

    async def authenticate_user_password(self, email: str, password: str) -> SessionUser:
        u = next((u for u in self.users.values() if u["email"].lower() == email.lower()), None)
        if not u or not verify_password(password, u["password_hash"]):
            raise GatewayError(401, "Invalid email or password", error_type="authentication_error", code="invalid_credentials")
        if u["status"] != "active":
            raise GatewayError(403, "Account is suspended or deleted", error_type="permission_error", code="account_inactive")
        return SessionUser(
            user_id=u["id"],
            email=u["email"],
            role=u["role"],
            status=u["status"],
            email_verified=u["email_verified_at"] is not None,
            default_routing_policy=u["default_routing_policy"],
            data_retention_days=u["data_retention_days"],
            log_prompts=u["log_prompts"],
            country_code=u["country_code"],
            default_workspace_id=u["default_workspace_id"],
        )

    async def create_session(self, user_id: UUID, ttl_hours: int = 168) -> str:
        raw, shash = generate_opaque_token()
        self.user_sessions[shash] = {
            "user_id": user_id,
            "expires_at": datetime.now(timezone.utc) + timedelta(hours=ttl_hours),
            "revoked_at": None,
        }
        return raw

    async def authenticate_session(self, raw_session: str) -> SessionUser:
        shash = hash_opaque_token(raw_session)
        s = self.user_sessions.get(shash)
        now = datetime.now(timezone.utc)
        if not s or s["revoked_at"] is not None or s["expires_at"] <= now:
            raise GatewayError(401, "Invalid or expired session", error_type="authentication_error", code="invalid_session")
        u = self.users[s["user_id"]]
        if u["status"] != "active":
            raise GatewayError(403, "Account is suspended or deleted", error_type="permission_error", code="account_inactive")
        return SessionUser(
            user_id=u["id"],
            email=u["email"],
            role=u["role"],
            status=u["status"],
            email_verified=u["email_verified_at"] is not None,
            default_routing_policy=u["default_routing_policy"],
            data_retention_days=u["data_retention_days"],
            log_prompts=u["log_prompts"],
            country_code=u["country_code"],
            default_workspace_id=u["default_workspace_id"],
        )

    async def revoke_session(self, raw_session: str) -> None:
        shash = hash_opaque_token(raw_session)
        if shash in self.user_sessions:
            self.user_sessions[shash]["revoked_at"] = datetime.now(timezone.utc)

    async def get_user_balance_by_id(self, user_id: UUID) -> Dict[str, Any]:
        return self.balances[user_id]

    async def get_usage_by_day_and_model(
        self, user_id: UUID, days: int = 30, workspace_id: Optional[UUID] = None
    ) -> Dict[str, Any]:
        since = datetime.now(timezone.utc) - timedelta(days=days)
        grouped: Dict[tuple[str, str], Dict[str, Any]] = {}
        for r in self.request_logs.values():
            if (
                (r.get("workspace_id") != workspace_id if workspace_id is not None else r["user_id"] != user_id)
                or r["created_at"] < since
            ):
                continue
            key = (r["created_at"].date().isoformat(), r["public_model_id"])
            g = grouped.setdefault(
                key,
                {
                    "day_utc": key[0],
                    "public_model_id": key[1],
                    "request_count": 0,
                    "total_tokens": 0,
                    "cached_tokens": 0,
                    "cost_nano": 0,
                },
            )
            g["request_count"] += 1
            g["total_tokens"] += r["prompt_tokens"] + r["completion_tokens"]
            g["cached_tokens"] += r.get("cached_tokens", 0)
            g["cost_nano"] += r["cost_nano"]
        return {"days": days, "series": list(grouped.values())}

    async def list_workspace_logs(
        self,
        user_id: UUID,
        *,
        workspace_id: Optional[UUID] = None,
        date_filter: Optional[datetime] = None,
        model: Optional[str] = None,
        key_prefix: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Dict[str, Any]:
        def matches_status(code: int) -> bool:
            return (
                status is None
                or (status == "2xx" and 200 <= code < 300)
                or (status == "4xx" and 400 <= code < 500)
                or (status == "5xx" and 500 <= code < 600)
                or (status.isdigit() and code == int(status))
            )

        rows = [
            row for row in self.request_logs.values()
            if (row.get("workspace_id") == workspace_id if workspace_id is not None else row["user_id"] == user_id)
            and (model is None or row["public_model_id"] == model)
            and (key_prefix is None or row.get("key_prefix") == key_prefix)
            and (date_filter is None or row["created_at"].date() == date_filter.date())
            and matches_status(row["status_code"])
        ]
        rows.sort(key=lambda row: row["created_at"], reverse=True)
        return {"data": rows[offset:offset + limit], "total": len(rows)}

    async def purge_expired_request_logs(self) -> int:
        now = datetime.now(timezone.utc)
        expired = [
            request_id
            for request_id, row in self.request_logs.items()
            if row["created_at"]
            < now - timedelta(
                days=self.workspaces[row["workspace_id"]]["data_retention_days"]
                if row.get("workspace_id") in self.workspaces
                else self.users[row["user_id"]]["data_retention_days"]
            )
        ]
        for request_id in expired:
            del self.request_logs[request_id]
        return len(expired)

    async def update_account_settings(
        self,
        user_id: UUID,
        data_retention_days: Optional[int],
        log_prompts: Optional[bool],
        default_routing_policy: Optional[str],
    ) -> SessionUser:
        u = self.users[user_id]
        if data_retention_days is not None:
            u["data_retention_days"] = data_retention_days
        if log_prompts is not None:
            u["log_prompts"] = log_prompts
        if default_routing_policy is not None:
            u["default_routing_policy"] = default_routing_policy
        return await self.authenticate_session_user_row(u)

    async def authenticate_session_user_row(self, u: Dict[str, Any]) -> SessionUser:
        return SessionUser(
            user_id=u["id"],
            email=u["email"],
            role=u["role"],
            status=u["status"],
            email_verified=u["email_verified_at"] is not None,
            default_routing_policy=u["default_routing_policy"],
            data_retention_days=u["data_retention_days"],
            log_prompts=u["log_prompts"],
            country_code=u["country_code"],
            default_workspace_id=u["default_workspace_id"],
        )

    async def export_user_gdpr_data(self, user_id: UUID) -> Dict[str, Any]:
        u = self.users[user_id]
        return {
            "exported_at_utc": datetime.now(timezone.utc).isoformat(),
            "profile": {k: str(v) if isinstance(v, UUID) else v for k, v in u.items() if k != "password_hash"},
            "balance": self.balances[user_id],
            "api_keys": await self.list_api_keys(user_id),
            "ledger_entries": [e for e in self.ledger_entries if e["user_id"] == user_id],
            "payments": await self.list_user_payments(user_id),
            "request_logs": [r for r in self.request_logs.values() if r["user_id"] == user_id],
        }

    async def delete_user_gdpr(self, user_id: UUID) -> None:
        now = datetime.now(timezone.utc)
        u = self.users[user_id]
        u["email"] = f"deleted-{user_id}@redacted.invalid"
        u["password_hash"] = "DELETED"
        u["status"] = "deleted"
        for k in self.api_keys.values():
            if k["user_id"] == user_id and k["revoked_at"] is None:
                k["revoked_at"] = now
        for s in self.user_sessions.values():
            if s["user_id"] == user_id and s["revoked_at"] is None:
                s["revoked_at"] = now
        for rid in [rid for rid, r in self.request_logs.items() if r["user_id"] == user_id]:
            del self.request_logs[rid]



    async def create_preset(
        self,
        user_id: UUID,
        name: str,
        model: str,
        system_prompt: Optional[str],
        parameters: Dict[str, Any],
        workspace_id: Optional[UUID] = None,
    ) -> Dict[str, Any]:
        async with self._lock:
            workspace_id = workspace_id or self.users[user_id]["default_workspace_id"]
            if (workspace_id, name) in self.presets:
                raise GatewayError(409, "Preset already exists", code="preset_already_exists")
            now = datetime.now(timezone.utc)
            row = {
                "name": name,
                "model": model,
                "system_prompt": system_prompt,
                "parameters": dict(parameters),
                "created_at": now,
                "updated_at": now,
            }
            self.presets[(workspace_id, name)] = row
            return dict(row)

    async def update_preset(
        self,
        user_id: UUID,
        name: str,
        model: Optional[str],
        system_prompt: Optional[str],
        parameters: Optional[Dict[str, Any]],
        workspace_id: Optional[UUID] = None,
    ) -> bool:
        async with self._lock:
            workspace_id = workspace_id or self.users[user_id]["default_workspace_id"]
            row = self.presets.get((workspace_id, name))
            if not row:
                return False
            if model is not None:
                row["model"] = model
            if system_prompt is not None:
                row["system_prompt"] = system_prompt
            if parameters is not None:
                row["parameters"] = dict(parameters)
            row["updated_at"] = datetime.now(timezone.utc)
            return True

    async def get_usage_by_provider(
        self,
        from_utc: datetime,
        to_utc: datetime,
        workspace_id: Optional[UUID] = None,
    ) -> List[Dict[str, Any]]:
        async with self._lock:
            grouped: Dict[str, Dict[str, Any]] = {}
            for r in self.request_logs.values():
                if workspace_id is not None and r.get("workspace_id") != workspace_id:
                    continue
                if not (from_utc <= r["created_at"] <= to_utc):
                    continue
                p = r["provider_name"]
                g = grouped.setdefault(
                    p,
                    {
                        "provider_name": p,
                        "request_count": 0,
                        "prompt_tokens": 0,
                        "cached_tokens": 0,
                        "completion_tokens": 0,
                        "cost_nano": 0,
                    },
                )
                g["request_count"] += 1
                g["prompt_tokens"] += int(r.get("prompt_tokens", 0))
                g["cached_tokens"] += int(r.get("cached_tokens", 0))
                g["completion_tokens"] += int(r.get("completion_tokens", 0))
                g["cost_nano"] += int(r.get("cost_nano", 0))
            return list(grouped.values())

    async def create_usage_webhook(
        self,
        user_id: UUID,
        url: str,
        secret: Optional[str],
        threshold_nano: int,
        workspace_id: Optional[UUID] = None,
    ) -> Dict[str, Any]:
        async with self._lock:
            webhook_id = uuid4()
            now = datetime.now(timezone.utc)
            row = {
                "id": webhook_id,
                "user_id": user_id,
                "workspace_id": workspace_id,
                "url": url,
                "secret": secret,
                "threshold_nano": threshold_nano,
                "fired": False,
                "fired_at": None,
                "fires": 0,
                "created_at": now,
            }
            self.usage_webhooks[webhook_id] = row
            return dict(row)

    async def get_usage_webhooks(
        self, user_id: UUID, workspace_id: Optional[UUID] = None
    ) -> List[Dict[str, Any]]:
        async with self._lock:
            return [
                dict(r)
                for r in self.usage_webhooks.values()
                if r["user_id"] == user_id and (workspace_id is None or r.get("workspace_id") == workspace_id)
            ]

    async def delete_usage_webhook(
        self, webhook_id: UUID, user_id: UUID, workspace_id: Optional[UUID] = None
    ) -> bool:
        async with self._lock:
            row = self.usage_webhooks.get(webhook_id)
            if not row or row["user_id"] != user_id or (workspace_id is not None and row.get("workspace_id") != workspace_id):
                return False
            del self.usage_webhooks[webhook_id]
            return True

    async def fire_usage_webhooks(self, key_id: UUID) -> List[Dict[str, Any]]:
        async with self._lock:
            key = self.api_keys.get(key_id)
            if not key:
                return []
            user_id = key["user_id"]
            spent = int(key.get("spent_nano", 0))
            now = datetime.now(timezone.utc)
            fired_events: List[Dict[str, Any]] = []
            for wh in self.usage_webhooks.values():
                if wh["user_id"] != user_id or wh["fired"]:
                    continue
                if spent < int(wh["threshold_nano"]):
                    continue
                wh["fired"] = True
                wh["fired_at"] = now
                wh["fires"] = int(wh.get("fires", 0)) + 1
                payload = {
                    "event_id": str(uuid4()),
                    "webhook_id": str(wh["id"]),
                    "key_id": str(key_id),
                    "event": "usage.threshold_crossed",
                    "spent_nano": spent,
                    "threshold_nano": int(wh["threshold_nano"]),
                    "timestamp": now.isoformat(),
                }
                body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
                secret = (wh.get("secret") or "").encode("utf-8")
                signature = hmac.new(secret, body, hashlib.sha256).hexdigest()
                event = {
                    "event_id": payload["event_id"],
                    "webhook_id": wh["id"],
                    "key_id": key_id,
                    "spent_nano": spent,
                    "threshold_nano": int(wh["threshold_nano"]),
                    "signature": signature,
                    "payload": payload,
                    "fired_at": now,
                }
                self.usage_webhook_fires.append(event)
                fired_events.append(event)
            return fired_events

    async def get_platform_stats(self) -> Dict[str, Any]:
        async with self._lock:
            now = datetime.now(timezone.utc)
            today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            total_users = len(self.users)
            total_keys = sum(1 for k in self.api_keys.values() if k["revoked_at"] is None)
            today_logs = [r for r in self.request_logs.values() if r["created_at"] >= today_start]
            requests_today = len(today_logs)
            spend_today_nano = sum(int(r["cost_nano"]) for r in today_logs)
            models: Dict[str, Dict[str, Any]] = {}
            providers: Dict[str, Dict[str, Any]] = {}
            for r in today_logs:
                for target, pkey in ((models, "public_model_id"), (providers, "provider_name")):
                    k = r[pkey]
                    g = target.setdefault(
                        k,
                        {pkey: k, "request_count": 0, "prompt_tokens": 0, "cached_tokens": 0, "completion_tokens": 0, "cost_nano": 0},
                    )
                    g["request_count"] += 1
                    g["prompt_tokens"] += int(r.get("prompt_tokens", 0))
                    g["cached_tokens"] += int(r.get("cached_tokens", 0))
                    g["completion_tokens"] += int(r.get("completion_tokens", 0))
                    g["cost_nano"] += int(r.get("cost_nano", 0))
            top_models = []
            for k, g in sorted(models.items(), key=lambda kv: kv[1]["cost_nano"], reverse=True)[:5]:
                top_models.append(
                    {
                        "public_model_id": k,
                        "request_count": g["request_count"],
                        "prompt_tokens": g["prompt_tokens"],
                        "cached_tokens": g["cached_tokens"],
                        "completion_tokens": g["completion_tokens"],
                        "cost_nano": g["cost_nano"],
                        "cost_usd": nano_to_usd_str(g["cost_nano"]),
                    }
                )
            top_providers = []
            for k, g in sorted(providers.items(), key=lambda kv: kv[1]["cost_nano"], reverse=True)[:5]:
                top_providers.append(
                    {
                        "provider_name": k,
                        "request_count": g["request_count"],
                        "prompt_tokens": g["prompt_tokens"],
                        "cached_tokens": g["cached_tokens"],
                        "completion_tokens": g["completion_tokens"],
                        "cost_nano": g["cost_nano"],
                        "cost_usd": nano_to_usd_str(g["cost_nano"]),
                    }
                )
            active_holds = sum(1 for h in self.usage_holds.values() if h["status"] == "HELD")
        return {
            "total_users": total_users,
            "total_keys": total_keys,
            "requests_today": requests_today,
            "spend_today_nano": spend_today_nano,
            "spend_today_usd": nano_to_usd_str(spend_today_nano),
            "top_models": top_models,
            "top_providers": top_providers,
            "active_holds": active_holds,
        }

class MockStripeCheckoutGateway:
    """In-memory mock for Stripe Checkout Session creation."""

    def __init__(self) -> None:
        self.created_sessions: List[Dict[str, Any]] = []
        self._counter = 0

    async def create_checkout_session(self, params: Dict[str, Any]) -> Dict[str, Any]:
        self._counter += 1
        sid = f"cs_test_{self._counter}"
        self.created_sessions.append(params)
        return {"id": sid, "url": f"https://checkout.stripe.test/pay/{sid}"}


@pytest.fixture
def test_settings() -> Settings:
    return Settings(
        app_env="test",
        api_key_pepper="test-pepper-32-bytes-minimum-12345678",
        admin_bootstrap_token="test-admin-secret",
        litellm_base_url="http://mock-litellm.internal:4000",
        litellm_master_key="sk-test-master",
        stripe_webhook_secret="whsec_test_secret_1234567890",
        default_max_tokens=512,
        run_migrations_on_startup=False,
    )


class MockLiteLLMTransport(httpx.AsyncBaseTransport):
    """Programmable mocked LiteLLM transport capturing every outbound payload for security assertions."""

    def __init__(self) -> None:
        self.recorded_requests: List[Dict[str, Any]] = []
        self.mode: str = "ok"  # ok | error_500 | timeout | missing_usage | cached | tools | json | slow_stream

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        self.recorded_requests.append({"headers": dict(request.headers), "body": body})

        if self.mode == "error_500":
            return httpx.Response(
                500,
                json={"error": {"message": "Upstream provider failure", "type": "api_error"}},
            )
        if self.mode == "timeout":
            raise httpx.ReadTimeout("Simulated upstream timeout", request=request)
        if self.mode == "missing_usage":
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-no-usage",
                    "object": "chat.completion",
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "Not delivered"},
                            "finish_reason": "stop",
                        }
                    ],
                },
            )

        url_path = request.url.path
        if url_path == "/v1/embeddings":
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "data": [{"object": "embedding", "embedding": [0.1, -0.2, 0.3], "index": 0}],
                    "model": body.get("model", "openai-text-embedding-3-small"),
                    "usage": {"prompt_tokens": 7, "total_tokens": 7},
                },
            )
        if url_path == "/v1/images/generations":
            response_format = body.get("response_format", "url")
            n = max(1, int(body.get("n", 1) or 1))
            items = []
            for _ in range(n):
                item = {"revised_prompt": "revised: " + str(body.get("prompt", ""))}
                if response_format == "b64_json":
                    item["b64_json"] = "base64-placeholder-image"
                else:
                    item["url"] = "https://placeholder.test/generated.png"
                items.append(item)
            return httpx.Response(200, json={"created": 1765929600, "data": items, "model": body.get("model", "openai/dall-e-3")})
        if url_path == "/v1/audio/speech":
            return httpx.Response(200, content=b"fake-speech-audio", headers={"content-type": "audio/mpeg"})
        if url_path == "/v1/audio/transcriptions":
            return httpx.Response(200, json={"text": "hello world", "language": "en", "duration": 5.5})
        if url_path == "/v1/rerank":
            docs = body.get("documents") or []
            results = [
                {"index": i, "relevance_score": round(1.0 - (i * 0.15), 2), "document": {"text": docs[i] if i < len(docs) else ""}}
                for i in range(len(docs))
            ]
            return httpx.Response(200, json={"id": "rerank-1", "results": results, "model": body.get("model", "cohere/rerank-v3.5")})
        if url_path == "/v1/videos":
            return httpx.Response(200, json={"id": "vid_abc_123", "status": "queued", "created": 1765929600, "model": body.get("model", "runway/gen-2")})
        if body.get("stream"):
            chunks = [
                'data: {"id":"chatcmpl-1","object":"chat.completion.chunk","created":1765929600,"model":"openai-gpt-5.4-mini","choices":[{"index":0,"delta":{"role":"assistant","content":"Hello"},"finish_reason":null}]}\n\n',
                'data: {"id":"chatcmpl-1","object":"chat.completion.chunk","created":1765929600,"model":"openai-gpt-5.4-mini","choices":[{"index":0,"delta":{"content":" world"},"finish_reason":null}]}\n\n',
                'data: {"id":"chatcmpl-1","object":"chat.completion.chunk","created":1765929600,"model":"openai-gpt-5.4-mini","choices":[{"index":0,"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":10,"completion_tokens":4,"total_tokens":14,"prompt_tokens_details":{"cached_tokens":4}}}\n\n',
                "data: [DONE]\n\n",
            ]

            class _MockSSEStream(httpx.AsyncByteStream):
                def __init__(self, slow: bool) -> None:
                    self._slow = slow

                async def __aiter__(self):
                    for idx, ch in enumerate(chunks):
                        if self._slow and idx >= 1:
                            await asyncio.sleep(0.05)
                        yield ch.encode("utf-8")

            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=_MockSSEStream(self.mode == "slow_stream"),
            )

        if self.mode == "tools":
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-tools",
                    "object": "chat.completion",
                    "created": 1765929600,
                    "model": body["model"],
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {"name": "get_weather", "arguments": '{"city":"Mumbai"}'},
                                    }
                                ],
                            },
                            "finish_reason": "tool_calls",
                        }
                    ],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 12, "total_tokens": 32},
                },
            )

        if self.mode == "json":
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-json",
                    "object": "chat.completion",
                    "created": 1765929600,
                    "model": body["model"],
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": '{"ok":true}'},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 15, "completion_tokens": 5, "total_tokens": 20},
                },
            )

        cached = 80 if self.mode == "cached" else 0
        prompt_toks = 100 if self.mode == "cached" else 20
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-ok",
                "object": "chat.completion",
                "created": 1765929600,
                "model": body["model"],
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "Pong"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": prompt_toks,
                    "completion_tokens": 10,
                    "total_tokens": prompt_toks + 10,
                    "prompt_tokens_details": {"cached_tokens": cached},
                },
            },
        )


@pytest_asyncio.fixture
async def gateway_env(test_settings: Settings, monkeypatch):
    # Ensure get_settings() returns test_settings across routers/deps
    monkeypatch.setattr("app.config.get_settings", lambda: test_settings)
    monkeypatch.setattr("app.deps.get_settings", lambda: test_settings)
    monkeypatch.setattr("app.routers.chat.get_settings", lambda: test_settings)
    monkeypatch.setattr("app.routers.keys.get_settings", lambda: test_settings)
    monkeypatch.setattr("app.routers.billing.get_settings", lambda: test_settings)
    monkeypatch.setattr("app.routers.batches.get_settings", lambda: test_settings)
    monkeypatch.setattr("app.routers.auth.get_settings", lambda: test_settings)
    monkeypatch.setattr("app.routers.dashboard.get_settings", lambda: test_settings)

    store = InMemoryLedgerStore()
    redis = fakeredis.aioredis.FakeRedis(decode_responses=False)
    transport = MockLiteLLMTransport()
    http_client = httpx.AsyncClient(transport=transport)
    stripe_mock = MockStripeCheckoutGateway()
    email_sender = RecordingEmailSender()

    app = create_app(
        settings=test_settings,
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
            yield {
                "app": app,
                "client": client,
                "store": store,
                "redis": redis,
                "transport": transport,
                "stripe_mock": stripe_mock,
                "email_sender": email_sender,
                "settings": test_settings,
            }
        finally:
            await client.aclose()
            await http_client.aclose()
            await redis.aclose()
