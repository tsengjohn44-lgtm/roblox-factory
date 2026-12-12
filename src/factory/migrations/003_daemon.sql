-- Keep publication retries distinct from new executions, even across a restart.
ALTER TABLE jobs ADD COLUMN head_sha TEXT;
ALTER TABLE jobs ADD COLUMN pending_sha TEXT;
ALTER TABLE jobs ADD COLUMN fix_logs TEXT NOT NULL DEFAULT '[]';
ALTER TABLE jobs ADD COLUMN escalation_reason TEXT;

CREATE TABLE agent_limits (
    agent TEXT PRIMARY KEY NOT NULL,
    limited_until TEXT NOT NULL,
    probe_required INTEGER NOT NULL CHECK (probe_required IN (0, 1))
);
