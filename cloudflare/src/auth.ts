/** Two shared keys: connector (agent tools) and admin (every tool). */
import type { Role } from "./types";

export const AGENT_TOOLS = [
  "register_agent",
  "update_agent",
  "heartbeat",
  "report_usage",
  "who_handles",
  "get_my_record",
  "route_feedback",
] as const;

export const ADMIN_TOOLS = [
  "list_agents",
  "get_agent",
  "approve_agent",
  "reject_agent",
  "retire_agent",
  "find_overlaps",
  "access_vs_use",
  "stale_agents",
  "blast_radius",
  "export_inventory",
  "routing_misses",
  "connector_health",
] as const;

export function toolsFor(role: Role): readonly string[] {
  return role === "admin" ? [...AGENT_TOOLS, ...ADMIN_TOOLS] : AGENT_TOOLS;
}

async function sha256(value: string): Promise<Uint8Array> {
  return new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(value)));
}

function timingSafeEqual(a: Uint8Array, b: Uint8Array): boolean {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a[i] ^ b[i];
  return diff === 0;
}

export function bearerToken(request: Request): string | null {
  const header = request.headers.get("Authorization") ?? "";
  const match = /^Bearer\s+(\S+)\s*$/i.exec(header);
  return match ? match[1] : null;
}

export async function authenticate(
  token: string | null,
  connectorKey: string | undefined,
  adminKey: string | undefined,
): Promise<Role | null> {
  if (!token || !connectorKey || !adminKey) return null;
  const [got, connector, admin] = await Promise.all([sha256(token), sha256(connectorKey), sha256(adminKey)]);
  const isAdmin = timingSafeEqual(got, admin);
  const isConnector = timingSafeEqual(got, connector);
  if (isAdmin) return "admin";
  if (isConnector) return "connector";
  return null;
}
