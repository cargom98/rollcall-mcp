/** Admin-only read export of confirmed routing misses for eval import. */
import type { OAuthHelpers } from "@cloudflare/workers-oauth-provider";
import { checkAdminCaller, parseAdminAgentIds } from "./admin-binding";
import { bearerToken, isScope, resolveStaticKey, scopeFromList } from "./auth";
import { RollcallError } from "./errors";
import { Store } from "./store";
import type { AuthProps, Scope } from "./types";

function json(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8" },
  });
}

async function resolveAdmin(request: Request, env: Env): Promise<AuthProps | Response> {
  const token = bearerToken(request);
  if (!token) return json({ error: "Admin credential required." }, 401);
  const staticProps = await resolveStaticKey(token, env);
  if (staticProps) return staticProps;
  const oauth = (env as Env & { OAUTH_PROVIDER?: OAuthHelpers }).OAUTH_PROVIDER;
  if (!oauth) return json({ error: "Admin credential required." }, 401);
  const summary = await oauth.unwrapToken<AuthProps>(token);
  if (!summary) return json({ error: "Admin credential required." }, 401);
  if (summary.expiresAt && summary.expiresAt * 1000 <= Date.now()) {
    return json({ error: "Admin credential required." }, 401);
  }
  const props = summary.grant.props;
  const scope: Scope | null =
    props?.scope && isScope(props.scope) ? props.scope : scopeFromList(summary.grant.scope);
  if (!scope) return json({ error: "Token is missing a rollcall scope" }, 403);
  return {
    scope,
    subject: props?.subject ?? "oauth",
    via: props?.via ?? "oauth",
    adminAgentId: props?.adminAgentId ?? null,
  };
}

export async function handleMissExport(request: Request, env: Env): Promise<Response> {
  if (request.method !== "GET") return json({ error: "Use GET." }, 405);
  const auth = await resolveAdmin(request, env);
  if (auth instanceof Response) return auth;
  if (auth.scope !== "admin:read" && auth.scope !== "admin:manage") {
    return json({ error: "Admin scope required." }, 403);
  }
  const allowed = parseAdminAgentIds(env.ADMIN_AGENT_IDS);
  if (allowed.length) {
    const bindError = checkAdminCaller({
      callerAgentId: auth.adminAgentId,
      boundAgentId: auth.adminAgentId,
      allowedIds: allowed,
    });
    if (bindError) return json({ error: bindError }, 403);
  }
  const url = new URL(request.url);
  const days = url.searchParams.get("days") ?? 3650;
  const store = new Store({
    db: env.DB,
    ai: env.AI,
    staleDays: env.ROLLCALL_STALE_DAYS,
    requireBotTokens: env.REQUIRE_BOT_TOKENS,
    botTokenPepper: env.BOT_TOKEN_PEPPER,
  });
  try {
    return json(await store.confirmedRoutingMisses(days));
  } catch (exc) {
    const message = exc instanceof RollcallError ? exc.message : "Unable to export routing misses.";
    return json({ error: message }, 400);
  }
}
