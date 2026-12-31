"""Persisted routing index: FTS5 tokens and per-agent embeddings."""
from __future__ import annotations

import base64
import json
import sqlite3
from typing import Any

from . import embeddings
from .matching import document, lexical_document_tokens

ROUTING_FIELDS = frozenset({
    "name", "purpose", "section", "keywords", "example_requests",
})

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_routing (
    agent_id TEXT PRIMARY KEY REFERENCES agents(agent_id),
    content_hash TEXT NOT NULL,
    tokens TEXT NOT NULL,
    document_vector BLOB,
    example_vectors TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS agent_fts USING fts5(
    agent_id UNINDEXED,
    tokens,
    tokenize = 'unicode61 remove_diacritics 0'
);
"""


def content_hash(agent: dict[str, Any]) -> str:
    examples = "\n".join(str(x) for x in (agent.get("example_requests") or []))
    return embeddings.content_hash(document(agent) + "\n" + examples)


def fts_query(tokens: list[str]) -> str | None:
    cleaned = []
    seen: set[str] = set()
    for token in tokens:
        value = token.replace('"', " ").strip()
        if not value or value in seen:
            continue
        seen.add(value)
        cleaned.append(f'"{value}"')
    if not cleaned:
        return None
    return " OR ".join(cleaned)


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_routing (
            agent_id TEXT PRIMARY KEY REFERENCES agents(agent_id),
            content_hash TEXT NOT NULL,
            tokens TEXT NOT NULL,
            document_vector BLOB,
            example_vectors TEXT NOT NULL DEFAULT '[]',
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS agent_fts USING fts5(
            agent_id UNINDEXED,
            tokens,
            tokenize = 'unicode61 remove_diacritics 0'
        )
        """
    )


def _pack_examples(vectors: list[list[float]]) -> str:
    return json.dumps([base64.b64encode(embeddings.pack(vec)).decode("ascii") for vec in vectors])


def _unpack_examples(raw: str | None) -> list[list[float]]:
    if not raw:
        return []
    items = json.loads(raw)
    out = []
    for item in items:
        if isinstance(item, str):
            out.append(embeddings.unpack(base64.b64decode(item.encode("ascii"))))
        else:
            out.append([float(x) for x in item])
    return out


def _cache_lookup(conn: sqlite3.Connection, hashes: list[str]) -> dict[str, list[float]]:
    found: dict[str, list[float]] = {}
    if not hashes:
        return found
    for start in range(0, len(hashes), 500):
        chunk = hashes[start:start + 500]
        marks = ", ".join("?" for _ in chunk)
        for row in conn.execute(
            f"SELECT content_hash, vector FROM embedding_cache WHERE model = ? AND content_hash IN ({marks})",
            [embeddings.MODEL_NAME, *chunk],
        ):
            found[row["content_hash"]] = embeddings.unpack(row["vector"])
    return found


def _cache_store(conn: sqlite3.Connection, vectors: dict[str, list[float]], stamp: str) -> None:
    conn.executemany(
        "INSERT OR IGNORE INTO embedding_cache(model, content_hash, vector, created_at) VALUES (?, ?, ?, ?)",
        [(embeddings.MODEL_NAME, h, embeddings.pack(vec), stamp) for h, vec in vectors.items()],
    )


def embed_texts(conn: sqlite3.Connection, texts: list[str], stamp: str) -> list[list[float]] | None:
    """Embed texts using the current connection's cache. Does not open another writer."""
    if not texts:
        return []
    model = embeddings._load()
    if model is None:
        return None
    hashes = [embeddings.content_hash(t) for t in texts]
    found = _cache_lookup(conn, hashes)
    missing: list[str] = []
    lookup: dict[str, str] = {}
    for h, text in zip(hashes, texts):
        lookup.setdefault(h, text)
        if h not in found and h not in embeddings._memory and h not in missing:
            missing.append(h)
        elif h not in found and h in embeddings._memory:
            found[h] = embeddings._memory[h]
            _cache_store(conn, {h: embeddings._memory[h]}, stamp)
    if missing:
        try:
            fresh_vecs = list(model.embed([lookup[h] for h in missing]))
        except Exception:
            return None
        fresh: dict[str, list[float]] = {}
        for h, vec in zip(missing, fresh_vecs):
            value = embeddings._normalize([float(x) for x in vec])
            found[h] = value
            embeddings._memory[h] = value
            fresh[h] = value
        if fresh:
            _cache_store(conn, fresh, stamp)
    try:
        return [found[h] for h in hashes]
    except KeyError:
        return None


def _write_fts(conn: sqlite3.Connection, agent_id: str, tokens: list[str]) -> None:
    conn.execute("DELETE FROM agent_fts WHERE agent_id = ?", (agent_id,))
    conn.execute(
        "INSERT INTO agent_fts(agent_id, tokens) VALUES (?, ?)",
        (agent_id, " ".join(tokens)),
    )


def index_agent(conn: sqlite3.Connection, agent: dict[str, Any], stamp: str) -> None:
    """Store tokens, FTS row, and embeddings. Recompute vectors only when text changes."""
    digest = content_hash(agent)
    tokens = lexical_document_tokens(agent)
    row = conn.execute(
        "SELECT content_hash, document_vector, example_vectors FROM agent_routing WHERE agent_id = ?",
        (agent["agent_id"],),
    ).fetchone()
    document_vector = None
    example_vectors: list[list[float]] = []
    reuse = (
        row is not None
        and row["content_hash"] == digest
        and row["document_vector"] is not None
    )
    if reuse:
        document_vector = embeddings.unpack(row["document_vector"])
        example_vectors = _unpack_examples(row["example_vectors"])
    else:
        texts = [document(agent), *[str(x) for x in (agent.get("example_requests") or [])]]
        vectors = embed_texts(conn, texts, stamp)
        if vectors:
            document_vector = vectors[0]
            example_vectors = vectors[1:]
        elif row is not None and row["content_hash"] == digest and row["document_vector"] is not None:
            document_vector = embeddings.unpack(row["document_vector"])
            example_vectors = _unpack_examples(row["example_vectors"])
    conn.execute(
        """
        INSERT INTO agent_routing(agent_id, content_hash, tokens, document_vector, example_vectors, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(agent_id) DO UPDATE SET
            content_hash = excluded.content_hash,
            tokens = excluded.tokens,
            document_vector = excluded.document_vector,
            example_vectors = excluded.example_vectors,
            updated_at = excluded.updated_at
        """,
        (
            agent["agent_id"],
            digest,
            json.dumps(tokens),
            embeddings.pack(document_vector) if document_vector is not None else None,
            _pack_examples(example_vectors),
            stamp,
        ),
    )
    _write_fts(conn, agent["agent_id"], tokens)


def backfill(conn: sqlite3.Connection, stamp: str) -> int:
    """Index agents whose routing row is missing, stale, or lacks vectors."""
    agents = []
    for row in conn.execute("SELECT * FROM agents"):
        item = dict(row)
        for key in ("example_requests", "keywords", "does_not_handle"):
            item[key] = json.loads(item[key]) if item.get(key) is not None else []
        agents.append(item)
    existing = {
        r["agent_id"]: r
        for r in conn.execute("SELECT agent_id, content_hash, document_vector FROM agent_routing")
    }
    fts_ids = {r["agent_id"] for r in conn.execute("SELECT agent_id FROM agent_fts")}
    changed = 0
    needs_vectors = any(
        existing.get(agent["agent_id"]) is None
        or existing[agent["agent_id"]]["document_vector"] is None
        for agent in agents
    )
    model_ready = embeddings.available() if needs_vectors else False
    for agent in agents:
        digest = content_hash(agent)
        row = existing.get(agent["agent_id"])
        missing_vectors = model_ready and (row is None or row["document_vector"] is None)
        stale = row is None or row["content_hash"] != digest or agent["agent_id"] not in fts_ids
        if stale or missing_vectors:
            index_agent(conn, agent, stamp)
            changed += 1
    return changed


def load_active(conn: sqlite3.Connection) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Return active routing records and stored tokens/vectors. Omits connectors and accounts."""
    agents: list[dict[str, Any]] = []
    stored: dict[str, dict[str, Any]] = {}
    rows = conn.execute(
        """
        SELECT a.agent_id, a.name, a.purpose, a.section, a.status, a.last_heartbeat,
               a.example_requests, a.keywords, a.does_not_handle,
               r.tokens, r.document_vector, r.example_vectors, r.content_hash
        FROM agents a
        LEFT JOIN agent_routing r ON r.agent_id = a.agent_id
        WHERE a.status = 'active'
        ORDER BY a.section, a.name, a.agent_id
        """
    )
    for row in rows:
        agent = {
            "agent_id": row["agent_id"],
            "name": row["name"],
            "purpose": row["purpose"],
            "section": row["section"],
            "status": row["status"],
            "last_heartbeat": row["last_heartbeat"],
            "example_requests": json.loads(row["example_requests"] or "[]"),
            "keywords": json.loads(row["keywords"] or "[]"),
            "does_not_handle": json.loads(row["does_not_handle"] or "[]"),
        }
        agents.append(agent)
        tokens = json.loads(row["tokens"]) if row["tokens"] else lexical_document_tokens(agent)
        document_vector = embeddings.unpack(row["document_vector"]) if row["document_vector"] else None
        stored[agent["agent_id"]] = {
            "tokens": tokens,
            "document": document_vector,
            "examples": _unpack_examples(row["example_vectors"]) if row["example_vectors"] else [],
            "content_hash": row["content_hash"],
        }
    return agents, stored


def fts_match(conn: sqlite3.Connection, tokens: list[str]) -> set[str] | None:
    query = fts_query(tokens)
    if query is None:
        return set()
    try:
        return {
            row["agent_id"]
            for row in conn.execute(
                "SELECT agent_id FROM agent_fts WHERE agent_fts MATCH ?",
                (query,),
            )
        }
    except sqlite3.OperationalError:
        return None
