ALTER TABLE workspace_tool_flags DROP CONSTRAINT IF EXISTS workspace_tool_flags_enabled_check;

CREATE TABLE IF NOT EXISTS workspace_tool_executions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    tool_id TEXT NOT NULL,
    status TEXT NOT NULL,
    duration_ms INTEGER NOT NULL CHECK (duration_ms >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now())
);

CREATE INDEX IF NOT EXISTS idx_workspace_tool_executions_workspace_created
    ON workspace_tool_executions(workspace_id, created_at DESC);
