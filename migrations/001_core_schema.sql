-- 001_core_schema.sql
-- Core schema for Global OpenRouter-style LLM Gateway
-- All timestamps in UTC (TIMESTAMPTZ). All money in integer nano-USD (1 USD = 1_000_000_000 nano_usd).

CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS citext;

-- 1. Users
CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email CITEXT NOT NULL UNIQUE,
    email_verified_at TIMESTAMPTZ,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('user', 'admin')),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended', 'deleted')),
    default_routing_policy TEXT NOT NULL DEFAULT 'reliable' CHECK (default_routing_policy IN ('cheapest', 'fastest', 'reliable')),
    data_retention_days INTEGER NOT NULL DEFAULT 90 CHECK (data_retention_days >= 0 AND data_retention_days <= 3650),
    log_prompts BOOLEAN NOT NULL DEFAULT FALSE,
    country_code CHAR(2),
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    deleted_at TIMESTAMPTZ
);

-- 2. Hashed API Keys & Per-Key Spend Limits
CREATE TABLE IF NOT EXISTS api_keys (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    key_prefix VARCHAR(20) NOT NULL,
    key_hash BYTEA NOT NULL UNIQUE,
    spend_limit_nano BIGINT CHECK (spend_limit_nano IS NULL OR spend_limit_nano >= 0),
    spent_nano BIGINT NOT NULL DEFAULT 0 CHECK (spent_nano >= 0),
    rpm_limit INTEGER NOT NULL DEFAULT 60 CHECK (rpm_limit > 0),
    tpm_limit INTEGER NOT NULL DEFAULT 100000 CHECK (tpm_limit > 0),
    max_concurrent INTEGER NOT NULL DEFAULT 10 CHECK (max_concurrent > 0),
    expires_at TIMESTAMPTZ,
    revoked_at TIMESTAMPTZ,
    last_used_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now())
);

CREATE INDEX IF NOT EXISTS idx_api_keys_user_id ON api_keys(user_id);
CREATE INDEX IF NOT EXISTS idx_api_keys_prefix ON api_keys(key_prefix);

-- 3. Materialized Account Balances (guarded by row-level locks + CHECK constraints)
CREATE TABLE IF NOT EXISTS account_balances (
    user_id UUID PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    available_nano BIGINT NOT NULL DEFAULT 0 CHECK (available_nano >= 0),
    held_nano BIGINT NOT NULL DEFAULT 0 CHECK (held_nano >= 0),
    deficit_nano BIGINT NOT NULL DEFAULT 0 CHECK (deficit_nano >= 0),
    currency CHAR(3) NOT NULL DEFAULT 'USD' CHECK (currency = 'USD'),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now())
);

-- 4. Append-Only Ledger (Immutable financial source of truth)
CREATE TABLE IF NOT EXISTS ledger_entries (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    entry_type TEXT NOT NULL CHECK (entry_type IN (
        'TOPUP',
        'TOPUP_FEE',
        'HOLD',
        'CHARGE',
        'HOLD_RELEASE',
        'HOLD_EXPIRE_RELEASE',
        'REFUND',
        'DISPUTE_DEBIT',
        'DISPUTE_REVERSAL',
        'ADMIN_ADJUST'
    )),
    amount_nano BIGINT NOT NULL,
    balance_after_nano BIGINT NOT NULL,
    reference_type TEXT NOT NULL,
    reference_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now())
);

CREATE INDEX IF NOT EXISTS idx_ledger_entries_user_created ON ledger_entries(user_id, created_at DESC);

CREATE OR REPLACE FUNCTION prevent_ledger_mutation()
RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'ledger_entries is append-only; UPDATE and DELETE are forbidden';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_ledger_no_update ON ledger_entries;
CREATE TRIGGER trg_ledger_no_update
    BEFORE UPDATE OR DELETE ON ledger_entries
    FOR EACH ROW EXECUTE FUNCTION prevent_ledger_mutation();

-- 5. Versioned Price Table
CREATE TABLE IF NOT EXISTS price_versions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    version_tag TEXT NOT NULL UNIQUE,
    effective_from TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    effective_until TIMESTAMPTZ,
    default_markup_bps INTEGER NOT NULL DEFAULT 1000 CHECK (default_markup_bps >= 0 AND default_markup_bps <= 50000),
    topup_fee_bps INTEGER NOT NULL DEFAULT 0 CHECK (topup_fee_bps >= 0 AND topup_fee_bps <= 5000),
    topup_flat_nano BIGINT NOT NULL DEFAULT 0 CHECK (topup_flat_nano >= 0),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_by UUID REFERENCES users(id),
    notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now())
);

CREATE TABLE IF NOT EXISTS model_prices (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    price_version_id UUID NOT NULL REFERENCES price_versions(id) ON DELETE CASCADE,
    public_model_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    provider_name TEXT NOT NULL,
    upstream_model_id TEXT NOT NULL,
    context_window INTEGER NOT NULL CHECK (context_window > 0),
    max_output_tokens INTEGER NOT NULL CHECK (max_output_tokens > 0),
    long_context_threshold INTEGER CHECK (long_context_threshold IS NULL OR long_context_threshold > 0),
    input_nano_per_tok BIGINT NOT NULL CHECK (input_nano_per_tok >= 0),
    output_nano_per_tok BIGINT NOT NULL CHECK (output_nano_per_tok >= 0),
    cached_read_nano_per_tok BIGINT NOT NULL DEFAULT 0 CHECK (cached_read_nano_per_tok >= 0),
    cache_write_5m_nano_per_tok BIGINT NOT NULL DEFAULT 0 CHECK (cache_write_5m_nano_per_tok >= 0),
    cache_write_1h_nano_per_tok BIGINT NOT NULL DEFAULT 0 CHECK (cache_write_1h_nano_per_tok >= 0),
    long_input_nano_per_tok BIGINT CHECK (long_input_nano_per_tok IS NULL OR long_input_nano_per_tok >= 0),
    long_output_nano_per_tok BIGINT CHECK (long_output_nano_per_tok IS NULL OR long_output_nano_per_tok >= 0),
    long_cached_read_nano_per_tok BIGINT CHECK (long_cached_read_nano_per_tok IS NULL OR long_cached_read_nano_per_tok >= 0),
    markup_bps_override INTEGER CHECK (markup_bps_override IS NULL OR (markup_bps_override >= 0 AND markup_bps_override <= 50000)),
    supports_tools BOOLEAN NOT NULL DEFAULT TRUE,
    supports_json_mode BOOLEAN NOT NULL DEFAULT TRUE,
    supports_caching BOOLEAN NOT NULL DEFAULT FALSE,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    UNIQUE (price_version_id, public_model_id, provider_name)
);

CREATE INDEX IF NOT EXISTS idx_model_prices_lookup ON model_prices(price_version_id, public_model_id, is_active);

-- 6. Provider Endpoints (Routing & Health)
CREATE TABLE IF NOT EXISTS provider_endpoints (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    provider_name TEXT NOT NULL,
    deployment_id TEXT NOT NULL UNIQUE,
    public_model_id TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 100,
    is_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    health_status TEXT NOT NULL DEFAULT 'healthy' CHECK (health_status IN ('healthy', 'degraded', 'down')),
    ewma_latency_ms DOUBLE PRECISION NOT NULL DEFAULT 500.0,
    error_rate_5m DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    last_checked_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now())
);

CREATE INDEX IF NOT EXISTS idx_provider_endpoints_model ON provider_endpoints(public_model_id, is_enabled, health_status);

-- 7. Atomic Usage Holds (tracks in-flight worst-case holds & crash recovery)
CREATE TABLE IF NOT EXISTS usage_holds (
    request_id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    api_key_id UUID NOT NULL REFERENCES api_keys(id) ON DELETE RESTRICT,
    public_model_id TEXT NOT NULL,
    provider_name TEXT NOT NULL,
    price_version_id UUID NOT NULL REFERENCES price_versions(id),
    hold_nano BIGINT NOT NULL CHECK (hold_nano >= 0),
    settled_nano BIGINT CHECK (settled_nano IS NULL OR settled_nano >= 0),
    status TEXT NOT NULL CHECK (status IN ('HELD', 'SETTLED', 'RELEASED', 'EXPIRED_RECOVERY')),
    gateway_instance_id TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    settled_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_usage_holds_recovery ON usage_holds(status, expires_at) WHERE status = 'HELD';
CREATE INDEX IF NOT EXISTS idx_usage_holds_user ON usage_holds(user_id, created_at DESC);

-- 8. Request Usage Logs (no prompt or completion content stored by default)
CREATE TABLE IF NOT EXISTS request_logs (
    request_id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    api_key_id UUID NOT NULL REFERENCES api_keys(id) ON DELETE CASCADE,
    public_model_id TEXT NOT NULL,
    provider_name TEXT NOT NULL,
    price_version_id UUID NOT NULL REFERENCES price_versions(id),
    status_code INTEGER NOT NULL,
    is_streaming BOOLEAN NOT NULL DEFAULT FALSE,
    client_disconnected BOOLEAN NOT NULL DEFAULT FALSE,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    reasoning_tokens INTEGER NOT NULL DEFAULT 0,
    cost_nano BIGINT NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    ttft_ms INTEGER,
    routing_policy TEXT NOT NULL DEFAULT 'reliable',
    used_byok BOOLEAN NOT NULL DEFAULT FALSE,
    error_code TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now())
);

CREATE INDEX IF NOT EXISTS idx_request_logs_user_created ON request_logs(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_request_logs_model_created ON request_logs(public_model_id, created_at DESC);

-- 9. Admin Audit Logs
CREATE TABLE IF NOT EXISTS admin_audit_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    admin_user_id UUID REFERENCES users(id),
    action TEXT NOT NULL,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    before_state JSONB,
    after_state JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now())
);
