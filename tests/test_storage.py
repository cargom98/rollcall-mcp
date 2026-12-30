import json
import os
import sqlite3
import stat
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

from rollcall.storage import Store, database_path
from rollcall.validation import RollcallError


def add(store, aid="pool", **kwargs):
    fields = dict(
        name="Home Pool",
        purpose="Monitor the swimming pool.",
        owner="Carlos Gomez",
        section="Home",
    )
    fields.update(kwargs)
    return store.register(aid, fields)


def test_create_defaults_permissions_and_persistence(store, db_path):
    result = add(store)
    a = result["agent"]
    assert result["created"]
    assert a["status"] == "pending"
    assert a["review_by"] == (datetime.now(timezone.utc).date() + timedelta(days=90)).isoformat()
    assert a["connectors"] == [] and a["can_spend"] is False
    assert Store(db_path).get("pool") == a
    assert stat.S_IMODE(db_path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(db_path.stat().st_mode) == 0o600
    conn = store._connect()
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 10000
        with store.transaction(write=True):
            pass
        store.report_usage("pool", "iAquaLink", "get_status")
        store.update("pool", {"name": "Pool"})
        conn.execute("BEGIN")
        conn.execute("SELECT * FROM agents").fetchall()
        for suffix in ("-wal", "-shm"):
            p = db_path.with_name(db_path.name + suffix)
            if p.exists():
                assert stat.S_IMODE(p.stat().st_mode) == 0o600
    finally:
        conn.close()


def test_default_database_path(monkeypatch):
    monkeypatch.delenv("ROLLCALL_DB")
    assert str(database_path()) == "/workspace/rollcall-data/rollcall.db"
    monkeypatch.setenv("ROLLCALL_DB", "")
    with pytest.raises(RollcallError):
        database_path()


def test_refuse_shared_custom_directory_and_symlink(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir(mode=0o755)
    shared.chmod(0o755)
    with pytest.raises(RollcallError):
        Store(shared / "db.sqlite")
    assert stat.S_IMODE(shared.stat().st_mode) == 0o755

    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    target = tmp_path / "target"
    target.write_text("unchanged")
    (private / "db.sqlite").symlink_to(target)
    with pytest.raises(RollcallError):
        Store(private / "db.sqlite")
    assert target.read_text() == "unchanged"


def test_reregister_and_partial_updates_preserve_status(store):
    original = add(store, connectors=["iAquaLink"], can_spend=False)["agent"]
    store.set_status("pool", "active")
    result = add(store, name="Pool monitor")
    assert not result["created"]
    a = result["agent"]
    assert a["status"] == "active"
    assert a["name"] == "Pool monitor"
    assert a["connectors"] == ["iAquaLink"]
    assert a["registered_at"] == original["registered_at"]
    assert a["review_by"] == original["review_by"]

    updated = store.update("pool", {"connectors": [], "can_send_external": True})
    assert updated["connectors"] == [] and updated["can_send_external"] is True
    audit = store.detail("pool")["recent_audit"]
    assert audit[0]["actor_role"] == "agent"
    assert audit[0]["changes"] == {
        "connectors": {"old": ["iAquaLink"], "new": []},
        "can_send_external": {"old": False, "new": True},
    }
    assert len(store.list_agents()) == 1


def test_status_audit_and_filters(store):
    add(store)
    add(store, "blog", section="GM", name="Blog writer")
    for status, action in [("active", "approve"), ("rejected", "reject"), ("retired", "retire")]:
        assert store.set_status("pool", status)["status"] == status
        entry = store.detail("pool")["recent_audit"][0]
        assert entry["action"] == action
        assert entry["actor_role"] == "admin"
        assert entry["changes"]["status"]["new"] == status
        assert entry["timestamp"]
    assert [a["agent_id"] for a in store.list_agents(section="gm")] == ["blog"]
    assert [a["agent_id"] for a in store.list_agents(status="retired")] == ["pool"]
    assert store.list_agents(status="retired", section="GM") == []
    assert add(store)["agent"]["status"] == "retired"


def test_noop_does_not_add_audit(store):
    add(store)
    before = len(store.detail("pool")["recent_audit"])
    store.update("pool", {"name": "Home Pool"})
    assert len(store.detail("pool")["recent_audit"]) == before


@pytest.mark.parametrize("sql", ["DELETE FROM audit_log", "UPDATE audit_log SET action = 'changed'"])
def test_audit_is_append_only(store, sql):
    add(store)
    with pytest.raises(sqlite3.IntegrityError):
        with store.transaction(write=True) as conn:
            conn.execute(sql)
    actions = [row["action"] for row in store.detail("pool")["recent_audit"]]
    assert "create" in actions
    assert "bot_token_issue" in actions


def test_audit_failure_rolls_back_change(store, monkeypatch):
    add(store)

    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("failure")

    monkeypatch.setattr(store, "_audit", fail)
    with pytest.raises(sqlite3.Error):
        store.update("pool", {"name": "Changed"})
    assert store.get("pool")["name"] == "Home Pool"


def test_missing_agent_and_empty_update(store):
    for call in [
        lambda: store.get("missing"),
        lambda: store.update("missing", {"name": "X"}),
        lambda: store.heartbeat("missing"),
        lambda: store.report_usage("missing", "gmail", "search"),
        lambda: store.set_status("missing", "active"),
    ]:
        with pytest.raises(RollcallError, match="not registered"):
            call()
    add(store)
    with pytest.raises(RollcallError):
        store.update("pool", {})


def test_access_vs_use(store):
    now = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)
    store.clock = lambda: now - timedelta(days=31)
    add(store, connectors=["Gmail", "Slack", "Notion"])
    store.report_usage("pool", "Notion", "search")
    store.report_usage("pool", "OldDrive", "read")

    store.clock = lambda: now - timedelta(days=2)
    store.report_usage("pool", "gmail", "search", 2)
    store.report_usage("pool", "gmail", "search", 3)
    store.report_usage("pool", "GitHub", "get_file")

    store.clock = lambda: now
    report = store.access_vs_use()
    a = report["agents"][0]
    assert a["unused_declared_connectors"] == ["Notion", "Slack"]
    assert a["undeclared_connector_usage"] == ["GitHub"]
    assert {f["type"] for f in a["flags"]} == {
        "unused_declared_connector", "undeclared_connector_usage"
    }
    assert report["flagged_agents"] == 1

    wider = store.access_vs_use(days=60)["agents"][0]
    assert wider["unused_declared_connectors"] == ["Slack"]
    assert wider["undeclared_connector_usage"] == ["GitHub", "OldDrive"]

    usage = {u["connector"]: u for u in store.detail("pool")["usage"]}
    assert usage["gmail"]["count"] == 5

    store.update("pool", {"connectors": ["gmail", "GitHub"]})
    assert store.access_vs_use()["flagged_agents"] == 0
    store.set_status("pool", "retired")
    assert store.access_vs_use()["agents"] == []


def test_heartbeat_and_stale_reviews(store):
    now = datetime(2026, 12, 29, tzinfo=timezone.utc)
    store.clock = lambda: now
    add(store, "old")
    add(store, "review", review_by="2026-12-28")
    add(store, "retired")
    add(store, "fresh")
    store.set_status("retired", "retired")

    later = now + timedelta(days=15)
    store.clock = lambda: later
    for aid in ("review", "fresh"):
        store.heartbeat(aid)
    result = {a["agent_id"]: a["reasons"] for a in store.stale_agents()["agents"]}
    assert result == {"old": ["stale_heartbeat"], "review": ["review_overdue"]}
    assert store.detail("fresh")["recent_audit"][0]["action"] == "heartbeat"


def test_concurrent_processes(db_path):
    code = """
import sys
from rollcall.storage import Store
s = Store(sys.argv[1])
s.register("shared", dict(name="Shared", purpose="Test concurrent access.", owner="Owner", section="GM"))
s.register("worker-" + sys.argv[2], dict(name="Worker", purpose="Test concurrent access.", owner="Owner", section="GM"))
for _ in range(10):
    s.report_usage("shared", "gmail", "search")
"""
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", code, str(db_path), str(i)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        for i in range(6)
    ]
    outputs = [p.communicate(timeout=60) for p in processes]
    assert [p.returncode for p in processes] == [0] * 6, outputs
    store = Store(db_path)
    assert len(store.list_agents()) == 7
    assert store.detail("shared")["usage"][0]["count"] == 60


def test_cli(store, db_path):
    add(store)

    def run(*args):
        return subprocess.run(
            [sys.executable, "-m", "rollcall", *args],
            env={**os.environ, "ROLLCALL_DB": str(db_path)},
            capture_output=True, text=True, timeout=30,
        )

    approved = run("approve", "pool")
    assert approved.returncode == 0, approved.stderr
    assert "active" in run("list").stdout
    exported = run("export", "--format", "json")
    assert json.loads(exported.stdout)["agents"][0]["status"] == "active"
    assert "# rollcall agent inventory" in run("export", "--format", "md").stdout
    assert run("approve", "missing").returncode == 1
    secret = "ghp_" + "A1b2C3d4" * 4
    rejected = run("approve", secret)
    assert rejected.returncode == 1
    assert secret not in rejected.stdout + rejected.stderr
