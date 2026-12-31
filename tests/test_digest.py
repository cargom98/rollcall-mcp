import json
import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import anyio
import pytest
from mcp.server.fastmcp.exceptions import ToolError

from rollcall.server import create_server
from rollcall.storage import Store
from rollcall.validation import RollcallError


def add(store, aid, name=None, **kwargs):
    fields = dict(
        name=name or aid,
        purpose="Handle a distinct test job for digest coverage.",
        owner="Carlos Gomez",
        section="GM",
    )
    fields.update(kwargs)
    return store.register(aid, fields)


def call(server, name, arguments=None):
    async def go():
        return await server.call_tool(name, arguments or {})

    return anyio.run(go)


def run_cli(db_path, *args):
    env = {"PATH": os.environ.get("PATH", ""), "ROLLCALL_DB": str(db_path)}
    return subprocess.run(
        [sys.executable, "-m", "rollcall", *args],
        env=env, input="", capture_output=True, text=True, timeout=15,
    )


def test_empty_digest_says_nothing_needs_attention(store):
    result = store.digest()
    assert result["since_days"] == 7
    assert result["counts"] == {
        "newly_stale_agents": 0,
        "connectors_in_error": 0,
        "routing_miss_bots": 0,
        "pending_approvals": 0,
        "pending_changes": 0,
        "pending_claims": 0,
        "active_without_token": 0,
    }
    assert result["summary"] == "Rollcall digest for the last 7 days: nothing needs attention."
    dumped = json.dumps(result)
    assert "bot_token" not in dumped
    assert "claim_secret" not in dumped
    assert "bot_token_hash" not in dumped


def test_digest_collects_health_and_pending_work(store, db_path):
    now = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
    store.clock = lambda: now

    pending = add(store, "pending-bot", "Pending Bot")
    assert pending["agent"]["status"] == "pending"

    stale = add(store, "stale-bot", "Stale Bot")
    store.set_status("stale-bot", "active")
    old = add(store, "old-stale", "Old Stale")
    store.set_status("old-stale", "active")
    healthy = add(store, "healthy-bot", "Healthy Bot")
    store.set_status("healthy-bot", "active")

    store.report_usage("healthy-bot", "shell", "df", 2, "error", "timeout")
    store.route_feedback("healthy-bot", "Draft a LinkedIn post", "not_mine")

    tokenless = add(store, "tokenless", "Tokenless Bot")
    store.set_status("tokenless", "active")
    with store.transaction(write=True) as conn:
        conn.execute(
            "UPDATE agents SET bot_token_hash = NULL, bot_token_issued_at = NULL WHERE agent_id = ?",
            ("tokenless",),
        )
    claim = store.claim_agent("tokenless", "Need a token after rollout.")

    queued = store.update(
        "healthy-bot",
        {"purpose": "Handle a queued digest change for the approved bot."},
        lock_active=True,
    )
    assert queued["queued"] is True

    conn = sqlite3.connect(db_path)
    conn.execute(
        "UPDATE agents SET last_heartbeat = ? WHERE agent_id = ?",
        ((now - timedelta(days=16)).isoformat(timespec="microseconds"), "stale-bot"),
    )
    conn.execute(
        "UPDATE agents SET last_heartbeat = ? WHERE agent_id = ?",
        ((now - timedelta(days=40)).isoformat(timespec="microseconds"), "old-stale"),
    )
    conn.commit()
    conn.close()

    result = store.digest(7)
    assert [a["agent_id"] for a in result["newly_stale_agents"]] == ["stale-bot"]
    assert "old-stale" not in {a["agent_id"] for a in result["newly_stale_agents"]}
    assert result["connectors_in_error"][0]["connector"] == "shell"
    assert result["connectors_in_error"][0]["status"] == "failing"
    assert result["routing_misses"][0]["agent_id"] == "healthy-bot"
    assert result["pending_approvals"][0]["agent_id"] == "pending-bot"
    assert result["pending_changes"][0]["agent_id"] == "healthy-bot"
    assert result["pending_claims"][0]["claim_id"] == claim["claim_id"]
    assert result["pending_claims"][0]["verification_code"] == claim["verification_code"]
    assert result["active_without_token"][0]["agent_id"] == "tokenless"
    assert result["counts"]["newly_stale_agents"] == 1
    assert result["counts"]["connectors_in_error"] == 1
    assert result["counts"]["routing_miss_bots"] == 1
    assert "newly stale bot" in result["summary"]
    dumped = json.dumps(result)
    assert stale["bot_token"] not in dumped
    assert healthy["bot_token"] not in dumped
    assert claim["claim_secret"] not in dumped
    assert "bot_token_hash" not in dumped
    assert "marriott" not in dumped


def test_digest_since_window_and_validation(store):
    with pytest.raises(RollcallError):
        store.digest(0)
    with pytest.raises(RollcallError):
        store.digest(4000)
    result = store.digest(1)
    assert result["since_days"] == 1
    assert result["summary"].startswith("Rollcall digest for the last 1 day:")


def test_digest_is_admin_read_only_and_hidden_from_agents(store, monkeypatch):
    add(store, "pool", "Home Pool", connectors=["iAquaLink"], accounts=["Home iAquaLink"])
    store.set_status("pool", "active")
    agent = create_server("agent", store)
    with pytest.raises(ToolError):
        call(agent, "digest")
    async def agent_names():
        return {t.name for t in await agent.list_tools()}

    assert "digest" not in anyio.run(agent_names)

    key = store.create_admin_key("digest-reader", "read")
    monkeypatch.setenv("ROLLCALL_ADMIN_KEY", key)
    admin = create_server("admin", store)

    async def admin_names():
        return {t.name for t in await admin.list_tools()}

    assert "digest" in anyio.run(admin_names)
    payload = call(admin, "digest", {"since": 7})
    assert payload["counts"]["pending_approvals"] == 0
    assert "iAquaLink" not in json.dumps(call(agent, "who_handles", {"request": "Monitor the pool"}))
    dumped = json.dumps(payload)
    assert "bot_token_hash" not in dumped
    # Admin digest may name connectors that are in error, but this fleet has none.
    assert payload["connectors_in_error"] == []


def test_cli_digest_json_and_text(store, db_path):
    add(store, "pending-bot", "Pending Bot")
    json_run = run_cli(db_path, "digest")
    assert json_run.returncode == 0, json_run.stderr
    payload = json.loads(json_run.stdout)
    assert payload["counts"]["pending_approvals"] == 1
    assert payload["summary"]
    text_run = run_cli(db_path, "digest", "--format", "text", "--since", "7")
    assert text_run.returncode == 0, text_run.stderr
    assert text_run.stdout.strip() == payload["summary"]
    bad = run_cli(db_path, "digest", "--since", "0")
    assert bad.returncode == 1
    assert "since" in bad.stderr
