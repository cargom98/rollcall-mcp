import { SELF } from "cloudflare:test";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { ADMIN, ADMIN_READ, CONNECTOR, callTool, resetDb, toolPayload } from "./helpers";

const ORIGIN = "https://rollcall.test";

function cookies(response: Response): string {
  const raw = typeof response.headers.getSetCookie === "function" ? response.headers.getSetCookie() : [];
  return raw.map((item) => item.split(";")[0]).join("; ");
}

async function seed(): Promise<{ token: string; hash: string }> {
  const created = toolPayload(
    await callTool(CONNECTOR, "register_agent", {
      agent_id: "pool-one",
      name: "Home Pool",
      purpose: "Monitor the swimming pool and report chemistry.",
      owner: "Carlos Gomez",
      section: "Home",
      connectors: ["iAquaLink"],
      accounts: ["pool-account"],
    }),
  );
  const token = (created.data as { bot_token: string }).bot_token;
  toolPayload(
    await callTool(CONNECTOR, "register_agent", {
      agent_id: "pool-two",
      name: "Pool Helper",
      purpose: "Monitor the swimming pool chemistry and pumps.",
      owner: "Alex Rivera",
      section: "Home",
      connectors: ["iAquaLink", "gmail"],
    }),
  );
  toolPayload(await callTool(ADMIN, "approve_agent", { agent_id: "pool-one" }));
  toolPayload(
    await callTool(CONNECTOR, "report_usage", {
      agent_id: "pool-one",
      bot_token: token,
      connector: "gmail",
      tool: "list",
    }),
  );
  const { env } = await import("cloudflare:workers");
  const row = await env.DB.prepare("SELECT bot_token_hash FROM agents WHERE agent_id = 'pool-one'").first<{
    bot_token_hash: string;
  }>();
  return { token, hash: row?.bot_token_hash ?? "" };
}

async function ownerCookie(): Promise<string> {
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
    const start = await SELF.fetch(`${ORIGIN}/admin`, { redirect: "manual" });
    expect(start.status).toBe(302);
    const github = new URL(start.headers.get("Location") ?? "");
    const state = github.searchParams.get("state");
    const callback = await SELF.fetch(`${ORIGIN}/callback?code=gh-code&state=${state}`, {
      redirect: "manual",
      headers: { Cookie: cookies(start) },
    });
    expect(callback.status).toBe(302);
    expect(callback.headers.get("Location")).toBe("/admin");
    return cookies(callback);
  } finally {
    globalThis.fetch = originalFetch;
  }
}

describe("admin dashboard", () => {
  const originalFetch = globalThis.fetch;

  beforeEach(async () => {
    await resetDb();
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  it("redirects unauthenticated browsers to GitHub and never returns inventory", async () => {
    await seed();
    const response = await SELF.fetch(`${ORIGIN}/admin`, { redirect: "manual" });
    expect(response.status).toBe(302);
    expect(response.headers.get("Location") ?? "").toContain("github.test");
    const body = await response.text();
    expect(body).not.toContain("Home Pool");
    expect(body).not.toContain("pool-one");
  });

  it("rejects the agent role and unknown bearer tokens", async () => {
    const seeded = await seed();
    const agent = await SELF.fetch(`${ORIGIN}/admin`, {
      headers: { Authorization: `Bearer ${CONNECTOR}` },
    });
    expect(agent.status).toBe(403);
    const agentBody = await agent.text();
    expect(agentBody).not.toContain("Home Pool");
    expect(agentBody).not.toContain(seeded.token);

    const unknown = await SELF.fetch(`${ORIGIN}/admin`, {
      headers: { Authorization: "Bearer not-a-real-token" },
    });
    expect(unknown.status).toBe(401);
    expect(await unknown.text()).not.toContain("Home Pool");
  });

  it("serves the dashboard to admin read, admin manage, and the owner session", async () => {
    const seeded = await seed();
    for (const key of [ADMIN_READ, ADMIN]) {
      const response = await SELF.fetch(`${ORIGIN}/admin`, {
        headers: { Authorization: `Bearer ${key}` },
      });
      expect(response.status).toBe(200);
      const html = await response.text();
      expect(html).toContain("Home Pool");
      expect(html).toContain("has token");
      expect(html).toContain("Overlap clusters");
      expect(html).toContain("Blast radius per connector");
      expect(html).toContain("Access vs use");
      expect(html).not.toContain(seeded.token);
      expect(html).not.toContain(seeded.hash);
      expect(html).not.toContain("bot_token_hash");
      expect(html).not.toContain(CONNECTOR);
      expect(html).not.toContain(ADMIN);
      expect(html).not.toContain(ADMIN_READ);
      expect(response.headers.get("Content-Security-Policy") ?? "").toContain("default-src 'none'");
      expect(response.headers.get("Content-Security-Policy") ?? "").not.toContain("unsafe-inline");
      expect(response.headers.get("Cache-Control")).toBe("no-store");
    }

    const cookie = await ownerCookie();
    const owned = await SELF.fetch(`${ORIGIN}/admin`, { headers: { Cookie: cookie } });
    expect(owned.status).toBe(200);
    const ownedHtml = await owned.text();
    expect(ownedHtml).toContain("Home Pool");
    expect(ownedHtml).not.toContain(seeded.token);
    expect(ownedHtml).not.toContain(seeded.hash);
  });

  it("rejects an OAuth agent token and accepts an OAuth admin token", async () => {
    await seed();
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

    async function issue(scope: string): Promise<string> {
      const registered = await SELF.fetch(`${ORIGIN}/oauth/register`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          client_name: `dash-${scope}`,
          redirect_uris: ["https://client.test/callback"],
          grant_types: ["authorization_code", "refresh_token"],
          response_types: ["code"],
          token_endpoint_auth_method: "none",
        }),
      });
      const client = (await registered.json()) as { client_id: string };
      const verifier = "a".repeat(64);
      const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
      const challenge = btoa(String.fromCharCode(...new Uint8Array(digest)))
        .replace(/\+/g, "-")
        .replace(/\//g, "_")
        .replace(/=+$/g, "");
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
      const approved = await SELF.fetch(`${ORIGIN}/authorize`, {
        method: "POST",
        redirect: "manual",
        headers: {
          Cookie: [cookies(callback), cookies(consent)].filter(Boolean).join("; "),
          "Content-Type": "application/x-www-form-urlencoded",
        },
        body: new URLSearchParams({ handle, decision: "approve", scope }),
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
    }

    const agentToken = await issue("agent");
    const denied = await SELF.fetch(`${ORIGIN}/admin`, {
      headers: { Authorization: `Bearer ${agentToken}` },
    });
    expect(denied.status).toBe(403);
    expect(await denied.text()).not.toContain("Home Pool");

    const adminToken = await issue("admin:read");
    const allowed = await SELF.fetch(`${ORIGIN}/admin`, {
      headers: { Authorization: `Bearer ${adminToken}` },
    });
    expect(allowed.status).toBe(200);
    const html = await allowed.text();
    expect(html).toContain("Home Pool");
    expect(html).not.toContain(agentToken);
    expect(html).not.toContain(adminToken);
  });
});
