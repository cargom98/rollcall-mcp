/** Scopes, static-key mapping, and constant-time secret checks. */
import type { AuthProps, Role, Scope } from "./types";

export const SCOPES: Scope[] = ["agent", "admin:read", "admin:manage"];

export const AGENT_TOOLS = [
  "register_agent",
  "update_agent",
  "heartbeat",
  "report_usage",
  "who_handles",
  "get_my_record",
  "route_feedback",
  "claim_agent",
  "collect_token",
] as const;

export const ADMIN_READ_TOOLS = [
  "list_agents",
  "get_agent",
  "find_overlaps",
  "access_vs_use",
  "stale_agents",
  "blast_radius",
  "export_inventory",
  "routing_misses",
  "connector_health",
  "list_pending_changes",
  "list_claims",
  "check_new_agent",
  "digest",
  "token_hygiene",
] as const;

export const ADMIN_MANAGE_TOOLS = [
  "approve_agent",
  "reject_agent",
  "retire_agent",
  "approve_pending_change",
  "reject_pending_change",
  "approve_claim",
  "reject_claim",
  "reissue_bot_token",
  "revoke_bot_token",
] as const;

export const ADMIN_TOOLS = [...ADMIN_READ_TOOLS, ...ADMIN_MANAGE_TOOLS] as const;

export function toolsFor(scope: Scope): readonly string[] {
  if (scope === "admin:manage") return [...AGENT_TOOLS, ...ADMIN_READ_TOOLS, ...ADMIN_MANAGE_TOOLS];
  if (scope === "admin:read") return [...ADMIN_READ_TOOLS];
  return AGENT_TOOLS;
}

export function roleFor(scope: Scope): Role {
  return scope === "agent" ? "connector" : "admin";
}

export function isScope(value: string): value is Scope {
  return (SCOPES as string[]).includes(value);
}

/** Highest rollcall scope present on an OAuth token. */
export function scopeFromList(scopes: string[] | undefined): Scope | null {
  if (!scopes?.length) return null;
  if (scopes.includes("admin:manage")) return "admin:manage";
  if (scopes.includes("admin:read")) return "admin:read";
  if (scopes.includes("agent")) return "agent";
  return null;
}

export function staticKeysAllowed(flag: string | undefined): boolean {
  return (flag ?? "true").toLowerCase() !== "false";
}

async function sha256(value: string): Promise<Uint8Array> {
  return new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(value)));
}

export async function sha256Hex(value: string): Promise<string> {
  const digest = await sha256(value);
  return [...digest].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function timingSafeEqual(a: Uint8Array, b: Uint8Array): boolean {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a[i] ^ b[i];
  return diff === 0;
}

async function matches(token: string, secret: string | undefined): Promise<boolean> {
  if (!secret) return false;
  const [got, expected] = await Promise.all([sha256(token), sha256(secret)]);
  return timingSafeEqual(got, expected);
}

export function bearerToken(request: Request): string | null {
  const header = request.headers.get("Authorization") ?? "";
  const match = /^Bearer\s+(\S+)\s*$/i.exec(header);
  return match ? match[1] : null;
}

export type StaticKeyEnv = {
  ALLOW_STATIC_KEYS?: string;
  STATIC_ADMIN_SCOPE?: string;
  CONNECTOR_KEY?: string;
  ADMIN_KEY?: string;
  ADMIN_READ_KEY?: string;
  ADMIN_KEY_AGENT_ID?: string;
  ADMIN_READ_KEY_AGENT_ID?: string;
};

/**
 * Map a static Bearer key to a scope when ALLOW_STATIC_KEYS is not "false".
 * ADMIN_KEY is admin:manage unless STATIC_ADMIN_SCOPE=read.
 * ADMIN_READ_KEY, when set, is always admin:read.
 */
export async function resolveStaticKey(token: string | null, env: StaticKeyEnv): Promise<AuthProps | null> {
  if (!token || !staticKeysAllowed(env.ALLOW_STATIC_KEYS)) return null;
  const adminScope: Scope = env.STATIC_ADMIN_SCOPE === "read" ? "admin:read" : "admin:manage";
  const [isAdmin, isRead, isConnector] = await Promise.all([
    matches(token, env.ADMIN_KEY),
    matches(token, env.ADMIN_READ_KEY),
    matches(token, env.CONNECTOR_KEY),
  ]);
  if (isAdmin) {
    return {
      scope: adminScope,
      subject: "static:admin",
      via: "static",
      adminAgentId: env.ADMIN_KEY_AGENT_ID?.trim() || null,
    };
  }
  if (isRead) {
    return {
      scope: "admin:read",
      subject: "static:admin-read",
      via: "static",
      adminAgentId: env.ADMIN_READ_KEY_AGENT_ID?.trim() || null,
    };
  }
  if (isConnector) return { scope: "agent", subject: "static:connector", via: "static" };
  return null;
}
