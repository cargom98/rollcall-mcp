import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from rollcall.evaluation import DEFAULT_EVAL, load_eval
from rollcall.miss_import import (
    confirmed_from_feedback,
    import_misses,
    promote_candidates,
    redact_request,
)
from rollcall.storage import Store
from rollcall.validation import RollcallError

SECRET = "ghp_" + "Q7w8E9r2" * 4


def add(store, aid, name):
    store.register(aid, {
        "name": name,
        "purpose": f"{name} handles its own work for the fleet.",
        "owner": "Carlos Gomez",
        "section": "GM",
    })
    store.set_status(aid, "active")


def fleet(store):
    add(store, "linkedin", "GM · LinkedIn")
    add(store, "facebook", "GM · Facebook")
    add(store, "xbot", "GM · X")


def test_confirmed_miss_needs_not_mine_and_one_mine():
    rows = [
        {"agent_id": "facebook", "name": "GM · Facebook", "request": "Draft a LinkedIn post", "outcome": "not_mine"},
        {"agent_id": "linkedin", "name": "GM · LinkedIn", "request": "Draft a LinkedIn post", "outcome": "mine"},
        {"agent_id": "xbot", "name": "GM · X", "request": "Unconfirmed miss", "outcome": "not_mine"},
        {"agent_id": "linkedin", "name": "GM · LinkedIn", "request": "Already handled", "outcome": "mine"},
    ]
    confirmed = confirmed_from_feedback(rows)
    assert [item["request"] for item in confirmed] == ["Draft a LinkedIn post"]
    assert confirmed[0]["expected"] == "GM · LinkedIn"


def test_redact_strips_tokens_from_request_text():
    cleaned = redact_request(f"Draft a tweet with {SECRET} please")
    assert cleaned is not None
    assert SECRET not in cleaned
    assert "[redacted]" in cleaned
    assert redact_request(SECRET) is None


def test_import_writes_candidates_and_skips_existing(store, tmp_path):
    fleet(store)
    store.route_feedback("facebook", "Draft a LinkedIn post about hiring", "not_mine")
    store.route_feedback("linkedin", "Draft a LinkedIn post about hiring", "mine")
    store.route_feedback("facebook", "Draft a tweet announcing the new blog post", "not_mine")
    store.route_feedback("xbot", "Draft a tweet announcing the new blog post", "mine")

    candidates = tmp_path / "routing.candidates.yaml"
    before = DEFAULT_EVAL.read_text(encoding="utf-8")
    result = import_misses(
        store.confirmed_routing_misses()["confirmed"],
        candidates_path=candidates,
    )
    after = DEFAULT_EVAL.read_text(encoding="utf-8")
    assert after == before
    data = yaml.safe_load(candidates.read_text(encoding="utf-8"))
    assert data["fixtures"]
    requests = [case["request"] for case in data["cases"]]
    assert "Draft a LinkedIn post about hiring" in requests
    assert "Draft a tweet announcing the new blog post" not in requests
    assert result["added"] >= 1
    assert result["skipped_duplicate"] >= 1

    again = import_misses(store.confirmed_routing_misses()["confirmed"], candidates_path=candidates)
    assert again["added"] == 0
    assert again["skipped_duplicate"] >= 1


def test_promote_only_mapped_fixture_names(tmp_path):
    routing = tmp_path / "routing.yaml"
    routing.write_text(DEFAULT_EVAL.read_text(encoding="utf-8"), encoding="utf-8")
    candidates = tmp_path / "routing.candidates.yaml"
    original = load_eval(routing)
    candidates.write_text(
        yaml.safe_dump({
            "fixtures": original["fixtures"],
            "cases": [
                {"request": "Schedule a LinkedIn follow-up", "expected": "GM · LinkedIn", "kind": "imported"},
                {"request": "Live bot only", "expected": "Some Live Bot", "kind": "imported"},
            ],
        }),
        encoding="utf-8",
    )
    result = promote_candidates(eval_path=routing, candidates_path=candidates)
    assert result["promoted"] == 1
    assert result["skipped_unmapped"] == 1
    updated = load_eval(routing)
    assert any(case["request"] == "Schedule a LinkedIn follow-up" for case in updated["cases"])
    leftover = yaml.safe_load(candidates.read_text(encoding="utf-8"))
    assert leftover["cases"][0]["expected"] == "Some Live Bot"
    # Default gate file is unchanged by promoting a copy.
    assert "Schedule a LinkedIn follow-up" not in DEFAULT_EVAL.read_text(encoding="utf-8")


def test_import_cli_from_local_db_and_export(store, db_path, tmp_path):
    fleet(store)
    store.route_feedback("facebook", "Need a LinkedIn comment reply", "not_mine")
    store.route_feedback("linkedin", "Need a LinkedIn comment reply", "mine")
    candidates = tmp_path / "out.candidates.yaml"
    env = {"PATH": os.environ.get("PATH", ""), "ROLLCALL_DB": str(db_path)}
    run = subprocess.run(
        [sys.executable, "-m", "rollcall", "eval", "--import-misses", "--candidates", str(candidates)],
        env=env, capture_output=True, text=True,
    )
    assert run.returncode == 0, run.stderr
    assert "candidate" in run.stdout
    data = yaml.safe_load(candidates.read_text(encoding="utf-8"))
    assert data["cases"][0]["expected"] == "GM · LinkedIn"

    export = tmp_path / "misses.json"
    export.write_text(json.dumps(store.routing_misses(30)), encoding="utf-8")
    other = tmp_path / "from-export.candidates.yaml"
    run = subprocess.run(
        [
            sys.executable, "-m", "rollcall", "eval", "--import-misses",
            "--from-export", str(export), "--candidates", str(other),
        ],
        env=env, capture_output=True, text=True,
    )
    assert run.returncode == 0, run.stderr
    exported = yaml.safe_load(other.read_text(encoding="utf-8"))
    assert exported["cases"][0]["request"] == "Need a LinkedIn comment reply"


def test_eval_cli_still_scores_routing_yaml(db_path):
    env = {"PATH": os.environ.get("PATH", ""), "ROLLCALL_DB": str(db_path)}
    run = subprocess.run([sys.executable, "-m", "rollcall", "eval"], env=env, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    assert "top-1" in run.stdout


def test_promote_cli_requires_candidates(tmp_path):
    env = {"PATH": os.environ.get("PATH", ""), "ROLLCALL_DB": str(tmp_path / "missing.db")}
    run = subprocess.run(
        [sys.executable, "-m", "rollcall", "eval", "--promote-candidates", "--candidates", str(tmp_path / "nope.yaml")],
        env=env, capture_output=True, text=True,
    )
    assert run.returncode == 1
    assert "Candidate file not found" in run.stderr


def test_worker_fetch_requires_env_key(monkeypatch):
    from rollcall.miss_import import fetch_worker_export

    monkeypatch.delenv("ROLLCALL_WORKER_ADMIN_KEY", raising=False)
    monkeypatch.delenv("ROLLCALL_ADMIN_KEY", raising=False)
    with pytest.raises(RollcallError):
        fetch_worker_export("https://rollcall.example.workers.dev")
