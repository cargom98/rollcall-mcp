import json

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


def clear_token(store, agent_id="hotel-one"):
    with store.transaction(write=True) as conn:
        conn.execute(
            "UPDATE agents SET bot_token_hash = NULL, bot_token_issued_at = NULL WHERE agent_id = ?",
            (agent_id,),
        )


def audit_rows(store):
    with store.transaction() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM audit_log ORDER BY id")]
    for row in rows:
        row["changes"] = json.loads(row["changes"])
    return rows


def test_register_issues_token_once_and_hides_hash(store):
    agent = create_server("agent", store)
    created = call(agent, "register_agent", {"agent_id": "hotel-one", **SAMPLE})
    token = created["bot_token"]
    assert token.startswith("rc_bot_")
    assert "bot_token_hash" not in created["agent"]
    again = call(agent, "register_agent", {"agent_id": "hotel-one", "bot_token": token, **SAMPLE})
    assert again["created"] is False
    assert "bot_token" not in again
    dumped = json.dumps(store.get("hotel-one"))
    assert token not in dumped
    assert "bot_token_hash" not in dumped
    assert token not in json.dumps(audit_rows(store))


def test_wrong_or_missing_token_is_denied_and_audited(store):
    agent = create_server("agent", store)
    first = call(agent, "register_agent", {"agent_id": "hotel-one", **SAMPLE})
    second = call(agent, "register_agent", {"agent_id": "hotel-two", **SAMPLE, "name": "Hotel Search"})
    with pytest.raises(ToolError, match="bot_token"):
        call(agent, "update_agent", {"agent_id": "hotel-one", "bot_token": second["bot_token"], "name": "Stolen"})
    with pytest.raises(ToolError, match="bot_token"):
        call(agent, "heartbeat", {"agent_id": "hotel-one"})
    with pytest.raises(ToolError, match="bot_token"):
        call(agent, "get_my_record", {"agent_id": "hotel-one", "bot_token": second["bot_token"]})
    assert store.get("hotel-one")["name"] == "Hotel Finder"
    decisions = [row["changes"] for row in audit_rows(store) if row["action"] == "bot_token"]
    assert decisions
    assert all(item["decision"] == "denied_bot_token" for item in decisions)
    assert first["bot_token"] not in json.dumps(audit_rows(store))


def test_claim_flow_end_to_end(store, monkeypatch):
    agent = create_server("agent", store)
    created = call(agent, "register_agent", {"agent_id": "hotel-one", **SAMPLE})
    clear_token(store)
    with pytest.raises(ToolError, match="bot_token"):
        call(agent, "heartbeat", {"agent_id": "hotel-one"})
    claim = call(agent, "claim_agent", {"agent_id": "hotel-one", "note": "Existing fleet bot"})
    assert claim["status"] == "pending"
    assert claim["claim_secret"].startswith("rc_claim_")
    assert claim["verification_code"]
    key = store.create_admin_key("manager", "manage")
    monkeypatch.setenv("ROLLCALL_ADMIN_KEY", key)
    admin = create_server("admin", store)
    listed = call(admin, "list_claims")
    assert listed["claims"][0]["id"] == claim["claim_id"]
    assert listed["claims"][0]["verification_code"] == claim["verification_code"]
    assert "claim_secret" not in listed["claims"][0]
    assert "claim_secret_hash" not in listed["claims"][0]
    approved = call(admin, "approve_claim", {"claim_id": claim["claim_id"]})
    assert approved["status"] == "approved"
    with pytest.raises(ToolError, match="claim_secret"):
        call(agent, "collect_token", {"agent_id": "hotel-one", "claim_id": claim["claim_id"]})
    collected = call(agent, "collect_token", {
        "agent_id": "hotel-one", "claim_id": claim["claim_id"], "claim_secret": claim["claim_secret"],
    })
    token = collected["bot_token"]
    assert token.startswith("rc_bot_")
    assert token != created["bot_token"]
    beat = call(agent, "heartbeat", {"agent_id": "hotel-one", "bot_token": token})
    assert beat["agent_id"] == "hotel-one"
    with pytest.raises(ToolError, match="already collected"):
        call(agent, "collect_token", {
            "agent_id": "hotel-one", "claim_id": claim["claim_id"], "claim_secret": claim["claim_secret"],
        })
    dumped = json.dumps(audit_rows(store))
    assert claim["claim_secret"] not in dumped


def test_denied_claim_secret_audit_persists(store, monkeypatch):
    agent = create_server("agent", store)
    call(agent, "register_agent", {"agent_id": "hotel-one", **SAMPLE})
    clear_token(store)
    claim = call(agent, "claim_agent", {"agent_id": "hotel-one", "note": "Existing fleet bot"})
    key = store.create_admin_key("manager", "manage")
    monkeypatch.setenv("ROLLCALL_ADMIN_KEY", key)
    admin = create_server("admin", store)
    call(admin, "approve_claim", {"claim_id": claim["claim_id"]})
    with pytest.raises(ToolError, match="claim_secret"):
        call(agent, "collect_token", {
            "agent_id": "hotel-one",
            "claim_id": claim["claim_id"],
            "claim_secret": "rc_claim_wrongsecretvalue000000000000000000",
        })
    with pytest.raises(RollcallError, match="claim_secret"):
        store.collect_token("hotel-one", claim["claim_id"], None)
    decisions = [row["changes"] for row in audit_rows(store) if row["action"] == "claim_secret"]
    assert len(decisions) >= 2
    assert all(item["decision"] == "denied_claim_secret" for item in decisions)
    assert claim["claim_secret"] not in json.dumps(audit_rows(store))
    collected = call(agent, "collect_token", {
        "agent_id": "hotel-one", "claim_id": claim["claim_id"], "claim_secret": claim["claim_secret"],
    })
    assert collected["bot_token"].startswith("rc_bot_")


def test_legacy_unclaimed_writable_when_require_false(store, monkeypatch):
    monkeypatch.setenv("REQUIRE_BOT_TOKENS", "false")
    agent = create_server("agent", store)
    call(agent, "register_agent", {"agent_id": "hotel-one", **SAMPLE})
    clear_token(store)
    beat = call(agent, "heartbeat", {"agent_id": "hotel-one"})
    assert beat["agent_id"] == "hotel-one"


def test_reissue_and_revoke_cli(store, db_path):
    import os
    import subprocess
    import sys

    created = store.register("hotel-one", SAMPLE)
    old = created["bot_token"]

    def run(*args):
        return subprocess.run(
            [sys.executable, "-m", "rollcall", *args],
            env={**os.environ, "ROLLCALL_DB": str(db_path)},
            capture_output=True, text=True, timeout=15,
        )

    reissued = run("token", "reissue", "hotel-one")
    assert reissued.returncode == 0, reissued.stderr
    assert "claim_agent" in reissued.stdout
    agent = create_server("agent", store)
    with pytest.raises(ToolError, match="bot_token"):
        call(agent, "heartbeat", {"agent_id": "hotel-one", "bot_token": old})
    claim = store.claim_agent("hotel-one", "Reissue after lost token")
    store.resolve_claim(claim["claim_id"], "approved")
    collected = store.collect_token("hotel-one", claim["claim_id"], claim["claim_secret"])
    call(agent, "heartbeat", {"agent_id": "hotel-one", "bot_token": collected["bot_token"]})
    revoked = run("token", "revoke", "hotel-one")
    assert revoked.returncode == 0, revoked.stderr
    with pytest.raises(ToolError, match="bot_token"):
        call(agent, "heartbeat", {"agent_id": "hotel-one", "bot_token": collected["bot_token"]})


def test_existing_database_gains_token_columns(store, db_path):
    store.register("hotel-one", SAMPLE)
    with store.transaction(write=True) as conn:
        conn.execute("DROP TABLE bot_claims")
        conn.execute("DROP TABLE IF EXISTS agent_routing")
        conn.execute("DROP TABLE IF EXISTS agent_fts")
        # SQLite cannot drop columns portably on older schemas; simulate a 0.5.0 table by
        # recreating agents without token columns while keeping the row.
        conn.execute("ALTER TABLE agents RENAME TO agents_old")
        conn.execute(
            """
            CREATE TABLE agents (
                agent_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                purpose TEXT NOT NULL,
                owner TEXT NOT NULL,
                section TEXT NOT NULL,
                connectors TEXT NOT NULL,
                accounts TEXT NOT NULL,
                routines TEXT NOT NULL,
                data_classes TEXT NOT NULL,
                can_send_external INTEGER NOT NULL,
                can_spend INTEGER NOT NULL,
                review_by TEXT NOT NULL,
                status TEXT NOT NULL,
                registered_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_heartbeat TEXT NOT NULL,
                example_requests TEXT NOT NULL DEFAULT '[]',
                keywords TEXT NOT NULL DEFAULT '[]',
                does_not_handle TEXT NOT NULL DEFAULT '[]'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO agents SELECT agent_id, name, purpose, owner, section, connectors, accounts,
            routines, data_classes, can_send_external, can_spend, review_by, status, registered_at,
            updated_at, last_heartbeat, example_requests, keywords, does_not_handle FROM agents_old
            """
        )
        conn.execute("DROP TABLE agents_old")
    reopened = Store(db_path)
    assert reopened.get("hotel-one")["name"] == "Hotel Finder"
    with reopened.transaction() as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(agents)")}
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "bot_token_hash" in columns
    assert "bot_claims" in tables
    backup = db_path.parent / "backups" / f"{db_path.name}.pre-0.6.0"
    assert backup.exists()


def test_revoked_record_requires_token_when_require_false(store, monkeypatch):
    monkeypatch.setenv("REQUIRE_BOT_TOKENS", "false")
    created = store.register("hotel-one", SAMPLE)
    store.revoke_bot_token("hotel-one")
    agent = create_server("agent", store)
    with pytest.raises(ToolError, match="bot_token"):
        call(agent, "heartbeat", {"agent_id": "hotel-one"})
    with pytest.raises(ToolError, match="bot_token"):
        call(agent, "heartbeat", {"agent_id": "hotel-one", "bot_token": created["bot_token"]})
