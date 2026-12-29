/** Remote MCP Worker for rollcall. Streamable HTTP at /mcp, OAuth 2.1 for clients. */
import { createProvider } from "./oauth";
import { enforceRateLimit } from "./ratelimit";

export default {
  async fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    const limited = await enforceRateLimit(request, env);
    if (limited) return limited;
    const origin = new URL(request.url).origin;
    return createProvider(origin, env).fetch(request, env, ctx);
  },
} satisfies ExportedHandler<Env>;
