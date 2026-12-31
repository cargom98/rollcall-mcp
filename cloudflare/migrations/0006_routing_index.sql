-- Precomputed routing index for who_handles.
-- Embeddings are filled by the Worker on register/update and by backfill.
-- D1 supports FTS5; tokens are the same stemmed terms used by BM25.

CREATE TABLE IF NOT EXISTS agent_routing (
    agent_id TEXT PRIMARY KEY REFERENCES agents(agent_id),
    content_hash TEXT NOT NULL,
    tokens TEXT NOT NULL,
    document_vector TEXT,
    example_vectors TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS agent_fts USING fts5(
    agent_id UNINDEXED,
    tokens,
    tokenize = 'unicode61 remove_diacritics 0'
);

CREATE TABLE IF NOT EXISTS routing_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

INSERT OR IGNORE INTO routing_meta(key, value) VALUES ('generation', '0');
INSERT OR IGNORE INTO routing_meta(key, value) VALUES ('needs_backfill', '1');
