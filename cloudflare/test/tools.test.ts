import { beforeEach, describe, expect, it } from "vitest";
import { ADMIN, CONNECTOR, callTool, resetDb, toolPayload } from "./helpers";

describe("agent and admin tools", () => {
  beforeEach(async () => {
    await resetDb();
  });

  it("registers, approves, routes, and keeps pending bots out of who_handles", async () => {
    const created = toolPayload(
      await callTool(CONNECTOR, "register_agent", {
        agent_id: "linkedin",
        name: "GM · LinkedIn",
        purpose: "Curates cloud, security, and MCP news and drafts bilingual LinkedIn posts and comment replies.",
        owner: "Carlos Gomez",
        section: "GM",
        example_requests: ["Draft a LinkedIn post about the new article"],
        keywords: ["LinkedIn", "Buffer"],
        does_not_handle: ["Facebook page posts"],
        connectors: ["buffer"],
        accounts: ["Carlos LinkedIn"],
      }),
    );
    expect(created.isError).toBeFalsy();
    expect((created.data as { created: boolean; agent: { status: string } }).created).toBe(true);
    expect((created.data as { agent: { status: string } }).agent.status).toBe("pending");
    const botToken = (created.data as { bot_token: string }).bot_token;
    expect(botToken.startsWith("rc_bot_")).toBe(true);

    const pending = toolPayload(await callTool(CONNECTOR, "who_handles", { request: "Draft a LinkedIn post" }));
    expect((pending.data as { matches: unknown[] }).matches).toEqual([]);

    const approved = toolPayload(await callTool(ADMIN, "approve_agent", { agent_id: "linkedin" }));
    expect((approved.data as { status: string }).status).toBe("active");

    const routed = toolPayload(await callTool(CONNECTOR, "who_handles", { request: "Draft a LinkedIn post about the new article" }));
    const matches = (routed.data as { matches: { agent_id: string }[]; verdict: string }).matches;
    expect(matches[0].agent_id).toBe("linkedin");
    expect(JSON.stringify(routed.data)).not.toContain("buffer");
    expect(JSON.stringify(routed.data)).not.toContain("Carlos LinkedIn");

    const mine = toolPayload(await callTool(CONNECTOR, "get_my_record", { agent_id: "linkedin", bot_token: botToken }));
    expect((mine.data as { connectors: string[] }).connectors).toEqual(["buffer"]);

    const listed = toolPayload(await callTool(ADMIN, "list_agents", {}));
    expect((listed.data as { summary: { total: number } }).summary.total).toBe(1);

    const usage = toolPayload(
      await callTool(CONNECTOR, "report_usage", {
        agent_id: "linkedin",
        bot_token: botToken,
        connector: "buffer",
        tool: "create_draft",
        outcome: "ok",
      }),
    );
    expect(usage.isError).toBeFalsy();

    const health = toolPayload(await callTool(ADMIN, "connector_health", { days: 7 }));
    expect((health.data as { connectors: { connector: string }[] }).connectors[0].connector).toBe("buffer");
  });

  it("rejects secrets without echoing them", async () => {
    const secret = "ghp_" + "Q7w8E9r2".repeat(4);
    const result = toolPayload(
      await callTool(CONNECTOR, "register_agent", {
        agent_id: "bot",
        name: "Bot",
        purpose: "Test bot.",
        owner: "Owner",
        section: "GM",
        accounts: [secret],
      }),
    );
    expect(result.isError).toBe(true);
    expect(result.text).not.toContain(secret);
  });
});
