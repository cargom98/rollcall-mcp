import hashlib
import hmac
import json
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.fastmcp.exceptions import ToolError

from rollcall import cli
from rollcall.server import create_server
from rollcall.storage import Store
from rollcall.validation import RollcallError

AGENT = {
    "register_agent", "update_agent", "heartbeat", "report_usage",
    "who_handles", "get_my_record", "route_feedback",
    "claim_agent", "collect_token",
}
READ = {
    "list_agents", "get_agent", "find_overlaps", "access_vs_use",
    "stale_agents", "blast_radius", "export_inventory",
    "routing_misses", "connector_health", "list_pending_changes",
    "list_claims", "check_new_agent", "digest", "token_hygiene",
}
MANAGE = {
    "approve_agent", "reject_agent", "retire_agent",
    "approve_pending_change", "reject_pending_change",
    "approve_claim", "reject_claim",
    "reissue_bot_token", "revoke_bot_token",
}
STATUS = {"approve_agent", "reject_agent", "retire_agent"}


@pytest.fixture(autouse=True)
def clear_admin_env(monkeypatch):
    monkeypatch.delenv("ROLLCALL_ADMIN_KEY", raising=False)


def run_cli(db_path, *args, key=None):
    env = {"PATH": os.environ.get("PATH", ""), "ROLLCALL_DB": str(db_path)}
    if key is not None:
        env["ROLLCALL_ADMIN_KEY"] = key
    return subprocess.run(
        [sys.executable, "-m", "rollcall", *args],
        env=env, input="", capture_output=True, text=True, timeout=15,
    )


def audit(store):
    with store.transaction() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM audit_log ORDER BY id")]
    for row in rows:
        row["changes"] = json.loads(row["changes"])
    return rows


def calls(store):
    return [r for r in audit(store) if r["action"] == "admin_tool_call"]


def add(store):
    return store.register("pool", dict(
        name="Home Pool", purpose="Monitor the swimming pool.",
        owner="Owner", section="Home",
    ))["bot_token"]


def args_for(name):
    if name in {"approve_pending_change", "reject_pending_change"}:
        return {"change_id": 1}
    if name in {"approve_claim", "reject_claim"}:
        return {"claim_id": 1}
    if name in {"reissue_bot_token", "revoke_bot_token"}:
        return {"agent_id": "missing-bot"}
    if name == "check_new_agent":
        return {
            "name": "Pool Helper",
            "description": "Monitor the swimming pool temperature and chemistry.",
        }
    return {"agent_id": "pool"} if name in STATUS | {"get_agent"} else {}


def call(server, name, arguments=None):
    async def go():
        return await server.call_tool(name, args_for(name) if arguments is None else arguments)
    return anyio.run(go)


def key_for(store, scope, invalid_case):
    if invalid_case == "missing":
        return None
    if invalid_case == "empty":
        return ""
    if invalid_case == "unknown":
        return "rc_admin_" + "x" * 43
    key = store.create_admin_key("revoked-reader", scope)
    store.revoke_admin_key("revoked-reader")
    return key


@pytest.mark.parametrize("scope", ["read", "manage"])
def test_cli_create_list_revoke(store, db_path, monkeypatch, scope):
    created = run_cli(db_path, "admin-key", "create", "--label", "inventory-reader", "--scope", scope)
    assert created.returncode == 0, created.stderr
    assert re.fullmatch(r"rc_admin_[A-Za-z0-9_-]{43}\n", created.stdout)
    key = created.stdout.strip()
    digest = hashlib.sha256(key.encode()).hexdigest()
    assert created.stderr == ""

    with store.transaction() as conn:
        row = dict(conn.execute("SELECT * FROM admin_keys").fetchone())
    assert row["label"] == "inventory-reader"
    assert row["scope"] == scope
    assert row["key_hash"] == digest
    assert row["created_at"]
    assert row["last_used_at"] is None and row["revoked_at"] is None

    duplicate = run_cli(db_path, "admin-key", "create", "--label", "inventory-reader", "--scope", "read")
    assert duplicate.returncode == 1
    assert duplicate.stdout == ""

    monkeypatch.setenv("ROLLCALL_ADMIN_KEY", key)
    call(create_server("admin", store), "list_agents")
    assert store.list_admin_keys()[0]["last_used_at"]

    revoked = run_cli(db_path, "admin-key", "revoke", "--label", "inventory-reader")
    assert revoked.returncode == 0
    assert store.list_admin_keys()[0]["revoked_at"]
    assert run_cli(db_path, "admin-key", "revoke", "--label", "inventory-reader").returncode == 1
    assert run_cli(db_path, "admin-key", "revoke", "--label", "missing").returncode == 1

    listed = run_cli(db_path, "admin-key", "list")
    assert listed.returncode == 0
    meta = store.list_admin_keys()[0]
    for value in meta.values():
        if value is not None:
            assert value in listed.stdout

    events = [r for r in audit(store) if r["action"].startswith("admin_key_")]
    assert [r["action"] for r in events] == ["admin_key_create", "admin_key_revoke"]
    assert all(r["actor_role"] == "admin" for r in events)
    assert events[0]["changes"] == {"key_label": "inventory-reader", "scope": scope, "agent_id": None}
    assert events[1]["changes"] == {"key_label": "inventory-reader", "scope": scope}

    public = "".join(r.stdout + r.stderr for r in (duplicate, revoked, listed)) + json.dumps(audit(store))
    assert key not in public
    assert digest not in public
    for path in db_path.parent.iterdir():
        assert key.encode() not in path.read_bytes()


def test_generation_uses_256_bit_token(store, monkeypatch):
    seen = []
    def token(n):
        seen.append(n)
        return "A" * 43
    monkeypatch.setattr("rollcall.admin_keys.secrets.token_urlsafe", token)
    assert store.create_admin_key("reader", "read") == "rc_admin_" + "A" * 43
    assert seen == [32]


@pytest.mark.parametrize("scope", ["read", "manage"])
@pytest.mark.parametrize("case,message", [
    ("missing", "requires ROLLCALL_ADMIN_KEY"),
    ("empty", "requires ROLLCALL_ADMIN_KEY"),
    ("unknown", "invalid or unknown"),
    ("revoked", "revoked"),
])
def test_startup_refused(store, monkeypatch, scope, case, message):
    key = key_for(store, scope, case)
    if key is not None:
        monkeypatch.setenv("ROLLCALL_ADMIN_KEY", key)
    with pytest.raises(RollcallError, match=message) as exc:
        create_server("admin", store)
    if key:
        assert key not in str(exc.value)


def test_constant_time_comparison(store, monkeypatch):
    store.create_admin_key("first", "manage")
    key = store.create_admin_key("second", "read")
    store.create_admin_key("third", "read")
    compared = []
    original = hmac.compare_digest

    def compare(a, b):
        compared.append((a, b))
        return original(a, b)

    monkeypatch.setattr("rollcall.admin_keys.hmac.compare_digest", compare)
    monkeypatch.setenv("ROLLCALL_ADMIN_KEY", key)
    server = create_server("admin", store)
    assert len(compared) == 3
    call(server, "list_agents")
    assert len(compared) == 6


@pytest.mark.parametrize("scope", ["read", "manage"])
def test_scopes_audit_and_revocation(store, monkeypatch, scope):
    add(store)
    key = store.create_admin_key("bot-" + scope, scope)
    monkeypatch.setenv("ROLLCALL_ADMIN_KEY", key)
    server = create_server("admin", store)

    async def names():
        return {t.name for t in await server.list_tools()}

    assert anyio.run(names) == (READ if scope == "read" else AGENT | READ | MANAGE)
    assert store.list_admin_keys()[0]["last_used_at"] is None

    for name in sorted(READ):
        call(server, name)
    for name in sorted(STATUS):
        if scope == "read":
            with pytest.raises(ToolError, match="does not permit"):
                call(server, name)
            assert store.get("pool")["status"] == "pending"
        else:
            call(server, name)
    for name in sorted(MANAGE - STATUS):
        if scope == "read":
            with pytest.raises(ToolError, match="does not permit"):
                call(server, name)
        else:
            with pytest.raises(ToolError, match="not found|not registered"):
                call(server, name)

    entries = calls(store)
    assert [e["changes"]["tool"] for e in entries] == sorted(READ) + sorted(STATUS) + sorted(MANAGE - STATUS)
    assert all(e["changes"]["key_label"] == "bot-" + scope for e in entries)
    assert all(e["actor_role"] == "admin" for e in entries)
    assert [e["changes"]["decision"] for e in entries[len(READ):]] == [
        "denied" if scope == "read" else "allowed"
    ] * len(MANAGE)
    used = store.list_admin_keys()[0]["last_used_at"]
    assert used

    store.revoke_admin_key("bot-" + scope)
    for name in sorted(READ | MANAGE):
        with pytest.raises(ToolError, match="revoked"):
            call(server, name)
    denied = calls(store)[len(entries):]
    assert len(denied) == len(READ | MANAGE)
    assert all(
        e["changes"]["key_label"] == "bot-" + scope and e["changes"]["decision"] == "denied"
        for e in denied
    )
    assert store.list_admin_keys()[0]["last_used_at"] == used


def test_unknown_tool_and_invalid_arguments_do_not_leak(store, monkeypatch):
    key = store.create_admin_key("reader", "read")
    monkeypatch.setenv("ROLLCALL_ADMIN_KEY", key)
    server = create_server("admin", store)
    for name, arguments in [
        (key, {}),
        ("get_agent", {"agent_id": key}),
        ("get_agent", {}),
    ]:
        with pytest.raises(ToolError) as exc:
            call(server, name, arguments)
        assert key not in str(exc.value)
    entries = calls(store)
    assert [e["changes"]["tool"] for e in entries] == ["<unknown>", "get_agent", "get_agent"]
    assert key not in json.dumps(audit(store))


def test_audit_failure_prevents_admin_action(store, monkeypatch):
    add(store)
    key = store.create_admin_key("manager", "manage")
    monkeypatch.setenv("ROLLCALL_ADMIN_KEY", key)
    server = create_server("admin", store)

    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("failure")

    monkeypatch.setattr(store, "_audit", fail)
    with pytest.raises(ToolError, match="Database operation failed"):
        call(server, "approve_agent")
    assert store.get("pool")["status"] == "pending"
    assert store.list_admin_keys()[0]["last_used_at"] is None


def test_mutation_rechecks_key_in_transaction(store, monkeypatch):
    add(store)
    key = store.create_admin_key("manager", "manage")
    monkeypatch.setenv("ROLLCALL_ADMIN_KEY", key)
    server = create_server("admin", store)
    original = store.authorize_admin_call

    def revoke_after_authorization(*args, **kwargs):
        result = original(*args, **kwargs)
        store.revoke_admin_key("manager")
        return result

    monkeypatch.setattr(store, "authorize_admin_call", revoke_after_authorization)
    with pytest.raises(ToolError, match="revoked"):
        call(server, "approve_agent")
    assert store.get("pool")["status"] == "pending"


def test_invalid_labels_and_scopes(store):
    key = store.create_admin_key("reader", "read")
    for bad in ("", "   ", "a\nb", "x" * 121, key, "rc_admin_abc"):
        with pytest.raises(RollcallError) as exc:
            store.create_admin_key(bad, "read")
        assert key not in str(exc.value)
    with pytest.raises(RollcallError):
        store.create_admin_key("other", "owner")
    assert len(store.list_admin_keys()) == 1


def test_failed_key_audit_creates_no_key(store, monkeypatch):
    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("failure")
    monkeypatch.setattr(store, "_audit", fail)
    with pytest.raises(sqlite3.Error):
        store.create_admin_key("reader", "read")
    assert store.list_admin_keys() == []


def test_owner_cli_needs_no_key(store, db_path):
    add(store)
    assert run_cli(db_path, "list").returncode == 0
    assert "pool" in run_cli(db_path, "list").stdout
    assert run_cli(db_path, "approve", "pool").returncode == 0
    exported = run_cli(db_path, "export", "--format", "json")
    assert exported.returncode == 0
    assert json.loads(exported.stdout)["agents"][0]["status"] == "active"
    assert run_cli(db_path, "admin-key", "list").stdout.strip() == "No admin keys."


def test_existing_database_gains_key_table(store, db_path):
    add(store)
    with store.transaction(write=True) as conn:
        conn.execute("DROP TABLE admin_keys")
    reopened = Store(db_path)
    assert reopened.get("pool")["agent_id"] == "pool"
    assert reopened.list_admin_keys() == []


def test_create_prints_only_key(store, capsys):
    assert cli.main(["admin-key", "create", "--label", "reader", "--scope", "read"]) == 0
    out = capsys.readouterr()
    assert len(out.out.splitlines()) == 1
    assert out.out.startswith("rc_admin_")
    assert out.err == ""


@pytest.mark.parametrize("case,message", [
    ("missing", "requires ROLLCALL_ADMIN_KEY"),
    ("empty", "requires ROLLCALL_ADMIN_KEY"),
    ("unknown", "invalid or unknown"),
    ("revoked", "revoked"),
])
def test_stdio_startup_refused(store, db_path, case, message):
    key = key_for(store, "manage", case)
    result = run_cli(db_path, "serve", "--role", "admin", key=key)
    assert result.returncode == 1
    assert result.stdout == ""
    assert message in result.stderr
    if key:
        assert key not in result.stderr


@asynccontextmanager
async def connect(db_path, role, errlog, key=None):
    env = {"ROLLCALL_DB": str(db_path)}
    if key is not None:
        env["ROLLCALL_ADMIN_KEY"] = key
    params = StdioServerParameters(
        command=str(Path(sys.executable).parent / "rollcall"),
        args=["serve", "--role", role],
        env=env,
    )
    async with stdio_client(params, errlog=errlog) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield session


@pytest.mark.parametrize("scope", ["read", "manage"])
def test_stdio_scopes_audit_and_mid_session_revoke(store, db_path, tmp_path, scope):
    pool_token = add(store)
    created = run_cli(db_path, "admin-key", "create", "--label", "session-bot", "--scope", scope)
    assert created.returncode == 0
    key = created.stdout.strip()
    other = store.create_admin_key("other-reader", "read")
    log_path = tmp_path / "admin.log"

    async def scenario(errlog):
        with anyio.fail_after(60):
            async with (
                connect(db_path, "admin", errlog, key) as admin,
                connect(db_path, "admin", errlog, other) as other_admin,
                connect(db_path, "agent", errlog, "invalid-but-ignored") as agent,
            ):
                tools = {t.name for t in (await admin.list_tools()).tools}
                assert tools == (READ if scope == "read" else AGENT | READ | MANAGE)

                for name in sorted(READ):
                    result = await admin.call_tool(name, args_for(name))
                    assert not result.isError, result.content

                for name in ("approve_agent", "reject_agent", "retire_agent"):
                    result = await admin.call_tool(name, {"agent_id": "pool"})
                    if scope == "read":
                        assert result.isError
                        assert store.get("pool")["status"] == "pending"
                    else:
                        assert not result.isError, result.content
                assert store.get("pool")["status"] == ("pending" if scope == "read" else "retired")

                expected = sorted(READ) + ["approve_agent", "reject_agent", "retire_agent"]
                entries = calls(store)
                assert [e["changes"]["tool"] for e in entries] == expected
                assert all(e["changes"]["key_label"] == "session-bot" for e in entries)

                revoked = run_cli(db_path, "admin-key", "revoke", "--label", "session-bot")
                assert revoked.returncode == 0
                for name in sorted(READ | MANAGE):
                    result = await admin.call_tool(name, args_for(name))
                    assert result.isError
                    text = " ".join(getattr(c, "text", "") for c in result.content)
                    assert "revoked" in text
                    assert key not in text

                denied = calls(store)[len(entries):]
                assert len(denied) == len(READ | MANAGE)
                assert all(
                    e["changes"]["decision"] == "denied"
                    and e["changes"]["key_label"] == "session-bot"
                    for e in denied
                )

                assert not (await other_admin.call_tool("list_agents", {})).isError
                assert calls(store)[-1]["changes"]["key_label"] == "other-reader"
                heartbeat = await agent.call_tool(
                    "heartbeat", {"agent_id": "pool", "bot_token": pool_token}
                )
                if scope == "manage":
                    assert heartbeat.isError
                else:
                    assert not heartbeat.isError
                assert not (await agent.call_tool(
                    "who_handles", {"request": "Monitor the swimming pool temperature."}
                )).isError

    with log_path.open("w") as errlog:
        anyio.run(scenario, errlog)

    logs = log_path.read_text()
    for secret in (key, other):
        assert secret not in logs
        assert secret not in json.dumps(audit(store))
    for meta in store.list_admin_keys():
        assert meta["last_used_at"]
