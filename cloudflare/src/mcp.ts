/** Role-gated MCP tools. Connector keys never see admin tools. */
import { McpServer } from "@modelcontextprotocol/server";
import { z } from "zod";
import { checkAdminCaller, parseAdminAgentIds, warnIfUnbound } from "./admin-binding";
import { IDENTITY_TOOLS } from "./bot-tokens";
import { ADMIN_TOOLS, roleFor, toolsFor } from "./auth";
import { RollcallError } from "./errors";
import { Store } from "./store";
import type { AuthProps, Role, Scope } from "./types";
import * as v from "./validation";

const optionalString = z.string().optional();
const optionalStringList = z.array(z.string()).optional();
const optionalBool = z.boolean().optional();

function jsonResult(data: unknown) {
  return {
    content: [{ type: "text" as const, text: JSON.stringify(data) }],
    structuredContent: data as Record<string, unknown>,
  };
}

function errorResult(message: string) {
  return {
    content: [{ type: "text" as const, text: message }],
    isError: true,
  };
}

function supplied(fields: Record<string, unknown>): Record<string, unknown> {
  return Object.fromEntries(Object.entries(fields).filter(([, value]) => value !== undefined));
}

async function runTool(
  store: Store,
  role: Role,
  scope: Scope,
  name: string,
  args: Record<string, unknown>,
  allowed: readonly string[],
  auth: AuthProps,
  env: Env,
  fn: (args: Record<string, unknown>) => Promise<unknown>,
) {
  const recorded = allowed.includes(name) ? name : "<unknown>";
  const target = typeof args.agent_id === "string" ? args.agent_id : "";
  const caller = args.caller_agent_id;
  try {
    v.screen(args);
    if (!allowed.includes(name)) {
      await store.audit(role, target, "tool_call", { role: scope, tool: recorded, decision: "denied" });
      return errorResult("Unknown tool for this role.");
    }
    for (const [key, value] of Object.entries(args)) {
      if (value === null) throw new RollcallError(`${key}: null is not allowed; omit the field instead.`);
    }
    if ((ADMIN_TOOLS as readonly string[]).includes(name)) {
      warnIfUnbound(env.ADMIN_AGENT_IDS);
      const bindError = checkAdminCaller({
        callerAgentId: caller,
        boundAgentId: auth.adminAgentId,
        allowedIds: parseAdminAgentIds(env.ADMIN_AGENT_IDS),
      });
      if (bindError) {
        await store.audit(role, typeof caller === "string" ? caller : target, "tool_call", {
          role: scope,
          tool: recorded,
          decision: "denied_admin_agent",
          caller_agent_id: typeof caller === "string" ? caller : null,
          credential_subject: auth.subject,
        });
        return errorResult(bindError);
      }
    }
    if (IDENTITY_TOOLS.has(name)) {
      const aid = typeof args.agent_id === "string" ? args.agent_id : "";
      const creating = name === "register_agent" && aid !== "" && !(await store.agentExists(aid));
      if (!creating) {
        await store.authorizeBotToken(aid, args.bot_token, name, role);
      }
    }
    await store.audit(role, target, "tool_call", {
      role: scope,
      tool: recorded,
      decision: "allowed",
      caller_agent_id: typeof caller === "string" ? caller : null,
      credential_subject: auth.subject,
    });
    const forwarded = { ...args };
    delete forwarded.caller_agent_id;
    return jsonResult(await fn(forwarded));
  } catch (exc) {
    const message =
      exc instanceof RollcallError
        ? exc.message
        : "Internal error while processing the request.";
    try {
      await store.audit(role, target, "tool_call", { role: scope, tool: recorded, decision: "error" });
    } catch {
      // Keep the original error if audit write fails after a tool error.
    }
    return errorResult(message);
  }
}

export function createServer(store: Store, scope: Scope, auth: AuthProps, env: Env): McpServer {
  const role = roleFor(scope);
  const lockActive = scope === "agent";
  const server = new McpServer({
    name: scope === "agent" ? "rollcall" : "rollcall-admin",
    version: "0.6.0",
  });
  const allowed = toolsFor(scope);

  const add = (
    name: string,
    description: string,
    schema: Record<string, z.ZodTypeAny>,
    fn: (args: Record<string, unknown>) => Promise<unknown>,
  ) => {
    if (!allowed.includes(name)) return;
    const inputSchema = (ADMIN_TOOLS as readonly string[]).includes(name)
      ? { ...schema, caller_agent_id: optionalString }
      : schema;
    server.registerTool(
      name,
      { description, inputSchema },
      async (args) =>
        runTool(
          store,
          role,
          scope,
          name,
          (args ?? {}) as Record<string, unknown>,
          allowed,
          auth,
          env,
          fn,
        ),
    );
  };

  add(
    "register_agent",
    "Register a bot as pending owner approval. Re-registering updates supplied fields and keeps status. Use account labels only, never credentials.",
    {
      agent_id: z.string(),
      name: z.string(),
      purpose: z.string(),
      owner: z.string(),
      section: z.string(),
      connectors: optionalStringList,
      accounts: optionalStringList,
      routines: z.array(z.object({ name: z.string(), schedule: z.string() })).optional(),
      data_classes: optionalStringList,
      can_send_external: optionalBool,
      can_spend: optionalBool,
      review_by: optionalString,
      example_requests: optionalStringList,
      keywords: optionalStringList,
      does_not_handle: optionalStringList,
      bot_token: optionalString,
    },
    async (args) => {
      const { agent_id, bot_token: _token, ...fields } = args;
      return store.register(String(agent_id), supplied(fields), role, lockActive);
    },
  );

  add(
    "update_agent",
    "Partially update a registered bot. Supplied lists replace existing lists. Status can only be changed by the owner.",
    {
      agent_id: z.string(),
      name: optionalString,
      purpose: optionalString,
      owner: optionalString,
      section: optionalString,
      connectors: optionalStringList,
      accounts: optionalStringList,
      routines: z.array(z.object({ name: z.string(), schedule: z.string() })).optional(),
      data_classes: optionalStringList,
      can_send_external: optionalBool,
      can_spend: optionalBool,
      review_by: optionalString,
      example_requests: optionalStringList,
      keywords: optionalStringList,
      does_not_handle: optionalStringList,
      bot_token: optionalString,
    },
    async (args) => {
      const { agent_id, bot_token: _token, ...fields } = args;
      return store.update(String(agent_id), supplied(fields), role, lockActive);
    },
  );

  add(
    "heartbeat",
    "Record that a registered bot is still active.",
    { agent_id: z.string(), bot_token: optionalString },
    (args) => store.heartbeat(String(args.agent_id), role),
  );

  add(
    "report_usage",
    "Add connector and tool usage counts. Optionally report outcome (ok or error) and a short error_kind label. Do not include tool arguments, results, or raw error text.",
    {
      agent_id: z.string(),
      connector: z.string(),
      tool: z.string(),
      count: z.number().int().optional(),
      outcome: z.enum(["ok", "error"]).optional(),
      error_kind: optionalString,
      bot_token: optionalString,
    },
    (args) =>
      store.reportUsage(
        String(args.agent_id),
        String(args.connector),
        String(args.tool),
        args.count ?? 1,
        args.outcome,
        args.error_kind,
        role,
      ),
  );

  add(
    "who_handles",
    "Find up to three active bots matching a request, with verdict, confidence, matched terms, reasons, warnings, and next step. Check this before creating a new bot.",
    { request: z.string() },
    (args) => store.whoHandles(String(args.request)),
  );

  add(
    "route_feedback",
    "Report whether a routed request belonged to this bot: mine, not_mine, or partial. Used to improve later routing.",
    { agent_id: z.string(), request: z.string(), outcome: z.enum(["mine", "not_mine", "partial"]), bot_token: optionalString },
    (args) => store.routeFeedback(String(args.agent_id), String(args.request), String(args.outcome), role),
  );

  add(
    "get_my_record",
    "Read the inventory record for the given bot ID, with quality hints for improving routing.",
    { agent_id: z.string(), bot_token: optionalString },
    (args) => store.myRecord(String(args.agent_id)),
  );

  add(
    "claim_agent",
    "Request a bot token for an existing record that has none. Returns claim_id, a one-time claim_secret, and a verification_code.",
    { agent_id: z.string(), note: z.string() },
    (args) => store.claimAgent(String(args.agent_id), String(args.note), role),
  );

  add(
    "collect_token",
    "Collect a bot token once after the owner approved a claim. Requires the claim_secret from claim_agent.",
    { agent_id: z.string(), claim_id: z.number().int(), claim_secret: z.string() },
    (args) => store.collectToken(String(args.agent_id), Number(args.claim_id), args.claim_secret, role),
  );

  add(
    "list_agents",
    "List the full inventory, optionally filtered by status and section. Starts with summary counts for the whole inventory.",
    { status: optionalString, section: optionalString },
    async (args) => ({
      summary: await store.summary(),
      agents: await store.listAgents(
        args.status == null ? null : String(args.status),
        args.section == null ? null : String(args.section),
      ),
    }),
  );

  add(
    "get_agent",
    "Read a bot record, its reported usage, and its 100 most recent audit entries.",
    { agent_id: z.string() },
    (args) => store.detail(String(args.agent_id)),
  );

  add("approve_agent", "Approve a bot and set its status to active.", { agent_id: z.string() }, (args) =>
    store.setStatus(String(args.agent_id), "active"),
  );
  add("reject_agent", "Reject a bot so it is excluded from routing.", { agent_id: z.string() }, (args) =>
    store.setStatus(String(args.agent_id), "rejected"),
  );
  add("retire_agent", "Retire a bot, revoke its token, and reject open or uncollected claims.", { agent_id: z.string() }, (args) =>
    store.setStatus(String(args.agent_id), "retired"),
  );

  add(
    "find_overlaps",
    "Find active or pending bots with overlapping purposes and access. Score = 0.7 * purpose cosine + 0.3 * access Jaccard.",
    { threshold: z.number().optional() },
    (args) => store.findOverlaps(args.threshold ?? 0.5),
  );
  add(
    "check_new_agent",
    "Read-only check before creating a bot. Returns ranked existing matches, overlap scores, and a create, extend, or merge recommendation.",
    {
      name: z.string(),
      description: z.string(),
      handles: optionalStringList,
      does_not_handle: optionalStringList,
      merge_threshold: z.number().optional(),
      extend_threshold: z.number().optional(),
      match_threshold: z.number().optional(),
    },
    (args) => store.checkNewAgent(args),
  );
  add(
    "access_vs_use",
    "Flag declared connectors without recent reported usage and recent usage of undeclared connectors.",
    { days: z.number().int().optional() },
    (args) => store.accessVsUse(args.days ?? 30),
  );
  add(
    "stale_agents",
    "Find non-retired bots with an old heartbeat or a past review date.",
    { days: z.number().int().optional() },
    (args) => store.staleAgents(args.days ?? 14),
  );
  add(
    "blast_radius",
    "Score active and pending bots from 0 to 100 using documented data, sending, spending, and connector weights.",
    {},
    () => store.blastRadius(),
  );
  add(
    "export_inventory",
    "Export the full inventory as Markdown or JSON, with summary counts first.",
    { format: z.enum(["md", "json"]).optional() },
    (args) => store.exportInventory(args.format ?? "json"),
  );
  add(
    "routing_misses",
    "List not_mine routing feedback grouped by bot, with a hint to fix each bot's purpose or examples.",
    { days: z.number().int().optional() },
    (args) => store.routingMisses(args.days ?? 30),
  );
  add(
    "connector_health",
    "Show ok and error counts per connector from usage reported with an outcome, and which bots are affected.",
    { days: z.number().int().optional() },
    (args) => store.connectorHealth(args.days ?? 7),
  );
  add(
    "digest",
    "Return a compact weekly health digest: newly stale bots, connector errors, routing misses, pending work, and active bots without a token.",
    { since: z.number().int().optional() },
    (args) => store.digest(args.since ?? 7),
  );

  add(
    "list_pending_changes",
    "List queued profile changes for approved bots. Defaults to changes still waiting for owner review.",
    { status: optionalString },
    async (args) => ({
      changes: await store.listPendingChanges(args.status == null ? "pending" : String(args.status)),
    }),
  );
  add(
    "approve_pending_change",
    "Apply a queued profile change to an approved bot.",
    { change_id: z.number().int() },
    (args) => store.resolvePendingChange(Number(args.change_id), "approved"),
  );
  add(
    "reject_pending_change",
    "Reject a queued profile change and leave the approved bot record unchanged.",
    { change_id: z.number().int() },
    (args) => store.resolvePendingChange(Number(args.change_id), "rejected"),
  );

  add(
    "list_claims",
    "List bot-token claims. Defaults to claims still waiting for owner review.",
    { status: optionalString },
    async (args) => ({
      claims: await store.listClaims(args.status == null ? "pending" : String(args.status)),
    }),
  );
  add(
    "token_hygiene",
    "List bot tokens by last use, flag tokens unused for N days, and list active agents that still have no token. Use the missing-token list as a readiness check before REQUIRE_BOT_TOKENS=true.",
    { days: z.number().int().optional() },
    (args) => store.tokenHygiene(args.days ?? 30),
  );
  add(
    "approve_claim",
    "Approve a bot-token claim so the bot can collect its token once.",
    { claim_id: z.number().int() },
    (args) => store.resolveClaim(Number(args.claim_id), "approved"),
  );
  add(
    "reject_claim",
    "Reject a bot-token claim and leave the record without a token.",
    { claim_id: z.number().int() },
    (args) => store.resolveClaim(Number(args.claim_id), "rejected"),
  );
  add(
    "reissue_bot_token",
    "Revoke the current bot token and create a collectable replacement.",
    { agent_id: z.string() },
    (args) => store.reissueBotToken(String(args.agent_id)),
  );
  add(
    "revoke_bot_token",
    "Revoke the current bot token without issuing a replacement.",
    { agent_id: z.string() },
    (args) => store.revokeBotToken(String(args.agent_id)),
  );

  return server;
}
