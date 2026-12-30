-- Per-bot identity tokens. Existing rows keep a NULL hash until claimed.
-- Only the SHA-256 hash is stored. Plaintext tokens are never written.

ALTER TABLE agents ADD COLUMN bot_token_hash TEXT;
ALTER TABLE agents ADD COLUMN bot_token_issued_at TEXT;
ALTER TABLE agents ADD COLUMN bot_token_revoked_at TEXT;

CREATE TABLE IF NOT EXISTS bot_claims (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL REFERENCES agents(agent_id),
    note TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('claim', 'reissue')),
    status TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'rejected', 'collected')),
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    resolved_by TEXT,
    collected_at TEXT
);
CREATE INDEX IF NOT EXISTS bot_claims_status ON bot_claims(status, id);
CREATE INDEX IF NOT EXISTS bot_claims_agent ON bot_claims(agent_id, status);
