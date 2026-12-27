-- Workspace tenancy for the developer console. Account balances and the
-- append-only financial ledger remain user-scoped.

CREATE TABLE IF NOT EXISTS workspaces (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name TEXT NOT NULL CHECK (char_length(name) BETWEEN 1 AND 80),
    created_by UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    default_model TEXT,
    fallback_models JSONB NOT NULL DEFAULT '[]'::jsonb,
    allowed_models JSONB NOT NULL DEFAULT '[]'::jsonb,
    monthly_budget_nano BIGINT CHECK (monthly_budget_nano IS NULL OR monthly_budget_nano >= 0),
    budget_alert_sent_month DATE,
    store_content BOOLEAN NOT NULL DEFAULT FALSE,
    data_retention_days INTEGER NOT NULL DEFAULT 90
        CHECK (data_retention_days BETWEEN 0 AND 3650),
    webhook_url TEXT,
    webhook_secret BYTEA,
    routing_sort TEXT NOT NULL DEFAULT 'balanced'
        CHECK (routing_sort IN ('balanced', 'price', 'throughput', 'latency')),
    default_service_tier TEXT,
    allowed_service_tiers JSONB NOT NULL DEFAULT '[]'::jsonb,
    byok_only BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    UNIQUE (created_by, name)
);

ALTER TABLE users
    ADD COLUMN IF NOT EXISTS default_workspace_id UUID;

INSERT INTO workspaces (name, created_by, default_model, fallback_models, allowed_models,
                        monthly_budget_nano, budget_alert_sent_month, store_content,
                        data_retention_days, webhook_url, webhook_secret)
SELECT 'Default Workspace', u.id, u.default_model, u.fallback_models, u.allowed_models,
       u.monthly_budget_nano, u.budget_alert_sent_month, u.store_content,
       u.data_retention_days, u.webhook_url, u.webhook_secret
FROM users u
WHERE NOT EXISTS (
    SELECT 1 FROM workspaces w
    WHERE w.created_by = u.id AND w.name = 'Default Workspace'
)
ON CONFLICT (created_by, name) DO NOTHING;

CREATE TABLE IF NOT EXISTS workspace_members (
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('owner', 'admin', 'viewer')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    PRIMARY KEY (workspace_id, user_id)
);

INSERT INTO workspace_members (workspace_id, user_id, role)
SELECT w.id, w.created_by, 'owner'
FROM workspaces w
WHERE w.name = 'Default Workspace'
ON CONFLICT (workspace_id, user_id) DO UPDATE SET role = 'owner';

UPDATE users u
SET default_workspace_id = w.id
FROM workspaces w
WHERE w.created_by = u.id
  AND w.name = 'Default Workspace'
  AND u.default_workspace_id IS NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'users_default_workspace_fk'
    ) THEN
        ALTER TABLE users
            ADD CONSTRAINT users_default_workspace_fk
            FOREIGN KEY (default_workspace_id) REFERENCES workspaces(id);
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_workspace_members_user
    ON workspace_members(user_id, workspace_id);

ALTER TABLE api_keys
    ADD COLUMN IF NOT EXISTS workspace_id UUID REFERENCES workspaces(id);
UPDATE api_keys k
SET workspace_id = u.default_workspace_id
FROM users u
WHERE u.id = k.user_id AND k.workspace_id IS NULL;
ALTER TABLE api_keys ALTER COLUMN workspace_id SET NOT NULL;
CREATE INDEX IF NOT EXISTS idx_api_keys_workspace_created
    ON api_keys(workspace_id, created_at DESC);

ALTER TABLE usage_holds
    ADD COLUMN IF NOT EXISTS workspace_id UUID REFERENCES workspaces(id);
UPDATE usage_holds h
SET workspace_id = k.workspace_id
FROM api_keys k
WHERE k.id = h.api_key_id AND h.workspace_id IS NULL;
ALTER TABLE usage_holds ALTER COLUMN workspace_id SET NOT NULL;
CREATE INDEX IF NOT EXISTS idx_usage_holds_workspace_created
    ON usage_holds(workspace_id, created_at DESC);

ALTER TABLE request_logs
    ADD COLUMN IF NOT EXISTS workspace_id UUID REFERENCES workspaces(id),
    ADD COLUMN IF NOT EXISTS error_class TEXT;
UPDATE request_logs rl
SET workspace_id = k.workspace_id
FROM api_keys k
WHERE k.id = rl.api_key_id AND rl.workspace_id IS NULL;
ALTER TABLE request_logs ALTER COLUMN workspace_id SET NOT NULL;
CREATE INDEX IF NOT EXISTS idx_request_logs_workspace_created
    ON request_logs(workspace_id, created_at DESC);

ALTER TABLE account_presets
    ADD COLUMN IF NOT EXISTS workspace_id UUID REFERENCES workspaces(id);
UPDATE account_presets p
SET workspace_id = u.default_workspace_id
FROM users u
WHERE u.id = p.user_id AND p.workspace_id IS NULL;
ALTER TABLE account_presets ALTER COLUMN workspace_id SET NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_account_presets_workspace_name
    ON account_presets(workspace_id, name);

ALTER TABLE webhook_deliveries
    ADD COLUMN IF NOT EXISTS workspace_id UUID REFERENCES workspaces(id);
UPDATE webhook_deliveries d
SET workspace_id = u.default_workspace_id
FROM users u
WHERE u.id = d.user_id AND d.workspace_id IS NULL;
ALTER TABLE webhook_deliveries ALTER COLUMN workspace_id SET NOT NULL;
CREATE INDEX IF NOT EXISTS idx_webhook_deliveries_workspace_created
    ON webhook_deliveries(workspace_id, created_at DESC);

ALTER TABLE request_content
    ADD COLUMN IF NOT EXISTS workspace_id UUID REFERENCES workspaces(id);
UPDATE request_content c
SET workspace_id = rl.workspace_id
FROM request_logs rl
WHERE rl.request_id = c.request_id AND c.workspace_id IS NULL;
ALTER TABLE request_content ALTER COLUMN workspace_id SET NOT NULL;

CREATE TABLE IF NOT EXISTS workspace_guardrails (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    name TEXT NOT NULL CHECK (char_length(name) BETWEEN 1 AND 80),
    kind TEXT NOT NULL CHECK (kind IN ('budget', 'model_access', 'provider_access')),
    config JSONB NOT NULL DEFAULT '{}'::jsonb,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    UNIQUE (workspace_id, name)
);

CREATE TABLE IF NOT EXISTS workspace_webhooks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    target_url TEXT NOT NULL,
    secret_ciphertext BYTEA NOT NULL,
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    UNIQUE (workspace_id, target_url)
);

CREATE TABLE IF NOT EXISTS workspace_byok_keys (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    provider_name TEXT NOT NULL,
    secret_ciphertext BYTEA NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    UNIQUE (workspace_id, provider_name)
);

CREATE TABLE IF NOT EXISTS workspace_files (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    uploaded_by UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    object_key TEXT NOT NULL UNIQUE,
    filename TEXT NOT NULL,
    content_type TEXT NOT NULL,
    size_bytes BIGINT NOT NULL CHECK (size_bytes > 0),
    status TEXT NOT NULL DEFAULT 'available'
        CHECK (status IN ('uploading', 'available', 'failed')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now())
);
CREATE INDEX IF NOT EXISTS idx_workspace_files_workspace_created
    ON workspace_files(workspace_id, created_at DESC);

CREATE TABLE IF NOT EXISTS workspace_tool_flags (
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    tool_id TEXT NOT NULL,
    enabled BOOLEAN NOT NULL DEFAULT FALSE CHECK (enabled = FALSE),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    PRIMARY KEY (workspace_id, tool_id)
);

CREATE TABLE IF NOT EXISTS workspace_classifier_rules (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    name TEXT NOT NULL CHECK (char_length(name) BETWEEN 1 AND 80),
    rule JSONB NOT NULL DEFAULT '{}'::jsonb,
    tags JSONB NOT NULL DEFAULT '[]'::jsonb,
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    UNIQUE (workspace_id, name)
);

CREATE TABLE IF NOT EXISTS monthly_usage_counters (
    scope_type TEXT NOT NULL CHECK (scope_type IN ('account', 'workspace')),
    scope_id UUID NOT NULL,
    month DATE NOT NULL,
    held_nano BIGINT NOT NULL DEFAULT 0 CHECK (held_nano >= 0),
    spent_nano BIGINT NOT NULL DEFAULT 0 CHECK (spent_nano >= 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    PRIMARY KEY (scope_type, scope_id, month)
);

INSERT INTO monthly_usage_counters (scope_type, scope_id, month, spent_nano)
SELECT 'account', user_id, date_trunc('month', timezone('utc', now()))::date, SUM(cost_nano)
FROM request_logs
WHERE created_at >= date_trunc('month', timezone('utc', now()))
GROUP BY user_id
ON CONFLICT (scope_type, scope_id, month) DO UPDATE
SET spent_nano = EXCLUDED.spent_nano;

INSERT INTO monthly_usage_counters (scope_type, scope_id, month, held_nano)
SELECT 'account', user_id, date_trunc('month', timezone('utc', now()))::date, SUM(hold_nano)
FROM usage_holds
WHERE status = 'HELD' AND created_at >= date_trunc('month', timezone('utc', now()))
GROUP BY user_id
ON CONFLICT (scope_type, scope_id, month) DO UPDATE
SET held_nano = EXCLUDED.held_nano;

INSERT INTO monthly_usage_counters (scope_type, scope_id, month, spent_nano)
SELECT 'workspace', workspace_id, date_trunc('month', timezone('utc', now()))::date, SUM(cost_nano)
FROM request_logs
WHERE created_at >= date_trunc('month', timezone('utc', now()))
GROUP BY workspace_id
ON CONFLICT (scope_type, scope_id, month) DO UPDATE
SET spent_nano = EXCLUDED.spent_nano;

INSERT INTO monthly_usage_counters (scope_type, scope_id, month, held_nano)
SELECT 'workspace', workspace_id, date_trunc('month', timezone('utc', now()))::date, SUM(hold_nano)
FROM usage_holds
WHERE status = 'HELD' AND created_at >= date_trunc('month', timezone('utc', now()))
GROUP BY workspace_id
ON CONFLICT (scope_type, scope_id, month) DO UPDATE
SET held_nano = EXCLUDED.held_nano;
