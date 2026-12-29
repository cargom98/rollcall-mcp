-- Pending profile changes for approved (active) bots.
-- Agent-role register/update on an active record queues a diff here instead of applying it.

CREATE TABLE IF NOT EXISTS pending_agent_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL REFERENCES agents(agent_id),
    requested_by TEXT NOT NULL,
    changes TEXT NOT NULL,
    proposed TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'rejected', 'superseded')),
    resolved_at TEXT,
    resolved_by TEXT
);
CREATE INDEX IF NOT EXISTS pending_agent_changes_status ON pending_agent_changes(status, id);
CREATE INDEX IF NOT EXISTS pending_agent_changes_agent ON pending_agent_changes(agent_id, status);
