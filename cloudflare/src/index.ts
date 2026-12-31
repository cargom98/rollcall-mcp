/** Remote MCP Worker for rollcall. Streamable HTTP at /mcp, OAuth 2.1 for clients. */
import { createProvider } from "./oauth";
import { enforceRateLimit } from "./ratelimit";
import { Store } from "./store";

export function digestCronEnabled(flag: string | undefined): boolean {
  return (flag ?? "false").toLowerCase() === "true";
}

export async function runDigestCron(env: Env): Promise<string | null> {
  if (!digestCronEnabled(env.ENABLE_DIGEST_CRON)) return null;
  const store = new Store({
    db: env.DB,
    ai: env.AI,
    staleDays: env.ROLLCALL_STALE_DAYS,
    requireBotTokens: env.REQUIRE_BOT_TOKENS,
    botTokenPepper: env.BOT_TOKEN_PEPPER,
  });
  const digest = await store.digest(7);
  const summary = String(digest.summary ?? "");
  console.log(summary);
  return summary;
}

export default {
  async fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    const limited = await enforceRateLimit(request, env);
    if (limited) return limited;
    const origin = new URL(request.url).origin;
    return createProvider(origin, env).fetch(request, env, ctx);
  },
  async scheduled(_controller: ScheduledController, env: Env, _ctx: ExecutionContext): Promise<void> {
    await runDigestCron(env);
  },
} satisfies ExportedHandler<Env>;
