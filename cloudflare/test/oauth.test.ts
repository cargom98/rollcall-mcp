import { SELF } from "cloudflare:test";
import { afterEach, describe, expect, it } from "vitest";
import { listTools, mcp } from "./helpers";
import { AGENT_TOOLS } from "../src/auth";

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

describe("OAuth token validation", () => {
  const originalFetch = globalThis.fetch;

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  it("rejects an unknown bearer token", async () => {
    const result = await mcp("not-a-real-oauth-token", "tools/list", {});
    expect(result.status).toBe(401);
  });

  it("issues a scoped access token after mocked GitHub login and consent", async () => {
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

    const registered = await SELF.fetch(`${ORIGIN}/oauth/register`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        client_name: "test-client",
        redirect_uris: ["https://client.test/callback"],
        grant_types: ["authorization_code", "refresh_token"],
        response_types: ["code"],
        token_endpoint_auth_method: "none",
      }),
    });
    expect(registered.status).toBe(201);
    const client = (await registered.json()) as { client_id: string };
    const { verifier, challenge } = await pkce();
    const authorize = new URL(`${ORIGIN}/authorize`);
    authorize.searchParams.set("response_type", "code");
    authorize.searchParams.set("client_id", client.client_id);
    authorize.searchParams.set("redirect_uri", "https://client.test/callback");
    authorize.searchParams.set("code_challenge", challenge);
    authorize.searchParams.set("code_challenge_method", "S256");
    authorize.searchParams.set("scope", "agent offline_access");
    authorize.searchParams.set("resource", `${ORIGIN}/mcp`);
    authorize.searchParams.set("state", "xyz");

    const start = await SELF.fetch(authorize, { redirect: "manual" });
    expect(start.status).toBe(302);
    const github = new URL(start.headers.get("Location") ?? "");
    expect(github.origin).toBe("https://github.test");
    const state = github.searchParams.get("state");
    const callback = await SELF.fetch(`${ORIGIN}/callback?code=gh-code&state=${state}`, {
      redirect: "manual",
      headers: { Cookie: cookies(start) },
    });
    expect(callback.status).toBe(302);

    const consent = await SELF.fetch(authorize, {
      redirect: "manual",
      headers: { Cookie: cookies(callback) },
    });
    expect(consent.status).toBe(200);
    const html = await consent.text();
    expect(html).toContain("carlos-owner");
    expect(html).toContain("admin:manage");
    const handle = /name="handle" value="([^"]+)"/.exec(html)?.[1];
    expect(handle).toBeTruthy();

    const approved = await SELF.fetch(`${ORIGIN}/authorize`, {
      method: "POST",
      redirect: "manual",
      headers: {
        Cookie: [cookies(callback), cookies(consent)].filter(Boolean).join("; "),
        "Content-Type": "application/x-www-form-urlencoded",
      },
      body: new URLSearchParams({ handle: handle ?? "", decision: "approve", scope: "agent" }),
    });
    expect(approved.status).toBe(302);
    const redirected = new URL(approved.headers.get("Location") ?? "");
    const code = redirected.searchParams.get("code");
    expect(code).toBeTruthy();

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
    expect(tokenResponse.status).toBe(200);
    const tokens = (await tokenResponse.json()) as { access_token: string; refresh_token?: string; expires_in: number };
    expect(tokens.expires_in).toBe(900);
    expect(tokens.refresh_token).toBeTruthy();
    expect(await listTools(tokens.access_token)).toEqual([...AGENT_TOOLS].sort());

    const denied = await mcp(tokens.access_token, "tools/call", { name: "list_agents", arguments: {} });
    const payload = denied.body as { result?: { isError?: boolean }; error?: unknown };
    expect(Boolean(payload.error) || payload.result?.isError || denied.status >= 400).toBe(true);
  });

  it("rejects a GitHub login that is not on the allowlist", async () => {
    globalThis.fetch = async (input, init) => {
      const url = String(input instanceof Request ? input.url : input);
      if (url.startsWith("https://github.test/login/oauth/access_token")) {
        return Response.json({ access_token: "gho_other" });
      }
      if (url.startsWith("https://github.test/user")) {
        return Response.json({ login: "someone-else" });
      }
      return originalFetch(input, init);
    };
    const registered = await SELF.fetch(`${ORIGIN}/oauth/register`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        client_name: "other-client",
        redirect_uris: ["https://client.test/callback"],
        grant_types: ["authorization_code", "refresh_token"],
        response_types: ["code"],
        token_endpoint_auth_method: "none",
      }),
    });
    const client = (await registered.json()) as { client_id: string };
    const { challenge } = await pkce();
    const authorize = new URL(`${ORIGIN}/authorize`);
    authorize.searchParams.set("response_type", "code");
    authorize.searchParams.set("client_id", client.client_id);
    authorize.searchParams.set("redirect_uri", "https://client.test/callback");
    authorize.searchParams.set("code_challenge", challenge);
    authorize.searchParams.set("code_challenge_method", "S256");
    authorize.searchParams.set("resource", `${ORIGIN}/mcp`);
    const start = await SELF.fetch(authorize, { redirect: "manual" });
    const state = new URL(start.headers.get("Location") ?? "").searchParams.get("state");
    const callback = await SELF.fetch(`${ORIGIN}/callback?code=gh-code&state=${state}`, {
      redirect: "manual",
      headers: { Cookie: cookies(start) },
    });
    expect(callback.status).toBe(403);
  });
});
