/** Optional binding of admin tools to declared admin bot ids. */
import { RollcallError } from "./errors";
import { agentId } from "./validation";

let warned = false;

export function parseAdminAgentIds(raw: string | undefined): string[] {
  const ids: string[] = [];
  const seen = new Set<string>();
  for (const part of (raw ?? "").split(",")) {
    const value = part.trim();
    if (!value) continue;
    const parsed = agentId(value);
    if (!seen.has(parsed)) {
      ids.push(parsed);
      seen.add(parsed);
    }
  }
  return ids;
}

export function warnIfUnbound(raw: string | undefined): void {
  if (warned || parseAdminAgentIds(raw).length) return;
  warned = true;
  console.warn("ADMIN_AGENT_IDS is unset; admin tools are not bound to an admin bot id.");
}

export function checkAdminCaller(opts: {
  callerAgentId: unknown;
  boundAgentId: string | null | undefined;
  allowedIds: string[];
}): string | null {
  if (!opts.allowedIds.length) return null;
  if (!opts.boundAgentId) return "This admin credential is not bound to an admin bot id.";
  if (!opts.allowedIds.includes(opts.boundAgentId)) {
    return "This admin credential is bound to an id that is not in ADMIN_AGENT_IDS.";
  }
  if (opts.callerAgentId == null || opts.callerAgentId === "") {
    return "caller_agent_id is required for admin tools when ADMIN_AGENT_IDS is set.";
  }
  let declared: string;
  try {
    declared = agentId(opts.callerAgentId);
  } catch (exc) {
    if (exc instanceof RollcallError) return "caller_agent_id is not an allowed admin bot.";
    throw exc;
  }
  if (!opts.allowedIds.includes(declared)) return "caller_agent_id is not an allowed admin bot.";
  if (declared !== opts.boundAgentId) return "caller_agent_id does not match the credential binding.";
  return null;
}
