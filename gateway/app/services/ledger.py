"""PostgreSQL-backed append-only ledger, atomic holds, API key auth, and usage queries."""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import TYPE_CHECKING, Any, Dict, List, Optional
from uuid import UUID, uuid4

from app.schemas.openai import GatewayError
from app.security import (
    constant_time_compare,
    extract_key_prefix,
    generate_api_key,
    generate_opaque_token,
    hash_api_key,
    hash_opaque_token,
    hash_password,
    verify_password,
)
from app.services.pricing import ModelPrice


def _registry_rate_to_nano_per_token(value: Any) -> int:
    return int(
        (Decimal(str(value)) * Decimal(1_000_000_000)).to_integral_value(
            rounding=ROUND_HALF_UP
        )
    )

if TYPE_CHECKING:
    from psycopg_pool import AsyncConnectionPool


@dataclass(frozen=True)
class AuthContext:
    user_id: UUID
    email: str
    user_status: str
    key_id: UUID
    key_prefix: str
    key_name: str
    spend_limit_nano: Optional[int]
    spent_nano: int
    rpm_limit: int
    tpm_limit: int
    max_concurrent: int
    expires_at: Optional[datetime] = None
    allowed_models: Optional[List[str]] = None
    workspace_id: Optional[UUID] = None
    credit_limit_nano: Optional[int] = None


@dataclass(frozen=True)
class SessionUser:
    user_id: UUID
    email: str
    role: str
    status: str
    email_verified: bool
    default_routing_policy: str
    data_retention_days: int
    log_prompts: bool
    country_code: Optional[str]
    default_workspace_id: Optional[UUID] = None


@dataclass(frozen=True)
class WorkspaceContext:
    workspace_id: UUID
    user_id: UUID
    role: str
    name: str


@dataclass(frozen=True)
class ManagementKeyContext:
    key_id: UUID
    user_id: UUID
    name: str
    key_prefix: str
    rate_limit_daily: int


class PostgresLedgerStore:
    """Stateless async data access layer for Postgres ledger, keys, pricing, and usage."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self.pool = pool

    async def record_model_discoveries(self, models: List[Dict[str, Any]]) -> Dict[str, int]:
        """Store registry snapshots and calibrate only already-enabled matching deployments."""
        calibrated_prices = 0
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                for model in models:
                    await cur.execute(
                        """
                        INSERT INTO model_catalog_discoveries (
                            provider_name, upstream_model_id, litellm_model_id, api_surface, display_name,
                            catalog_source_url, pricing_source_url, terms_source_url, capabilities,
                            registry_pricing, registry_version
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s)
                        ON CONFLICT (provider_name, litellm_model_id, api_surface)
                        DO UPDATE SET
                            display_name = EXCLUDED.display_name,
                            catalog_source_url = EXCLUDED.catalog_source_url,
                            pricing_source_url = EXCLUDED.pricing_source_url,
                            terms_source_url = EXCLUDED.terms_source_url,
                            capabilities = EXCLUDED.capabilities,
                            registry_pricing = EXCLUDED.registry_pricing,
                            registry_version = EXCLUDED.registry_version,
                            last_seen_at = timezone('utc', now())
                        """,
                        (
                            model["provider_name"],
                            model["upstream_model_id"],
                            model["litellm_model_id"],
                            model["api_surface"],
                            model["display_name"],
                            model["catalog_source_url"],
                            model.get("pricing_source_url"),
                            model.get("terms_source_url"),
                            json.dumps(model.get("capabilities") or {}, separators=(",", ":")),
                            json.dumps(model.get("registry_pricing") or {}, separators=(",", ":")),
                            model.get("registry_version"),
                        ),
                    )
                    registry_pricing = model.get("registry_pricing") or {}
                    if (
                        "input_cost_per_token" not in registry_pricing
                        or "output_cost_per_token" not in registry_pricing
                    ):
                        continue
                    capabilities = model.get("capabilities") or {}
                    long_threshold = (
                        200_000
                        if any(
                            key.endswith("_above_200k_tokens")
                            for key in registry_pricing
                        )
                        else 272_000
                        if any(
                            key.endswith("_above_272k_tokens")
                            for key in registry_pricing
                        )
                        else None
                    )
                    long_input_key = (
                        f"input_cost_per_token_above_{long_threshold // 1000}k_tokens"
                        if long_threshold
                        else None
                    )
                    long_output_key = (
                        f"output_cost_per_token_above_{long_threshold // 1000}k_tokens"
                        if long_threshold
                        else None
                    )
                    max_input = capabilities.get("max_input_tokens")
                    max_output = capabilities.get("max_output_tokens") or capabilities.get("max_tokens")
                    try:
                        max_input = int(max_input) if max_input is not None else None
                        max_output = int(max_output) if max_output is not None else None
                    except (TypeError, ValueError):
                        max_input = None
                        max_output = None
                    context_window = (
                        max_input + max_output
                        if max_input is not None and max_output is not None
                        else None
                    )
                    supports_tools = capabilities.get("supports_function_calling")
                    supports_json = capabilities.get("supports_response_schema")
                    supports_cache = capabilities.get("supports_prompt_caching")
                    if not isinstance(supports_cache, bool):
                        supports_cache = any(
                            key in registry_pricing
                            for key in (
                                "cache_read_input_token_cost",
                                "cache_creation_input_token_cost",
                            )
                        )
                    supports_vision = capabilities.get("supports_vision")
                    supports_reasoning = capabilities.get("supports_reasoning")
                    await cur.execute(
                        """
                        UPDATE model_prices mp SET
                            input_nano_per_tok = %s,
                            output_nano_per_tok = %s,
                            cached_read_nano_per_tok = COALESCE(%s, mp.cached_read_nano_per_tok),
                            cache_write_5m_nano_per_tok = COALESCE(%s, mp.cache_write_5m_nano_per_tok),
                            cache_write_1h_nano_per_tok = COALESCE(%s, mp.cache_write_1h_nano_per_tok),
                            max_input_tokens = COALESCE(%s, mp.max_input_tokens),
                            max_output_tokens = COALESCE(%s, mp.max_output_tokens),
                            context_window = COALESCE(%s, mp.context_window),
                            long_context_threshold = COALESCE(%s, mp.long_context_threshold),
                            long_input_nano_per_tok = COALESCE(%s, mp.long_input_nano_per_tok),
                            long_output_nano_per_tok = COALESCE(%s, mp.long_output_nano_per_tok),
                            supports_tools = COALESCE(%s, mp.supports_tools),
                            supports_json_mode = COALESCE(%s, mp.supports_json_mode),
                            supports_caching = COALESCE(%s, mp.supports_caching),
                            supports_vision = COALESCE(%s, mp.supports_vision),
                            supports_reasoning = COALESCE(%s, mp.supports_reasoning),
                            catalog_source_url = %s,
                            pricing_source_url = %s,
                            verified_at = timezone('utc', now())
                        FROM provider_endpoints pe, price_versions pv
                        WHERE pe.public_model_id = mp.public_model_id
                          AND pe.provider_name = mp.provider_name
                          AND pe.is_enabled = TRUE
                          AND pe.health_status = 'healthy'
                          AND pv.id = mp.price_version_id
                          AND pv.is_active = TRUE
                          AND pv.effective_from <= timezone('utc', now())
                          AND (pv.effective_until IS NULL OR pv.effective_until > timezone('utc', now()))
                          AND mp.is_active = TRUE
                          AND mp.provider_name = %s
                          AND mp.upstream_model_id = %s
                        """,
                        (
                            _registry_rate_to_nano_per_token(registry_pricing["input_cost_per_token"]),
                            _registry_rate_to_nano_per_token(registry_pricing["output_cost_per_token"]),
                            _registry_rate_to_nano_per_token(registry_pricing["cache_read_input_token_cost"])
                            if "cache_read_input_token_cost" in registry_pricing else None,
                            _registry_rate_to_nano_per_token(registry_pricing["cache_creation_input_token_cost"])
                            if "cache_creation_input_token_cost" in registry_pricing else None,
                            _registry_rate_to_nano_per_token(registry_pricing["cache_creation_input_token_cost_above_1hr"])
                            if "cache_creation_input_token_cost_above_1hr" in registry_pricing else None,
                            max_input,
                            max_output,
                            context_window,
                            long_threshold,
                            _registry_rate_to_nano_per_token(registry_pricing[long_input_key])
                            if long_input_key and long_input_key in registry_pricing else None,
                            _registry_rate_to_nano_per_token(registry_pricing[long_output_key])
                            if long_output_key and long_output_key in registry_pricing else None,
                            supports_tools if isinstance(supports_tools, bool) else None,
                            supports_json if isinstance(supports_json, bool) else None,
                            supports_cache if isinstance(supports_cache, bool) else None,
                            supports_vision if isinstance(supports_vision, bool) else None,
                            supports_reasoning if isinstance(supports_reasoning, bool) else None,
                            model["catalog_source_url"],
                            model.get("pricing_source_url"),
                            model["provider_name"],
                            model["upstream_model_id"],
                        ),
                    )
                    calibrated_prices += max(0, cur.rowcount)
                await cur.execute(
                    """
                    INSERT INTO admin_audit_logs (
                        action, target_type, target_id, reason, after_state
                    )
                    VALUES (%s, %s, %s, %s, %s::jsonb)
                    """,
                    (
                        "model_catalog.discovery_sync",
                        "model_catalog",
                        "provider_batch",
                        "Recorded registry price and capability snapshots; calibrated matching healthy deployments; no models were activated.",
                        json.dumps({"recorded": len(models), "calibrated": calibrated_prices, "activated": 0}),
                    ),
                )
            await conn.commit()
        return {"recorded": len(models), "calibrated": calibrated_prices, "activated": 0}

    async def list_model_discoveries(
        self,
        provider_name: Optional[str],
        api_surface: Optional[str],
        review_status: Optional[str],
        limit: int,
        offset: int,
    ) -> List[Dict[str, Any]]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT provider_name, upstream_model_id, litellm_model_id, api_surface, display_name,
                           catalog_source_url, pricing_source_url, terms_source_url,
                           capabilities, registry_pricing, registry_version, review_status, review_notes,
                           first_seen_at, last_seen_at, reviewed_at
                    FROM model_catalog_discoveries
                    WHERE (%s IS NULL OR provider_name = %s)
                      AND (%s IS NULL OR api_surface = %s)
                      AND (%s IS NULL OR review_status = %s)
                    ORDER BY provider_name, api_surface, upstream_model_id
                    LIMIT %s OFFSET %s
                    """,
                    (
                        provider_name,
                        provider_name,
                        api_surface,
                        api_surface,
                        review_status,
                        review_status,
                        limit,
                        offset,
                    ),
                )
                return list(await cur.fetchall())

    async def list_public_model_discoveries(
        self, limit: int = 2000, offset: int = 0
    ) -> List[Dict[str, Any]]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT provider_name, upstream_model_id, litellm_model_id, api_surface,
                           display_name, catalog_source_url, pricing_source_url, review_status,
                           capabilities, registry_pricing, registry_version
                    FROM model_catalog_discoveries
                    WHERE review_status IN ('discovered', 'in_review')
                    ORDER BY provider_name, api_surface, upstream_model_id
                    LIMIT %s
                    OFFSET %s
                    """,
                    (limit, offset),
                )
                return list(await cur.fetchall())

    async def count_public_model_discoveries(self) -> int:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT COUNT(*)::int AS total
                    FROM model_catalog_discoveries
                    WHERE review_status IN ('discovered', 'in_review')
                    """
                )
                return int((await cur.fetchone())["total"])

    async def get_model_routing_performance(self, days: int = 14) -> List[Dict[str, Any]]:
        """Return persisted routing observations for priceable models over a recent window."""
        window_days = max(1, min(int(days), 90))
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT provider_name, public_model_id,
                           COUNT(*)::int AS request_count,
                           COUNT(*) FILTER (WHERE status_code BETWEEN 200 AND 299)::int AS success_count,
                           COUNT(*) FILTER (WHERE status_code = 429)::int AS error_429_count,
                           COUNT(*) FILTER (WHERE status_code >= 500)::int AS error_5xx_count,
                           COALESCE(SUM(GREATEST(latency_ms, 0)), 0)::bigint AS total_latency_ms,
                           COALESCE(SUM(GREATEST(COALESCE(ttft_ms, 0), 0)), 0)::bigint AS total_ttft_ms,
                           COUNT(ttft_ms)::int AS ttft_sample_count,
                           COALESCE(SUM(GREATEST(completion_tokens, 0)), 0)::bigint AS total_output_tokens
                    FROM request_logs
                    WHERE created_at >= timezone('utc', now()) - (%s * INTERVAL '1 day')
                    GROUP BY provider_name, public_model_id
                    """,
                    (window_days,),
                )
                return list(await cur.fetchall())

    async def review_model_discovery(
        self,
        provider_name: str,
        litellm_model_id: str,
        api_surface: str,
        review_status: str,
        review_notes: str,
    ) -> Dict[str, Any]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT upstream_model_id, review_status, review_notes
                    FROM model_catalog_discoveries
                    WHERE provider_name = %s AND litellm_model_id = %s AND api_surface = %s
                    FOR UPDATE
                    """,
                    (provider_name, litellm_model_id, api_surface),
                )
                previous = await cur.fetchone()
                if previous is None:
                    raise GatewayError(
                        status_code=404,
                        message="Discovered model was not found",
                        code="catalog_discovery_not_found",
                    )

                await cur.execute(
                    """
                    UPDATE model_catalog_discoveries
                    SET review_status = %s, review_notes = %s, reviewed_at = timezone('utc', now())
                    WHERE provider_name = %s AND litellm_model_id = %s AND api_surface = %s
                    """,
                    (review_status, review_notes, provider_name, litellm_model_id, api_surface),
                )
                before_state = {
                    "review_status": previous["review_status"],
                    "review_notes": previous["review_notes"],
                }
                after_state = {
                    "review_status": review_status,
                    "review_notes": review_notes,
                }
                await cur.execute(
                    """
                    INSERT INTO admin_audit_logs (
                        action, target_type, target_id, reason, before_state, after_state
                    )
                    VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb)
                    """,
                    (
                        "model_catalog.discovery_review",
                        "model_catalog_discovery",
                        f"{provider_name}:{litellm_model_id}:{api_surface}",
                        review_notes,
                        json.dumps(before_state),
                        json.dumps(after_state),
                    ),
                )
            await conn.commit()
        return {
            "provider_name": provider_name,
            "upstream_model_id": previous["upstream_model_id"],
            "litellm_model_id": litellm_model_id,
            "api_surface": api_surface,
            "review_status": review_status,
        }

    async def create_user(
        self,
        email: str,
        password: str,
        initial_credit_nano: int = 0,
        country_code: Optional[str] = None,
        verified: bool = True,
    ) -> Dict[str, Any]:
        pw_hash = hash_password(password)
        verified_at = datetime.now(timezone.utc) if verified else None
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("SELECT id FROM users WHERE email = %s", (email,))
                if await cur.fetchone():
                    raise GatewayError(
                        status_code=409,
                        message="A user with this email already exists",
                        error_type="invalid_request_error",
                        param="email",
                        code="duplicate_email",
                    )

                await cur.execute(
                    """
                    INSERT INTO users (email, email_verified_at, password_hash, country_code)
                    VALUES (%s, %s, %s, %s)
                    RETURNING id, email::text AS email, created_at
                    """,
                    (email, verified_at, pw_hash, country_code.upper() if country_code else None),
                )
                user = await cur.fetchone()
                user_id = user["id"]

                await cur.execute(
                    """
                    INSERT INTO account_balances (user_id, available_nano, held_nano, deficit_nano, currency)
                    VALUES (%s, %s, 0, 0, 'USD')
                    """,
                    (user_id, initial_credit_nano),
                )

                if initial_credit_nano > 0:
                    await cur.execute(
                        """
                        INSERT INTO ledger_entries (
                            user_id, entry_type, amount_nano, balance_after_nano,
                            reference_type, reference_id, idempotency_key, metadata
                        )
                        VALUES (%s, 'TOPUP', %s, %s, 'user_init', %s, %s, %s::jsonb)
                        """,
                        (
                            user_id,
                            initial_credit_nano,
                            initial_credit_nano,
                            str(user_id),
                            f"init-credit:{user_id}",
                            json.dumps({"source": "admin_bootstrap"}),
                        ),
                    )

                workspace_id = None
                if verified:
                    await cur.execute(
                        """
                        INSERT INTO workspaces (name, created_by)
                        VALUES ('Default Workspace', %s)
                        RETURNING id
                        """,
                        (user_id,),
                    )
                    workspace_id = (await cur.fetchone())["id"]
                    await cur.execute(
                        "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES (%s, %s, 'owner')",
                        (workspace_id, user_id),
                    )
                    await cur.execute(
                        "UPDATE users SET default_workspace_id = %s WHERE id = %s",
                        (workspace_id, user_id),
                    )
            await conn.commit()
        return {
            "user_id": user_id,
            "email": user["email"],
            "available_nano": initial_credit_nano,
            "default_workspace_id": workspace_id,
        }

    async def ensure_default_workspace(self, user_id: UUID) -> UUID:
        """Create a user's default workspace on their first successful sign-in."""
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT status, default_workspace_id FROM users WHERE id = %s FOR UPDATE",
                    (user_id,),
                )
                user = await cur.fetchone()
                if not user or user["status"] != "active":
                    raise GatewayError(
                        403, "Account is suspended or unavailable",
                        error_type="permission_error", code="account_inactive",
                    )
                workspace_id = user["default_workspace_id"]
                if workspace_id is None:
                    await cur.execute(
                        """
                        INSERT INTO workspaces (name, created_by)
                        VALUES ('Default Workspace', %s)
                        ON CONFLICT (created_by, name) DO UPDATE SET name = EXCLUDED.name
                        RETURNING id
                        """,
                        (user_id,),
                    )
                    workspace_id = (await cur.fetchone())["id"]
                    await cur.execute(
                        """
                        INSERT INTO workspace_members (workspace_id, user_id, role)
                        VALUES (%s, %s, 'owner')
                        ON CONFLICT (workspace_id, user_id) DO NOTHING
                        """,
                        (workspace_id, user_id),
                    )
                    await cur.execute(
                        "UPDATE users SET default_workspace_id = %s WHERE id = %s",
                        (workspace_id, user_id),
                    )
            await conn.commit()
        return workspace_id

    async def get_or_create_google_user(self, email: str, google_sub: str) -> UUID:
        """Link a verified Google identity to an account, or create its initial account."""
        from psycopg.errors import UniqueViolation

        normalized_email = email.strip().lower()
        now = datetime.now(timezone.utc)
        try:
            async with self.pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("SELECT id, status FROM users WHERE google_sub = %s FOR UPDATE", (google_sub,))
                    user = await cur.fetchone()
                    if user:
                        if user["status"] != "active":
                            raise GatewayError(
                                403, "Account is suspended or deleted",
                                error_type="permission_error", code="account_inactive",
                            )
                        await conn.commit()
                        return user["id"]

                    await cur.execute("SELECT id, google_sub, status FROM users WHERE email = %s FOR UPDATE", (normalized_email,))
                    user = await cur.fetchone()
                    if user:
                        if user["google_sub"] not in (None, google_sub):
                            raise GatewayError(
                                409, "This email is linked to another Google account",
                                error_type="authentication_error", code="oauth_identity_conflict",
                            )
                        if user["status"] != "active":
                            raise GatewayError(
                                403, "Account is suspended or deleted",
                                error_type="permission_error", code="account_inactive",
                            )
                        await cur.execute(
                            """
                            UPDATE users
                            SET google_sub = %s, email_verified_at = COALESCE(email_verified_at, %s), updated_at = %s
                            WHERE id = %s
                            """,
                            (google_sub, now, now, user["id"]),
                        )
                        await conn.commit()
                        return user["id"]

                    await cur.execute(
                        """
                        INSERT INTO users (email, email_verified_at, password_hash, google_sub)
                        VALUES (%s, %s, %s, %s)
                        ON CONFLICT (email) DO NOTHING
                        RETURNING id
                        """,
                        (normalized_email, now, hash_password(secrets.token_urlsafe(64)), google_sub),
                    )
                    created = await cur.fetchone()
                    if not created:
                        await cur.execute(
                            "SELECT id, google_sub, status FROM users WHERE email = %s FOR UPDATE",
                            (normalized_email,),
                        )
                        user = await cur.fetchone()
                        if not user or user["google_sub"] not in (None, google_sub):
                            raise GatewayError(
                                409, "This email is linked to another Google account",
                                error_type="authentication_error", code="oauth_identity_conflict",
                            )
                        if user["status"] != "active":
                            raise GatewayError(
                                403, "Account is suspended or deleted",
                                error_type="permission_error", code="account_inactive",
                            )
                        await cur.execute(
                            """
                            UPDATE users
                            SET google_sub = %s, email_verified_at = COALESCE(email_verified_at, %s), updated_at = %s
                            WHERE id = %s
                            """,
                            (google_sub, now, now, user["id"]),
                        )
                        await conn.commit()
                        return user["id"]

                    user_id = created["id"]
                    await cur.execute(
                        """
                        INSERT INTO account_balances (user_id, available_nano, held_nano, deficit_nano, currency)
                        VALUES (%s, 0, 0, 0, 'USD')
                        """,
                        (user_id,),
                    )
                    await cur.execute(
                        """
                        INSERT INTO workspaces (name, created_by)
                        VALUES ('Default Workspace', %s)
                        RETURNING id
                        """,
                        (user_id,),
                    )
                    workspace_id = (await cur.fetchone())["id"]
                    await cur.execute(
                        "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES (%s, %s, 'owner')",
                        (workspace_id, user_id),
                    )
                    await cur.execute("UPDATE users SET default_workspace_id = %s WHERE id = %s", (workspace_id, user_id))
                await conn.commit()
            return user_id
        except UniqueViolation as exc:
            raise GatewayError(
                409, "This Google account is already linked to another user",
                error_type="authentication_error", code="oauth_identity_conflict",
            ) from exc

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
        raw_key, key_prefix, key_hash = generate_api_key(pepper)
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("SELECT id, status, default_workspace_id FROM users WHERE id = %s", (user_id,))
                user = await cur.fetchone()
                if not user or user["status"] != "active":
                    raise GatewayError(
                        status_code=404,
                        message="Active user not found",
                        error_type="invalid_request_error",
                        param="user_id",
                        code="user_not_found",
                    )
                resolved_workspace_id = workspace_id or user["default_workspace_id"]
                await cur.execute(
                    """
                    SELECT role FROM workspace_members
                    WHERE workspace_id = %s AND user_id = %s
                    """,
                    (resolved_workspace_id, user_id),
                )
                membership = await cur.fetchone()
                if not membership:
                    raise GatewayError(403, "User is not a member of this workspace", code="workspace_access_denied")

                await cur.execute(
                    """
                    INSERT INTO api_keys (
                        user_id, workspace_id, name, key_prefix, key_hash, spend_limit_nano, credit_limit_nano,
                        rpm_limit, tpm_limit, max_concurrent, expires_at, allowed_models
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                    RETURNING id, user_id, name, key_prefix, spend_limit_nano, credit_limit_nano, rpm_limit, tpm_limit, max_concurrent
                    """,
                    (
                        user_id,
                        resolved_workspace_id,
                        name,
                        key_prefix,
                        key_hash,
                        spend_limit_nano,
                        credit_limit_nano,
                        rpm_limit,
                        tpm_limit,
                        max_concurrent,
                        expires_at,
                        json.dumps(allowed_models or []),
                    ),
                )
                row = await cur.fetchone()
            await conn.commit()

        return {
            "key_id": row["id"],
            "user_id": row["user_id"],
            "name": row["name"],
            "key_prefix": row["key_prefix"],
            "api_key": raw_key,
            "spend_limit_nano": row["spend_limit_nano"],
            "credit_limit_nano": row["credit_limit_nano"],
            "rpm_limit": row["rpm_limit"],
            "tpm_limit": row["tpm_limit"],
            "max_concurrent": row["max_concurrent"],
        }

    async def list_api_keys(
        self, user_id: UUID, workspace_id: Optional[UUID] = None
    ) -> List[Dict[str, Any]]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT id AS key_id, name, key_prefix, spend_limit_nano, spent_nano,
                           rpm_limit, tpm_limit, max_concurrent, expires_at, revoked_at,
                           last_used_at, created_at, allowed_models
                    FROM api_keys
                    WHERE (%s::uuid IS NOT NULL AND workspace_id = %s)
                       OR (%s::uuid IS NULL AND user_id = %s)
                    ORDER BY created_at DESC
                    """,
                    (workspace_id, workspace_id, workspace_id, user_id),
                )
                return list(await cur.fetchall())

    async def revoke_api_key(
        self, user_id: UUID, key_id: UUID, workspace_id: Optional[UUID] = None
    ) -> bool:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    UPDATE api_keys
                    SET revoked_at = timezone('utc', now())
                    WHERE id = %s
                      AND revoked_at IS NULL
                      AND ((%s::uuid IS NOT NULL AND workspace_id = %s)
                           OR (%s::uuid IS NULL AND user_id = %s))
                    RETURNING id
                    """,
                    (key_id, workspace_id, workspace_id, workspace_id, user_id),
                )
                row = await cur.fetchone()
            await conn.commit()
        return row is not None
    async def get_api_key_by_id(self, key_id: UUID) -> Optional[Dict[str, Any]]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT id, user_id, workspace_id, name, key_prefix, key_hash, spend_limit_nano,
                           credit_limit_nano, spent_nano, rpm_limit, tpm_limit, max_concurrent,
                           expires_at, revoked_at, last_used_at, created_at, allowed_models
                    FROM api_keys WHERE id = %s
                    """,
                    (key_id,),
                )
                return await cur.fetchone()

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
        sets = []
        params: List[Any] = []
        if spend_limit_nano is not None:
            sets.append("spend_limit_nano = %s"); params.append(spend_limit_nano)
        if credit_limit_nano is not None:
            sets.append("credit_limit_nano = %s"); params.append(credit_limit_nano)
        if allowed_models is not None:
            sets.append("allowed_models = %s::jsonb"); params.append(json.dumps(allowed_models))
        if expires_at is not None:
            sets.append("expires_at = %s"); params.append(expires_at)
        if revoked:
            sets.append("revoked_at = timezone('utc', now())")
        if not sets:
            return False
        params.extend([key_id, user_id])
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    f"UPDATE api_keys SET {', '.join(sets)} WHERE id = %s AND user_id = %s RETURNING id",
                    tuple(params),
                )
                row = await cur.fetchone()
            await conn.commit()
        return row is not None

    async def create_management_key(
        self,
        user_id: UUID,
        name: str,
        pepper: str,
        rate_limit_daily: int = 10000,
        expires_at: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        raw_key, key_prefix, key_hash = generate_api_key(pepper)
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("SELECT id, status FROM users WHERE id = %s", (user_id,))
                user = await cur.fetchone()
                if not user or user["status"] != "active":
                    raise GatewayError(404, "Active user not found", param="user_id", code="user_not_found")
                await cur.execute(
                    """
                    INSERT INTO management_keys (
                        user_id, name, key_prefix, key_hash, rate_limit_daily, expires_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s)
                    RETURNING id, user_id, name, key_prefix, rate_limit_daily, expires_at
                    """,
                    (user_id, name, key_prefix, key_hash, rate_limit_daily, expires_at),
                )
                row = await cur.fetchone()
            await conn.commit()
        return {
            "key_id": row["id"],
            "user_id": row["user_id"],
            "name": row["name"],
            "key_prefix": row["key_prefix"],
            "management_key": raw_key,
            "rate_limit_daily": row["rate_limit_daily"],
            "expires_at": row["expires_at"],
        }

    async def authenticate_management_key(self, raw_key: str, pepper: str) -> ManagementKeyContext:
        if not raw_key.startswith("sk-gw-") or len(raw_key) < 20:
            raise GatewayError(401, "Invalid API key format", error_type="authentication_error", code="invalid_api_key")
        prefix = extract_key_prefix(raw_key)
        candidate_hash = hash_api_key(raw_key, pepper)
        now = datetime.now(timezone.utc)
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT id, user_id, name, key_prefix, key_hash, rate_limit_daily, expires_at, revoked_at FROM management_keys WHERE key_prefix = %s",
                    (prefix,),
                )
                candidates = await cur.fetchall()
                matched = None
                for row in candidates:
                    if constant_time_compare(candidate_hash, bytes(row["key_hash"])):
                        matched = row
                        break
                if matched is None:
                    raise GatewayError(401, "Incorrect API key provided", error_type="authentication_error", code="invalid_api_key")
                if matched["revoked_at"] is not None:
                    raise GatewayError(401, "This management key has been revoked", error_type="authentication_error", code="api_key_revoked")
                if matched["expires_at"] is not None and matched["expires_at"] <= now:
                    raise GatewayError(401, "This management key has expired", error_type="authentication_error", code="api_key_expired")
                await cur.execute("UPDATE management_keys SET last_used_at = timezone('utc', now()) WHERE id = %s", (matched["id"],))
            await conn.commit()
        return ManagementKeyContext(
            key_id=matched["id"],
            user_id=matched["user_id"],
            name=matched["name"],
            key_prefix=matched["key_prefix"],
            rate_limit_daily=int(matched["rate_limit_daily"]),
        )

    async def list_management_keys(self, user_id: Optional[UUID] = None) -> List[Dict[str, Any]]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                if user_id is not None:
                    await cur.execute(
                        """
                        SELECT id, user_id, name, key_prefix, rate_limit_daily, expires_at, revoked_at,
                               last_used_at, created_at
                        FROM management_keys WHERE user_id = %s ORDER BY created_at DESC
                        """,
                        (user_id,),
                    )
                else:
                    await cur.execute(
                        """
                        SELECT id, user_id, name, key_prefix, rate_limit_daily, expires_at, revoked_at,
                               last_used_at, created_at
                        FROM management_keys ORDER BY created_at DESC
                        """
                    )
                return list(await cur.fetchall())

    async def revoke_management_key(self, key_id: UUID, user_id: Optional[UUID] = None) -> bool:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                if user_id is not None:
                    await cur.execute(
                        """
                        UPDATE management_keys SET revoked_at = timezone('utc', now())
                        WHERE id = %s AND revoked_at IS NULL AND user_id = %s RETURNING id
                        """,
                        (key_id, user_id),
                    )
                else:
                    await cur.execute(
                        """
                        UPDATE management_keys SET revoked_at = timezone('utc', now())
                        WHERE id = %s AND revoked_at IS NULL RETURNING id
                        """,
                        (key_id,),
                    )
                row = await cur.fetchone()
            await conn.commit()
        return row is not None

    async def increment_key_spent(self, key_id: UUID, cost: int) -> int:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "UPDATE api_keys SET spent_nano = spent_nano + %s WHERE id = %s RETURNING spent_nano",
                    (cost, key_id),
                )
                row = await cur.fetchone()
            await conn.commit()
        return int(row["spent_nano"]) if row else 0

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
        batch_id = uuid4()
        now = datetime.now(timezone.utc)
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO batches (
                        id, user_id, endpoint, input_file_id, completion_window, status,
                        created_at, request_counts, errors, output_file_id, metadata
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s::jsonb)
                    RETURNING id, user_id, endpoint, input_file_id, completion_window, status,
                              created_at, completed_at, request_counts, output_file_id, errors, metadata
                    """,
                    (
                        batch_id, user_id, endpoint, input_file_id, completion_window, status, now,
                        json.dumps(request_counts or {"completed": 0, "failed": 0, "total": 0}),
                        json.dumps(errors or {}),
                        output_file_id,
                        json.dumps(metadata or {}),
                    ),
                )
                row = await cur.fetchone()
            await conn.commit()
        return dict(row)

    async def get_batch(self, batch_id: UUID) -> Optional[Dict[str, Any]]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT id, user_id, endpoint, input_file_id, completion_window, status,
                           created_at, completed_at, request_counts, output_file_id, errors, metadata
                    FROM batches WHERE id = %s
                    """,
                    (batch_id,),
                )
                row = await cur.fetchone()
                return dict(row) if row else None

    async def list_batches(
        self, user_id: UUID, limit: int = 50, offset: int = 0
    ) -> List[Dict[str, Any]]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT id, user_id, endpoint, input_file_id, completion_window, status,
                           created_at, completed_at, request_counts, output_file_id, errors, metadata
                    FROM batches WHERE user_id = %s
                    ORDER BY created_at DESC
                    LIMIT %s OFFSET %s
                    """,
                    (user_id, limit, offset),
                )
                return [dict(r) for r in await cur.fetchall()]

    async def cancel_batch(self, batch_id: UUID, user_id: UUID) -> bool:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    UPDATE batches SET status = 'cancelled'
                    WHERE id = %s AND user_id = %s AND status IN ('validating', 'in_progress') RETURNING id
                    """,
                    (batch_id, user_id),
                )
                row = await cur.fetchone()
            await conn.commit()
        return row is not None

    async def set_batch_output_file(self, batch_id: UUID, output_file_id: UUID) -> None:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "UPDATE batches SET output_file_id = %s WHERE id = %s",
                    (output_file_id, batch_id),
                )
            await conn.commit()

    async def update_batch_completion(
        self,
        batch_id: UUID,
        status: str,
        completed_at: datetime,
        request_counts: Dict[str, int],
    ) -> None:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    UPDATE batches SET status = %s, completed_at = %s, request_counts = %s::jsonb
                    WHERE id = %s
                    """,
                    (status, completed_at, json.dumps(request_counts), batch_id),
                )
            await conn.commit()

    async def create_file(
        self,
        user_id: UUID,
        filename: str,
        purpose: str,
        content: bytes,
    ) -> Dict[str, Any]:
        file_id = uuid4()
        now = datetime.now(timezone.utc)
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO files (id, user_id, filename, purpose, content, bytes, created_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    RETURNING id, user_id, filename, purpose, bytes, created_at
                    """,
                    (file_id, user_id, filename, purpose, content, len(content), now),
                )
                row = await cur.fetchone()
            await conn.commit()
        return dict(row)

    async def get_file(self, file_id: UUID) -> Optional[Dict[str, Any]]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT id, user_id, filename, purpose, content, bytes, created_at FROM files WHERE id = %s",
                    (file_id,),
                )
                return await cur.fetchone()

    async def delete_file(self, file_id: UUID, user_id: UUID) -> bool:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "DELETE FROM files WHERE id = %s AND user_id = %s RETURNING id",
                    (file_id, user_id),
                )
                row = await cur.fetchone()
            await conn.commit()
        return row is not None

    async def authenticate_api_key(self, raw_key: str, pepper: str) -> AuthContext:
        if not raw_key.startswith("sk-gw-") or len(raw_key) < 20:
            raise GatewayError(
                status_code=401,
                message="Invalid API key format",
                error_type="authentication_error",
                code="invalid_api_key",
            )

        prefix = extract_key_prefix(raw_key)
        candidate_hash = hash_api_key(raw_key, pepper)
        now = datetime.now(timezone.utc)

        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT k.id AS key_id, k.user_id, k.workspace_id, k.name AS key_name, k.key_prefix,
                           k.key_hash, k.spend_limit_nano, k.credit_limit_nano, k.spent_nano, k.rpm_limit,
                           k.tpm_limit, k.max_concurrent, k.expires_at, k.revoked_at,
                           k.allowed_models,
                           u.email::text AS email, u.status AS user_status
                    FROM api_keys k
                    JOIN users u ON u.id = k.user_id
                    WHERE k.key_prefix = %s
                    """,
                    (prefix,),
                )
                candidates = await cur.fetchall()

                matched = None
                for row in candidates:
                    stored_hash = bytes(row["key_hash"])
                    if constant_time_compare(candidate_hash, stored_hash):
                        matched = row
                        break

                if matched is None:
                    raise GatewayError(
                        status_code=401,
                        message="Incorrect API key provided",
                        error_type="authentication_error",
                        code="invalid_api_key",
                    )

                if matched["revoked_at"] is not None:
                    raise GatewayError(
                        status_code=401,
                        message="This API key has been revoked",
                        error_type="authentication_error",
                        code="api_key_revoked",
                    )
                if matched["expires_at"] is not None and matched["expires_at"] <= now:
                    raise GatewayError(
                        status_code=401,
                        message="This API key has expired",
                        error_type="authentication_error",
                        code="api_key_expired",
                    )
                if matched["user_status"] != "active":
                    raise GatewayError(
                        status_code=403,
                        message="Account is suspended or inactive",
                        error_type="permission_error",
                        code="account_suspended",
                    )

                await cur.execute(
                    "UPDATE api_keys SET last_used_at = timezone('utc', now()) WHERE id = %s",
                    (matched["key_id"],),
                )
            await conn.commit()

        return AuthContext(
            user_id=matched["user_id"],
            email=matched["email"],
            user_status=matched["user_status"],
            key_id=matched["key_id"],
            key_prefix=matched["key_prefix"],
            key_name=matched["key_name"],
            spend_limit_nano=matched["spend_limit_nano"],
            credit_limit_nano=matched["credit_limit_nano"],
            spent_nano=matched["spent_nano"],
            rpm_limit=matched["rpm_limit"],
            tpm_limit=matched["tpm_limit"],
            max_concurrent=matched["max_concurrent"],
            expires_at=matched["expires_at"],
            allowed_models=list(matched.get("allowed_models") or []),
            workspace_id=matched["workspace_id"],
        )

    async def list_active_models(self) -> List[ModelPrice]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT DISTINCT ON (mp.public_model_id)
                        pv.id AS price_version_id,
                        pv.version_tag,
                        EXTRACT(EPOCH FROM pv.effective_from)::bigint AS created,
                        mp.public_model_id,
                        mp.display_name,
                        mp.provider_name,
                        mp.upstream_model_id,
                        pe.deployment_id AS litellm_model_id,
                        mp.context_window,
                        mp.max_input_tokens,
                        mp.max_output_tokens,
                        mp.long_context_threshold,
                        mp.input_nano_per_tok,
                        mp.output_nano_per_tok,
                        mp.cached_read_nano_per_tok,
                        mp.cache_write_5m_nano_per_tok,
                        mp.cache_write_1h_nano_per_tok,
                        mp.long_input_nano_per_tok,
                        mp.long_output_nano_per_tok,
                        mp.long_cached_read_nano_per_tok,
                        COALESCE(mp.markup_bps_override, pv.default_markup_bps) AS markup_bps,
                        mp.supports_tools,
                        mp.supports_json_mode,
                        mp.supports_caching,
                        mp.supports_vision,
                        mp.supports_reasoning
                    FROM model_prices mp
                    JOIN price_versions pv ON pv.id = mp.price_version_id
                    JOIN provider_endpoints pe
                        ON pe.public_model_id = mp.public_model_id AND pe.provider_name = mp.provider_name
                    WHERE pv.is_active = TRUE
                      AND pv.effective_from <= timezone('utc', now())
                      AND (pv.effective_until IS NULL OR pv.effective_until > timezone('utc', now()))
                      AND mp.is_active = TRUE
                      AND pe.is_enabled = TRUE
                      AND pe.health_status != 'down'
                    ORDER BY mp.public_model_id, COALESCE(pe.priority, 0) DESC, mp.input_nano_per_tok ASC
                    """
                )
                rows = await cur.fetchall()
        return [ModelPrice(**r) for r in rows]

    async def resolve_model_price(self, public_model_id: str) -> ModelPrice:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT
                        pv.id AS price_version_id,
                        pv.version_tag,
                        EXTRACT(EPOCH FROM pv.effective_from)::bigint AS created,
                        mp.public_model_id,
                        mp.display_name,
                        mp.provider_name,
                        mp.upstream_model_id,
                        pe.deployment_id AS litellm_model_id,
                        mp.context_window,
                        mp.max_input_tokens,
                        mp.max_output_tokens,
                        mp.long_context_threshold,
                        mp.input_nano_per_tok,
                        mp.output_nano_per_tok,
                        mp.cached_read_nano_per_tok,
                        mp.cache_write_5m_nano_per_tok,
                        mp.cache_write_1h_nano_per_tok,
                        mp.long_input_nano_per_tok,
                        mp.long_output_nano_per_tok,
                        mp.long_cached_read_nano_per_tok,
                        COALESCE(mp.markup_bps_override, pv.default_markup_bps) AS markup_bps,
                        mp.supports_tools,
                        mp.supports_json_mode,
                        mp.supports_caching,
                        mp.supports_vision,
                        mp.supports_reasoning
                    FROM model_prices mp
                    JOIN price_versions pv ON pv.id = mp.price_version_id
                    JOIN provider_endpoints pe
                        ON pe.public_model_id = mp.public_model_id AND pe.provider_name = mp.provider_name
                    WHERE mp.public_model_id = %s
                      AND pv.is_active = TRUE
                      AND pv.effective_from <= timezone('utc', now())
                      AND (pv.effective_until IS NULL OR pv.effective_until > timezone('utc', now()))
                      AND mp.is_active = TRUE
                      AND pe.is_enabled = TRUE
                      AND pe.health_status != 'down'
                    ORDER BY pv.effective_from DESC, COALESCE(pe.priority, 0) DESC
                    LIMIT 1
                    """,
                    (public_model_id,),
                )
                row = await cur.fetchone()
        if not row:
            raise GatewayError(
                status_code=404,
                message=f"Model '{public_model_id}' does not exist or has no healthy provider",
                error_type="invalid_request_error",
                param="model",
                code="model_not_found",
            )
        return ModelPrice(**row)

    async def acquire_hold(
        self,
        request_id: UUID,
        auth: AuthContext,
        price: ModelPrice,
        hold_nano: int,
        gateway_instance_id: str,
        expires_at: datetime,
    ) -> None:
        """Atomically reserve worst-case nano-USD hold without allowing overspend or key-limit breach."""
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                if auth.workspace_id is None:
                    raise GatewayError(403, "API key has no workspace", code="workspace_not_found")

                await cur.execute(
                    """
                    SELECT monthly_budget_nano, allowed_models
                    FROM workspaces WHERE id = %s FOR UPDATE
                    """,
                    (auth.workspace_id,),
                )
                workspace = await cur.fetchone()
                if not workspace:
                    await conn.rollback()
                    raise GatewayError(403, "API key workspace is unavailable", code="workspace_not_found")

                await cur.execute(
                    """
                    SELECT monthly_budget_nano, allowed_models
                    FROM users WHERE id = %s FOR UPDATE
                    """,
                    (auth.user_id,),
                )
                account = await cur.fetchone()
                await cur.execute(
                    """
                    SELECT allowed_models
                    FROM api_keys
                    WHERE id = %s AND workspace_id = %s AND revoked_at IS NULL
                    FOR UPDATE
                    """,
                    (auth.key_id, auth.workspace_id),
                )
                key_guardrails = await cur.fetchone()
                if not account or not key_guardrails:
                    await conn.rollback()
                    raise GatewayError(401, "API key is no longer active", code="api_key_revoked")

                key_allowed = list(key_guardrails["allowed_models"] or [])
                account_allowed = list(account["allowed_models"] or [])
                workspace_allowed = list(workspace["allowed_models"] or [])
                if key_allowed and price.public_model_id not in key_allowed:
                    await conn.rollback()
                    raise GatewayError(403, "Model is not allowed for this API key", code="model_not_allowed")
                if account_allowed and price.public_model_id not in account_allowed:
                    await conn.rollback()
                    raise GatewayError(403, "Model is not allowed for this account", code="model_not_allowed")
                if workspace_allowed and price.public_model_id not in workspace_allowed:
                    await conn.rollback()
                    raise GatewayError(403, "Model is not allowed for this workspace", code="model_not_allowed")

                month_start = datetime.now(timezone.utc).date().replace(day=1)
                budgets = (
                    ("account", auth.user_id, account["monthly_budget_nano"], "monthly_budget_exceeded"),
                    ("workspace", auth.workspace_id, workspace["monthly_budget_nano"], "workspace_budget_exceeded"),
                )
                for scope_type, scope_id, budget_nano, error_code in budgets:
                    await cur.execute(
                        """
                        INSERT INTO monthly_usage_counters (scope_type, scope_id, month)
                        VALUES (%s, %s, %s)
                        ON CONFLICT (scope_type, scope_id, month) DO NOTHING
                        """,
                        (scope_type, scope_id, month_start),
                    )
                    await cur.execute(
                        """
                        SELECT held_nano, spent_nano
                        FROM monthly_usage_counters
                        WHERE scope_type = %s AND scope_id = %s AND month = %s
                        FOR UPDATE
                        """,
                        (scope_type, scope_id, month_start),
                    )
                    counter = await cur.fetchone()
                    if budget_nano is not None and int(counter["held_nano"]) + int(counter["spent_nano"]) + hold_nano > int(budget_nano):
                        await conn.rollback()
                        message = "Workspace monthly budget exceeded" if scope_type == "workspace" else "Monthly account budget exceeded"
                        raise GatewayError(402, message, code=error_code)
                    await cur.execute(
                        """
                        UPDATE monthly_usage_counters
                        SET held_nano = held_nano + %s, updated_at = timezone('utc', now())
                        WHERE scope_type = %s AND scope_id = %s AND month = %s
                        """,
                        (hold_nano, scope_type, scope_id, month_start),
                    )

                # 1. Atomically reserve from account_balances
                await cur.execute(
                    """
                    UPDATE account_balances
                    SET available_nano = available_nano - %s,
                        held_nano      = held_nano + %s,
                        updated_at     = timezone('utc', now())
                    WHERE user_id = %s AND available_nano >= %s
                    RETURNING available_nano
                    """,
                    (hold_nano, hold_nano, auth.user_id, hold_nano),
                )
                bal_row = await cur.fetchone()
                if bal_row is None:
                    await conn.rollback()
                    raise GatewayError(
                        status_code=402,
                        message="Insufficient USD credit balance to cover worst-case request cost",
                        error_type="insufficient_quota",
                        code="insufficient_balance",
                    )

                # 2. Atomically check & reserve per-key spend limit
                await cur.execute(
                    """
                    UPDATE api_keys
                    SET spent_nano = spent_nano + %s
                    WHERE id = %s
                      AND workspace_id = %s
                      AND revoked_at IS NULL
                      AND (spend_limit_nano IS NULL OR spent_nano + %s <= spend_limit_nano)
                    RETURNING spent_nano
                    """,
                    (hold_nano, auth.key_id, auth.workspace_id, hold_nano),
                )
                key_row = await cur.fetchone()
                if key_row is None:
                    await conn.rollback()
                    raise GatewayError(
                        status_code=403,
                        message="API key spend limit exceeded",
                        error_type="insufficient_quota",
                        code="key_spend_limit_exceeded",
                    )

                # 3. Record usage_hold and immutable HOLD ledger entry
                await cur.execute(
                    """
                    INSERT INTO usage_holds (
                        request_id, user_id, workspace_id, api_key_id, public_model_id, provider_name,
                        price_version_id, hold_nano, status, gateway_instance_id, expires_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'HELD', %s, %s)
                    """,
                    (
                        request_id,
                        auth.user_id,
                        auth.workspace_id,
                        auth.key_id,
                        price.public_model_id,
                        price.provider_name,
                        price.price_version_id,
                        hold_nano,
                        gateway_instance_id,
                        expires_at,
                    ),
                )

                await cur.execute(
                    """
                    INSERT INTO ledger_entries (
                        user_id, entry_type, amount_nano, balance_after_nano,
                        reference_type, reference_id, idempotency_key, metadata
                    )
                    VALUES (%s, 'HOLD', %s, %s, 'request', %s, %s, %s::jsonb)
                    """,
                    (
                        auth.user_id,
                        -hold_nano,
                        bal_row["available_nano"],
                        str(request_id),
                        f"hold:{request_id}",
                        json.dumps({"model": price.public_model_id, "key_id": str(auth.key_id)}),
                    ),
                )
            await conn.commit()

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
        """Idempotently settle an in-flight hold exactly once. Returns True if settled now, False if already finalized."""
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT request_id, user_id, workspace_id, api_key_id, public_model_id,
                           provider_name, price_version_id, hold_nano, status, created_at
                    FROM usage_holds
                    WHERE request_id = %s
                    FOR UPDATE
                    """,
                    (request_id,),
                )
                hold = await cur.fetchone()
                if hold is None or hold["status"] != "HELD":
                    await conn.rollback()
                    return False

                hold_nano = int(hold["hold_nano"])
                actual_nano = max(0, actual_cost_nano)
                new_status = "RELEASED" if actual_nano == 0 else "SETTLED"
                month_start = hold["created_at"].date().replace(day=1)
                for scope_type, scope_id in (
                    ("account", hold["user_id"]),
                    ("workspace", hold["workspace_id"]),
                ):
                    await cur.execute(
                        """
                        INSERT INTO monthly_usage_counters (scope_type, scope_id, month)
                        VALUES (%s, %s, %s)
                        ON CONFLICT (scope_type, scope_id, month) DO NOTHING
                        """,
                        (scope_type, scope_id, month_start),
                    )
                    await cur.execute(
                        """
                        UPDATE monthly_usage_counters
                        SET held_nano = GREATEST(0, held_nano - %s),
                            spent_nano = spent_nano + %s,
                            updated_at = timezone('utc', now())
                        WHERE scope_type = %s AND scope_id = %s AND month = %s
                        """,
                        (hold_nano, actual_nano, scope_type, scope_id, month_start),
                    )

                # Lock balance row
                await cur.execute(
                    "SELECT available_nano, held_nano, deficit_nano FROM account_balances WHERE user_id = %s FOR UPDATE",
                    (hold["user_id"],),
                )
                bal = await cur.fetchone()
                avail = int(bal["available_nano"])
                held = int(bal["held_nano"])
                deficit = int(bal["deficit_nano"])

                new_held = max(0, held - hold_nano)
                if actual_nano <= hold_nano:
                    refund_nano = hold_nano - actual_nano
                    new_avail = avail + refund_nano
                    new_deficit = deficit
                else:
                    overage = actual_nano - hold_nano
                    if avail >= overage:
                        new_avail = avail - overage
                        new_deficit = deficit
                    else:
                        new_avail = 0
                        new_deficit = deficit + (overage - avail)

                await cur.execute(
                    """
                    UPDATE account_balances
                    SET available_nano = %s,
                        held_nano = %s,
                        deficit_nano = %s,
                        updated_at = timezone('utc', now())
                    WHERE user_id = %s
                    """,
                    (new_avail, new_held, new_deficit, hold["user_id"]),
                )

                await cur.execute(
                    """
                    UPDATE api_keys
                    SET spent_nano = GREATEST(0, spent_nano - %s + %s)
                    WHERE id = %s
                    """,
                    (hold_nano, actual_nano, hold["api_key_id"]),
                )

                await cur.execute(
                    """
                    UPDATE usage_holds
                    SET status = %s,
                        settled_nano = %s,
                        settled_at = timezone('utc', now())
                    WHERE request_id = %s
                    """,
                    (new_status, actual_nano, request_id),
                )

                if actual_nano == 0:
                    await cur.execute(
                        """
                        INSERT INTO ledger_entries (
                            user_id, entry_type, amount_nano, balance_after_nano,
                            reference_type, reference_id, idempotency_key, metadata
                        )
                        VALUES (%s, 'HOLD_RELEASE', %s, %s, 'request', %s, %s, %s::jsonb)
                        ON CONFLICT (idempotency_key) DO NOTHING
                        """,
                        (
                            hold["user_id"],
                            hold_nano,
                            new_avail,
                            str(request_id),
                            f"release:{request_id}",
                            json.dumps({"reason": error_code or "zero_output"}),
                        ),
                    )
                else:
                    delta = hold_nano - actual_nano
                    await cur.execute(
                        """
                        INSERT INTO ledger_entries (
                            user_id, entry_type, amount_nano, balance_after_nano,
                            reference_type, reference_id, idempotency_key, metadata
                        )
                        VALUES (%s, 'CHARGE', %s, %s, 'request', %s, %s, %s::jsonb)
                        ON CONFLICT (idempotency_key) DO NOTHING
                        """,
                        (
                            hold["user_id"],
                            delta,
                            new_avail,
                            str(request_id),
                            f"settle:{request_id}",
                            json.dumps(
                                {
                                    "hold_nano": hold_nano,
                                    "actual_nano": actual_nano,
                                    "client_disconnected": client_disconnected,
                                }
                            ),
                        ),
                    )

                await cur.execute(
                    """
                    INSERT INTO request_logs (
                        request_id, user_id, workspace_id, api_key_id, public_model_id, provider_name,
                        price_version_id, status_code, is_streaming, client_disconnected,
                        prompt_tokens, cached_tokens, cache_write_tokens,
                        cache_write_5m_tokens, cache_write_1h_tokens,
                        completion_tokens, reasoning_tokens, cost_nano,
                        latency_ms, ttft_ms, error_code, error_class, used_byok
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (request_id) DO NOTHING
                    """,
                    (
                        request_id,
                        hold["user_id"],
                        hold["workspace_id"],
                        hold["api_key_id"],
                        hold["public_model_id"],
                        hold["provider_name"],
                        hold["price_version_id"],
                        status_code,
                        is_streaming,
                        client_disconnected,
                        prompt_tokens,
                        cached_tokens,
                        cache_write_tokens,
                        cache_write_5m_tokens,
                        cache_write_1h_tokens,
                        completion_tokens,
                        reasoning_tokens,
                        actual_nano,
                        latency_ms,
                        ttft_ms,
                        error_code,
                        ("client_error" if 400 <= status_code < 500 else "gateway_error" if status_code >= 500 else None),
                        used_byok,
                    ),
                )
            await conn.commit()
        return True

    async def get_balance(self, auth: AuthContext) -> Dict[str, Any]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT available_nano, held_nano, deficit_nano, currency
                    FROM account_balances
                    WHERE user_id = %s
                    """,
                    (auth.user_id,),
                )
                bal = await cur.fetchone()
                await cur.execute(
                    "SELECT spend_limit_nano, spent_nano FROM api_keys WHERE id = %s",
                    (auth.key_id,),
                )
                key = await cur.fetchone()
        if not bal:
            raise GatewayError(status_code=404, message="Balance account not found", code="account_not_found")
        return {
            **bal,
            "spend_limit_nano": key["spend_limit_nano"] if key else auth.spend_limit_nano,
            "spent_nano": key["spent_nano"] if key else auth.spent_nano,
        }

    async def get_usage(
        self,
        user_id: UUID,
        from_utc: datetime,
        to_utc: datetime,
        limit: int = 50,
        workspace_id: Optional[UUID] = None,
    ) -> Dict[str, Any]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT
                        public_model_id,
                        COUNT(*)::int AS request_count,
                        COALESCE(SUM(prompt_tokens), 0)::bigint AS prompt_tokens,
                        COALESCE(SUM(cached_tokens), 0)::bigint AS cached_tokens,
                        COALESCE(SUM(completion_tokens), 0)::bigint AS completion_tokens,
                        COALESCE(SUM(cost_nano), 0)::bigint AS cost_nano
                    FROM request_logs
                    WHERE ((%s::uuid IS NULL AND user_id = %s)
                           OR (%s::uuid IS NOT NULL AND workspace_id = %s))
                      AND created_at >= %s AND created_at <= %s
                    GROUP BY public_model_id
                    ORDER BY cost_nano DESC
                    """,
                    (workspace_id, user_id, workspace_id, workspace_id, from_utc, to_utc),
                )
                by_model = list(await cur.fetchall())

                await cur.execute(
                    """
                    SELECT request_id, public_model_id, provider_name, status_code,
                           is_streaming, client_disconnected, prompt_tokens, cached_tokens,
                           completion_tokens, reasoning_tokens, cost_nano, latency_ms, created_at
                    FROM request_logs
                    WHERE ((%s::uuid IS NULL AND user_id = %s)
                           OR (%s::uuid IS NOT NULL AND workspace_id = %s))
                      AND created_at >= %s AND created_at <= %s
                    ORDER BY created_at DESC
                    LIMIT %s
                    """,
                    (workspace_id, user_id, workspace_id, workspace_id, from_utc, to_utc, limit),
                )
                recent = list(await cur.fetchall())
        return {"by_model": by_model, "recent_requests": recent}

    async def recover_expired_holds(self, limit: int = 100) -> int:
        """Recover orphaned HELD usage_holds past expires_at (e.g. after gateway crash/restart)."""
        recovered = 0
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT request_id, user_id, workspace_id, api_key_id, hold_nano, created_at
                    FROM usage_holds
                    WHERE status = 'HELD' AND expires_at < timezone('utc', now())
                    ORDER BY expires_at ASC
                    LIMIT %s
                    FOR UPDATE SKIP LOCKED
                    """,
                    (limit,),
                )
                expired = list(await cur.fetchall())
                for hold in expired:
                    req_id = hold["request_id"]
                    hold_nano = int(hold["hold_nano"])
                    month_start = hold["created_at"].date().replace(day=1)
                    for scope_type, scope_id in (
                        ("account", hold["user_id"]),
                        ("workspace", hold["workspace_id"]),
                    ):
                        await cur.execute(
                            """
                            UPDATE monthly_usage_counters
                            SET held_nano = GREATEST(0, held_nano - %s),
                                updated_at = timezone('utc', now())
                            WHERE scope_type = %s AND scope_id = %s AND month = %s
                            """,
                            (hold_nano, scope_type, scope_id, month_start),
                        )
                    await cur.execute(
                        "SELECT available_nano, held_nano FROM account_balances WHERE user_id = %s FOR UPDATE",
                        (hold["user_id"],),
                    )
                    bal = await cur.fetchone()
                    new_avail = int(bal["available_nano"]) + hold_nano
                    new_held = max(0, int(bal["held_nano"]) - hold_nano)
                    await cur.execute(
                        """
                        UPDATE account_balances
                        SET available_nano = %s, held_nano = %s, updated_at = timezone('utc', now())
                        WHERE user_id = %s
                        """,
                        (new_avail, new_held, hold["user_id"]),
                    )
                    await cur.execute(
                        "UPDATE api_keys SET spent_nano = GREATEST(0, spent_nano - %s) WHERE id = %s",
                        (hold_nano, hold["api_key_id"]),
                    )
                    await cur.execute(
                        """
                        UPDATE usage_holds
                        SET status = 'EXPIRED_RECOVERY', settled_nano = 0, settled_at = timezone('utc', now())
                        WHERE request_id = %s
                        """,
                        (req_id,),
                    )
                    await cur.execute(
                        """
                        INSERT INTO ledger_entries (
                            user_id, entry_type, amount_nano, balance_after_nano,
                            reference_type, reference_id, idempotency_key, metadata
                        )
                        VALUES (%s, 'HOLD_EXPIRE_RELEASE', %s, %s, 'request', %s, %s, %s::jsonb)
                        ON CONFLICT (idempotency_key) DO NOTHING
                        """,
                        (
                            hold["user_id"],
                            hold_nano,
                            new_avail,
                            str(req_id),
                            f"expire-release:{req_id}",
                            json.dumps({"reason": "crash_or_timeout_recovery"}),
                        ),
                    )
                    recovered += 1
            await conn.commit()
        return recovered

    async def get_user_billing_profile(self, user_id: UUID) -> Dict[str, Any]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT id, email::text AS email, email_verified_at, status, trust_tier, country_code
                    FROM users
                    WHERE id = %s
                    """,
                    (user_id,),
                )
                user = await cur.fetchone()
                if not user:
                    raise GatewayError(status_code=404, message="User not found", code="user_not_found")

                await cur.execute(
                    """
                    SELECT topup_fee_bps, topup_flat_nano
                    FROM price_versions
                    WHERE is_active = TRUE AND effective_from <= timezone('utc', now())
                    ORDER BY effective_from DESC
                    LIMIT 1
                    """
                )
                pv = await cur.fetchone()
        return {
            **user,
            "topup_fee_bps": int(pv["topup_fee_bps"]) if pv else 0,
            "topup_flat_nano": int(pv["topup_flat_nano"]) if pv else 0,
        }

    async def create_pending_payment(
        self,
        user_id: UUID,
        checkout_session_id: str,
        gross_cents: int,
        fee_cents: int,
        credit_nano: int,
        country_code: Optional[str],
    ) -> None:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO stripe_payments (
                        user_id, checkout_session_id, gross_cents, fee_cents, credit_nano, currency, status, country_code
                    )
                    VALUES (%s, %s, %s, %s, %s, 'USD', 'pending', %s)
                    ON CONFLICT (checkout_session_id) DO NOTHING
                    """,
                    (user_id, checkout_session_id, gross_cents, fee_cents, credit_nano, country_code),
                )
            await conn.commit()

    async def list_user_payments(self, user_id: UUID) -> List[Dict[str, Any]]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT id, checkout_session_id, payment_intent_id, charge_id,
                           gross_cents, tax_cents, fee_cents, credit_nano, refunded_nano,
                           currency, status, country_code, invoice_id, created_at
                    FROM stripe_payments
                    WHERE user_id = %s
                    ORDER BY created_at DESC
                    LIMIT 100
                    """,
                    (user_id,),
                )
                return list(await cur.fetchall())

    async def apply_stripe_event(self, event_id: str, event_type: str, payload_hash: str, data_obj: Dict[str, Any]) -> Dict[str, Any]:
        """Process Stripe webhook event idempotently inside a single ACID transaction."""
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO stripe_webhook_events (stripe_event_id, event_type, payload_hash)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (stripe_event_id) DO NOTHING
                    RETURNING stripe_event_id
                    """,
                    (event_id, event_type, payload_hash),
                )
                if await cur.fetchone() is None:
                    await conn.rollback()
                    return {"status": "duplicate", "event_id": event_id}

                result: Dict[str, Any] = {"status": "ignored", "event_id": event_id, "event_type": event_type}

                if event_type == "checkout.session.completed":
                    result = await self._handle_checkout_completed(cur, data_obj)
                elif event_type == "charge.refunded":
                    result = await self._handle_charge_refunded(cur, data_obj)
                elif event_type == "charge.dispute.created":
                    result = await self._handle_dispute_created(cur, data_obj)
                elif event_type == "charge.dispute.closed":
                    result = await self._handle_dispute_closed(cur, data_obj)

                if result.get("status") in {"payment_not_found", "dispute_not_found", "unpaid_pending"}:
                    await cur.execute(
                        "DELETE FROM stripe_webhook_events WHERE stripe_event_id = %s",
                        (event_id,),
                    )
                    result = {"status": "retry", "event_id": event_id}

            await conn.commit()
        return result

    async def _handle_checkout_completed(self, cur, session_obj: Dict[str, Any]) -> Dict[str, Any]:
        session_id = session_obj["id"]
        if session_obj.get("payment_status") != "paid":
            return {"status": "unpaid_pending", "session_id": session_id}

        await cur.execute(
            "SELECT * FROM stripe_payments WHERE checkout_session_id = %s FOR UPDATE",
            (session_id,),
        )
        pay = await cur.fetchone()
        if not pay:
            return {"status": "payment_not_found", "session_id": session_id}
        if pay["status"] != "pending":
            return {"status": "already_processed", "session_id": session_id}

        credit_nano = int(pay["credit_nano"])
        user_id = pay["user_id"]
        pi_id = session_obj.get("payment_intent")
        total_details = session_obj.get("total_details") or {}
        tax_cents = int(total_details.get("amount_tax") or 0)
        cust_details = session_obj.get("customer_details") or {}
        address = cust_details.get("address") or {}
        country = address.get("country") or pay["country_code"]
        tax_exempt = cust_details.get("tax_exempt")
        invoice_id = session_obj.get("invoice")

        await cur.execute(
            "SELECT available_nano FROM account_balances WHERE user_id = %s FOR UPDATE",
            (user_id,),
        )
        bal = await cur.fetchone()
        new_avail = int(bal["available_nano"]) + credit_nano
        await cur.execute(
            "UPDATE account_balances SET available_nano = %s, updated_at = timezone('utc', now()) WHERE user_id = %s",
            (new_avail, user_id),
        )
        await cur.execute(
            """
            UPDATE users
            SET trust_tier = CASE WHEN trust_tier = 'new' THEN 'verified_payer' ELSE trust_tier END,
                first_topup_at = COALESCE(first_topup_at, timezone('utc', now()))
            WHERE id = %s
            """,
            (user_id,),
        )
        await cur.execute(
            """
            UPDATE stripe_payments
            SET status = 'completed', payment_intent_id = %s, tax_cents = %s,
                country_code = %s, tax_exempt_status = %s, invoice_id = %s,
                updated_at = timezone('utc', now())
            WHERE id = %s
            """,
            (pi_id, tax_cents, country, tax_exempt, invoice_id, pay["id"]),
        )
        await cur.execute(
            """
            INSERT INTO ledger_entries (
                user_id, entry_type, amount_nano, balance_after_nano,
                reference_type, reference_id, idempotency_key, metadata
            )
            VALUES (%s, 'TOPUP', %s, %s, 'stripe_checkout', %s, %s, %s::jsonb)
            ON CONFLICT (idempotency_key) DO NOTHING
            """,
            (
                user_id,
                credit_nano,
                new_avail,
                session_id,
                f"stripe-topup:{session_id}",
                json.dumps(
                    {
                        "payment_intent": pi_id,
                        "tax_cents": tax_cents,
                        "country": country,
                        "gross_cents": int(pay["gross_cents"]),
                        "fee_cents": int(pay["fee_cents"]),
                    }
                ),
            ),
        )
        return {"status": "credited", "credit_nano": credit_nano, "session_id": session_id}

    async def _handle_charge_refunded(self, cur, charge_obj: Dict[str, Any]) -> Dict[str, Any]:
        charge_id = charge_obj["id"]
        pi_id = charge_obj.get("payment_intent")
        await cur.execute(
            """
            SELECT * FROM stripe_payments
            WHERE charge_id = %s OR payment_intent_id = %s
            FOR UPDATE
            """,
            (charge_id, pi_id),
        )
        pay = await cur.fetchone()
        if not pay:
            return {"status": "payment_not_found", "charge_id": charge_id}

        amount_total = max(1, int(charge_obj.get("amount") or pay["gross_cents"]))
        amount_refunded = max(0, int(charge_obj.get("amount_refunded") or 0))
        credit_nano = int(pay["credit_nano"])
        already_refunded = int(pay["refunded_nano"])
        target_refunded = min(credit_nano, (credit_nano * amount_refunded) // amount_total)
        delta_refund = max(0, target_refunded - already_refunded)
        if delta_refund == 0:
            return {"status": "no_refund_delta", "charge_id": charge_id}

        await cur.execute(
            "SELECT available_nano, deficit_nano FROM account_balances WHERE user_id = %s FOR UPDATE",
            (pay["user_id"],),
        )
        bal = await cur.fetchone()
        avail = int(bal["available_nano"])
        deficit = int(bal["deficit_nano"])
        if avail >= delta_refund:
            new_avail = avail - delta_refund
            new_deficit = deficit
        else:
            new_avail = 0
            new_deficit = deficit + (delta_refund - avail)

        await cur.execute(
            """
            UPDATE account_balances
            SET available_nano = %s, deficit_nano = %s, updated_at = timezone('utc', now())
            WHERE user_id = %s
            """,
            (new_avail, new_deficit, pay["user_id"]),
        )
        new_status = "refunded" if target_refunded >= credit_nano else "partially_refunded"
        await cur.execute(
            """
            UPDATE stripe_payments
            SET charge_id = COALESCE(charge_id, %s), refunded_nano = %s, status = %s, updated_at = timezone('utc', now())
            WHERE id = %s
            """,
            (charge_id, target_refunded, new_status, pay["id"]),
        )
        await cur.execute(
            """
            INSERT INTO ledger_entries (
                user_id, entry_type, amount_nano, balance_after_nano,
                reference_type, reference_id, idempotency_key, metadata
            )
            VALUES (%s, 'REFUND', %s, %s, 'stripe_charge', %s, %s, %s::jsonb)
            ON CONFLICT (idempotency_key) DO NOTHING
            """,
            (
                pay["user_id"],
                -delta_refund,
                new_avail,
                charge_id,
                f"stripe-refund:{charge_id}:{target_refunded}",
                json.dumps({"amount_refunded_cents": amount_refunded, "deficit_nano": new_deficit}),
            ),
        )
        return {"status": new_status, "debited_nano": delta_refund, "charge_id": charge_id}

    async def _handle_dispute_created(self, cur, dispute_obj: Dict[str, Any]) -> Dict[str, Any]:
        dispute_id = dispute_obj["id"]
        charge_id = dispute_obj.get("charge")
        pi_id = dispute_obj.get("payment_intent")
        await cur.execute(
            """
            SELECT * FROM stripe_payments
            WHERE charge_id = %s OR (payment_intent_id IS NOT NULL AND payment_intent_id = %s)
            FOR UPDATE
            """,
            (charge_id, pi_id),
        )
        pay = await cur.fetchone()
        if not pay:
            return {"status": "payment_not_found", "dispute_id": dispute_id}

        remaining_credit = max(0, int(pay["credit_nano"]) - int(pay["refunded_nano"]))
        gross_total = max(1, int(pay["gross_cents"]) + int(pay["tax_cents"]))
        dispute_cents = max(0, int(dispute_obj.get("amount") or gross_total))
        dispute_nano = min(remaining_credit, (int(pay["credit_nano"]) * dispute_cents) // gross_total)

        await cur.execute(
            """
            INSERT INTO stripe_disputes (stripe_dispute_id, charge_id, user_id, amount_nano, status, reason, tax_cents_unreversed)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (stripe_dispute_id) DO NOTHING
            RETURNING stripe_dispute_id
            """,
            (
                dispute_id,
                charge_id or "",
                pay["user_id"],
                dispute_nano,
                dispute_obj.get("status") or "needs_response",
                dispute_obj.get("reason"),
                int(pay["tax_cents"]),
            ),
        )
        if await cur.fetchone() is None:
            return {"status": "already_processed", "dispute_id": dispute_id}

        await cur.execute(
            "SELECT available_nano, deficit_nano FROM account_balances WHERE user_id = %s FOR UPDATE",
            (pay["user_id"],),
        )
        bal = await cur.fetchone()
        avail = int(bal["available_nano"])
        deficit = int(bal["deficit_nano"])
        if avail >= dispute_nano:
            new_avail = avail - dispute_nano
            new_deficit = deficit
        else:
            new_avail = 0
            new_deficit = deficit + (dispute_nano - avail)

        await cur.execute(
            """
            UPDATE account_balances
            SET available_nano = %s, deficit_nano = %s, updated_at = timezone('utc', now())
            WHERE user_id = %s
            """,
            (new_avail, new_deficit, pay["user_id"]),
        )
        await cur.execute("UPDATE users SET status = 'suspended' WHERE id = %s", (pay["user_id"],))
        await cur.execute(
            "UPDATE stripe_payments SET charge_id = COALESCE(charge_id, %s), status = 'disputed', updated_at = timezone('utc', now()) WHERE id = %s",
            (charge_id, pay["id"]),
        )
        await cur.execute(
            """
            INSERT INTO ledger_entries (
                user_id, entry_type, amount_nano, balance_after_nano,
                reference_type, reference_id, idempotency_key, metadata
            )
            VALUES (%s, 'DISPUTE_DEBIT', %s, %s, 'stripe_dispute', %s, %s, %s::jsonb)
            ON CONFLICT (idempotency_key) DO NOTHING
            """,
            (
                pay["user_id"],
                -dispute_nano,
                new_avail,
                dispute_id,
                f"stripe-dispute-created:{dispute_id}",
                json.dumps({"reason": dispute_obj.get("reason"), "deficit_nano": new_deficit}),
            ),
        )
        return {"status": "dispute_debited", "dispute_id": dispute_id, "debited_nano": dispute_nano}

    async def _handle_dispute_closed(self, cur, dispute_obj: Dict[str, Any]) -> Dict[str, Any]:
        dispute_id = dispute_obj["id"]
        outcome = dispute_obj.get("status")
        await cur.execute(
            "SELECT * FROM stripe_disputes WHERE stripe_dispute_id = %s FOR UPDATE",
            (dispute_id,),
        )
        disp = await cur.fetchone()
        if not disp:
            return {"status": "dispute_not_found", "dispute_id": dispute_id}
        if disp["closed_at"] is not None:
            return {"status": "already_processed", "dispute_id": dispute_id}

        await cur.execute(
            "UPDATE stripe_disputes SET status = %s, closed_at = timezone('utc', now()) WHERE stripe_dispute_id = %s",
            (outcome, dispute_id),
        )

        if outcome == "won":
            amount_nano = int(disp["amount_nano"])
            await cur.execute(
                "SELECT available_nano, deficit_nano FROM account_balances WHERE user_id = %s FOR UPDATE",
                (disp["user_id"],),
            )
            bal = await cur.fetchone()
            avail = int(bal["available_nano"])
            deficit = int(bal["deficit_nano"])
            if deficit >= amount_nano:
                new_deficit = deficit - amount_nano
                new_avail = avail
            else:
                new_avail = avail + (amount_nano - deficit)
                new_deficit = 0

            await cur.execute(
                """
                UPDATE account_balances
                SET available_nano = %s, deficit_nano = %s, updated_at = timezone('utc', now())
                WHERE user_id = %s
                """,
                (new_avail, new_deficit, disp["user_id"]),
            )
            await cur.execute(
                """
                INSERT INTO ledger_entries (
                    user_id, entry_type, amount_nano, balance_after_nano,
                    reference_type, reference_id, idempotency_key, metadata
                )
                VALUES (%s, 'DISPUTE_REVERSAL', %s, %s, 'stripe_dispute', %s, %s, %s::jsonb)
                ON CONFLICT (idempotency_key) DO NOTHING
                """,
                (
                    disp["user_id"],
                    amount_nano,
                    new_avail,
                    dispute_id,
                    f"stripe-dispute-won:{dispute_id}",
                    json.dumps({"charge_id": disp["charge_id"]}),
                ),
            )
            await cur.execute(
                """
                SELECT COUNT(*)::int AS open_cnt
                FROM stripe_disputes
                WHERE user_id = %s AND closed_at IS NULL
                """,
                (disp["user_id"],),
            )
            open_cnt = int((await cur.fetchone())["open_cnt"])
            if open_cnt == 0 and new_deficit == 0:
                await cur.execute("UPDATE users SET status = 'active' WHERE id = %s", (disp["user_id"],))
            return {"status": "dispute_won_reversed", "dispute_id": dispute_id, "reversed_nano": amount_nano}

        return {
            "status": f"dispute_closed_{outcome}",
            "dispute_id": dispute_id,
            "tax_cents_unreversed": int(disp["tax_cents_unreversed"]),
        }

    async def get_daily_provider_costs(self, report_date) -> List[Dict[str, Any]]:
        """Aggregate UTC daily platform-key request costs per provider for invoice reconciliation."""
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT
                        rl.provider_name,
                        COUNT(*)::int AS request_count,
                        COALESCE(SUM(rl.cost_nano), 0)::bigint AS gateway_billed_nano,
                        COALESCE(SUM(
                            (
                                rl.prompt_tokens
                                - LEAST(rl.cached_tokens, rl.prompt_tokens)
                                - LEAST(
                                    rl.cache_write_tokens,
                                    rl.prompt_tokens - LEAST(rl.cached_tokens, rl.prompt_tokens)
                                )
                            ) * rates.input_rate
                            + LEAST(rl.cached_tokens, rl.prompt_tokens) * rates.cached_rate
                            + writes.write_5m_tokens * rates.cache_write_5m_rate
                            + writes.write_1h_tokens * rates.cache_write_1h_rate
                            + writes.unclassified_tokens * GREATEST(
                                rates.cache_write_5m_rate,
                                rates.cache_write_1h_rate
                            )
                            + rl.completion_tokens * rates.output_rate
                        ), 0)::bigint AS gateway_base_cost_nano
                    FROM request_logs rl
                    JOIN model_prices mp
                      ON mp.price_version_id = rl.price_version_id
                     AND mp.public_model_id = rl.public_model_id
                     AND mp.provider_name = rl.provider_name
                    CROSS JOIN LATERAL (
                        SELECT
                            CASE
                                WHEN mp.long_context_threshold IS NOT NULL
                                 AND rl.prompt_tokens > mp.long_context_threshold
                                THEN COALESCE(mp.long_input_nano_per_tok, mp.input_nano_per_tok)
                                ELSE mp.input_nano_per_tok
                            END AS input_rate,
                            CASE
                                WHEN mp.long_context_threshold IS NOT NULL
                                 AND rl.prompt_tokens > mp.long_context_threshold
                                THEN COALESCE(mp.long_cached_read_nano_per_tok, mp.cached_read_nano_per_tok)
                                ELSE mp.cached_read_nano_per_tok
                            END AS cached_rate,
                            COALESCE(
                                NULLIF(mp.cache_write_5m_nano_per_tok, 0),
                                CASE
                                    WHEN mp.long_context_threshold IS NOT NULL
                                     AND rl.prompt_tokens > mp.long_context_threshold
                                    THEN COALESCE(mp.long_input_nano_per_tok, mp.input_nano_per_tok)
                                    ELSE mp.input_nano_per_tok
                                END
                            ) AS cache_write_5m_rate,
                            COALESCE(
                                NULLIF(mp.cache_write_1h_nano_per_tok, 0),
                                CASE
                                    WHEN mp.long_context_threshold IS NOT NULL
                                     AND rl.prompt_tokens > mp.long_context_threshold
                                    THEN COALESCE(mp.long_input_nano_per_tok, mp.input_nano_per_tok)
                                    ELSE mp.input_nano_per_tok
                                END
                            ) AS cache_write_1h_rate,
                            CASE
                                WHEN mp.long_context_threshold IS NOT NULL
                                 AND rl.prompt_tokens > mp.long_context_threshold
                                THEN COALESCE(mp.long_output_nano_per_tok, mp.output_nano_per_tok)
                                ELSE mp.output_nano_per_tok
                            END AS output_rate
                    ) rates
                    CROSS JOIN LATERAL (
                        SELECT GREATEST(
                            0,
                            rl.prompt_tokens - LEAST(rl.cached_tokens, rl.prompt_tokens)
                        ) AS write_budget
                    ) capacity
                    CROSS JOIN LATERAL (
                        SELECT
                            LEAST(GREATEST(rl.cache_write_5m_tokens, 0), capacity.write_budget)
                                AS write_5m_tokens,
                            LEAST(
                                GREATEST(rl.cache_write_1h_tokens, 0),
                                GREATEST(
                                    capacity.write_budget
                                    - LEAST(GREATEST(rl.cache_write_5m_tokens, 0), capacity.write_budget),
                                    0
                                )
                            ) AS write_1h_tokens
                    ) known_writes
                    CROSS JOIN LATERAL (
                        SELECT
                            known_writes.write_5m_tokens,
                            known_writes.write_1h_tokens,
                            LEAST(
                                GREATEST(
                                    rl.cache_write_tokens
                                    - rl.cache_write_5m_tokens
                                    - rl.cache_write_1h_tokens,
                                    0
                                ),
                                GREATEST(
                                    capacity.write_budget
                                    - known_writes.write_5m_tokens
                                    - known_writes.write_1h_tokens,
                                    0
                                )
                            ) AS unclassified_tokens
                    ) writes
                    WHERE rl.used_byok = FALSE
                      AND rl.created_at >= (%s::date::timestamp AT TIME ZONE 'UTC')
                      AND rl.created_at < ((%s::date + 1)::timestamp AT TIME ZONE 'UTC')
                    GROUP BY rl.provider_name
                    """,
                    (report_date, report_date),
                )
                return list(await cur.fetchall())

    async def upsert_reconciliation_report(
        self,
        provider_name: str,
        report_date,
        gateway_base_cost_nano: int,
        gateway_billed_nano: int,
        provider_invoice_nano: int,
        delta_nano: int,
        status: str,
        details: Dict[str, Any],
    ) -> Dict[str, Any]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO reconciliation_reports (
                        provider_name, report_date, gateway_base_cost_nano, gateway_billed_nano,
                        provider_invoice_nano, delta_nano, status, details
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                    ON CONFLICT (provider_name, report_date) DO UPDATE
                    SET gateway_base_cost_nano = EXCLUDED.gateway_base_cost_nano,
                        gateway_billed_nano = EXCLUDED.gateway_billed_nano,
                        provider_invoice_nano = EXCLUDED.provider_invoice_nano,
                        delta_nano = EXCLUDED.delta_nano,
                        status = EXCLUDED.status,
                        details = EXCLUDED.details
                    RETURNING id, provider_name, report_date, gateway_base_cost_nano,
                              gateway_billed_nano, provider_invoice_nano, delta_nano, status, created_at
                    """,
                    (
                        provider_name,
                        report_date,
                        gateway_base_cost_nano,
                        gateway_billed_nano,
                        provider_invoice_nano,
                        delta_nano,
                        status,
                        json.dumps(details),
                    ),
                )
                row = await cur.fetchone()
            await conn.commit()
        return row

    async def list_reconciliation_reports(self, limit: int = 30) -> List[Dict[str, Any]]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT id, provider_name, report_date, gateway_base_cost_nano,
                           gateway_billed_nano, provider_invoice_nano, delta_nano,
                           status, details, created_at
                    FROM reconciliation_reports
                    ORDER BY report_date DESC, provider_name ASC
                    LIMIT %s
                    """,
                    (limit,),
                )
                return list(await cur.fetchall())

    # --- Phase 3: Web Auth, Sessions, Dashboard Usage & GDPR ---

    async def create_email_token(self, user_id: UUID, purpose: str, ttl_hours: int) -> str:
        raw_token, token_hash = generate_opaque_token()
        expires_at = datetime.now(timezone.utc) + timedelta(hours=ttl_hours)
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO email_tokens (user_id, token_hash, purpose, expires_at)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (user_id, token_hash, purpose, expires_at),
                )
            await conn.commit()
        return raw_token

    async def create_password_reset_token_for_email(self, email: str, ttl_hours: int = 1) -> Optional[str]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("SELECT id, status FROM users WHERE email = %s", (email,))
                user = await cur.fetchone()
                if not user or user["status"] != "active":
                    return None
        return await self.create_email_token(user["id"], "reset_password", ttl_hours=ttl_hours)

    async def verify_email_with_token(self, raw_token: str) -> UUID:
        token_hash = hash_opaque_token(raw_token)
        now = datetime.now(timezone.utc)
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT id, user_id, expires_at, used_at
                    FROM email_tokens
                    WHERE token_hash = %s AND purpose = 'verify_email'
                    FOR UPDATE
                    """,
                    (token_hash,),
                )
                tok = await cur.fetchone()
                if not tok or tok["used_at"] is not None or tok["expires_at"] <= now:
                    raise GatewayError(400, "Invalid or expired verification token", code="invalid_token")
                await cur.execute("UPDATE email_tokens SET used_at = %s WHERE id = %s", (now, tok["id"]))
                await cur.execute(
                    "UPDATE users SET email_verified_at = COALESCE(email_verified_at, %s), updated_at = %s WHERE id = %s",
                    (now, now, tok["user_id"]),
                )
            await conn.commit()
        return tok["user_id"]

    async def reset_password_with_token(self, raw_token: str, new_password: str) -> UUID:
        token_hash = hash_opaque_token(raw_token)
        now = datetime.now(timezone.utc)
        new_pw_hash = hash_password(new_password)
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT id, user_id, expires_at, used_at
                    FROM email_tokens
                    WHERE token_hash = %s AND purpose = 'reset_password'
                    FOR UPDATE
                    """,
                    (token_hash,),
                )
                tok = await cur.fetchone()
                if not tok or tok["used_at"] is not None or tok["expires_at"] <= now:
                    raise GatewayError(400, "Invalid or expired password reset token", code="invalid_token")
                await cur.execute("UPDATE email_tokens SET used_at = %s WHERE id = %s", (now, tok["id"]))
                await cur.execute(
                    "UPDATE users SET password_hash = %s, updated_at = %s WHERE id = %s",
                    (new_pw_hash, now, tok["user_id"]),
                )
                await cur.execute(
                    "UPDATE user_sessions SET revoked_at = %s WHERE user_id = %s AND revoked_at IS NULL",
                    (now, tok["user_id"]),
                )
            await conn.commit()
        return tok["user_id"]

    async def authenticate_user_password(self, email: str, password: str) -> SessionUser:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT id, email::text AS email, password_hash, role, status, email_verified_at,
                           default_routing_policy, data_retention_days, log_prompts, country_code,
                           default_workspace_id
                    FROM users
                    WHERE email = %s
                    """,
                    (email,),
                )
                row = await cur.fetchone()

        if not row or not verify_password(password, row["password_hash"]):
            raise GatewayError(401, "Invalid email or password", error_type="authentication_error", code="invalid_credentials")
        if row["status"] != "active":
            raise GatewayError(403, "Account is suspended or deleted", error_type="permission_error", code="account_inactive")

        return SessionUser(
            user_id=row["id"],
            email=row["email"],
            role=row["role"],
            status=row["status"],
            email_verified=row["email_verified_at"] is not None,
            default_routing_policy=row["default_routing_policy"],
            data_retention_days=int(row["data_retention_days"]),
            log_prompts=bool(row["log_prompts"]),
            country_code=row["country_code"],
            default_workspace_id=row["default_workspace_id"],
        )

    async def create_session(self, user_id: UUID, ttl_hours: int = 168) -> str:
        raw_session, session_hash = generate_opaque_token()
        expires_at = datetime.now(timezone.utc) + timedelta(hours=ttl_hours)
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "INSERT INTO user_sessions (user_id, session_hash, expires_at) VALUES (%s, %s, %s)",
                    (user_id, session_hash, expires_at),
                )
            await conn.commit()
        return raw_session

    async def list_workspaces(self, user_id: UUID) -> List[Dict[str, Any]]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT w.id AS workspace_id, w.name, wm.role,
                           (u.default_workspace_id = w.id) AS is_default
                    FROM workspace_members wm
                    JOIN workspaces w ON w.id = wm.workspace_id
                    JOIN users u ON u.id = wm.user_id
                    WHERE wm.user_id = %s
                    ORDER BY is_default DESC, w.name, w.id
                    """,
                    (user_id,),
                )
                return list(await cur.fetchall())

    async def create_workspace(self, user_id: UUID, name: str) -> Dict[str, Any]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT 1 FROM workspaces WHERE created_by = %s AND name = %s",
                    (user_id, name),
                )
                if await cur.fetchone():
                    raise GatewayError(409, "A workspace with that name already exists", code="workspace_name_taken")
                await cur.execute(
                    """
                    INSERT INTO workspaces (name, created_by)
                    VALUES (%s, %s)
                    RETURNING id AS workspace_id, name
                    """,
                    (name, user_id),
                )
                row = await cur.fetchone()
                await cur.execute(
                    """
                    INSERT INTO workspace_members (workspace_id, user_id, role)
                    VALUES (%s, %s, 'owner')
                    """,
                    (row["workspace_id"], user_id),
                )
            await conn.commit()
        return {**row, "role": "owner", "is_default": False}

    async def list_workspace_byok(self, workspace_id: UUID) -> List[Dict[str, Any]]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT provider_name, created_at, updated_at
                    FROM workspace_byok_keys WHERE workspace_id = %s
                    ORDER BY provider_name
                    """,
                    (workspace_id,),
                )
                return list(await cur.fetchall())

    async def get_workspace_byok_secret(
        self, workspace_id: UUID, provider_name: str
    ) -> Optional[bytes]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT secret_ciphertext
                    FROM workspace_byok_keys
                    WHERE workspace_id = %s AND provider_name = %s
                    """,
                    (workspace_id, provider_name),
                )
                row = await cur.fetchone()
        return row["secret_ciphertext"] if row else None

    async def update_workspace_byok_only(
        self, workspace_id: UUID, enabled: bool
    ) -> Dict[str, Any]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    UPDATE workspaces
                    SET byok_only = %s, updated_at = timezone('utc', now())
                    WHERE id = %s
                    """,
                    (enabled, workspace_id),
                )
            await conn.commit()
        return await self.get_workspace_settings(workspace_id)

    async def save_workspace_byok(
        self, workspace_id: UUID, provider_name: str, secret_ciphertext: bytes
    ) -> Dict[str, Any]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO workspace_byok_keys (workspace_id, provider_name, secret_ciphertext)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (workspace_id, provider_name) DO UPDATE SET
                        secret_ciphertext = EXCLUDED.secret_ciphertext,
                        updated_at = timezone('utc', now())
                    RETURNING provider_name, created_at, updated_at
                    """,
                    (workspace_id, provider_name, secret_ciphertext),
                )
                row = await cur.fetchone()
            await conn.commit()
        return row

    async def delete_workspace_byok(self, workspace_id: UUID, provider_name: str) -> bool:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "DELETE FROM workspace_byok_keys WHERE workspace_id = %s AND provider_name = %s RETURNING id",
                    (workspace_id, provider_name),
                )
                row = await cur.fetchone()
            await conn.commit()
        return row is not None

    async def list_workspace_files(self, workspace_id: UUID) -> List[Dict[str, Any]]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT id, filename, content_type, size_bytes, status, created_at
                    FROM workspace_files WHERE workspace_id = %s AND status = 'available'
                    ORDER BY created_at DESC
                    """,
                    (workspace_id,),
                )
                return list(await cur.fetchall())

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
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("SELECT id FROM workspaces WHERE id = %s FOR UPDATE", (workspace_id,))
                if not await cur.fetchone():
                    await conn.rollback()
                    raise GatewayError(404, "Workspace not found", code="workspace_not_found")
                await cur.execute(
                    """
                    SELECT COALESCE(SUM(size_bytes), 0)::bigint AS used_bytes
                    FROM workspace_files
                    WHERE workspace_id = %s AND status IN ('uploading', 'available')
                    """,
                    (workspace_id,),
                )
                used_bytes = int((await cur.fetchone())["used_bytes"])
                if used_bytes + size_bytes > quota_bytes:
                    await conn.rollback()
                    raise GatewayError(413, "Workspace file quota exceeded", code="file_quota_exceeded")
                await cur.execute(
                    """
                    INSERT INTO workspace_files (
                        workspace_id, uploaded_by, object_key, filename, content_type, size_bytes, status
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, 'uploading')
                    RETURNING id, filename, content_type, size_bytes, status, created_at
                    """,
                    (workspace_id, uploaded_by, object_key, filename, content_type, size_bytes),
                )
                row = await cur.fetchone()
            await conn.commit()
        return row

    async def mark_workspace_file_available(self, workspace_id: UUID, file_id: UUID) -> bool:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    UPDATE workspace_files SET status = 'available'
                    WHERE id = %s AND workspace_id = %s AND status = 'uploading'
                    RETURNING id
                    """,
                    (file_id, workspace_id),
                )
                row = await cur.fetchone()
            await conn.commit()
        return row is not None

    async def get_workspace_file(self, workspace_id: UUID, file_id: UUID) -> Optional[Dict[str, Any]]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT id, object_key, filename, content_type, size_bytes, status
                    FROM workspace_files WHERE id = %s AND workspace_id = %s
                    """,
                    (file_id, workspace_id),
                )
                return await cur.fetchone()

    async def delete_workspace_file(self, workspace_id: UUID, file_id: UUID) -> bool:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "DELETE FROM workspace_files WHERE id = %s AND workspace_id = %s RETURNING id",
                    (file_id, workspace_id),
                )
                row = await cur.fetchone()
            await conn.commit()
        return row is not None

    async def list_workspace_classifier_rules(self, workspace_id: UUID) -> List[Dict[str, Any]]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT id, name, rule, tags, enabled, created_at, updated_at
                    FROM workspace_classifier_rules
                    WHERE workspace_id = %s ORDER BY name
                    """,
                    (workspace_id,),
                )
                return list(await cur.fetchall())

    async def save_workspace_classifier_rule(
        self, workspace_id: UUID, name: str, rule: Dict[str, Any], tags: List[str]
    ) -> Dict[str, Any]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO workspace_classifier_rules (workspace_id, name, rule, tags, enabled)
                    VALUES (%s, %s, %s::jsonb, %s::jsonb, FALSE)
                    ON CONFLICT (workspace_id, name) DO UPDATE SET
                        rule = EXCLUDED.rule, tags = EXCLUDED.tags,
                        updated_at = timezone('utc', now())
                    RETURNING id, name, rule, tags, enabled, created_at, updated_at
                    """,
                    (workspace_id, name, json.dumps(rule), json.dumps(tags)),
                )
                row = await cur.fetchone()
            await conn.commit()
        return row

    async def delete_workspace_classifier_rule(self, workspace_id: UUID, rule_id: UUID) -> bool:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "DELETE FROM workspace_classifier_rules WHERE workspace_id = %s AND id = %s RETURNING id",
                    (workspace_id, rule_id),
                )
                row = await cur.fetchone()
            await conn.commit()
        return row is not None

    async def list_workspace_tool_flags(self, workspace_id: UUID) -> List[Dict[str, Any]]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT tool_id, enabled, updated_at
                    FROM workspace_tool_flags WHERE workspace_id = %s ORDER BY tool_id
                    """,
                    (workspace_id,),
                )
                return list(await cur.fetchall())

    async def set_workspace_tool_flag(
        self, workspace_id: UUID, tool_id: str, enabled: bool
    ) -> Dict[str, Any]:
        if tool_id != "calculator" and not tool_id.startswith("plugin:") and enabled:
            raise GatewayError(409, "Hosted tool execution is not available", code="tool_execution_unavailable")
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO workspace_tool_flags (workspace_id, tool_id, enabled)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (workspace_id, tool_id) DO UPDATE SET
                        enabled = EXCLUDED.enabled, updated_at = timezone('utc', now())
                    RETURNING tool_id, enabled, updated_at
                    """,
                    (workspace_id, tool_id, enabled),
                )
                row = await cur.fetchone()
            await conn.commit()
        return row

    async def record_workspace_tool_execution(
        self,
        workspace_id: UUID,
        tool_id: str,
        status: str,
        duration_ms: int,
    ) -> None:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO workspace_tool_executions
                        (workspace_id, tool_id, status, duration_ms)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (workspace_id, tool_id, status, max(0, duration_ms)),
                )
            await conn.commit()

    async def resolve_workspace(
        self, user_id: UUID, workspace_id: Optional[UUID] = None
    ) -> WorkspaceContext:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT w.id AS workspace_id, w.name, wm.role
                    FROM users u
                    JOIN workspaces w ON w.id = COALESCE(%s, u.default_workspace_id)
                    JOIN workspace_members wm
                      ON wm.workspace_id = w.id AND wm.user_id = u.id
                    WHERE u.id = %s AND u.status = 'active'
                    """,
                    (workspace_id, user_id),
                )
                row = await cur.fetchone()
        if not row:
            raise GatewayError(404, "Workspace not found", code="workspace_not_found")
        return WorkspaceContext(
            workspace_id=row["workspace_id"],
            user_id=user_id,
            role=row["role"],
            name=row["name"],
        )

    async def get_workspace_settings(self, workspace_id: UUID) -> Dict[str, Any]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT id AS workspace_id, name, default_model, fallback_models,
                           allowed_models, monthly_budget_nano, store_content,
                           data_retention_days, routing_sort, default_service_tier,
                           allowed_service_tiers, byok_only
                    FROM workspaces WHERE id = %s
                    """,
                    (workspace_id,),
                )
                row = await cur.fetchone()
        if not row:
            raise GatewayError(404, "Workspace not found", code="workspace_not_found")
        return row

    async def update_workspace_guardrails(
        self,
        workspace_id: UUID,
        allowed_models: List[str],
        monthly_budget_nano: Optional[int],
    ) -> Dict[str, Any]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    UPDATE workspaces SET
                        allowed_models = %s::jsonb,
                        monthly_budget_nano = %s,
                        updated_at = timezone('utc', now())
                    WHERE id = %s
                    RETURNING allowed_models, monthly_budget_nano
                    """,
                    (json.dumps(allowed_models), monthly_budget_nano, workspace_id),
                )
                row = await cur.fetchone()
            await conn.commit()
        if not row:
            raise GatewayError(404, "Workspace not found", code="workspace_not_found")
        return row

    async def update_workspace_profile(
        self,
        workspace_id: UUID,
        *,
        name: Optional[str] = None,
        data_retention_days: Optional[int] = None,
        store_content: Optional[bool] = None,
    ) -> Dict[str, Any]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    UPDATE workspaces SET
                        name = COALESCE(%s, name),
                        data_retention_days = COALESCE(%s, data_retention_days),
                        store_content = COALESCE(%s, store_content),
                        updated_at = timezone('utc', now())
                    WHERE id = %s
                    RETURNING id AS workspace_id, name, data_retention_days, store_content
                    """,
                    (name, data_retention_days, store_content, workspace_id),
                )
                row = await cur.fetchone()
            await conn.commit()
        if not row:
            raise GatewayError(404, "Workspace not found", code="workspace_not_found")
        return row

    async def list_workspace_members(self, workspace_id: UUID) -> List[Dict[str, Any]]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT u.id AS user_id, u.email::text AS email, wm.role, wm.created_at
                    FROM workspace_members wm JOIN users u ON u.id = wm.user_id
                    WHERE wm.workspace_id = %s
                    ORDER BY CASE wm.role WHEN 'owner' THEN 0 WHEN 'admin' THEN 1 ELSE 2 END,
                             u.email
                    """,
                    (workspace_id,),
                )
                return list(await cur.fetchall())

    async def add_workspace_member(
        self, workspace_id: UUID, email: str, role: str
    ) -> Dict[str, Any]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("SELECT id, email::text AS email FROM users WHERE email = %s AND status = 'active'", (email,))
                user = await cur.fetchone()
                if not user:
                    raise GatewayError(404, "An active account with that email was not found", code="member_not_found")
                await cur.execute(
                    """
                    INSERT INTO workspace_members (workspace_id, user_id, role)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (workspace_id, user_id) DO UPDATE SET role = EXCLUDED.role
                    RETURNING workspace_id, user_id, role, created_at
                    """,
                    (workspace_id, user["id"], role),
                )
                row = await cur.fetchone()
            await conn.commit()
        return {**row, "email": user["email"]}

    async def update_workspace_member_role(
        self, workspace_id: UUID, user_id: UUID, role: str
    ) -> bool:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    UPDATE workspace_members SET role = %s
                    WHERE workspace_id = %s AND user_id = %s AND role <> 'owner'
                    RETURNING user_id
                    """,
                    (role, workspace_id, user_id),
                )
                row = await cur.fetchone()
            await conn.commit()
        return row is not None

    async def remove_workspace_member(self, workspace_id: UUID, user_id: UUID) -> bool:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    DELETE FROM workspace_members
                    WHERE workspace_id = %s AND user_id = %s AND role <> 'owner'
                    RETURNING user_id
                    """,
                    (workspace_id, user_id),
                )
                row = await cur.fetchone()
            await conn.commit()
        return row is not None

    async def authenticate_session(self, raw_session: str) -> SessionUser:
        session_hash = hash_opaque_token(raw_session)
        now = datetime.now(timezone.utc)
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT s.expires_at, s.revoked_at,
                           u.id AS user_id, u.email::text AS email, u.role, u.status, u.email_verified_at,
                           u.default_routing_policy, u.data_retention_days, u.log_prompts, u.country_code,
                           u.default_workspace_id
                    FROM user_sessions s
                    JOIN users u ON u.id = s.user_id
                    WHERE s.session_hash = %s
                    """,
                    (session_hash,),
                )
                row = await cur.fetchone()
        if not row or row["revoked_at"] is not None or row["expires_at"] <= now:
            raise GatewayError(401, "Invalid or expired session", error_type="authentication_error", code="invalid_session")
        if row["status"] != "active":
            raise GatewayError(403, "Account is suspended or deleted", error_type="permission_error", code="account_inactive")
        return SessionUser(
            user_id=row["user_id"],
            email=row["email"],
            role=row["role"],
            status=row["status"],
            email_verified=row["email_verified_at"] is not None,
            default_routing_policy=row["default_routing_policy"],
            data_retention_days=int(row["data_retention_days"]),
            log_prompts=bool(row["log_prompts"]),
            country_code=row["country_code"],
            default_workspace_id=row["default_workspace_id"],
        )

    async def revoke_session(self, raw_session: str) -> None:
        session_hash = hash_opaque_token(raw_session)
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "UPDATE user_sessions SET revoked_at = timezone('utc', now()) WHERE session_hash = %s",
                    (session_hash,),
                )
            await conn.commit()

    async def get_user_balance_by_id(self, user_id: UUID) -> Dict[str, Any]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT available_nano, held_nano, deficit_nano, currency FROM account_balances WHERE user_id = %s",
                    (user_id,),
                )
                bal = await cur.fetchone()
        if not bal:
            raise GatewayError(404, "Balance account not found", code="account_not_found")
        return bal

    async def get_usage_by_day_and_model(
        self, user_id: UUID, days: int = 30, workspace_id: Optional[UUID] = None
    ) -> Dict[str, Any]:
        since = datetime.now(timezone.utc) - timedelta(days=days)
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT (created_at AT TIME ZONE 'UTC')::date::text AS day_utc,
                           public_model_id,
                           COUNT(*)::int AS request_count,
                           COALESCE(SUM(prompt_tokens + completion_tokens), 0)::bigint AS total_tokens,
                           COALESCE(SUM(cached_tokens), 0)::bigint AS cached_tokens,
                           COALESCE(SUM(cost_nano), 0)::bigint AS cost_nano
                    FROM request_logs
                    WHERE ((%s::uuid IS NULL AND user_id = %s)
                           OR (%s::uuid IS NOT NULL AND workspace_id = %s))
                      AND created_at >= %s
                    GROUP BY 1, 2
                    ORDER BY 1 DESC, 5 DESC
                    """,
                    (workspace_id, user_id, workspace_id, workspace_id, since),
                )
                by_day = list(await cur.fetchall())
        return {"days": days, "series": by_day}

    async def get_workspace_observability(
        self,
        workspace_id: UUID,
        since: datetime,
        now: datetime,
        window_minutes: int,
    ) -> Dict[str, Any]:
        """Aggregate only bounded metadata for a workspace telemetry window."""
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT created_at, public_model_id, status_code, latency_ms, ttft_ms,
                           prompt_tokens, completion_tokens, cost_nano, error_code
                    FROM request_logs
                    WHERE workspace_id = %s AND created_at >= %s AND created_at <= %s
                    ORDER BY created_at ASC
                    """,
                    (workspace_id, since, now),
                )
                rows = list(await cur.fetchall())

        def percentile(values: List[int], p: float) -> int:
            if not values:
                return 0
            ordered = sorted(int(value) for value in values)
            index = max(0, min(len(ordered) - 1, int(round((p / 100.0) * (len(ordered) - 1)))))
            return ordered[index]

        latencies = [max(0, int(row["latency_ms"] or 0)) for row in rows]
        ttfts = [max(0, int(row["ttft_ms"])) for row in rows if row["ttft_ms"] is not None]
        success_count = sum(200 <= int(row["status_code"]) < 400 for row in rows)
        errors: Dict[str, int] = {}
        by_model: Dict[str, Dict[str, int]] = {}
        for row in rows:
            status_code = int(row["status_code"])
            code = str(row["error_code"] or ("http_" + str(status_code) if status_code >= 400 else "none"))
            if code != "none":
                errors[code] = errors.get(code, 0) + 1
            model = str(row["public_model_id"] or "unknown")
            model_row = by_model.setdefault(model, {"requests": 0, "errors": 0, "cost_nano": 0})
            model_row["requests"] += 1
            model_row["errors"] += 1 if status_code >= 400 else 0
            model_row["cost_nano"] += int(row["cost_nano"] or 0)

        bucket_minutes = 1 if window_minutes <= 15 else 5 if window_minutes <= 60 else 60
        bucket_seconds = bucket_minutes * 60
        bucket_count = max(1, int(window_minutes / bucket_minutes))
        series: List[Dict[str, Any]] = []
        for index in range(bucket_count):
            bucket_start = since + timedelta(seconds=index * bucket_seconds)
            bucket_end = min(now, bucket_start + timedelta(seconds=bucket_seconds))
            bucket_rows = [row for row in rows if bucket_start <= row["created_at"] < bucket_end]
            bucket_latencies = [max(0, int(row["latency_ms"] or 0)) for row in bucket_rows]
            series.append({
                "bucket_start": bucket_start.isoformat(),
                "requests": len(bucket_rows),
                "success_count": sum(200 <= int(row["status_code"]) < 400 for row in bucket_rows),
                "error_count": sum(int(row["status_code"]) >= 400 for row in bucket_rows),
                "latency_p95_ms": percentile(bucket_latencies, 95),
            })

        return {
            "generated_at": now.isoformat(),
            "window_minutes": window_minutes,
            "totals": {
                "requests": len(rows),
                "success_count": success_count,
                "error_count": len(rows) - success_count,
                "success_rate_bps": (success_count * 10000 // len(rows)) if rows else 10000,
                "throughput_per_minute": round(len(rows) / window_minutes, 3),
                "tokens": sum(int(row["prompt_tokens"] or 0) + int(row["completion_tokens"] or 0) for row in rows),
                "cost_nano": sum(int(row["cost_nano"] or 0) for row in rows),
                "latency_p50_ms": percentile(latencies, 50),
                "latency_p95_ms": percentile(latencies, 95),
                "latency_max_ms": max(latencies, default=0),
                "ttft_p50_ms": percentile(ttfts, 50),
                "ttft_p95_ms": percentile(ttfts, 95),
            },
            "top_errors": [
                {"code": code, "count": count}
                for code, count in sorted(errors.items(), key=lambda item: (-item[1], item[0]))[:8]
            ],
            "by_model": [
                {"model": model, **values}
                for model, values in sorted(by_model.items(), key=lambda item: (-item[1]["requests"], item[0]))
            ],
            "series": series,
        }

    async def evaluate_workspace_alert_rules(self, now: datetime) -> List[Dict[str, Any]]:
        """Evaluate enabled rules, persist deduplicated alert events, and return new deliveries."""
        delivered: List[Dict[str, Any]] = []
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT ar.id, ar.workspace_id, ar.name, ar.metric, ar.comparator,
                           ar.threshold, ar.window_minutes, u.email::text AS to_email
                    FROM workspace_alert_rules ar
                    JOIN workspaces w ON w.id = ar.workspace_id
                    JOIN users u ON u.id = w.created_by
                    WHERE ar.enabled = TRUE
                    """
                )
                rules = list(await cur.fetchall())
                bucket = int(now.timestamp()) // 900
                for rule in rules:
                    since = now - timedelta(minutes=int(rule["window_minutes"]))
                    await cur.execute(
                        """
                        SELECT COUNT(*)::bigint AS requests,
                               COUNT(*) FILTER (WHERE status_code >= 200 AND status_code < 400)::bigint AS success_count,
                               COUNT(*) FILTER (WHERE status_code >= 400)::bigint AS error_count,
                               COALESCE(PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY latency_ms), 0)::bigint AS latency_p95_ms,
                               COALESCE(SUM(cost_nano), 0)::bigint AS cost_nano
                        FROM request_logs
                        WHERE workspace_id = %s AND created_at >= %s AND created_at <= %s
                        """,
                        (rule["workspace_id"], since, now),
                    )
                    metrics = await cur.fetchone()
                    requests = int(metrics["requests"])
                    success_rate_bps = (int(metrics["success_count"]) * 10000 // requests) if requests else 10000
                    values = {
                        "success_rate_bps": success_rate_bps,
                        "error_count": int(metrics["error_count"]),
                        "latency_p95_ms": int(metrics["latency_p95_ms"]),
                        "throughput_per_minute": round(requests / int(rule["window_minutes"]), 3),
                        "cost_nano": int(metrics["cost_nano"]),
                    }
                    observed = values[rule["metric"]]
                    threshold = int(rule["threshold"])
                    comparator = rule["comparator"]
                    triggered = (
                        observed < threshold if comparator == "lt"
                        else observed > threshold if comparator == "gt"
                        else observed >= threshold
                    )
                    if not triggered:
                        continue
                    dedupe_key = f"{bucket}"
                    await cur.execute(
                        """
                        INSERT INTO workspace_alert_events (
                            workspace_id, rule_id, dedupe_key, metric, comparator,
                            threshold, observed_value, to_email, fired_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (rule_id, dedupe_key) DO NOTHING
                        RETURNING id, workspace_id, rule_id, metric, comparator,
                                  threshold, observed_value, to_email, fired_at
                        """,
                        (
                            rule["workspace_id"],
                            rule["id"],
                            dedupe_key,
                            rule["metric"],
                            comparator,
                            threshold,
                            int(observed),
                            rule["to_email"],
                            now,
                        ),
                    )
                    event = await cur.fetchone()
                    if event:
                        delivered.append(dict(event))
            await conn.commit()
        return delivered

    async def mark_workspace_alert_delivered(self, event_id: UUID, now: datetime) -> bool:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    UPDATE workspace_alert_events
                    SET delivered_at = %s
                    WHERE id = %s AND delivered_at IS NULL
                    RETURNING id
                    """,
                    (now, event_id),
                )
                row = await cur.fetchone()
            await conn.commit()
        return row is not None

    async def list_workspace_alert_rules(self, workspace_id: UUID) -> List[Dict[str, Any]]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT id, workspace_id, name, metric, comparator, threshold,
                           window_minutes, enabled, created_at, updated_at
                    FROM workspace_alert_rules
                    WHERE workspace_id = %s
                    ORDER BY updated_at DESC
                    """,
                    (workspace_id,),
                )
                return list(await cur.fetchall())

    async def create_workspace_alert_rule(
        self,
        workspace_id: UUID,
        values: Dict[str, Any],
    ) -> Dict[str, Any]:
        rule_id = uuid4()
        now = datetime.now(timezone.utc)
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO workspace_alert_rules (
                        id, workspace_id, name, metric, comparator, threshold,
                        window_minutes, enabled, created_at, updated_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (workspace_id, name) DO NOTHING
                    RETURNING id, workspace_id, name, metric, comparator, threshold,
                              window_minutes, enabled, created_at, updated_at
                    """,
                    (
                        rule_id,
                        workspace_id,
                        values["name"].strip(),
                        values["metric"],
                        values["comparator"],
                        values["threshold"],
                        values["window_minutes"],
                        values["enabled"],
                        now,
                        now,
                    ),
                )
                row = await cur.fetchone()
            await conn.commit()
        if not row:
            raise GatewayError(409, "An alert rule with this name already exists", code="alert_rule_duplicate")
        return row

    async def update_workspace_alert_rule(
        self,
        workspace_id: UUID,
        rule_id: UUID,
        values: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        now = datetime.now(timezone.utc)
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    UPDATE workspace_alert_rules
                    SET name = %s, metric = %s, comparator = %s, threshold = %s,
                        window_minutes = %s, enabled = %s, updated_at = %s
                    WHERE id = %s AND workspace_id = %s
                    RETURNING id, workspace_id, name, metric, comparator, threshold,
                              window_minutes, enabled, created_at, updated_at
                    """,
                    (
                        values["name"].strip(),
                        values["metric"],
                        values["comparator"],
                        values["threshold"],
                        values["window_minutes"],
                        values["enabled"],
                        now,
                        rule_id,
                        workspace_id,
                    ),
                )
                row = await cur.fetchone()
            await conn.commit()
        return row

    async def list_workspace_alert_events(self, workspace_id: UUID, limit: int = 100) -> List[Dict[str, Any]]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT id, workspace_id, rule_id, dedupe_key, metric, comparator,
                           threshold, observed_value, fired_at, delivered_at
                    FROM workspace_alert_events
                    WHERE workspace_id = %s
                    ORDER BY fired_at DESC
                    LIMIT %s
                    """,
                    (workspace_id, limit),
                )
                return list(await cur.fetchall())

    async def delete_workspace_alert_rule(self, workspace_id: UUID, rule_id: UUID) -> bool:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "DELETE FROM workspace_alert_rules WHERE id = %s AND workspace_id = %s RETURNING id",
                    (rule_id, workspace_id),
                )
                row = await cur.fetchone()
            await conn.commit()
        return row is not None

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
        """Return account-scoped request metadata only; content is never selected."""
        if workspace_id is not None:
            conditions = ["rl.workspace_id = %s"]
            params: List[Any] = [workspace_id]
        else:
            conditions = ["rl.user_id = %s"]
            params = [user_id]
        if date_filter is not None:
            conditions.append("rl.created_at >= %s AND rl.created_at < %s")
            params.extend((date_filter, date_filter + timedelta(days=1)))
        if model:
            conditions.append("rl.public_model_id = %s")
            params.append(model)
        if key_prefix:
            conditions.append("k.key_prefix = %s")
            params.append(key_prefix)
        if status == "2xx":
            conditions.append("rl.status_code >= 200 AND rl.status_code < 300")
        elif status == "4xx":
            conditions.append("rl.status_code >= 400 AND rl.status_code < 500")
        elif status == "5xx":
            conditions.append("rl.status_code >= 500 AND rl.status_code < 600")
        elif status:
            conditions.append("rl.status_code = %s")
            params.append(int(status))
        where_sql = " AND ".join(conditions)
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    f"""
                    SELECT COUNT(*)::int AS total
                    FROM request_logs rl
                    LEFT JOIN api_keys k ON k.id = rl.api_key_id
                    WHERE {where_sql}
                    """,
                    tuple(params),
                )
                total = int((await cur.fetchone())["total"])
                await cur.execute(
                    f"""
                    SELECT rl.request_id, rl.created_at, rl.public_model_id, rl.provider_name,
                           rl.status_code, rl.latency_ms, rl.ttft_ms, rl.prompt_tokens,
                           rl.completion_tokens, rl.cached_tokens, rl.cost_nano, rl.error_code,
                           rl.error_class,
                           rl.is_streaming, k.key_prefix,
                           COALESCE(rl.served_model, rl.public_model_id) AS served_model
                    FROM request_logs rl
                    LEFT JOIN api_keys k ON k.id = rl.api_key_id
                    WHERE {where_sql}
                    ORDER BY rl.created_at DESC
                    LIMIT %s OFFSET %s
                    """,
                    tuple(params + [limit, offset]),
                )
                rows = list(await cur.fetchall())
        return {"data": rows, "total": total}

    async def get_account_routing(
        self, user_id: UUID, workspace_id: Optional[UUID] = None
    ) -> Dict[str, Any]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                if workspace_id is not None:
                    await cur.execute(
                        """
                        SELECT w.default_model, w.fallback_models, w.allowed_models,
                               w.routing_sort, u.allowed_models AS account_allowed_models
                        FROM workspaces w
                        JOIN users u ON u.id = %s
                        WHERE w.id = %s
                        """,
                        (user_id, workspace_id),
                    )
                else:
                    await cur.execute(
                        """
                        SELECT default_model, fallback_models, allowed_models,
                               'balanced'::text AS routing_sort,
                               allowed_models AS account_allowed_models
                        FROM users WHERE id = %s
                        """,
                        (user_id,),
                    )
                row = await cur.fetchone()
        if not row:
            raise GatewayError(404, "Workspace or account not found", code="workspace_not_found")
        return {
            "default_model": row["default_model"],
            "fallback_models": list(row["fallback_models"] or []),
            "allowed_models": list(row["allowed_models"] or []),
            "account_allowed_models": list(row["account_allowed_models"] or []),
            "routing_sort": row["routing_sort"] or "balanced",
        }

    async def get_preset(
        self, user_id: UUID, name: str, workspace_id: Optional[UUID] = None
    ) -> Optional[Dict[str, Any]]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                if workspace_id is not None:
                    await cur.execute(
                        """
                        SELECT name, model, system_prompt, parameters
                        FROM account_presets WHERE workspace_id = %s AND name = %s
                        """,
                        (workspace_id, name),
                    )
                else:
                    await cur.execute(
                        "SELECT name, model, system_prompt, parameters FROM account_presets WHERE user_id = %s AND name = %s",
                        (user_id, name),
                    )
                return await cur.fetchone()

    async def create_or_update_preset(
        self,
        user_id: UUID,
        name: str,
        model: str,
        system_prompt: Optional[str],
        parameters: Dict[str, Any],
        workspace_id: Optional[UUID] = None,
    ) -> Dict[str, Any]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                if workspace_id is not None:
                    await cur.execute(
                        """
                        INSERT INTO account_presets (user_id, workspace_id, name, model, system_prompt, parameters)
                        VALUES (%s, %s, %s, %s, %s, %s::jsonb)
                        ON CONFLICT (workspace_id, name) DO UPDATE SET
                            model = EXCLUDED.model,
                            system_prompt = EXCLUDED.system_prompt,
                            parameters = EXCLUDED.parameters,
                            updated_at = timezone('utc', now())
                        RETURNING name, model, system_prompt, parameters
                        """,
                        (user_id, workspace_id, name, model, system_prompt, json.dumps(parameters)),
                    )
                else:
                    await cur.execute(
                        """
                        INSERT INTO account_presets (user_id, workspace_id, name, model, system_prompt, parameters)
                        VALUES (%s, (SELECT default_workspace_id FROM users WHERE id = %s), %s, %s, %s, %s::jsonb)
                        ON CONFLICT (user_id, name) DO UPDATE SET
                            model = EXCLUDED.model,
                            system_prompt = EXCLUDED.system_prompt,
                            parameters = EXCLUDED.parameters,
                            updated_at = timezone('utc', now())
                        RETURNING name, model, system_prompt, parameters
                        """,
                        (user_id, user_id, name, model, system_prompt, json.dumps(parameters)),
                    )
                row = await cur.fetchone()
            await conn.commit()
        return row

    async def list_presets(
        self, user_id: UUID, workspace_id: Optional[UUID] = None
    ) -> List[Dict[str, Any]]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                if workspace_id is not None:
                    await cur.execute(
                        "SELECT name, model, system_prompt, parameters FROM account_presets WHERE workspace_id = %s ORDER BY name",
                        (workspace_id,),
                    )
                else:
                    await cur.execute(
                        "SELECT name, model, system_prompt, parameters FROM account_presets WHERE user_id = %s ORDER BY name",
                        (user_id,),
                    )
                return list(await cur.fetchall())

    async def delete_preset(
        self, user_id: UUID, name: str, workspace_id: Optional[UUID] = None
    ) -> bool:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                if workspace_id is not None:
                    await cur.execute(
                        "DELETE FROM account_presets WHERE workspace_id = %s AND name = %s RETURNING id",
                        (workspace_id, name),
                    )
                else:
                    await cur.execute(
                        "DELETE FROM account_presets WHERE user_id = %s AND name = %s RETURNING id",
                        (user_id, name),
                    )
                row = await cur.fetchone()
            await conn.commit()
        return row is not None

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
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                if workspace_id is not None:
                    await cur.execute(
                        """
                        UPDATE workspaces SET
                            default_model = COALESCE(%s, default_model),
                            fallback_models = %s::jsonb,
                            allowed_models = %s::jsonb,
                            monthly_budget_nano = COALESCE(%s, monthly_budget_nano),
                            store_content = COALESCE(%s, store_content),
                            webhook_url = %s,
                            routing_sort = COALESCE(%s, routing_sort),
                            default_service_tier = COALESCE(%s, default_service_tier),
                            allowed_service_tiers = %s::jsonb,
                            updated_at = timezone('utc', now())
                        WHERE id = %s
                        """,
                        (
                            default_model,
                            json.dumps(fallback_models),
                            json.dumps(allowed_models),
                            monthly_budget_nano,
                            store_content,
                            webhook_url,
                            routing_sort,
                            default_service_tier,
                            json.dumps(allowed_service_tiers or []),
                            workspace_id,
                        ),
                    )
                else:
                    await cur.execute(
                        """
                        UPDATE users SET
                            default_model = COALESCE(%s, default_model),
                            fallback_models = %s::jsonb,
                            allowed_models = %s::jsonb,
                            monthly_budget_nano = COALESCE(%s, monthly_budget_nano),
                            store_content = COALESCE(%s, store_content),
                            webhook_url = %s,
                            updated_at = timezone('utc', now())
                        WHERE id = %s
                        """,
                        (
                            default_model,
                            json.dumps(fallback_models),
                            json.dumps(allowed_models),
                            monthly_budget_nano,
                            store_content,
                            webhook_url,
                            user_id,
                        ),
                    )
            await conn.commit()
        return await self.get_account_routing(user_id, workspace_id)

    async def purge_expired_request_logs(self) -> int:
        """Delete request logs past the per-user retention period; financial ledger entries are preserved."""
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    DELETE FROM request_logs AS rl
                    USING workspaces AS w
                    WHERE rl.workspace_id = w.id
                      AND rl.created_at < now() - (w.data_retention_days * INTERVAL '1 day')
                    RETURNING rl.request_id
                    """
                )
                deleted = len(await cur.fetchall())
            await conn.commit()
        return deleted

    async def update_account_settings(
        self,
        user_id: UUID,
        data_retention_days: Optional[int],
        log_prompts: Optional[bool],
        default_routing_policy: Optional[str],
    ) -> SessionUser:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    UPDATE users
                    SET data_retention_days = COALESCE(%s, data_retention_days),
                        log_prompts = COALESCE(%s, log_prompts),
                        default_routing_policy = COALESCE(%s, default_routing_policy),
                        updated_at = timezone('utc', now())
                    WHERE id = %s
                    RETURNING id AS user_id, email::text AS email, role, status, email_verified_at,
                              default_routing_policy, data_retention_days, log_prompts, country_code
                    """,
                    (data_retention_days, log_prompts, default_routing_policy, user_id),
                )
                row = await cur.fetchone()
            await conn.commit()
        return SessionUser(
            user_id=row["user_id"],
            email=row["email"],
            role=row["role"],
            status=row["status"],
            email_verified=row["email_verified_at"] is not None,
            default_routing_policy=row["default_routing_policy"],
            data_retention_days=int(row["data_retention_days"]),
            log_prompts=bool(row["log_prompts"]),
            country_code=row["country_code"],
        )

    async def export_user_gdpr_data(self, user_id: UUID) -> Dict[str, Any]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT id, email::text AS email, role, status, email_verified_at,
                           default_routing_policy, data_retention_days, log_prompts, country_code, created_at
                    FROM users WHERE id = %s
                    """,
                    (user_id,),
                )
                profile = await cur.fetchone()
                await cur.execute(
                    "SELECT available_nano, held_nano, deficit_nano, currency FROM account_balances WHERE user_id = %s",
                    (user_id,),
                )
                balance = await cur.fetchone()
                await cur.execute(
                    "SELECT id, name, key_prefix, spend_limit_nano, spent_nano, created_at, revoked_at FROM api_keys WHERE user_id = %s",
                    (user_id,),
                )
                keys = list(await cur.fetchall())
                await cur.execute(
                    "SELECT id, entry_type, amount_nano, balance_after_nano, reference_type, reference_id, created_at FROM ledger_entries WHERE user_id = %s ORDER BY created_at DESC",
                    (user_id,),
                )
                ledger = list(await cur.fetchall())
                await cur.execute(
                    "SELECT id, gross_cents, tax_cents, credit_nano, currency, status, country_code, created_at FROM stripe_payments WHERE user_id = %s ORDER BY created_at DESC",
                    (user_id,),
                )
                payments = list(await cur.fetchall())
                await cur.execute(
                    "SELECT request_id, public_model_id, provider_name, prompt_tokens, completion_tokens, cost_nano, created_at FROM request_logs WHERE user_id = %s ORDER BY created_at DESC LIMIT 1000",
                    (user_id,),
                )
                logs = list(await cur.fetchall())
        return {
            "exported_at_utc": datetime.now(timezone.utc).isoformat(),
            "profile": profile,
            "balance": balance,
            "api_keys": keys,
            "ledger_entries": ledger,
            "payments": payments,
            "request_logs": logs,
        }

    async def delete_user_gdpr(self, user_id: UUID) -> None:
        """Anonymize PII and revoke all credentials while preserving immutable financial audit entries."""
        now = datetime.now(timezone.utc)
        redacted_email = f"deleted-{user_id}@redacted.invalid"
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    UPDATE users
                    SET email = %s,
                        password_hash = 'DELETED',
                        status = 'deleted',
                        deleted_at = %s,
                        updated_at = %s
                    WHERE id = %s
                    """,
                    (redacted_email, now, now, user_id),
                )
                await cur.execute(
                    "UPDATE api_keys SET revoked_at = COALESCE(revoked_at, %s) WHERE user_id = %s",
                    (now, user_id),
                )
                await cur.execute(
                    "UPDATE user_sessions SET revoked_at = COALESCE(revoked_at, %s) WHERE user_id = %s",
                    (now, user_id),
                )
                await cur.execute("DELETE FROM email_tokens WHERE user_id = %s", (user_id,))
                await cur.execute("DELETE FROM request_logs WHERE user_id = %s", (user_id,))
            await conn.commit()

    # --- OpenRouter parity: presets (create/update), usage-by-provider, webhooks, platform stats ---

    async def create_preset(
        self,
        user_id: UUID,
        name: str,
        model: str,
        system_prompt: Optional[str],
        parameters: Dict[str, Any],
        workspace_id: Optional[UUID] = None,
    ) -> Dict[str, Any]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                if workspace_id is not None:
                    await cur.execute(
                        """
                        INSERT INTO account_presets (user_id, workspace_id, name, model, system_prompt, parameters)
                        VALUES (%s, %s, %s, %s, %s, %s::jsonb)
                        ON CONFLICT (workspace_id, name) DO NOTHING
                        RETURNING name, model, system_prompt, parameters, created_at, updated_at
                        """,
                        (user_id, workspace_id, name, model, system_prompt, json.dumps(parameters)),
                    )
                else:
                    await cur.execute(
                        """
                        INSERT INTO account_presets (user_id, workspace_id, name, model, system_prompt, parameters)
                        VALUES (%s, (SELECT default_workspace_id FROM users WHERE id = %s), %s, %s, %s, %s::jsonb)
                        ON CONFLICT (user_id, name) DO NOTHING
                        RETURNING name, model, system_prompt, parameters, created_at, updated_at
                        """,
                        (user_id, user_id, name, model, system_prompt, json.dumps(parameters)),
                    )
                row = await cur.fetchone()
                if row is None:
                    await conn.rollback()
                    raise GatewayError(409, "Preset already exists", code="preset_already_exists")
            await conn.commit()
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
        sets: List[str] = []
        params: List[Any] = []
        if model is not None:
            sets.append("model = %s"); params.append(model)
        if system_prompt is not None:
            sets.append("system_prompt = %s"); params.append(system_prompt)
        if parameters is not None:
            sets.append("parameters = %s::jsonb"); params.append(json.dumps(parameters))
        if not sets:
            return False
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                if workspace_id is not None:
                    where = "WHERE workspace_id = %s AND name = %s"
                    where_params = [workspace_id, name]
                else:
                    where = "WHERE user_id = %s AND name = %s"
                    where_params = [user_id, name]
                await cur.execute(
                    f"UPDATE account_presets SET {', '.join(sets)}, updated_at = timezone('utc', now()) {where} RETURNING id",
                    tuple(params + where_params),
                )
                row = await cur.fetchone()
            await conn.commit()
        return row is not None


    async def get_usage_by_provider(
        self,
        from_utc: datetime,
        to_utc: datetime,
        workspace_id: Optional[UUID] = None,
    ) -> List[Dict[str, Any]]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                if workspace_id is not None:
                    await cur.execute(
                        """
                        SELECT provider_name,
                               COUNT(*)::int AS request_count,
                               COALESCE(SUM(prompt_tokens), 0)::bigint AS prompt_tokens,
                               COALESCE(SUM(cached_tokens), 0)::bigint AS cached_tokens,
                               COALESCE(SUM(completion_tokens), 0)::bigint AS completion_tokens,
                               COALESCE(SUM(cost_nano), 0)::bigint AS cost_nano
                        FROM request_logs
                        WHERE workspace_id = %s AND created_at >= %s AND created_at <= %s
                        GROUP BY provider_name
                        ORDER BY cost_nano DESC
                        """,
                        (workspace_id, from_utc, to_utc),
                    )
                else:
                    await cur.execute(
                        """
                        SELECT provider_name,
                               COUNT(*)::int AS request_count,
                               COALESCE(SUM(prompt_tokens), 0)::bigint AS prompt_tokens,
                               COALESCE(SUM(cached_tokens), 0)::bigint AS cached_tokens,
                               COALESCE(SUM(completion_tokens), 0)::bigint AS completion_tokens,
                               COALESCE(SUM(cost_nano), 0)::bigint AS cost_nano
                        FROM request_logs
                        WHERE created_at >= %s AND created_at <= %s
                        GROUP BY provider_name
                        ORDER BY cost_nano DESC
                        """,
                        (from_utc, to_utc),
                    )
                return list(await cur.fetchall())

    async def create_usage_webhook(
        self,
        user_id: UUID,
        url: str,
        secret: Optional[str],
        threshold_nano: int,
        workspace_id: Optional[UUID] = None,
    ) -> Dict[str, Any]:
        webhook_id = uuid4()
        now = datetime.now(timezone.utc)
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO usage_webhooks (id, user_id, workspace_id, url, secret, threshold_nano, fired, fired_at, fires, created_at)
                    VALUES (%s, %s, %s, %s, %s, %s, FALSE, NULL, 0, %s)
                    RETURNING id, user_id, workspace_id, url, secret, threshold_nano, fired, fired_at, fires, created_at
                    """,
                    (webhook_id, user_id, workspace_id, url, secret, threshold_nano, now),
                )
                row = await cur.fetchone()
            await conn.commit()
        return dict(row)

    async def get_usage_webhooks(
        self, user_id: UUID, workspace_id: Optional[UUID] = None
    ) -> List[Dict[str, Any]]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                if workspace_id is not None:
                    await cur.execute(
                        """
                        SELECT id, user_id, workspace_id, url, secret, threshold_nano, fired, fired_at, fires, created_at
                        FROM usage_webhooks WHERE user_id = %s AND workspace_id = %s ORDER BY created_at DESC
                        """,
                        (user_id, workspace_id),
                    )
                else:
                    await cur.execute(
                        """
                        SELECT id, user_id, workspace_id, url, secret, threshold_nano, fired, fired_at, fires, created_at
                        FROM usage_webhooks WHERE user_id = %s ORDER BY created_at DESC
                        """,
                        (user_id,),
                    )
                return list(await cur.fetchall())

    async def delete_usage_webhook(
        self, webhook_id: UUID, user_id: UUID, workspace_id: Optional[UUID] = None
    ) -> bool:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                if workspace_id is not None:
                    await cur.execute(
                        "DELETE FROM usage_webhooks WHERE id = %s AND user_id = %s AND workspace_id = %s RETURNING id",
                        (webhook_id, user_id, workspace_id),
                    )
                else:
                    await cur.execute(
                        "DELETE FROM usage_webhooks WHERE id = %s AND user_id = %s RETURNING id",
                        (webhook_id, user_id),
                    )
                row = await cur.fetchone()
            await conn.commit()
        return row is not None

    async def fire_usage_webhooks(self, key_id: UUID) -> List[Dict[str, Any]]:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT user_id, spent_nano FROM api_keys WHERE id = %s",
                    (key_id,),
                )
                key = await cur.fetchone()
                if not key:
                    return []
                user_id = key["user_id"]
                spent = int(key["spent_nano"])
                now = datetime.now(timezone.utc)
                await cur.execute(
                    """
                    SELECT id, url, secret, threshold_nano FROM usage_webhooks
                    WHERE user_id = %s AND fired = FALSE
                    """,
                    (user_id,),
                )
                fired_events: List[Dict[str, Any]] = []
                for row in await cur.fetchall():
                    threshold = int(row["threshold_nano"])
                    if spent < threshold:
                        continue
                    await cur.execute(
                        "UPDATE usage_webhooks SET fired = TRUE, fired_at = %s, fires = fires + 1 WHERE id = %s",
                        (now, row["id"]),
                    )
                    payload = {
                        "event_id": str(uuid4()),
                        "webhook_id": str(row["id"]),
                        "key_id": str(key_id),
                        "event": "usage.threshold_crossed",
                        "spent_nano": spent,
                        "threshold_nano": threshold,
                        "timestamp": now.isoformat(),
                    }
                    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
                    secret = (row["secret"] or "").encode("utf-8")
                    signature = hmac.new(secret, body, hashlib.sha256).hexdigest()
                    fired_events.append(
                        {
                            "event_id": payload["event_id"],
                            "webhook_id": row["id"],
                            "key_id": key_id,
                            "spent_nano": spent,
                            "threshold_nano": threshold,
                            "signature": signature,
                            "payload": payload,
                            "fired_at": now,
                        }
                    )
            await conn.commit()
        return fired_events

    async def get_platform_stats(self) -> Dict[str, Any]:
        now = datetime.now(timezone.utc)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("SELECT COUNT(*)::int AS total FROM users")
                total_users = int((await cur.fetchone())["total"])
                await cur.execute("SELECT COUNT(*)::int AS total FROM api_keys WHERE revoked_at IS NULL")
                total_keys = int((await cur.fetchone())["total"])
                await cur.execute(
                    "SELECT COUNT(*)::int AS total, COALESCE(SUM(cost_nano), 0)::bigint AS spend_nano FROM request_logs WHERE created_at >= %s",
                    (today_start,),
                )
                row = await cur.fetchone()
                requests_today = int(row["total"])
                spend_today_nano = int(row["spend_nano"])
                await cur.execute(
                    """
                    SELECT public_model_id, COUNT(*)::int AS request_count, COALESCE(SUM(cost_nano), 0)::bigint AS cost_nano
                    FROM request_logs WHERE created_at >= %s GROUP BY public_model_id ORDER BY cost_nano DESC LIMIT 5
                    """,
                    (today_start,),
                )
                top_models = list(await cur.fetchall())
                await cur.execute(
                    """
                    SELECT provider_name, COUNT(*)::int AS request_count, COALESCE(SUM(cost_nano), 0)::bigint AS cost_nano
                    FROM request_logs WHERE created_at >= %s GROUP BY provider_name ORDER BY cost_nano DESC LIMIT 5
                    """,
                    (today_start,),
                )
                top_providers = list(await cur.fetchall())
                await cur.execute(
                    "SELECT COUNT(*)::int AS total FROM usage_holds WHERE status = 'HELD'"
                )
                active_holds = int((await cur.fetchone())["total"])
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
