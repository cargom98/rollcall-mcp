import json

import anyio
import pytest
from mcp.server.fastmcp.exceptions import ToolError

from rollcall.server import create_server
from rollcall.validation import RollcallError


ADMIN_BOT = "admin-bot"
OTHER_BOT = "other-bot"


def call(server, name, arguments=None):
    async def go():
        return await server.call_tool(name, arguments or {})

    return anyio.run(go)


def tools(server):
    async def go():
        return {t.name for t in await server.list_tools()}

    return anyio.run(go)


def audit_decisions(store):
    with store.transaction() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM audit_log ORDER BY id")]
    for row in rows:
        row["changes"] = json.loads(row["changes"])
    return [r for r in rows if r["action"] == "admin_tool_call"]


def test_unbound_admin_still_works_without_caller_id(store, monkeypatch):
    key = store.create_admin_key("manager", "manage")
    monkeypatch.setenv("ROLLCALL_ADMIN_KEY", key)
    monkeypatch.delenv("ADMIN_AGENT_IDS", raising=False)
    server = create_server("admin", store)
    result = call(server, "list_agents")
    assert result["summary"]["total"] == 0


def test_bound_admin_right_wrong_and_missing_ids(store, monkeypatch):
    monkeypatch.setenv("ADMIN_AGENT_IDS", f"{ADMIN_BOT},{OTHER_BOT}")
    key = store.create_admin_key("manager", "manage", ADMIN_BOT)
    monkeypatch.setenv("ROLLCALL_ADMIN_KEY", key)
    server = create_server("admin", store)

    listed = call(server, "list_agents", {"caller_agent_id": ADMIN_BOT})
    assert listed["summary"]["total"] == 0

    with pytest.raises(ToolError, match="does not match"):
        call(server, "list_agents", {"caller_agent_id": OTHER_BOT})
    with pytest.raises(ToolError, match="caller_agent_id is required"):
        call(server, "list_agents")
    with pytest.raises(ToolError, match="not an allowed admin bot"):
        call(server, "list_agents", {"caller_agent_id": "stranger"})

    decisions = [row["changes"]["decision"] for row in audit_decisions(store)]
    assert "allowed" in decisions
    assert decisions.count("denied_admin_agent") == 3
    denied = [row["changes"] for row in audit_decisions(store) if row["changes"]["decision"] == "denied_admin_agent"]
    assert denied[0]["tool"] == "list_agents"
    assert denied[0]["credential_subject"] == "manager"
    assert denied[0]["caller_agent_id"] == OTHER_BOT


def test_unbound_key_refused_when_setting_on(store, monkeypatch):
    key = store.create_admin_key("legacy", "manage")
    monkeypatch.setenv("ADMIN_AGENT_IDS", ADMIN_BOT)
    monkeypatch.setenv("ROLLCALL_ADMIN_KEY", key)
    server = create_server("admin", store)
    with pytest.raises(ToolError, match="not bound"):
        call(server, "list_agents", {"caller_agent_id": ADMIN_BOT})
    assert audit_decisions(store)[-1]["changes"]["decision"] == "denied_admin_agent"


def test_create_requires_agent_id_when_setting_on(store, monkeypatch):
    monkeypatch.setenv("ADMIN_AGENT_IDS", ADMIN_BOT)
    with pytest.raises(RollcallError, match="require --agent-id"):
        store.create_admin_key("manager", "manage")
    store.create_admin_key("manager", "manage", ADMIN_BOT)


def test_agent_credentials_never_see_admin_tools(store):
    agent = create_server("agent", store)
    names = tools(agent)
    assert "list_agents" not in names
    assert "approve_agent" not in names
    with pytest.raises(ToolError, match="Unknown tool"):
        call(agent, "list_agents", {"caller_agent_id": ADMIN_BOT})
