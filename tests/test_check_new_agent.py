"""Pre-creation overlap check against the routing eval fixtures."""
from __future__ import annotations

from pathlib import Path

import anyio
import pytest
from mcp.server.fastmcp.exceptions import ToolError

from rollcall.evaluation import build_fixture_store, load_eval
from rollcall.server import create_server
from rollcall.storage import Store
from rollcall.validation import RollcallError

MODEL_DIR = "/workspace/rollcall-data/models"


@pytest.fixture(autouse=True)
def model_dir(monkeypatch):
    monkeypatch.setenv("ROLLCALL_MODEL_DIR", MODEL_DIR)
    monkeypatch.delenv("ROLLCALL_EMBEDDINGS", raising=False)
    monkeypatch.delenv("ROLLCALL_CHECK_MERGE_OVERLAP", raising=False)
    monkeypatch.delenv("ROLLCALL_CHECK_EXTEND_OVERLAP", raising=False)
    monkeypatch.delenv("ROLLCALL_CHECK_EXTEND_MATCH", raising=False)


@pytest.fixture
def eval_store(tmp_path):
    data = load_eval()
    store, names = build_fixture_store(data, tmp_path)
    return store, names, data


def fixture_by_name(data, name):
    return next(item for item in data["fixtures"] if item["name"] == name)


def call(server, name, arguments):
    async def go():
        return await server.call_tool(name, arguments)

    return anyio.run(go)


def tool_names(server):
    async def go():
        return {t.name for t in await server.list_tools()}

    return anyio.run(go)


def test_duplicate_linkedin_fixture_recommends_merge_or_extend(eval_store):
    store, names, data = eval_store
    linkedin = fixture_by_name(data, "GM · LinkedIn")
    before = store.list_agents()
    result = store.check_new_agent(
        linkedin["name"],
        linkedin["purpose"],
        handles=linkedin.get("example_requests"),
        does_not_handle=linkedin.get("does_not_handle"),
    )
    assert store.list_agents() == before
    assert result["matches"]
    top = result["matches"][0]
    assert names[top["agent_id"]] == "GM · LinkedIn"
    assert top["overlap_score"] >= result["thresholds"]["extend_overlap"]
    assert result["recommendation"] in {"merge", "extend"}
    assert result["target_agent_id"] == top["agent_id"]
    assert "connectors" not in top
    assert "accounts" not in top


def test_unrelated_proposal_recommends_create(eval_store):
    store, _names, _data = eval_store
    result = store.check_new_agent(
        "Dinner Reservations",
        "Books restaurant tables for Friday dinners and confirms the reservation.",
        handles=["Book a dinner reservation for Friday"],
    )
    assert result["recommendation"] == "create"
    assert result["target_agent_id"] is None
    for match in result["matches"]:
        assert match["overlap_score"] < result["thresholds"]["merge_overlap"]


def test_related_blog_proposal_recommends_extend(eval_store):
    store, names, _data = eval_store
    result = store.check_new_agent(
        "GM · Article Outlines",
        "Outlines technical blog articles for gomezmera.io before the Blog Writer drafts them.",
        handles=["Outline a post on AWS landing zones"],
    )
    names_found = {names[m["agent_id"]] for m in result["matches"]}
    assert "GomezMera IO Blog Writer" in names_found or result["recommendation"] != "create"
    if result["recommendation"] != "create":
        assert names[result["target_agent_id"]] in {
            "GomezMera IO Blog Writer",
            "GomezMera Web Operations",
        }


def test_pending_fixture_is_included(tmp_path):
    data = load_eval()
    pending = Store(tmp_path / "pending" / "rollcall.db")
    fixture = fixture_by_name(data, "GM · Disk Health")
    pending.register("disk-pending", {
        "name": fixture["name"],
        "purpose": fixture["purpose"],
        "owner": "Carlos Gomez",
        "section": "GM",
        "example_requests": fixture.get("example_requests"),
        "keywords": fixture.get("keywords"),
    })
    result = pending.check_new_agent(fixture["name"], fixture["purpose"])
    assert result["matches"][0]["agent_id"] == "disk-pending"
    assert result["matches"][0]["status"] == "pending"
    assert result["recommendation"] in {"merge", "extend"}


def test_thresholds_are_configurable(eval_store, monkeypatch):
    store, names, data = eval_store
    linkedin = fixture_by_name(data, "GM · LinkedIn")
    strict = store.check_new_agent(
        "Unrelated Scheduler",
        "Schedules calendar reminders for personal appointments.",
        merge_threshold=0.99,
        extend_threshold=0.98,
        match_threshold=0.99,
    )
    assert strict["recommendation"] == "create"
    monkeypatch.setenv("ROLLCALL_CHECK_MERGE_OVERLAP", "0.01")
    monkeypatch.setenv("ROLLCALL_CHECK_EXTEND_OVERLAP", "0.01")
    loose = store.check_new_agent(linkedin["name"], linkedin["purpose"])
    assert loose["thresholds"]["merge_overlap"] == 0.01
    assert loose["recommendation"] == "merge"
    assert names[loose["target_agent_id"]] == "GM · LinkedIn"


def test_invalid_input_and_read_only(eval_store):
    store, _names, _data = eval_store
    with pytest.raises(RollcallError, match="description"):
        store.check_new_agent("Name", "")
    with pytest.raises(RollcallError, match="extend_threshold"):
        store.check_new_agent(
            "Name",
            "A valid one sentence purpose for testing.",
            merge_threshold=0.2,
            extend_threshold=0.5,
        )
    before = [(a["agent_id"], a["updated_at"], a["status"]) for a in store.list_agents()]
    store.check_new_agent("Name", "A valid one sentence purpose for testing.")
    after = [(a["agent_id"], a["updated_at"], a["status"]) for a in store.list_agents()]
    assert after == before


def test_agent_role_cannot_call_or_see_access(eval_store, monkeypatch):
    store, _names, data = eval_store
    agent = create_server("agent", store)
    assert "check_new_agent" not in tool_names(agent)
    linkedin = fixture_by_name(data, "GM · LinkedIn")
    with pytest.raises(ToolError, match="Unknown tool"):
        call(agent, "check_new_agent", {
            "name": linkedin["name"],
            "description": linkedin["purpose"],
        })

    key = store.create_admin_key("reader", "read")
    monkeypatch.setenv("ROLLCALL_ADMIN_KEY", key)
    admin = create_server("admin", store)
    result = call(admin, "check_new_agent", {
        "name": linkedin["name"],
        "description": linkedin["purpose"],
        "handles": linkedin.get("example_requests"),
    })
    assert result["recommendation"] in {"merge", "extend"}
    blob = str(result)
    assert "ghp_" not in blob


def test_eval_file_is_the_routing_fixture():
    path = Path(__file__).resolve().parent.parent / "evals" / "routing.yaml"
    assert path.is_file()
    data = load_eval(path)
    assert len(data["fixtures"]) >= 16
