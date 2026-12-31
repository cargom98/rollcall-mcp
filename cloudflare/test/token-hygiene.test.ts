import { env } from "cloudflare:workers";
import { beforeEach, describe, expect, it } from "vitest";
import { ADMIN, ADMIN_READ, CONNECTOR, callTool, resetDb, toolPayload } from "./helpers";

const SAMPLE = {
  agent_id: "hotel-one",
  name: "Hotel Finder",
  purpose: "Find and compare hotel rooms for trips.",
  owner: "Carlos Gomez",
  section: "Family",
};

async function tokenRow(agentId = "hotel-one") {
  return env.DB.prepare(
    `SELECT bot_token_hash, bot_token_issued_at, bot_token_last_used_at,
            bot_token_expires_at, bot_token_revoked_at, status
     FROM agents WHERE agent_id = ?`,
  )
    .bind(agentId)
    .first<{
      bot_token_hash: string | null;
      bot_token_issued_at: string | null;
      bot_token_last_used_at: string | null;
      bot_token_expires_at: string | null;
      bot_token_revoked_at: string | null;
      status: string;
    }>();
}

describe("token hygiene", () => {
  beforeEach(async () => {
    await resetDb();
  });

  it("records last use and throttles D1 writes to about once an hour", async () => {
    const created = toolPayload(await callTool(CONNECTOR, "register_agent", SAMPLE));
    const token = (created.data as { bot_token: string }).bot_token;
    expect((await tokenRow())?.bot_token_last_used_at).toBeNull();
    const first = toolPayload(await callTool(CONNECTOR, "heartbeat", { agent_id: "hotel-one", bot_token: token }));
    expect(first.isError).toBeFalsy();
    const used = (await tokenRow())?.bot_token_last_used_at;
    expect(used).toBeTruthy();
    const second = toolPayload(await callTool(CONNECTOR, "heartbeat", { agent_id: "hotel-one", bot_token: token }));
    expect(second.isError).toBeFalsy();
    expect((await tokenRow())?.bot_token_last_used_at).toBe(used);

    const stale = new Date(Date.now() - 2 * 60 * 60 * 1000).toISOString().replace("Z", "000+00:00");
    await env.DB.prepare("UPDATE agents SET bot_token_last_used_at = ? WHERE agent_id = ?").bind(stale, "hotel-one").run();
    toolPayload(await callTool(CONNECTOR, "heartbeat", { agent_id: "hotel-one", bot_token: token }));
    expect((await tokenRow())?.bot_token_last_used_at).not.toBe(stale);
    expect(JSON.stringify(created.data)).not.toContain("bot_token_hash");
  });

  it("lists tokens by last use and flags active agents without a token", async () => {
    const first = toolPayload(await callTool(CONNECTOR, "register_agent", SAMPLE));
    const token = (first.data as { bot_token: string }).bot_token;
    toolPayload(await callTool(CONNECTOR, "register_agent", { ...SAMPLE, agent_id: "hotel-two", name: "Hotel Search" }));
    toolPayload(await callTool(ADMIN, "approve_agent", { agent_id: "hotel-one" }));
    toolPayload(await callTool(ADMIN, "approve_agent", { agent_id: "hotel-two" }));
    toolPayload(await callTool(CONNECTOR, "heartbeat", { agent_id: "hotel-one", bot_token: token }));
    await env.DB.prepare(
      "UPDATE agents SET bot_token_hash = NULL, bot_token_issued_at = NULL WHERE agent_id = ?",
    )
      .bind("hotel-two")
      .run();
    const listed = toolPayload(await callTool(ADMIN_READ, "token_hygiene", { days: 30 }));
    expect(listed.isError).toBeFalsy();
    const data = listed.data as {
      tokens: { agent_id: string }[];
      active_without_token: { agent_id: string }[];
      ready_for_require_bot_tokens: boolean;
      readiness: string;
    };
    expect(data.tokens[0].agent_id).toBe("hotel-one");
    expect(data.active_without_token[0].agent_id).toBe("hotel-two");
    expect(data.ready_for_require_bot_tokens).toBe(false);
    expect(data.readiness).toContain("REQUIRE_BOT_TOKENS=true");
    expect(JSON.stringify(data)).not.toContain(token);
    expect(JSON.stringify(data)).not.toContain("bot_token_hash");
    const denied = await callTool(CONNECTOR, "token_hygiene", {});
    const payload = toolPayload(denied);
    expect(payload.isError || denied.status >= 400).toBe(true);
  });

  it("revokes the token and rejects uncollected claims on retire", async () => {
    const created = toolPayload(await callTool(CONNECTOR, "register_agent", SAMPLE));
    const token = (created.data as { bot_token: string }).bot_token;
    toolPayload(await callTool(ADMIN, "approve_agent", { agent_id: "hotel-one" }));
    const retired = toolPayload(await callTool(ADMIN, "retire_agent", { agent_id: "hotel-one" }));
    expect((retired.data as { status: string }).status).toBe("retired");
    const row = await tokenRow();
    expect(row?.bot_token_hash).toBeNull();
    expect(row?.bot_token_revoked_at).toBeTruthy();
    const beat = toolPayload(await callTool(CONNECTOR, "heartbeat", { agent_id: "hotel-one", bot_token: token }));
    expect(beat.isError).toBe(true);

    toolPayload(await callTool(CONNECTOR, "register_agent", { ...SAMPLE, agent_id: "hotel-two", name: "Hotel Search" }));
    await env.DB.prepare(
      "UPDATE agents SET bot_token_hash = NULL, bot_token_issued_at = NULL WHERE agent_id = ?",
    )
      .bind("hotel-two")
      .run();
    const pending = toolPayload(
      await callTool(CONNECTOR, "claim_agent", { agent_id: "hotel-two", note: "Needs a token" }),
    );
    toolPayload(await callTool(CONNECTOR, "register_agent", { ...SAMPLE, agent_id: "hotel-three", name: "Hotel Desk" }));
    await env.DB.prepare(
      "UPDATE agents SET bot_token_hash = NULL, bot_token_issued_at = NULL WHERE agent_id = ?",
    )
      .bind("hotel-three")
      .run();
    const approved = toolPayload(
      await callTool(CONNECTOR, "claim_agent", { agent_id: "hotel-three", note: "Approved but not collected" }),
    );
    const approvedId = (approved.data as { claim_id: number }).claim_id;
    toolPayload(await callTool(ADMIN, "approve_claim", { claim_id: approvedId }));
    toolPayload(await callTool(ADMIN, "retire_agent", { agent_id: "hotel-two" }));
    toolPayload(await callTool(ADMIN, "retire_agent", { agent_id: "hotel-three" }));
    const rejected = toolPayload(await callTool(ADMIN_READ, "list_claims", { status: "rejected" }));
    const ids = ((rejected.data as { claims: { id: number }[] }).claims ?? []).map((item) => item.id);
    expect(ids).toContain((pending.data as { claim_id: number }).claim_id);
    expect(ids).toContain(approvedId);
    const collect = toolPayload(
      await callTool(CONNECTOR, "collect_token", {
        agent_id: "hotel-three",
        claim_id: approvedId,
        claim_secret: (approved.data as { claim_secret: string }).claim_secret,
      }),
    );
    expect(collect.isError).toBe(true);
  });

  it("rejects an expired token and leaves expiry off by default", async () => {
    const created = toolPayload(await callTool(CONNECTOR, "register_agent", SAMPLE));
    const token = (created.data as { bot_token: string }).bot_token;
    expect((await tokenRow())?.bot_token_expires_at).toBeNull();
    const ok = toolPayload(await callTool(CONNECTOR, "heartbeat", { agent_id: "hotel-one", bot_token: token }));
    expect(ok.isError).toBeFalsy();
    const past = new Date(Date.now() - 1000).toISOString().replace("Z", "000+00:00");
    await env.DB.prepare("UPDATE agents SET bot_token_expires_at = ? WHERE agent_id = ?").bind(past, "hotel-one").run();
    const expired = toolPayload(await callTool(CONNECTOR, "heartbeat", { agent_id: "hotel-one", bot_token: token }));
    expect(expired.isError).toBe(true);
  });
});
