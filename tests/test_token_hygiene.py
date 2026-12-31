import json
from datetime import datetime, timedelta, timezone

import anyio
import pytest
from mcp.server.fastmcp.exceptions import ToolError

from rollcall.server import create_server
from rollcall.storage import Store
from rollcall.validation import RollcallError


SAMPLE = dict(
    name="Hotel Finder",
    purpose="Find and compare hotel rooms for trips.",
    owner="Carlos Gomez",
    section="Family",
)


def call(server, name, arguments=None):
    async def go():
        return await server.call_tool(name, arguments or {})

    return anyio.run(go)


def token_row(store, agent_id="hotel-one"):
    with store.transaction() as conn:
        return dict(conn.execute(
            """
            SELECT bot_token_hash, bot_token_issued_at, bot_token_last_used_at,
                   bot_token_expires_at, bot_token_revoked_at, status
            FROM agents WHERE agent_id = ?
            """,
            (agent_id,),
        ).fetchone())


def test_successful_token_auth_records_last_used(store):
    created = store.register("hotel-one", SAMPLE)
    assert token_row(store)["bot_token_last_used_at"] is None
    store.authorize_bot_token("hotel-one", created["bot_token"], "heartbeat")
    used = token_row(store)["bot_token_last_used_at"]
    assert used is not None
    dumped = json.dumps(store.get("hotel-one"))
    assert created["bot_token"] not in dumped
    assert "bot_token_hash" not in dumped
    assert "bot_token_last_used_at" not in dumped


def test_token_hygiene_lists_unused_and_missing_tokens(store, monkeypatch):
    now = datetime(2026, 12, 31, 12, tzinfo=timezone.utc)
    store.clock = lambda: now
    first = store.register("hotel-one", SAMPLE)
    store.register("hotel-two", {**SAMPLE, "name": "Hotel Search"})
    store.set_status("hotel-one", "active")
    store.set_status("hotel-two", "active")
    store.authorize_bot_token("hotel-one", first["bot_token"], "heartbeat")
    with store.transaction(write=True) as conn:
        conn.execute(
            "UPDATE agents SET bot_token_hash = NULL, bot_token_issued_at = NULL WHERE agent_id = ?",
            ("hotel-two",),
        )
        conn.execute(
            "UPDATE agents SET bot_token_last_used_at = ? WHERE agent_id = ?",
            ((now - timedelta(days=40)).isoformat(timespec="microseconds"), "hotel-one"),
        )
    report = store.token_hygiene(days=30)
    assert report["tokens"][0]["agent_id"] == "hotel-one"
    assert report["tokens"][0]["unused"] is True
    assert report["unused_tokens"][0]["agent_id"] == "hotel-one"
    assert report["active_without_token"][0]["agent_id"] == "hotel-two"
    assert report["ready_for_require_bot_tokens"] is False
    assert "REQUIRE_BOT_TOKENS=true" in report["readiness"]
    blob = json.dumps(report)
    assert first["bot_token"] not in blob
    assert "bot_token_hash" not in blob

    key = store.create_admin_key("reader", "read")
    monkeypatch.setenv("ROLLCALL_ADMIN_KEY", key)
    admin = create_server("admin", store)
    listed = call(admin, "token_hygiene", {"days": 30})
    assert listed["active_without_token"][0]["agent_id"] == "hotel-two"
    agent = create_server("agent", store)
    with pytest.raises(ToolError, match="Unknown tool"):
        call(agent, "token_hygiene", {})


def test_retire_revokes_token_and_uncollected_claims(store):
    created = store.register("hotel-one", SAMPLE)
    store.set_status("hotel-one", "active")
    store.set_status("hotel-one", "retired")
    row = token_row(store)
    assert row["status"] == "retired"
    assert row["bot_token_hash"] is None
    assert row["bot_token_revoked_at"] is not None
    with pytest.raises(RollcallError, match="bot_token"):
        store.authorize_bot_token("hotel-one", created["bot_token"], "heartbeat")

    store.register("hotel-two", {**SAMPLE, "name": "Hotel Search"})
    with store.transaction(write=True) as conn:
        conn.execute(
            "UPDATE agents SET bot_token_hash = NULL, bot_token_issued_at = NULL WHERE agent_id = ?",
            ("hotel-two",),
        )
    pending = store.claim_agent("hotel-two", "Needs a token")
    approved_agent = store.register("hotel-three", {**SAMPLE, "name": "Hotel Desk"})
    with store.transaction(write=True) as conn:
        conn.execute(
            "UPDATE agents SET bot_token_hash = NULL, bot_token_issued_at = NULL WHERE agent_id = ?",
            ("hotel-three",),
        )
    approved = store.claim_agent("hotel-three", "Approved but not collected")
    store.resolve_claim(approved["claim_id"], "approved")
    store.set_status("hotel-two", "retired")
    store.set_status("hotel-three", "retired")
    claims = {item["id"]: item["status"] for item in store.list_claims("rejected")}
    assert claims[pending["claim_id"]] == "rejected"
    assert claims[approved["claim_id"]] == "rejected"
    with pytest.raises(RollcallError, match="Retired agents cannot collect"):
        store.collect_token("hotel-three", approved["claim_id"], approved["claim_secret"])
    assert approved_agent["bot_token"].startswith("rc_bot_")


def test_optional_expiry_off_by_default_and_enforced_when_set(store, monkeypatch):
    created = store.register("hotel-one", SAMPLE)
    assert token_row(store)["bot_token_expires_at"] is None
    store.authorize_bot_token("hotel-one", created["bot_token"], "heartbeat")

    monkeypatch.setenv("BOT_TOKEN_TTL_DAYS", "7")
    timed = store.register("hotel-two", {**SAMPLE, "name": "Hotel Search"})
    expires = token_row(store, "hotel-two")["bot_token_expires_at"]
    assert expires is not None
    store.authorize_bot_token("hotel-two", timed["bot_token"], "heartbeat")
    with store.transaction(write=True) as conn:
        conn.execute(
            "UPDATE agents SET bot_token_expires_at = ? WHERE agent_id = ?",
            ((store.now() - timedelta(seconds=1)).isoformat(timespec="microseconds"), "hotel-two"),
        )
    with pytest.raises(RollcallError, match="bot_token"):
        store.authorize_bot_token("hotel-two", timed["bot_token"], "heartbeat")


def test_migration_adds_hygiene_columns_and_closes_retired_leftovers(store, db_path):
    created = store.register("hotel-one", SAMPLE)
    store.set_status("hotel-one", "retired")
    with store.transaction(write=True) as conn:
        conn.execute(
            """
            UPDATE agents
            SET status = 'retired', bot_token_hash = ?, bot_token_revoked_at = NULL
            WHERE agent_id = ?
            """,
            ("abc", "hotel-one"),
        )
        conn.execute("ALTER TABLE agents DROP COLUMN bot_token_last_used_at")
        conn.execute("ALTER TABLE agents DROP COLUMN bot_token_expires_at")
        conn.execute(
            """
            INSERT INTO bot_claims(agent_id, note, kind, status, created_at, claim_secret_hash, verification_code)
            VALUES ('hotel-one', ' leftover', 'claim', 'approved', ?, 'hash', 'ABCD1234')
            """,
            (store.stamp(),),
        )
    reopened = Store(db_path)
    with reopened.transaction() as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(agents)")}
        row = conn.execute(
            "SELECT bot_token_hash, bot_token_revoked_at FROM agents WHERE agent_id = 'hotel-one'"
        ).fetchone()
        claim = conn.execute(
            "SELECT status FROM bot_claims WHERE agent_id = 'hotel-one' AND note = ' leftover'"
        ).fetchone()
    assert "bot_token_last_used_at" in columns
    assert "bot_token_expires_at" in columns
    assert row["bot_token_hash"] is None
    assert row["bot_token_revoked_at"] is not None
    assert claim["status"] == "rejected"
    assert created["bot_token"] not in json.dumps(reopened.token_hygiene())
