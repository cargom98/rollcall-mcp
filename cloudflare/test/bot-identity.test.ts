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

async function clearToken(agentId = "hotel-one") {
  await env.DB.prepare(
    "UPDATE agents SET bot_token_hash = NULL, bot_token_issued_at = NULL WHERE agent_id = ?",
  )
    .bind(agentId)
    .run();
}

describe("bot identity tokens", () => {
  beforeEach(async () => {
    await resetDb();
  });

  it("issues a token once and never returns the hash", async () => {
    const created = toolPayload(await callTool(CONNECTOR, "register_agent", SAMPLE));
    const token = (created.data as { bot_token: string }).bot_token;
    expect(token.startsWith("rc_bot_")).toBe(true);
    expect(JSON.stringify(created.data)).not.toContain("bot_token_hash");
    const again = toolPayload(
      await callTool(CONNECTOR, "register_agent", { ...SAMPLE, bot_token: token }),
    );
    expect((again.data as { created: boolean }).created).toBe(false);
    expect((again.data as { bot_token?: string }).bot_token).toBeUndefined();
    const row = await env.DB.prepare("SELECT bot_token_hash FROM agents WHERE agent_id = 'hotel-one'").first<{
      bot_token_hash: string;
    }>();
    expect(row?.bot_token_hash).toBeTruthy();
    expect(row?.bot_token_hash).not.toBe(token);
    const audits = await env.DB.prepare("SELECT changes FROM audit_log").all<{ changes: string }>();
    expect(JSON.stringify(audits.results)).not.toContain(token);
  });

  it("refuses another bot's token and audits denied_bot_token", async () => {
    const first = toolPayload(await callTool(CONNECTOR, "register_agent", SAMPLE));
    const second = toolPayload(
      await callTool(CONNECTOR, "register_agent", { ...SAMPLE, agent_id: "hotel-two", name: "Hotel Search" }),
    );
    const other = (second.data as { bot_token: string }).bot_token;
    const stolen = toolPayload(
      await callTool(CONNECTOR, "update_agent", { agent_id: "hotel-one", bot_token: other, name: "Stolen" }),
    );
    expect(stolen.isError).toBe(true);
    const missing = toolPayload(await callTool(CONNECTOR, "heartbeat", { agent_id: "hotel-one" }));
    expect(missing.isError).toBe(true);
    const read = toolPayload(
      await callTool(CONNECTOR, "get_my_record", { agent_id: "hotel-one", bot_token: other }),
    );
    expect(read.isError).toBe(true);
    const audits = await env.DB.prepare(
      "SELECT changes FROM audit_log WHERE action = 'bot_token'",
    ).all<{ changes: string }>();
    const decisions = (audits.results ?? []).map((row) => JSON.parse(row.changes) as { decision: string });
    expect(decisions.length).toBeGreaterThan(0);
    expect(decisions.every((item) => item.decision === "denied_bot_token")).toBe(true);
    expect(JSON.stringify(audits.results)).not.toContain((first.data as { bot_token: string }).bot_token);
  });

  it("runs the claim flow end to end", async () => {
    toolPayload(await callTool(CONNECTOR, "register_agent", SAMPLE));
    await clearToken();
    const denied = toolPayload(await callTool(CONNECTOR, "heartbeat", { agent_id: "hotel-one" }));
    expect(denied.isError).toBe(true);
    const claim = toolPayload(
      await callTool(CONNECTOR, "claim_agent", { agent_id: "hotel-one", note: "Existing fleet bot" }),
    );
    const claimId = (claim.data as { claim_id: number }).claim_id;
    const claimSecret = (claim.data as { claim_secret: string }).claim_secret;
    const code = (claim.data as { verification_code: string }).verification_code;
    expect(claimSecret.startsWith("rc_claim_")).toBe(true);
    const listed = toolPayload(await callTool(ADMIN_READ, "list_claims", {}));
    const listedClaim = (listed.data as { claims: { id: number; verification_code: string; claim_secret?: string }[] }).claims[0];
    expect(listedClaim.id).toBe(claimId);
    expect(listedClaim.verification_code).toBe(code);
    expect(listedClaim.claim_secret).toBeUndefined();
    expect(JSON.stringify(listed.data)).not.toContain("claim_secret_hash");
    const approved = toolPayload(await callTool(ADMIN, "approve_claim", { claim_id: claimId }));
    expect((approved.data as { status: string }).status).toBe("approved");
    const guessed = toolPayload(
      await callTool(CONNECTOR, "collect_token", { agent_id: "hotel-one", claim_id: claimId }),
    );
    expect(guessed.isError).toBe(true);
    const collected = toolPayload(
      await callTool(CONNECTOR, "collect_token", { agent_id: "hotel-one", claim_id: claimId, claim_secret: claimSecret }),
    );
    const token = (collected.data as { bot_token: string }).bot_token;
    const beat = toolPayload(await callTool(CONNECTOR, "heartbeat", { agent_id: "hotel-one", bot_token: token }));
    expect(beat.isError).toBeFalsy();
    const again = toolPayload(
      await callTool(CONNECTOR, "collect_token", { agent_id: "hotel-one", claim_id: claimId, claim_secret: claimSecret }),
    );
    expect(again.isError).toBe(true);
  });

  it("keeps competing claims separate and rejects the rest on approval", async () => {
    toolPayload(await callTool(CONNECTOR, "register_agent", SAMPLE));
    await clearToken();
    const first = toolPayload(await callTool(CONNECTOR, "claim_agent", { agent_id: "hotel-one", note: "First" }));
    const second = toolPayload(await callTool(CONNECTOR, "claim_agent", { agent_id: "hotel-one", note: "Second" }));
    const firstId = (first.data as { claim_id: number }).claim_id;
    const secondId = (second.data as { claim_id: number }).claim_id;
    expect(firstId).not.toBe(secondId);
    toolPayload(await callTool(ADMIN, "approve_claim", { claim_id: secondId }));
    const rejected = toolPayload(await callTool(ADMIN_READ, "list_claims", { status: "rejected" }));
    expect((rejected.data as { claims: { id: number }[] }).claims[0].id).toBe(firstId);
    const stolen = toolPayload(
      await callTool(CONNECTOR, "collect_token", {
        agent_id: "hotel-one",
        claim_id: firstId,
        claim_secret: (first.data as { claim_secret: string }).claim_secret,
      }),
    );
    expect(stolen.isError).toBe(true);
    const collected = toolPayload(
      await callTool(CONNECTOR, "collect_token", {
        agent_id: "hotel-one",
        claim_id: secondId,
        claim_secret: (second.data as { claim_secret: string }).claim_secret,
      }),
    );
    expect(collected.isError).toBeFalsy();
  });

  it("requires a new claim with a secret after reissue", async () => {
    const created = toolPayload(await callTool(CONNECTOR, "register_agent", SAMPLE));
    const old = (created.data as { bot_token: string }).bot_token;
    const reissued = toolPayload(await callTool(ADMIN, "reissue_bot_token", { agent_id: "hotel-one" }));
    expect((reissued.data as { revoked: boolean }).revoked).toBe(true);
    expect((reissued.data as { claim_id?: number }).claim_id).toBeUndefined();
    const denied = toolPayload(await callTool(CONNECTOR, "heartbeat", { agent_id: "hotel-one", bot_token: old }));
    expect(denied.isError).toBe(true);
    const claim = toolPayload(await callTool(CONNECTOR, "claim_agent", { agent_id: "hotel-one", note: "After reissue" }));
    const claimId = (claim.data as { claim_id: number }).claim_id;
    toolPayload(await callTool(ADMIN, "approve_claim", { claim_id: claimId }));
    const collected = toolPayload(
      await callTool(CONNECTOR, "collect_token", {
        agent_id: "hotel-one",
        claim_id: claimId,
        claim_secret: (claim.data as { claim_secret: string }).claim_secret,
      }),
    );
    expect(collected.isError).toBeFalsy();
  });

  it("lets who_handles run without a bot token", async () => {
    toolPayload(await callTool(CONNECTOR, "register_agent", SAMPLE));
    toolPayload(await callTool(ADMIN, "approve_agent", { agent_id: "hotel-one" }));
    const routed = toolPayload(await callTool(CONNECTOR, "who_handles", { request: "Find a hotel room" }));
    expect(routed.isError).toBeFalsy();
    expect((routed.data as { matches: { agent_id: string }[] }).matches[0].agent_id).toBe("hotel-one");
  });
});
