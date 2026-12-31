import { env } from "cloudflare:workers";
import { beforeEach, describe, expect, it } from "vitest";
import { digestCronEnabled, runDigestCron } from "../src/index";
import { Store } from "../src/store";
import { ADMIN, ADMIN_READ, CONNECTOR, callTool, listTools, resetDb, toolPayload } from "./helpers";

const SAMPLE = {
  agent_id: "hotel-one",
  name: "Hotel Finder",
  purpose: "Find and compare hotel rooms for trips.",
  owner: "Carlos Gomez",
  section: "Family",
  connectors: ["marriott"],
  accounts: ["Personal Marriott"],
};

describe("weekly health digest", () => {
  beforeEach(async () => {
    await resetDb();
  });

  it("is listed for admin scopes and hidden from the agent role", async () => {
    expect(await listTools(CONNECTOR)).not.toContain("digest");
    expect(await listTools(ADMIN_READ)).toContain("digest");
    expect(await listTools(ADMIN)).toContain("digest");
  });

  it("refuses agent callers and never leaks another bot's connectors through digest errors", async () => {
    const created = toolPayload(await callTool(CONNECTOR, "register_agent", SAMPLE));
    expect(created.isError).toBeFalsy();
    const denied = await callTool(CONNECTOR, "digest", {});
    const payload = toolPayload(denied);
    expect(payload.isError || denied.status >= 400 || Boolean((denied.body as { error?: unknown }).error)).toBe(true);
    const blob = JSON.stringify(denied.body);
    expect(blob).not.toContain("marriott");
    expect(blob).not.toContain("Personal Marriott");
  });

  it("returns a compact summary for admin read", async () => {
    const created = toolPayload(await callTool(CONNECTOR, "register_agent", SAMPLE));
    const token = (created.data as { bot_token: string }).bot_token;
    toolPayload(await callTool(ADMIN, "approve_agent", { agent_id: "hotel-one" }));
    expect(
      toolPayload(
        await callTool(CONNECTOR, "report_usage", {
          agent_id: "hotel-one",
          bot_token: token,
          connector: "marriott",
          tool: "search",
          outcome: "error",
          error_kind: "timeout",
        }),
      ).isError,
    ).toBeFalsy();
    expect(
      toolPayload(
        await callTool(CONNECTOR, "route_feedback", {
          agent_id: "hotel-one",
          bot_token: token,
          request: "Find a hotel room",
          outcome: "not_mine",
        }),
      ).isError,
    ).toBeFalsy();
    await env.DB.prepare(
      "UPDATE agents SET bot_token_hash = NULL, bot_token_issued_at = NULL WHERE agent_id = ?",
    )
      .bind("hotel-one")
      .run();

    const digest = toolPayload(await callTool(ADMIN_READ, "digest", { since: 7 }));
    expect(digest.isError).toBeFalsy();
    const data = digest.data as {
      since_days: number;
      summary: string;
      counts: Record<string, number>;
      connectors_in_error: { connector: string }[];
      routing_misses: { agent_id: string }[];
      active_without_token: { agent_id: string }[];
    };
    expect(data.since_days).toBe(7);
    expect(data.counts.connectors_in_error).toBe(1);
    expect(data.counts.routing_miss_bots).toBe(1);
    expect(data.counts.active_without_token).toBe(1);
    expect(data.connectors_in_error[0].connector).toBe("marriott");
    expect(data.routing_misses[0].agent_id).toBe("hotel-one");
    expect(data.active_without_token[0].agent_id).toBe("hotel-one");
    expect(data.summary).toContain("connector in error");
    const dumped = JSON.stringify(data);
    expect(dumped).not.toContain(token);
    expect(dumped).not.toContain("bot_token_hash");
    expect(dumped).not.toContain("claim_secret");
  });

  it("keeps the optional cron disabled by default", async () => {
    expect(digestCronEnabled(undefined)).toBe(false);
    expect(digestCronEnabled("false")).toBe(false);
    expect(digestCronEnabled("true")).toBe(true);
    expect(await runDigestCron(env)).toBeNull();
    const enabled = await runDigestCron({ ...env, ENABLE_DIGEST_CRON: "true" });
    expect(enabled).toContain("Rollcall digest for the last 7 days");
  });

  it("builds the same digest from the D1 store", async () => {
    const store = new Store({ db: env.DB, staleDays: "14", requireBotTokens: "true" });
    const digest = await store.digest(7);
    expect(digest.summary).toBe("Rollcall digest for the last 7 days: nothing needs attention.");
  });
});
