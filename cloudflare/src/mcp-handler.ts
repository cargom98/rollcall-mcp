import { createMcpHandler } from "agents/mcp/server";
import { createServer } from "./mcp";
import { Store } from "./store";
import type { AuthProps } from "./types";

export async function handleMcp(
  request: Request,
  env: Env,
  ctx: ExecutionContext,
  auth: AuthProps,
): Promise<Response> {
  const store = new Store({
    db: env.DB,
    ai: env.AI,
    staleDays: env.ROLLCALL_STALE_DAYS,
    requireBotTokens: env.REQUIRE_BOT_TOKENS,
    botTokenPepper: env.BOT_TOKEN_PEPPER,
    vectorize: "VECTORIZE" in env ? (env as Env & { VECTORIZE?: VectorizeIndex }).VECTORIZE ?? null : null,
    vectorizeEnabled: (env as Env & { ROLLCALL_VECTORIZE?: string }).ROLLCALL_VECTORIZE,
  });
  const handler = createMcpHandler(() => createServer(store, auth.scope, auth, env), {
    authContext: { props: auth },
  });
  return handler(request, env, ctx);
}
