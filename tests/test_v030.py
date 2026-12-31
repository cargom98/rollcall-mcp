import json
import os
import sqlite3
import subprocess
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import anyio
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from rollcall import embeddings
from rollcall.evaluation import evaluate, load_eval
from rollcall.matching import quality_hints
from rollcall.storage import Store
from rollcall.validation import RollcallError

MODEL_DIR = "/workspace/rollcall-data/models"
SECRET = "ghp_" + "Q7w8E9r2" * 4


@pytest.fixture(autouse=True)
def model_dir(monkeypatch):
    monkeypatch.setenv("ROLLCALL_MODEL_DIR", MODEL_DIR)
    monkeypatch.delenv("ROLLCALL_EMBEDDINGS", raising=False)
    monkeypatch.delenv("ROLLCALL_STALE_DAYS", raising=False)


def add(store, aid, name, purpose, examples=None, keywords=None, excludes=None, **extra):
    fields = dict(name=name, purpose=purpose, owner="Carlos Gomez", section="GM", **extra)
    if examples is not None:
        fields["example_requests"] = examples
    if keywords is not None:
        fields["keywords"] = keywords
    if excludes is not None:
        fields["does_not_handle"] = excludes
    store.register(aid, fields)
    store.set_status(aid, "active")


def fleet(store):
    add(store, "linkedin", "GM · LinkedIn",
        "Curates cloud, security, and MCP news and drafts bilingual LinkedIn posts and comment replies.",
        ["Draft a LinkedIn post about the new article"], ["LinkedIn", "Buffer"], ["Facebook page posts"])
    add(store, "facebook", "GM · Facebook",
        "Drafts bilingual posts for the GomezMera IO Facebook page and reports blog posts.",
        ["Draft a Facebook post for the new article"], ["Facebook"])
    add(store, "argpin", "mcp-argpin Maintainer",
        "Maintains the open-source mcp-argpin CLI, an MCP argument-pinning proxy: issues, fixes, and releases.",
        ["Fix a bug in mcp-argpin"], ["mcp-argpin", "argpin"])
    add(store, "disk", "GM · Disk Health",
        "Keeps the shared bot computer healthy on disk space: audits usage and finds safe cleanup.",
        ["Check how much disk space is left"], ["disk space"])


# ---------- 1. richer records ----------

def test_rich_fields_optional_validated_and_persisted(store, db_path):
    result = store.register("a", dict(name="A", purpose="Writes technical blog articles for the site.", owner="C", section="GM"))
    assert result["agent"]["example_requests"] == []
    assert result["quality_hints"]
    updated = store.update("a", {
        "example_requests": ["Write a blog article"], "keywords": ["blog"], "does_not_handle": ["publishing"],
    })
    assert updated["keywords"] == ["blog"]
    assert Store(db_path).get("a")["does_not_handle"] == ["publishing"]
    assert not any("example_requests" in h or "keywords" in h for h in updated["quality_hints"])
    assert store.my_record("a")["quality_hints"] == updated["quality_hints"]


@pytest.mark.parametrize("fields", [
    {"example_requests": [f"request {i}" for i in range(11)]},
    {"keywords": [f"kw{i}" for i in range(31)]},
    {"does_not_handle": [f"thing {i}" for i in range(11)]},
    {"keywords": "blog"},
    {"example_requests": [""]},
    {"example_requests": [SECRET]},
    {"keywords": [SECRET]},
    {"does_not_handle": ["password=hunter2"]},
])
def test_rich_fields_reject_invalid_and_secrets(store, fields):
    store.register("a", dict(name="A", purpose="Writes technical blog articles.", owner="C", section="GM"))
    with pytest.raises(RollcallError) as exc:
        store.update("a", fields)
    assert SECRET not in str(exc.value)


def test_quality_hints_are_warnings():
    hints = quality_hints({"purpose": "Helps with stuff."})
    assert any("generic" in h for h in hints)
    assert any("example_requests" in h for h in hints)
    assert any("keywords" in h for h in hints)


# ---------- migration ----------

def test_migration_from_020_is_additive_and_idempotent(db_path):
    db_path.parent.mkdir(parents=True, mode=0o700)
    conn = sqlite3.connect(db_path)
    conn.executescript("""
    CREATE TABLE agents (
        agent_id TEXT PRIMARY KEY, name TEXT NOT NULL, purpose TEXT NOT NULL, owner TEXT NOT NULL,
        section TEXT NOT NULL, connectors TEXT NOT NULL, accounts TEXT NOT NULL, routines TEXT NOT NULL,
        data_classes TEXT NOT NULL, can_send_external INTEGER NOT NULL, can_spend INTEGER NOT NULL,
        review_by TEXT NOT NULL, status TEXT NOT NULL, registered_at TEXT NOT NULL,
        updated_at TEXT NOT NULL, last_heartbeat TEXT NOT NULL);
    INSERT INTO agents VALUES ('old', 'Old Bot', 'Keeps old records.', 'C', 'GM', '["github"]', '[]', '[]',
        '[]', 0, 0, '2027-01-01', 'pending', '2026-12-01T00:00:00+00:00', '2026-12-01T00:00:00+00:00',
        '2026-12-01T00:00:00+00:00');
    """)
    conn.commit()
    conn.close()
    os.chmod(db_path, 0o600)
    store = Store(db_path)
    record = store.get("old")
    assert record["connectors"] == ["github"]
    assert record["status"] == "pending"
    assert record["example_requests"] == []
    Store(db_path)
    conn = sqlite3.connect(db_path)
    columns = [r[1] for r in conn.execute("PRAGMA table_info(agents)")]
    assert columns.count("keywords") == 1
    assert conn.execute("SELECT count(*) FROM agents").fetchone()[0] == 1
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"embedding_cache", "route_feedback", "usage_outcomes", "admin_keys"} <= tables
    conn.close()
    # A 0.2.0-style insert that lists only the old columns still works.
    conn = sqlite3.connect(db_path)
    conn.execute("""INSERT INTO agents (agent_id, name, purpose, owner, section, connectors, accounts, routines,
        data_classes, can_send_external, can_spend, review_by, status, registered_at, updated_at, last_heartbeat)
        VALUES ('old2', 'Old Two', 'Second.', 'C', 'GM', '[]', '[]', '[]', '[]', 0, 0, '2027-01-01', 'pending',
        'x', 'x', 'x')""")
    conn.commit()
    conn.close()
    assert store.get("old2")["keywords"] == []


# ---------- 2 and 3. explained and hybrid matching ----------

def test_explained_match_and_minimal_read(store):
    fleet(store)
    result = store.who_handles("Draft a LinkedIn post about the new article")
    assert result["verdict"] == "match"
    top = result["matches"][0]
    assert top["agent_id"] == "linkedin"
    assert top["confidence"] == "strong"
    assert "linkedin" in [t.casefold() for t in top["matched_terms"]]
    assert top["reason"]
    assert top["next_step"] == "Send this request to agent linkedin (GM · LinkedIn)."
    assert len(result["matches"]) <= 3
    for match in result["matches"]:
        assert set(match) == {
            "agent_id", "name", "purpose", "score", "confidence", "matched_terms",
            "reason", "next_step", "warnings",
        }
    text = json.dumps(result)
    assert "connectors" not in text and "accounts" not in text


def test_no_match_message(store):
    fleet(store)
    result = store.who_handles("Book a dinner reservation for Friday")
    assert result["verdict"] == "no_match"
    assert result["matches"] == []
    assert result["next_step"] == "No registered bot handles this. Ask Carlos before creating a new bot."


def test_does_not_handle_penalizes_and_explains(store):
    fleet(store)
    before = store.who_handles("Draft Facebook page posts")
    store.update("facebook", {"does_not_handle": ["Facebook page posts"]})
    after = store.who_handles("Draft Facebook page posts")
    old = next((m for m in before["matches"] if m["agent_id"] == "facebook"), None)
    new = next((m for m in after["matches"] if m["agent_id"] == "facebook"), None)
    assert old is not None
    assert new is None or new["score"] < old["score"]
    if new is not None:
        assert "does not handle" in new["reason"]


def test_exact_keyword_ranks_first(store):
    fleet(store)
    for request in ("Fix a bug in argpin", "Buffer"):
        result = store.who_handles(request)
        assert result["matches"], request
    assert store.who_handles("Fix a bug in argpin")["matches"][0]["agent_id"] == "argpin"
    assert store.who_handles("Put the post in Buffer drafts")["matches"][0]["agent_id"] == "linkedin"


def test_hybrid_finds_meaning_only_paraphrase(store):
    if not embeddings.available():
        pytest.skip("embedding model unavailable")
    fleet(store)
    hybrid = store.who_handles("Is the drive on our shared machine getting full?", mode="hybrid")
    assert hybrid["matching"] == "hybrid"
    assert hybrid["matches"][0]["agent_id"] == "disk"


def test_lexical_fallback_when_embeddings_disabled(store, monkeypatch):
    fleet(store)
    monkeypatch.setenv("ROLLCALL_EMBEDDINGS", "off")
    monkeypatch.setattr(embeddings, "_model", None)
    monkeypatch.setattr(embeddings, "_failed", False)
    result = store.who_handles("Draft a LinkedIn post")
    assert result["matching"] == "lexical"
    assert "matching_note" in result
    assert result["matches"][0]["agent_id"] == "linkedin"


def test_embedding_cache_written(store, db_path):
    if not embeddings.available():
        pytest.skip("embedding model unavailable")
    fleet(store)
    store.who_handles("Draft a LinkedIn post")
    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT count(*) FROM embedding_cache").fetchone()[0] > 0
    assert conn.execute("SELECT count(*) FROM agent_routing WHERE document_vector IS NOT NULL").fetchone()[0] > 0
    conn.close()


def test_pending_bots_never_routed(store):
    fleet(store)
    store.register("pending", dict(name="LinkedIn Helper", purpose="Drafts LinkedIn posts.", owner="C", section="GM"))
    ids = [m["agent_id"] for m in store.who_handles("Draft a LinkedIn post")["matches"]]
    assert "pending" not in ids


# ---------- 4. routing feedback ----------

def test_route_feedback_changes_ranking_and_is_audited(store, db_path):
    fleet(store)
    request = "Draft a social post for the new article"
    store.route_feedback("facebook", request, "mine")
    for _ in range(3):
        store.route_feedback("facebook", "Draft a social post about the article", "mine")
    result = store.route_feedback("facebook", request, "partial")
    assert result["outcome"] == "partial"
    conn = sqlite3.connect(db_path)
    actions = [r[0] for r in conn.execute("SELECT action FROM audit_log")]
    conn.close()
    assert actions.count("route_feedback") == 5
    with pytest.raises(RollcallError):
        store.route_feedback("facebook", request, "maybe")
    with pytest.raises(RollcallError):
        store.route_feedback("missing", request, "mine")
    with pytest.raises(RollcallError):
        store.route_feedback("facebook", SECRET, "mine")


def test_not_mine_feedback_penalizes(store):
    fleet(store)
    request = "Draft a LinkedIn post about the new article"
    base = store.who_handles(request)["matches"][0]
    assert base["agent_id"] == "linkedin"
    store.route_feedback("linkedin", request, "not_mine")
    after = next(m for m in store.who_handles(request)["matches"] if m["agent_id"] == "linkedin")
    assert after["score"] < base["score"]
    assert "not this bot" in after["reason"]
    misses = store.routing_misses(30)
    assert misses["bots"][0]["agent_id"] == "linkedin"
    assert "purpose" in misses["bots"][0]["hint"]


# ---------- 5. freshness and health ----------

def test_report_usage_outcome_validation(store):
    fleet(store)
    row = store.report_usage("disk", "shell", "df", 1, "error", "timeout")
    assert row["outcome"] == "error" and row["error_kind"] == "timeout"
    plain = store.report_usage("disk", "shell", "df")
    assert "outcome" not in plain
    with pytest.raises(RollcallError):
        store.report_usage("disk", "shell", "df", 1, "broken")
    with pytest.raises(RollcallError):
        store.report_usage("disk", "shell", "df", 1, "ok", "timeout")
    with pytest.raises(RollcallError):
        store.report_usage("disk", "shell", "df", 1, "error", "x" * 121)
    with pytest.raises(RollcallError):
        store.report_usage("disk", "shell", "df", 1, "error", SECRET)


def test_health_and_stale_warnings(store, db_path):
    fleet(store)
    for _ in range(3):
        store.report_usage("disk", "shell", "df", 1, "error", "timeout")
    store.report_usage("disk", "shell", "df", 1, "ok")
    result = store.who_handles("Check how much disk space is left")
    top = result["matches"][0]
    assert top["agent_id"] == "disk"
    assert any(w.startswith("unhealthy") for w in top["warnings"])
    health = store.connector_health(7)
    shell = health["connectors"][0]
    assert shell["connector"] == "shell"
    assert shell["errors"] == 3 and shell["ok"] == 1
    assert shell["status"] == "failing"
    assert shell["affected_bots"][0]["agent_id"] == "disk"

    old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(timespec="microseconds")
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE agents SET last_heartbeat = ? WHERE agent_id = 'disk'", (old,))
    conn.commit()
    conn.close()
    top = store.who_handles("Check how much disk space is left")["matches"][0]
    assert any(w.startswith("stale") for w in top["warnings"])


# ---------- 6. admin answers ----------

def test_admin_answers_are_actionable(store):
    add(store, "h1", "Hotel Finder", "Find and compare hotel rooms for trips.", connectors=["marriott", "gmail"])
    add(store, "h2", "Hotel Search", "Find and compare hotel rooms for trips.", connectors=["marriott"])
    store.report_usage("h1", "drive", "list")
    overlaps = store.find_overlaps(0.5)["overlaps"]
    assert overlaps[0]["recommendation"] in ("merge", "split responsibilities", "fine")
    assert overlaps[0]["why"]
    assert "hotel" in overlaps[0]["shared_terms"]
    access = store.access_vs_use(30)
    assert "Remove connector gmail from bot Hotel Finder (declared, no use in 30 days)" in access["actions"]
    assert "Declare connector drive on bot Hotel Finder (used but undeclared)" in access["actions"]
    blast = store.blast_radius()["agents"]
    for item in blast:
        assert sum(f["points"] for f in item["factors"]) == item["score"]
    listed = store.summary()
    assert listed["total"] == 2 and listed["by_status"]["active"] == 2
    exported = json.loads(store.export("json"))
    assert next(iter(exported)) == "summary"
    assert "## Summary" in store.export("md")


def test_stale_suggested_action(store, db_path):
    fleet(store)
    old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(timespec="microseconds")
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE agents SET last_heartbeat = ?", (old,))
    conn.commit()
    conn.close()
    stale = store.stale_agents(14)["agents"]
    assert stale and all(a["suggested_action"] for a in stale)


# ---------- 7. eval ----------

def test_eval_set_shape():
    data = load_eval()
    assert len(data["fixtures"]) == 16
    assert len(data["cases"]) >= 30
    assert sum(1 for c in data["cases"] if not c.get("expected")) >= 3
    assert sum(1 for c in data["cases"] if c.get("kind") == "paraphrase") >= 3


def test_eval_hybrid_baseline(monkeypatch, db_path):
    results = evaluate()
    assert "0.2.0 lexical" in results
    if "0.3.0 hybrid" in results:
        # Measured hybrid top-1 on this set is 0.967; allow one case of regression.
        assert results["0.3.0 hybrid"]["top1"] >= 0.967 - 0.034
    assert not db_path.exists() or Store(db_path).list_agents() == []


def test_eval_cli(db_path):
    env = {"PATH": os.environ.get("PATH", ""), "ROLLCALL_DB": str(db_path), "ROLLCALL_MODEL_DIR": MODEL_DIR}
    run = subprocess.run([sys.executable, "-m", "rollcall", "eval"], env=env, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    assert "top-1" in run.stdout and "0.2.0 lexical" in run.stdout


# ---------- stdio end to end ----------

@asynccontextmanager
async def connect(role, db_path, errlog, key=None):
    env = {"ROLLCALL_DB": str(db_path), "ROLLCALL_MODEL_DIR": MODEL_DIR}
    if key:
        env["ROLLCALL_ADMIN_KEY"] = key
    params = StdioServerParameters(
        command=str(Path(sys.executable).parent / "rollcall"), args=["serve", "--role", role], env=env
    )
    async with stdio_client(params, errlog=errlog) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield session


def payload(result):
    assert not result.isError, result.content
    return result.structuredContent if result.structuredContent is not None else json.loads(result.content[0].text)


def test_stdio_v030_tools(store, db_path, tmp_path):
    read_key = store.create_admin_key("reader", "read")

    async def scenario(errlog):
        with anyio.fail_after(120):
            async with connect("agent", db_path, errlog) as agent, connect("admin", db_path, errlog, read_key) as admin:
                registered = payload(await agent.call_tool("register_agent", {
                    "agent_id": "linkedin", "name": "GM · LinkedIn", "purpose": "Helps with stuff.",
                    "owner": "Carlos Gomez", "section": "GM",
                    "example_requests": ["Draft a LinkedIn post about the new article"],
                    "keywords": ["LinkedIn"], "does_not_handle": ["Facebook page posts"],
                }))
                linkedin_token = registered["bot_token"]
                assert registered["agent"]["keywords"] == ["LinkedIn"]
                assert any("generic" in h for h in registered["quality_hints"])
                # A 0.2.0 client registers without the new fields.
                old = payload(await agent.call_tool("register_agent", {
                    "agent_id": "disk", "name": "GM · Disk Health",
                    "purpose": "Keeps the shared bot computer healthy on disk space and finds safe cleanup.",
                    "owner": "Carlos Gomez", "section": "GM",
                }))
                disk_token = old["bot_token"]
                assert old["created"] is True and old["quality_hints"]
                assert payload(await agent.call_tool("who_handles", {"request": "Draft a LinkedIn post"}))["verdict"] == "no_match"
                for aid in ("linkedin", "disk"):
                    store.set_status(aid, "active")
                routed = payload(await agent.call_tool("who_handles", {"request": "Draft a LinkedIn post"}))
                assert routed["matches"][0]["agent_id"] == "linkedin"
                assert routed["verdict"] in ("match", "weak_match")
                updated = payload(await agent.call_tool("update_agent", {
                    "agent_id": "linkedin", "bot_token": linkedin_token,
                    "purpose": "Drafts bilingual LinkedIn posts, visuals, and comment replies for Carlos.",
                }))
                assert updated["queued"] is True
                store.resolve_pending_change(updated["change_id"], "approved")
                mine = payload(await agent.call_tool(
                    "get_my_record", {"agent_id": "linkedin", "bot_token": linkedin_token}
                ))
                assert "quality_hints" in mine and mine["does_not_handle"] == ["Facebook page posts"]
                feedback = payload(await agent.call_tool("route_feedback", {
                    "agent_id": "disk", "bot_token": disk_token,
                    "request": "Draft a LinkedIn post", "outcome": "not_mine",
                }))
                assert feedback["outcome"] == "not_mine"
                payload(await agent.call_tool("report_usage", {
                    "agent_id": "disk", "bot_token": disk_token,
                    "connector": "shell", "tool": "df", "outcome": "error", "error_kind": "timeout",
                }))
                rejected = await agent.call_tool(
                    "update_agent", {"agent_id": "disk", "bot_token": disk_token, "keywords": [SECRET]}
                )
                assert rejected.isError
                misses = payload(await admin.call_tool("routing_misses", {}))
                assert misses["bots"][0]["agent_id"] == "disk"
                health = payload(await admin.call_tool("connector_health", {"days": 7}))
                assert health["connectors"][0]["errors"] == 1
                listed = payload(await admin.call_tool("list_agents", {}))
                assert next(iter(listed)) == "summary"
                assert listed["summary"]["total"] == 2
                exported = payload(await admin.call_tool("export_inventory", {}))
                assert exported["summary"]["total"] == 2
                for name in ("routing_misses", "connector_health"):
                    assert (await agent.call_tool(name, {})).isError

    with (tmp_path / "server.log").open("w") as errlog:
        anyio.run(scenario, errlog)
    assert SECRET not in (tmp_path / "server.log").read_text()
