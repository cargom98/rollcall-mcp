import json
import sqlite3

from rollcall import embeddings
from rollcall.routing_index import content_hash
from rollcall.storage import Store


def _add(store, aid="linkedin"):
    store.register(aid, {
        "name": "GM · LinkedIn",
        "purpose": "Curates cloud news and drafts LinkedIn posts for Carlos.",
        "owner": "Carlos Gomez",
        "section": "GM",
        "keywords": ["LinkedIn", "Buffer"],
        "example_requests": ["Draft a LinkedIn post about the new article"],
    })
    store.set_status(aid, "active")


def test_register_writes_fts_and_embeddings(store, db_path):
    _add(store)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM agent_routing WHERE agent_id = 'linkedin'").fetchone()
    assert row is not None
    assert json.loads(row["tokens"])
    fts = conn.execute("SELECT agent_id FROM agent_fts WHERE agent_fts MATCH 'linkedin'").fetchall()
    assert [r["agent_id"] for r in fts] == ["linkedin"]
    if embeddings.available():
        assert row["document_vector"] is not None
        assert json.loads(row["example_vectors"])
    conn.close()


def test_update_recomputes_only_when_routing_text_changes(store, db_path):
    if not embeddings.available():
        return
    _add(store)
    conn = sqlite3.connect(db_path)
    before = conn.execute(
        "SELECT content_hash, document_vector, updated_at FROM agent_routing WHERE agent_id = 'linkedin'"
    ).fetchone()
    conn.close()
    store.update("linkedin", {"connectors": ["linkedin"]})
    conn = sqlite3.connect(db_path)
    after_access = conn.execute(
        "SELECT content_hash, document_vector FROM agent_routing WHERE agent_id = 'linkedin'"
    ).fetchone()
    conn.close()
    assert after_access[0] == before[0]
    assert after_access[1] == before[1]
    store.update("linkedin", {"purpose": "Drafts LinkedIn posts and comment replies about MCP security."})
    conn = sqlite3.connect(db_path)
    after_text = conn.execute(
        "SELECT content_hash, document_vector FROM agent_routing WHERE agent_id = 'linkedin'"
    ).fetchone()
    conn.close()
    assert after_text[0] != before[0]
    assert after_text[1] != before[1]


def test_heartbeat_does_not_rewrite_routing_row(store, db_path):
    _add(store)
    conn = sqlite3.connect(db_path)
    before = conn.execute(
        "SELECT content_hash, updated_at FROM agent_routing WHERE agent_id = 'linkedin'"
    ).fetchone()
    conn.close()
    store.heartbeat("linkedin")
    conn = sqlite3.connect(db_path)
    after = conn.execute(
        "SELECT content_hash, updated_at FROM agent_routing WHERE agent_id = 'linkedin'"
    ).fetchone()
    conn.close()
    assert after == before


def test_backfill_indexes_legacy_rows(store, db_path):
    _add(store)
    conn = sqlite3.connect(db_path)
    conn.execute("DELETE FROM agent_routing")
    conn.execute("DELETE FROM agent_fts")
    conn.commit()
    conn.close()
    reopened = Store(db_path)
    result = reopened.who_handles("Draft a LinkedIn post")
    assert result["matches"][0]["agent_id"] == "linkedin"
    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT count(*) FROM agent_routing").fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM agent_fts").fetchone()[0] == 1
    conn.close()


def test_content_hash_changes_with_examples(store):
    _add(store)
    agent = store.get("linkedin")
    first = content_hash(agent)
    agent["example_requests"] = ["Write a LinkedIn comment reply"]
    assert content_hash(agent) != first


def test_who_handles_does_not_return_connectors(store):
    _add(store)
    store.update("linkedin", {"connectors": ["linkedin"], "accounts": ["carlos"]})
    payload = json.dumps(store.who_handles("Draft a LinkedIn post"))
    assert "connectors" not in payload
    assert "accounts" not in payload
