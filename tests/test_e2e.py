import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from rollcall.storage import Store

AGENT_TOOLS = {
    "register_agent", "update_agent", "heartbeat", "report_usage",
    "who_handles", "get_my_record", "route_feedback",
    "claim_agent", "collect_token",
}
ADMIN_TOOLS = {
    "list_agents", "get_agent", "approve_agent", "reject_agent", "retire_agent",
    "find_overlaps", "access_vs_use", "stale_agents", "blast_radius", "export_inventory",
    "routing_misses", "connector_health",
    "list_pending_changes", "approve_pending_change", "reject_pending_change",
    "list_claims", "approve_claim", "reject_claim",
    "reissue_bot_token", "revoke_bot_token", "check_new_agent", "digest", "token_hygiene",
}


def payload(result):
    assert not result.isError, result.content
    if result.structuredContent is not None:
        return result.structuredContent
    return json.loads(result.content[0].text)


def error_text(result):
    assert result.isError, result
    return " ".join(getattr(c, "text", "") for c in result.content)


@asynccontextmanager
async def connect(role, db_path, errlog):
    executable = Path(sys.executable).parent / "rollcall"
    env = {"ROLLCALL_DB": str(db_path)}
    if role == "admin":
        env["ROLLCALL_ADMIN_KEY"] = Store(db_path).create_admin_key("e2e-manager", "manage")
    params = StdioServerParameters(
        command=str(executable),
        args=["serve", "--role", role],
        env=env,
    )
    async with stdio_client(params, errlog=errlog) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield session


def test_stdio_end_to_end(db_path, tmp_path):
    log_path = tmp_path / "server.log"
    secret = "ghp_" + "Q7w8E9r2" * 4

    async def scenario(errlog):
        with anyio.fail_after(60):
            async with connect("agent", db_path, errlog) as agent, connect("admin", db_path, errlog) as admin:
                agent_tools = (await agent.list_tools()).tools
                admin_tools = (await admin.list_tools()).tools
                assert {t.name for t in agent_tools} == AGENT_TOOLS
                assert not ({t.name for t in agent_tools} & ADMIN_TOOLS)
                assert {t.name for t in admin_tools} == AGENT_TOOLS | ADMIN_TOOLS
                assert all(t.inputSchema.get("additionalProperties") is False for t in agent_tools + admin_tools)

                samples = [
                    dict(
                        agent_id="hotel-one", name="Hotel Finder",
                        purpose="Find and compare hotel rooms.",
                        owner="Carlos Gomez", section="Family",
                        connectors=["marriott", "gmail"], accounts=["Personal Marriott"],
                        data_classes=["personal", "financial"], can_spend=True,
                    ),
                    dict(
                        agent_id="hotel-two", name="Hotel Search",
                        purpose="Find and compare hotel rooms.",
                        owner="Carlos Gomez", section="Family",
                        connectors=["marriott"], accounts=["Personal Marriott"],
                        data_classes=["personal"],
                    ),
                    dict(
                        agent_id="pool", name="Home Pool",
                        purpose="Monitor the swimming pool temperature.",
                        owner="Carlos Gomez", section="Home",
                        connectors=["iAquaLink"], accounts=["Home iAquaLink"],
                        routines=[{"name": "Check pool", "schedule": "Daily at 09:00"}],
                    ),
                ]
                tokens = {}
                for sample in samples:
                    result = payload(await agent.call_tool("register_agent", sample))
                    assert result["created"] is True
                    assert result["agent"]["status"] == "pending"
                    assert result["bot_token"].startswith("rc_bot_")
                    tokens[sample["agent_id"]] = result["bot_token"]

                assert payload(await agent.call_tool("who_handles", {"request": "Find a hotel room"}))["matches"] == []

                for name in sorted(ADMIN_TOOLS):
                    args = {"agent_id": "pool"} if name in {
                        "get_agent", "approve_agent", "reject_agent", "retire_agent"
                    } else {}
                    error_text(await agent.call_tool(name, args))
                assert payload(await agent.call_tool(
                    "get_my_record", {"agent_id": "pool", "bot_token": tokens["pool"]}
                ))["status"] == "pending"

                for aid in ("hotel-one", "hotel-two", "pool"):
                    approved = payload(await admin.call_tool("approve_agent", {"agent_id": aid}))
                    assert approved["status"] == "active"

                repeated = payload(await agent.call_tool(
                    "register_agent", {**samples[0], "bot_token": tokens["hotel-one"]}
                ))
                assert repeated["queued"] is False
                assert repeated["agent"]["status"] == "active"
                assert "bot_token" not in repeated

                updated = payload(await agent.call_tool(
                    "update_agent", {
                        "agent_id": "pool",
                        "bot_token": tokens["pool"],
                        "purpose": "Monitor swimming pool temperature and chemistry.",
                    }
                ))
                assert updated["queued"] is True
                assert payload(await agent.call_tool(
                    "get_my_record", {"agent_id": "pool", "bot_token": tokens["pool"]}
                ))["purpose"] == samples[2]["purpose"]
                approved_change = payload(await admin.call_tool(
                    "approve_pending_change", {"change_id": updated["change_id"]}
                ))
                assert approved_change["agent"]["purpose"] == "Monitor swimming pool temperature and chemistry."
                heartbeat = payload(await agent.call_tool(
                    "heartbeat", {"agent_id": "pool", "bot_token": tokens["pool"]}
                ))
                assert heartbeat["last_heartbeat"]

                for args in [
                    {"agent_id": "pool", "bot_token": tokens["pool"], "status": "rejected"},
                    {"agent_id": "pool", "bot_token": tokens["pool"], "password": secret},
                    {"agent_id": "pool", "bot_token": tokens["pool"], "accounts": [secret]},
                    {"agent_id": "pool", "bot_token": tokens["pool"], secret: "value"},
                    {"agent_id": "pool", "bot_token": tokens["pool"], "routines": [{"name": "daily", "schedule": secret}]},
                    {"agent_id": "pool", "bot_token": tokens["pool"], "can_spend": "yes"},
                    {"agent_id": "pool", "bot_token": tokens["pool"], "unknown": 1},
                ]:
                    message = error_text(await agent.call_tool("update_agent", args))
                    assert secret not in message
                error_text(await agent.call_tool(secret, {}))

                routed = payload(await agent.call_tool("who_handles", {"request": "Check swimming pool temperature"}))
                assert routed["matches"][0]["agent_id"] == "pool"
                assert all({"agent_id", "name", "purpose", "score"} <= set(m) for m in routed["matches"])

                payload(await agent.call_tool("report_usage", {
                    "agent_id": "hotel-one", "bot_token": tokens["hotel-one"],
                    "connector": "marriott", "tool": "search_hotels", "count": 2,
                }))
                payload(await agent.call_tool("report_usage", {
                    "agent_id": "hotel-one", "bot_token": tokens["hotel-one"],
                    "connector": "drive", "tool": "list_files",
                }))

                overlap = payload(await admin.call_tool("find_overlaps", {"threshold": 0.5}))["overlaps"]
                assert len(overlap) == 1
                assert {overlap[0]["agent_a"]["agent_id"], overlap[0]["agent_b"]["agent_id"]} == {
                    "hotel-one", "hotel-two"
                }

                access = payload(await admin.call_tool("access_vs_use", {"days": 30}))
                hotel = next(a for a in access["agents"] if a["agent_id"] == "hotel-one")
                assert hotel["unused_declared_connectors"] == ["gmail"]
                assert hotel["undeclared_connector_usage"] == ["drive"]

                detail = payload(await admin.call_tool("get_agent", {"agent_id": "hotel-one"}))
                assert detail["usage"][0]["agent_id"] == "hotel-one"
                assert any(e["actor_role"] == "admin" for e in detail["recent_audit"])

                family = payload(await admin.call_tool("list_agents", {"status": "active", "section": "Family"}))
                assert len(family["agents"]) == 2
                assert payload(await admin.call_tool("stale_agents", {}))["agents"] == []
                assert payload(await admin.call_tool("blast_radius", {}))["agents"][0]["agent_id"] == "hotel-one"

                for fmt in ("json", "md"):
                    exported = payload(await admin.call_tool("export_inventory", {"format": fmt}))["content"]
                    assert "hotel-one" in exported and "pool" in exported
                    assert secret not in exported
                    if fmt == "json":
                        assert len(json.loads(exported)["agents"]) == 3

                assert payload(await admin.call_tool("reject_agent", {"agent_id": "hotel-two"}))["status"] == "rejected"
                assert payload(await admin.call_tool("retire_agent", {"agent_id": "hotel-one"}))["status"] == "retired"

            # A new process sees the persisted state.
            async with connect("agent", db_path, errlog) as agent:
                assert payload(await agent.call_tool(
                    "get_my_record", {"agent_id": "pool", "bot_token": tokens["pool"]}
                ))["status"] == "active"

    with log_path.open("w") as errlog:
        anyio.run(scenario, errlog)

    logs = log_path.read_text()
    assert secret not in logs
    for path in db_path.parent.iterdir():
        assert secret.encode() not in path.read_bytes()
