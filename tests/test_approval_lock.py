import json
import os
import sqlite3
import subprocess
import sys

from rollcall.storage import Store


SAMPLE = dict(
    name="Hotel Finder",
    purpose="Find and compare hotel rooms for trips.",
    owner="Carlos Gomez",
    section="Family",
    connectors=["marriott"],
    accounts=["Personal Marriott"],
)


def test_agent_update_on_pending_applies_immediately(store):
    store.register("hotel-one", SAMPLE)
    updated = store.update("hotel-one", {"name": "Hotel Desk"}, lock_active=True)
    assert updated["name"] == "Hotel Desk"
    assert updated["status"] == "pending"
    assert store.list_pending_changes() == []


def test_agent_update_on_active_is_queued_until_approved(store):
    store.register("hotel-one", SAMPLE)
    store.set_status("hotel-one", "active")
    queued = store.update(
        "hotel-one",
        {"purpose": "Book hotel rooms for family trips."},
        lock_active=True,
    )
    assert queued["queued"] is True
    assert queued["changes"]["purpose"]["old"] == SAMPLE["purpose"]
    assert store.get("hotel-one")["purpose"] == SAMPLE["purpose"]
    store.heartbeat("hotel-one")
    pending = store.list_pending_changes()
    assert pending[0]["id"] == queued["change_id"]
    approved = store.resolve_pending_change(queued["change_id"], "approved")
    assert approved["agent"]["purpose"] == "Book hotel rooms for family trips."
    actions = [row["action"] for row in store.detail("hotel-one")["recent_audit"]]
    assert "queue_change" in actions and "approve_change" in actions


def test_reject_pending_change_leaves_record(store):
    store.register("hotel-one", SAMPLE)
    store.set_status("hotel-one", "active")
    queued = store.update("hotel-one", {"name": "Changed"}, lock_active=True)
    rejected = store.resolve_pending_change(queued["change_id"], "rejected")
    assert rejected["status"] == "rejected"
    assert store.get("hotel-one")["name"] == "Hotel Finder"


def test_second_queued_change_supersedes_the_first(store):
    store.register("hotel-one", SAMPLE)
    store.set_status("hotel-one", "active")
    first = store.update("hotel-one", {"name": "One"}, lock_active=True)
    second = store.update("hotel-one", {"name": "Two"}, lock_active=True)
    assert store.list_pending_changes("superseded")[0]["id"] == first["change_id"]
    assert store.list_pending_changes()[0]["id"] == second["change_id"]


def test_existing_database_gains_pending_table_without_dropping_rows(store, db_path):
    for index in range(16):
        store.register(f"bot-{index:02d}", {**SAMPLE, "name": f"Bot {index:02d}"})
    with store.transaction(write=True) as conn:
        conn.execute("DROP TABLE pending_agent_changes")
    reopened = Store(db_path)
    assert len(reopened.list_agents()) == 16
    assert reopened.get("bot-00")["name"] == "Bot 00"
    with reopened.transaction() as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "pending_agent_changes" in tables
    assert reopened.list_pending_changes() == []


def test_cli_pending_list_approve_reject(store, db_path):
    store.register("hotel-one", SAMPLE)
    store.set_status("hotel-one", "active")
    queued = store.update("hotel-one", {"name": "Hotel Desk"}, lock_active=True)

    def run(*args):
        return subprocess.run(
            [sys.executable, "-m", "rollcall", *args],
            env={**os.environ, "ROLLCALL_DB": str(db_path)},
            capture_output=True, text=True, timeout=15,
        )

    listed = run("pending")
    assert listed.returncode == 0, listed.stderr
    assert str(queued["change_id"]) in listed.stdout
    approved = run("pending", "approve", str(queued["change_id"]))
    assert approved.returncode == 0, approved.stderr
    assert store.get("hotel-one")["name"] == "Hotel Desk"

    again = store.update("hotel-one", {"name": "Changed"}, lock_active=True)
    rejected = run("pending", "reject", str(again["change_id"]))
    assert rejected.returncode == 0, rejected.stderr
    assert store.get("hotel-one")["name"] == "Hotel Desk"
    assert json.loads(json.dumps(store.list_pending_changes("rejected")))[0]["id"] == again["change_id"]


def test_status_cannot_be_changed_through_store_update(store):
    store.register("hotel-one", SAMPLE)
    try:
        store.update("hotel-one", {"status": "active"})
    except Exception as exc:
        assert "status" in str(exc)
    else:
        raise AssertionError("status update should fail")
    assert store.get("hotel-one")["status"] == "pending"
    with store.transaction() as conn:
        conn.execute("SELECT 1 FROM pending_agent_changes")
