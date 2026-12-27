CREATE TABLE IF NOT EXISTS workspace_alert_rules (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    name TEXT NOT NULL CHECK (char_length(name) BETWEEN 1 AND 80),
    metric TEXT NOT NULL CHECK (metric IN (
        'success_rate_bps',
        'error_count',
        'latency_p95_ms',
        'throughput_per_minute',
        'cost_nano'
    )),
    comparator TEXT NOT NULL CHECK (comparator IN ('lt', 'gt', 'gte')),
    threshold BIGINT NOT NULL CHECK (threshold >= 0),
    window_minutes INTEGER NOT NULL CHECK (window_minutes BETWEEN 15 AND 1440),
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    UNIQUE (workspace_id, name)
);

CREATE INDEX IF NOT EXISTS idx_workspace_alert_rules_workspace
    ON workspace_alert_rules(workspace_id, enabled, updated_at DESC);

CREATE TABLE IF NOT EXISTS workspace_alert_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    rule_id UUID NOT NULL REFERENCES workspace_alert_rules(id) ON DELETE CASCADE,
    dedupe_key TEXT NOT NULL CHECK (char_length(dedupe_key) BETWEEN 1 AND 64),
    metric TEXT NOT NULL,
    comparator TEXT NOT NULL,
    threshold BIGINT NOT NULL,
    observed_value BIGINT NOT NULL,
    to_email TEXT,
    fired_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    delivered_at TIMESTAMPTZ,
    UNIQUE (rule_id, dedupe_key)
);

CREATE INDEX IF NOT EXISTS idx_workspace_alert_events_workspace
    ON workspace_alert_events(workspace_id, fired_at DESC);
