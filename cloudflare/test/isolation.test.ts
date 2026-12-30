import { env } from "cloudflare:workers";
import { beforeEach, describe, expect, it } from "vitest";
import { ADMIN_TOOLS, AGENT_TOOLS } from "../src/auth";
import { ADMIN, CONNECTOR, callTool, listTools, mcp, resetDb, toolPayload } from "./helpers";

const SAMPLE = {
  agent_id: "hotel-one",
  name: "Hotel Finder",
  purpose: "Find and compare hotel rooms for trips.",
  owner: "Carlos Gomez",
  section: "Family",
  connectors: ["marriott", "gmail"],
  accounts: ["Personal Marriott"],
};

describe("auth and role isolation", () => {
  beforeEach(async () => {
    await resetDb();
  });

  it("rejects missing and unknown keys", async () => {
    expect((await mcp(null, "tools/list", {})).status).toBe(401);
    expect((await mcp("wrong-key", "tools/list", {})).status).toBe(401);
  });

  it("connector key lists only agent tools", async () => {
    expect(await listTools(CONNECTOR)).toEqual([...AGENT_TOOLS].sort());
  });

  it("admin key lists agent and admin tools", async () => {
    expect(await listTools(ADMIN)).toEqual([...AGENT_TOOLS, ...ADMIN_TOOLS].sort());
  });

  it("connector key cannot call admin tools or read other bots' connectors through inventory tools", async () => {
    const registered = toolPayload(await callTool(CONNECTOR, "register_agent", SAMPLE));
    expect(registered.isError).toBeFalsy();
    toolPayload(await callTool(ADMIN, "approve_agent", { agent_id: "hotel-one" }));

    await callTool(CONNECTOR, "register_agent", {
      agent_id: "pool",
      name: "Home Pool",
      purpose: "Monitor the swimming pool temperature.",
      owner: "Carlos Gomez",
      section: "Home",
      connectors: ["iAquaLink"],
      accounts: ["Home iAquaLink"],
    });

    for (const name of ADMIN_TOOLS) {
      const args = ["get_agent", "approve_agent", "reject_agent", "retire_agent", "reissue_bot_token", "revoke_bot_token"].includes(name)
        ? { agent_id: "hotel-one" }
        : ["approve_claim", "reject_claim"].includes(name)
          ? { claim_id: 1 }
          : {};
      const result = await callTool(CONNECTOR, name, args);
      const payload = toolPayload(result);
      const denied =
        result.status >= 400 ||
        payload.isError ||
        Boolean((result.body as { error?: unknown }).error);
      expect(denied, name).toBe(true);
      const blob = JSON.stringify(result.body);
      expect(blob).not.toContain("marriott");
      expect(blob).not.toContain("Personal Marriott");
      expect(blob).not.toContain("iAquaLink");
    }

    const routed = toolPayload(await callTool(CONNECTOR, "who_handles", { request: "Find a hotel room" }));
    expect(routed.isError).toBeFalsy();
    const text = JSON.stringify(routed.data);
    expect(text).not.toContain("connectors");
    expect(text).not.toContain("accounts");
    expect(text).not.toContain("marriott");
    expect(text).not.toContain("gmail");
    expect(text).not.toContain("Personal Marriott");
  });

  it("audits every tool call with its role", async () => {
    await callTool(CONNECTOR, "register_agent", SAMPLE);
    await callTool(ADMIN, "list_agents", {});
    const rows = await env.DB.prepare(
      "SELECT actor_role, action, changes FROM audit_log WHERE action = 'tool_call' ORDER BY id",
    ).all<{ actor_role: string; action: string; changes: string }>();
    const calls = (rows.results ?? []).map((r) => ({ ...r, changes: JSON.parse(r.changes) }));
    expect(calls.some((c) => c.actor_role === "agent" && c.changes.role === "agent" && c.changes.tool === "register_agent")).toBe(true);
    expect(calls.some((c) => c.actor_role === "admin" && c.changes.role === "admin:manage" && c.changes.tool === "list_agents")).toBe(true);
    const dumped = JSON.stringify(calls);
    expect(dumped).not.toContain(CONNECTOR);
    expect(dumped).not.toContain(ADMIN);
  });
});
