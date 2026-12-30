import { SELF } from "cloudflare:test";
import { env } from "cloudflare:workers";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { ADMIN, ADMIN_READ, CONNECTOR, callTool, listTools, resetDb, toolPayload } from "./helpers";
import { ADMIN_READ_TOOLS, ADMIN_TOOLS, AGENT_TOOLS } from "../src/auth";

const ADMIN_BOT = "admin-bot";
const OTHER_BOT = "other-bot";
const ORIGIN = "https://rollcall.test";

function cookies(response: Response): string {
  const raw = typeof response.headers.getSetCookie === "function" ? response.headers.getSetCookie() : [];
  return raw.map((item) => item.split(";")[0]).join("; ");
}

async function pkce(): Promise<{ verifier: string; challenge: string }> {
  const verifier = "a".repeat(64);
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  const challenge = btoa(String.fromCharCode(...new Uint8Array(digest)))
    .replace(/\+/g, "-")
    .replace(/\//g, "_")
    .replace(/=+$/g, "");
  return { verifier, challenge };
}

async function issueToken(scope: string, adminAgentId?: string): Promise<string> {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (input, init) => {
    const url = String(input instanceof Request ? input.url : input);
    if (url.startsWith("https://github.test/login/oauth/access_token")) {
      return Response.json({ access_token: "gho_test_token" });
    }
    if (url.startsWith("https://github.test/user")) {
      return Response.json({ login: "carlos-owner" });
    }
    return originalFetch(input, init);
  };
  try {
    const registered = await SELF.fetch(`${ORIGIN}/oauth/register`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        client_name: "bind-client",
        redirect_uris: ["https://client.test/callback"],
        grant_types: ["authorization_code", "refresh_token"],
        response_types: ["code"],
        token_endpoint_auth_method: "none",
      }),
    });
    const client = (await registered.json()) as { client_id: string };
    const { verifier, challenge } = await pkce();
    const authorize = new URL(`${ORIGIN}/authorize`);
    authorize.searchParams.set("response_type", "code");
    authorize.searchParams.set("client_id", client.client_id);
    authorize.searchParams.set("redirect_uri", "https://client.test/callback");
    authorize.searchParams.set("code_challenge", challenge);
    authorize.searchParams.set("code_challenge_method", "S256");
    authorize.searchParams.set("scope", `${scope} offline_access`);
    authorize.searchParams.set("resource", `${ORIGIN}/mcp`);
    const start = await SELF.fetch(authorize, { redirect: "manual" });
    const state = new URL(start.headers.get("Location") ?? "").searchParams.get("state");
    const callback = await SELF.fetch(`${ORIGIN}/callback?code=gh-code&state=${state}`, {
      redirect: "manual",
      headers: { Cookie: cookies(start) },
    });
    const consent = await SELF.fetch(authorize, {
      redirect: "manual",
      headers: { Cookie: cookies(callback) },
    });
    const html = await consent.text();
    const handle = /name="handle" value="([^"]+)"/.exec(html)?.[1] ?? "";
    const body = new URLSearchParams({ handle, decision: "approve", scope });
    if (adminAgentId) body.set("admin_agent_id", adminAgentId);
    const approved = await SELF.fetch(`${ORIGIN}/authorize`, {
      method: "POST",
      redirect: "manual",
      headers: {
        Cookie: [cookies(callback), cookies(consent)].filter(Boolean).join("; "),
        "Content-Type": "application/x-www-form-urlencoded",
      },
      body,
    });
    const code = new URL(approved.headers.get("Location") ?? "").searchParams.get("code");
    const tokenResponse = await SELF.fetch(`${ORIGIN}/oauth/token`, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({
        grant_type: "authorization_code",
        code: code ?? "",
        redirect_uri: "https://client.test/callback",
        client_id: client.client_id,
        code_verifier: verifier,
        resource: `${ORIGIN}/mcp`,
      }),
    });
    const tokens = (await tokenResponse.json()) as { access_token: string };
    return tokens.access_token;
  } finally {
    globalThis.fetch = originalFetch;
  }
}

describe("admin bot binding", () => {
  const original = {
    ids: env.ADMIN_AGENT_IDS,
    admin: env.ADMIN_KEY_AGENT_ID,
    read: env.ADMIN_READ_KEY_AGENT_ID,
  };

  beforeEach(async () => {
    await resetDb();
    env.ADMIN_AGENT_IDS = `${ADMIN_BOT},${OTHER_BOT}`;
    env.ADMIN_KEY_AGENT_ID = ADMIN_BOT;
    env.ADMIN_READ_KEY_AGENT_ID = ADMIN_BOT;
  });

  afterEach(() => {
    env.ADMIN_AGENT_IDS = original.ids;
    env.ADMIN_KEY_AGENT_ID = original.admin;
    env.ADMIN_READ_KEY_AGENT_ID = original.read;
  });

  it("lets a bound admin call with the right id", async () => {
    const listed = toolPayload(await callTool(ADMIN, "list_agents", { caller_agent_id: ADMIN_BOT }));
    expect(listed.isError).toBeFalsy();
  });

  it("denies a wrong id and writes denied_admin_agent", async () => {
    const denied = toolPayload(await callTool(ADMIN, "list_agents", { caller_agent_id: OTHER_BOT }));
    expect(denied.isError).toBe(true);
    const rows = await env.DB.prepare(
      "SELECT changes FROM audit_log WHERE action = 'tool_call' ORDER BY id DESC LIMIT 1",
    ).all<{ changes: string }>();
    const changes = JSON.parse(rows.results?.[0]?.changes ?? "{}") as {
      decision: string;
      caller_agent_id: string;
      credential_subject: string;
      tool: string;
    };
    expect(changes.decision).toBe("denied_admin_agent");
    expect(changes.caller_agent_id).toBe(OTHER_BOT);
    expect(changes.tool).toBe("list_agents");
    expect(changes.credential_subject).toBe("static:admin");
  });

  it("denies a missing id when ADMIN_AGENT_IDS is set", async () => {
    const denied = toolPayload(await callTool(ADMIN, "list_agents", {}));
    expect(denied.isError).toBe(true);
    expect(denied.text).toContain("caller_agent_id is required");
  });

  it("never exposes admin tools to agent credentials", async () => {
    expect(await listTools(CONNECTOR)).toEqual([...AGENT_TOOLS].sort());
    const denied = toolPayload(await callTool(CONNECTOR, "list_agents", { caller_agent_id: ADMIN_BOT }));
    expect(denied.isError).toBe(true);
    expect(await listTools(ADMIN_READ)).toEqual([...ADMIN_READ_TOOLS].sort());
    expect(await listTools(ADMIN)).toEqual([...AGENT_TOOLS, ...ADMIN_TOOLS].sort());
  });

  it("refuses an unbound static admin key when the setting is on", async () => {
    env.ADMIN_KEY_AGENT_ID = "";
    const denied = toolPayload(await callTool(ADMIN, "list_agents", { caller_agent_id: ADMIN_BOT }));
    expect(denied.isError).toBe(true);
    expect(denied.text).toContain("not bound");
  });

  it("does not let an OAuth token bound to id A call as id B", async () => {
    const token = await issueToken("admin:manage", ADMIN_BOT);
    const ok = toolPayload(await callTool(token, "list_agents", { caller_agent_id: ADMIN_BOT }));
    expect(ok.isError).toBeFalsy();
    const denied = toolPayload(await callTool(token, "list_agents", { caller_agent_id: OTHER_BOT }));
    expect(denied.isError).toBe(true);
    expect(denied.text).toContain("does not match");
    const agentToken = await issueToken("agent");
    expect(await listTools(agentToken)).toEqual([...AGENT_TOOLS].sort());
    const agentAdmin = toolPayload(await callTool(agentToken, "list_agents", { caller_agent_id: ADMIN_BOT }));
    expect(agentAdmin.isError).toBe(true);
  });
});
