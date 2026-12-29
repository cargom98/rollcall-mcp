-- D1 schema matching the local rollcall 0.3.0 SQLite data model.
-- Admin keys are Worker secrets, not rows in this database.

CREATE TABLE IF NOT EXISTS agents (
    agent_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    purpose TEXT NOT NULL,
    owner TEXT NOT NULL,
    section TEXT NOT NULL,
    connectors TEXT NOT NULL,
    accounts TEXT NOT NULL,
    routines TEXT NOT NULL,
    data_classes TEXT NOT NULL,
    can_send_external INTEGER NOT NULL CHECK (can_send_external IN (0, 1)),
    can_spend INTEGER NOT NULL CHECK (can_spend IN (0, 1)),
    review_by TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'active', 'rejected', 'retired')),
    registered_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_heartbeat TEXT NOT NULL,
    example_requests TEXT NOT NULL DEFAULT '[]',
    keywords TEXT NOT NULL DEFAULT '[]',
    does_not_handle TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    actor_role TEXT NOT NULL CHECK (actor_role IN ('agent', 'admin')),
    agent_id TEXT NOT NULL,
    action TEXT NOT NULL,
    changes TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_log_agent ON audit_log(agent_id, id);

CREATE TRIGGER IF NOT EXISTS audit_log_no_update
BEFORE UPDATE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is append-only');
END;

CREATE TRIGGER IF NOT EXISTS audit_log_no_delete
BEFORE DELETE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is append-only');
END;

CREATE TABLE IF NOT EXISTS usage (
    agent_id TEXT NOT NULL REFERENCES agents(agent_id),
    connector TEXT NOT NULL,
    tool TEXT NOT NULL,
    count INTEGER NOT NULL CHECK (count > 0),
    first_used TEXT NOT NULL,
    last_used TEXT NOT NULL,
    PRIMARY KEY (agent_id, connector, tool)
);

CREATE TABLE IF NOT EXISTS embedding_cache (
    model TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    vector TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (model, content_hash)
);

CREATE TABLE IF NOT EXISTS route_feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL REFERENCES agents(agent_id),
    request TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('mine', 'not_mine', 'partial')),
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS route_feedback_agent ON route_feedback(agent_id, created_at);

CREATE TABLE IF NOT EXISTS usage_outcomes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL REFERENCES agents(agent_id),
    connector TEXT NOT NULL,
    tool TEXT NOT NULL,
    count INTEGER NOT NULL CHECK (count > 0),
    outcome TEXT NOT NULL CHECK (outcome IN ('ok', 'error')),
    error_kind TEXT,
    reported_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS usage_outcomes_agent ON usage_outcomes(agent_id, reported_at);
