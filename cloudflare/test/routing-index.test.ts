import { env } from "cloudflare:workers";
import { beforeEach, describe, expect, it } from "vitest";
import { Store } from "../src/store";
import { ADMIN, callTool, CONNECTOR, resetDb, toolPayload } from "./helpers";

const PROFILE = {
  name: "GM · LinkedIn",
  purpose: "Curates cloud, security, and MCP news and drafts bilingual LinkedIn posts and comment replies.",
  owner: "Carlos Gomez",
  section: "GM",
  keywords: ["LinkedIn", "Buffer"],
  example_requests: ["Draft a LinkedIn post about the new article"],
};

describe("routing index", () => {
  beforeEach(async () => {
    await resetDb();
  });

  it("indexes tokens on register and routes without scanning connectors", async () => {
    const created = toolPayload(await callTool(CONNECTOR, "register_agent", { agent_id: "linkedin", ...PROFILE }));
    expect(created.isError).toBeFalsy();
    await callTool(ADMIN, "approve_agent", { agent_id: "linkedin" });

    const routing = await env.DB.prepare("SELECT tokens, content_hash FROM agent_routing WHERE agent_id = ?")
      .bind("linkedin")
      .first<{ tokens: string; content_hash: string }>();
    expect(routing?.content_hash).toBeTruthy();
    expect(JSON.parse(routing!.tokens).length).toBeGreaterThan(0);

    const fts = await env.DB.prepare("SELECT agent_id FROM agent_fts WHERE agent_fts MATCH ?")
      .bind('"linkedin"')
      .all<{ agent_id: string }>();
    expect((fts.results ?? []).map((row) => row.agent_id)).toContain("linkedin");

    const routed = toolPayload(await callTool(CONNECTOR, "who_handles", { request: "Draft a LinkedIn post" }));
    const data = routed.data as { matches: { agent_id: string }[]; matching: string };
    expect(data.matches[0]?.agent_id).toBe("linkedin");
    expect(JSON.stringify(data)).not.toContain("connectors");
    expect(JSON.stringify(data)).not.toContain("accounts");
  });

  it("reuses the content hash when only connectors change", async () => {
    const store = new Store({ db: env.DB, embed: async (texts) => texts.map(() => Array(8).fill(0.1)) });
    await store.register("linkedin", PROFILE);
    await store.setStatus("linkedin", "active");
    const before = await env.DB.prepare("SELECT content_hash, document_vector FROM agent_routing WHERE agent_id = ?")
      .bind("linkedin")
      .first<{ content_hash: string; document_vector: string }>();
    await store.update("linkedin", { connectors: ["linkedin"] });
    const after = await env.DB.prepare("SELECT content_hash, document_vector FROM agent_routing WHERE agent_id = ?")
      .bind("linkedin")
      .first<{ content_hash: string; document_vector: string }>();
    expect(after?.content_hash).toBe(before?.content_hash);
    expect(after?.document_vector).toBe(before?.document_vector);
  });

  it("backfills routing rows for agents inserted without an index", async () => {
    await env.DB.prepare(
      `INSERT INTO agents (
         agent_id, name, purpose, owner, section, connectors, accounts, routines, data_classes,
         can_send_external, can_spend, review_by, status, registered_at, updated_at, last_heartbeat,
         example_requests, keywords, does_not_handle
       ) VALUES (?, ?, ?, ?, ?, '[]', '[]', '[]', '[]', 0, 0, '2027-01-01', 'active', 't', 't', 't', ?, ?, '[]')`,
    )
      .bind(
        "linkedin",
        PROFILE.name,
        PROFILE.purpose,
        PROFILE.owner,
        PROFILE.section,
        JSON.stringify(PROFILE.example_requests),
        JSON.stringify(PROFILE.keywords),
      )
      .run();
    await env.DB.prepare("UPDATE routing_meta SET value = '1' WHERE key = 'needs_backfill'").run();
    const store = new Store({ db: env.DB });
    const result = await store.whoHandles("Draft a LinkedIn post", "lexical");
    expect((result.matches as { agent_id: string }[])[0]?.agent_id).toBe("linkedin");
    const row = await env.DB.prepare("SELECT agent_id FROM agent_routing WHERE agent_id = ?").bind("linkedin").first();
    expect(row).toBeTruthy();
  });
});
