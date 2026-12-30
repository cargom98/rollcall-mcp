import anyio
import pytest
from mcp.server.fastmcp.exceptions import ToolError

from rollcall.server import create_server
from tests.contract_runner import assert_expect, load_contract, resolve


CONTRACT = load_contract()


def _call(server, name, arguments):
    async def go():
        return await server.call_tool(name, arguments)

    try:
        return anyio.run(go), False
    except ToolError as exc:
        return str(exc), True


def _tools(server):
    async def go():
        return sorted(t.name for t in await server.list_tools())

    return anyio.run(go)


@pytest.fixture
def servers(store, monkeypatch):
    read_key = store.create_admin_key("contract-reader", "read")
    manage_key = store.create_admin_key("contract-manager", "manage")
    agent = create_server("agent", store)

    monkeypatch.setenv("ROLLCALL_ADMIN_KEY", read_key)
    read = create_server("admin", store)
    monkeypatch.setenv("ROLLCALL_ADMIN_KEY", manage_key)
    manage = create_server("admin", store)
    return {"agent": agent, "admin_read": read, "admin_manage": manage}


def test_contract_tools_list_matches_scopes(servers):
    for scope, spec in CONTRACT["tools_list"].items():
        names = _tools(servers[scope])
        assert names == sorted(spec["tools"])
        assert len(names) == spec["count"]


def test_contract_tool_scopes_and_required_args(servers):
    listed = {scope: set(_tools(server)) for scope, server in servers.items()}
    for name, spec in CONTRACT["tools"].items():
        for scope, tools in listed.items():
            if scope in spec["scopes"]:
                assert name in tools
            else:
                assert name not in tools
        owner = servers[spec["scopes"][0]]
        tool = owner._tool_manager.get_tool(name)
        required = set(tool.parameters.get("required", []))
        assert required == set(spec["required"])


def _servers_for(store, monkeypatch, bind_admin=None):
    if bind_admin:
        monkeypatch.setenv("ADMIN_AGENT_IDS", bind_admin)
        read_key = store.create_admin_key("contract-reader", "read", bind_admin)
        manage_key = store.create_admin_key("contract-manager", "manage", bind_admin)
    else:
        monkeypatch.delenv("ADMIN_AGENT_IDS", raising=False)
        read_key = store.create_admin_key("contract-reader", "read")
        manage_key = store.create_admin_key("contract-manager", "manage")
    agent = create_server("agent", store)
    monkeypatch.setenv("ROLLCALL_ADMIN_KEY", read_key)
    read = create_server("admin", store)
    monkeypatch.setenv("ROLLCALL_ADMIN_KEY", manage_key)
    manage = create_server("admin", store)
    return {"agent": agent, "admin_read": read, "admin_manage": manage}


@pytest.mark.parametrize("scenario", CONTRACT["scenarios"], ids=lambda s: s["name"])
def test_contract_scenarios(store, monkeypatch, scenario):
    servers = _servers_for(store, monkeypatch, scenario.get("bind_admin"))
    saved = {}
    for step in scenario["steps"]:
        payload, error = _call(
            servers[step["scope"]],
            step["tool"],
            resolve(step.get("args") or {}, saved),
        )
        assert_expect(payload, step.get("expect") or {}, saved, error=error)
        for key, path in (step.get("save") or {}).items():
            saved[key] = payload[path]
