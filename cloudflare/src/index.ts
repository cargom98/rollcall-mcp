/** Remote MCP Worker for rollcall. Streamable HTTP at /mcp. */
import { createMcpHandler } from "agents/mcp/server";
import { authenticate, bearerToken } from "./auth";
import { createServer } from "./mcp";
import { Store } from "./store";
import type { Role } from "./types";

function unauthorized(): Response {
  return new Response(JSON.stringify({ error: "Unauthorized" }), {
    status: 401,
    headers: {
      "Content-Type": "application/json",
      "WWW-Authenticate": 'Bearer realm="rollcall"',
    },
  });
}

export default {
  async fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    const url = new URL(request.url);
    if (url.pathname === "/" || url.pathname === "/health") {
      return Response.json({ ok: true, service: "rollcall", transport: "mcp-streamable-http" });
    }
    if (url.pathname !== "/mcp") {
      return new Response("Not found", { status: 404 });
    }
    const role = await authenticate(bearerToken(request), env.CONNECTOR_KEY, env.ADMIN_KEY);
    if (!role) return unauthorized();

    const store = new Store({
      db: env.DB,
      ai: env.AI,
      staleDays: env.ROLLCALL_STALE_DAYS,
    });
    const handler = createMcpHandler(() => createServer(store, role as Role), {
      authContext: { props: { role } },
    });
    return handler(request, env, ctx);
  },
} satisfies ExportedHandler<Env>;
