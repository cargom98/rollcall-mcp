/** OAuth 2.1 authorization server and MCP resource, plus the owner consent page. */
import {
  AuthorizationError,
  OAuthProvider,
  type AuthRequest,
  type OAuthHelpers,
} from "@cloudflare/workers-oauth-provider";
import { parseAdminAgentIds } from "./admin-binding";
import { isScope, resolveStaticKey, scopeFromList, SCOPES } from "./auth";
import { handleDashboard } from "./dashboard";
import { handleMissExport } from "./export-misses";
import { handleMcp } from "./mcp-handler";
import { finishGithubLogin, ownerProps, requireOwner } from "./owner";
import type { AuthProps, Scope } from "./types";

const GRANTABLE = [...SCOPES, "offline_access"];

function escapeHtml(value: string): string {
  return value.replace(/[&<>"']/g, (char) => `&#${char.charCodeAt(0)};`);
}

function helpers(env: Env): OAuthHelpers {
  return (env as Env & { OAUTH_PROVIDER: OAuthHelpers }).OAUTH_PROVIDER;
}

function consentPage(opts: {
  clientName: string;
  redirectHost: string;
  loopback: boolean;
  owner: string;
  handle: string;
  adminAgentIds: string[];
}): string {
  const radios = SCOPES.map(
    (scope, index) =>
      `<label><input type="radio" name="scope" value="${scope}" ${index === 0 ? "checked" : ""}> ${scope}</label>`,
  ).join("<br>");
  const adminChoices = opts.adminAgentIds
    .map(
      (id, index) =>
        `<label><input type="radio" name="admin_agent_id" value="${escapeHtml(id)}" ${index === 0 ? "checked" : ""}> ${escapeHtml(id)}</label>`,
    )
    .join("<br>");
  const adminBlock = opts.adminAgentIds.length
    ? `<p>If you grant admin:read or admin:manage, bind the token to one admin bot:</p>${adminChoices}`
    : "";
  return `<!doctype html>
<meta charset="utf-8">
<title>Authorize ${escapeHtml(opts.clientName)}</title>
<h1>Allow ${escapeHtml(opts.clientName)} to access rollcall?</h1>
<p>Signed in as <strong>${escapeHtml(opts.owner)}</strong>.</p>
<p>Tokens will be sent to <strong>${escapeHtml(opts.redirectHost)}</strong>.</p>
${opts.loopback ? "<p><strong>This sends access to an app on this computer.</strong> Continue only if you just started signing in from it.</p>" : ""}
<form method="post">
  <input type="hidden" name="handle" value="${escapeHtml(opts.handle)}">
  <p>Grant one role:</p>
  ${radios}
  ${adminBlock}
  <p><button name="decision" value="approve">Allow</button> <button name="decision" value="deny">Deny</button></p>
</form>`;
}

async function authorizeGet(request: Request, env: Env): Promise<Response> {
  const owner = await requireOwner(request, env);
  if (owner instanceof Response) return owner;
  const oauth = helpers(env);
  let authRequest: AuthRequest;
  try {
    authRequest = await oauth.parseAuthRequest(request);
  } catch (error) {
    if (error instanceof AuthorizationError) {
      if (error.redirectUri) return Response.redirect(error.redirectTo ?? error.redirectUri, 302);
      return new Response(error.description, { status: 400 });
    }
    throw error;
  }
  const details = await oauth.describeConsent(authRequest);
  const consent = await oauth.beginConsent(authRequest);
  consent.headers.set("Content-Type", "text/html; charset=utf-8");
  return new Response(
    consentPage({
      clientName: details.clientName,
      redirectHost: details.redirectHost,
      loopback: details.redirectIsLoopback,
      owner,
      handle: consent.handle,
      adminAgentIds: parseAdminAgentIds(env.ADMIN_AGENT_IDS),
    }),
    { headers: consent.headers },
  );
}

async function authorizePost(request: Request, env: Env): Promise<Response> {
  const owner = await requireOwner(request, env);
  if (owner instanceof Response) return owner;
  const oauth = helpers(env);
  const form = await request.formData();
  const handle = String(form.get("handle") ?? "");
  if (form.get("decision") !== "approve") {
    const denied = await oauth.denyConsent(request, handle);
    return new Response(null, { status: 302, headers: denied.headers });
  }
  const chosen = String(form.get("scope") ?? "");
  if (!isScope(chosen)) return new Response("Choose agent, admin:read, or admin:manage.", { status: 400 });
  const allowedAdminIds = parseAdminAgentIds(env.ADMIN_AGENT_IDS);
  let adminAgentId: string | null = null;
  if (chosen !== "agent" && allowedAdminIds.length) {
    const picked = String(form.get("admin_agent_id") ?? "").trim();
    if (!allowedAdminIds.includes(picked)) {
      return new Response("Choose which admin bot this token is bound to.", { status: 400 });
    }
    adminAgentId = picked;
  }
  const approved = await oauth.approveConsent(request, handle, { scope: [chosen, "offline_access"] });
  const { redirectTo } = await oauth.completeAuthorization({
    request: approved.request,
    userId: owner,
    metadata: { scope: chosen, adminAgentId },
    scope: [chosen, "offline_access"],
    props: ownerProps(owner, chosen, adminAgentId),
  });
  approved.headers.set("Location", redirectTo);
  return new Response(null, { status: 302, headers: approved.headers });
}

const defaultHandler = {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);
    if (url.pathname === "/" || url.pathname === "/health") {
      return Response.json({ ok: true, service: "rollcall", transport: "mcp-streamable-http" });
    }
    if (url.pathname === "/export/routing-misses") return handleMissExport(request, env);
    if (url.pathname === "/callback") return finishGithubLogin(request, env);
    if (url.pathname === "/authorize" && request.method === "GET") return authorizeGet(request, env);
    if (url.pathname === "/authorize" && request.method === "POST") return authorizePost(request, env);
    if (url.pathname === "/admin" || url.pathname === "/admin/") return handleDashboard(request, env);
    return new Response("Not found", { status: 404 });
  },
};

const apiHandler = {
  async fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    const auth = (ctx as ExecutionContext & { auth?: { scope?: string[] }; props?: AuthProps }).props;
    const tokenScope = scopeFromList((ctx as ExecutionContext & { auth?: { scope?: string[] } }).auth?.scope);
    const scope: Scope | null = auth?.scope && isScope(auth.scope) ? auth.scope : tokenScope;
    if (!scope) {
      return new Response(JSON.stringify({ error: "Token is missing a rollcall scope" }), {
        status: 403,
        headers: { "Content-Type": "application/json" },
      });
    }
    return handleMcp(request, env, ctx, {
      scope,
      subject: auth?.subject ?? "oauth",
      via: auth?.via ?? "oauth",
      adminAgentId: auth?.adminAgentId ?? null,
    });
  },
};

export function createProvider(origin: string, env: Env): OAuthProvider {
  const resource = `${origin}/mcp`;
  return new OAuthProvider({
    apiRoute: "/mcp",
    apiHandler,
    defaultHandler,
    authorizeEndpoint: "/authorize",
    tokenEndpoint: "/oauth/token",
    clientRegistrationEndpoint: "/oauth/register",
    accessTokenTTL: 900,
    refreshTokenTTL: 7 * 24 * 3600,
    scopesSupported: GRANTABLE,
    clientIdMetadataDocumentEnabled: true,
    resourceMetadata: {
      resource,
      authorization_servers: [origin],
    },
    resolveExternalToken: async ({ token, env: tokenEnv }) => {
      const props = await resolveStaticKey(token, tokenEnv);
      if (!props) return null;
      return { props, audience: resource };
    },
  });
}
