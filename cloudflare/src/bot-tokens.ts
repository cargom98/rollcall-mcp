/** Per-bot identity tokens. Only hashes are persisted. */
import { RollcallError } from "./errors";

export const TOKEN_PREFIX = "rc_bot_";
export const CLAIM_PREFIX = "rc_claim_";
export const MAX_OPEN_CLAIMS = 3;
export const SAVE_NOTICE =
  "Save bot_token in this bot's own private storage. Never put it in shared folders, chat, or logs. It is shown only once.";
export const CLAIM_SAVE_NOTICE =
  "Save claim_secret in this bot's own private storage. Never put it in shared folders, chat, or logs. It is shown only once. Tell the owner the verification_code so they can match this claim before approving.";

export const IDENTITY_TOOLS = new Set([
  "register_agent",
  "update_agent",
  "heartbeat",
  "report_usage",
  "get_my_record",
  "route_feedback",
]);

export function requireBotTokens(flag: string | undefined): boolean {
  const raw = (flag ?? "true").trim().toLowerCase();
  return raw !== "0" && raw !== "false" && raw !== "no" && raw !== "off";
}

/** Optional token lifetime. 0 (the default) means tokens do not expire. */
export function tokenTtlDays(flag: string | undefined): number {
  const raw = (flag ?? "0").trim();
  if (!raw) return 0;
  const days = Number(raw);
  if (!Number.isInteger(days) || days <= 0) return 0;
  return days;
}

export const LAST_USED_THROTTLE_MS = 60 * 60 * 1000;

function randomUrlSafe(prefix: string): string {
  const bytes = new Uint8Array(32);
  crypto.getRandomValues(bytes);
  let binary = "";
  for (const b of bytes) binary += String.fromCharCode(b);
  const b64 = btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
  return prefix + b64;
}

export function generateToken(): string {
  return randomUrlSafe(TOKEN_PREFIX);
}

export function generateClaimSecret(): string {
  return randomUrlSafe(CLAIM_PREFIX);
}

export async function verificationCode(secret: string): Promise<string> {
  const digest = await crypto.subtle.digest(
    "SHA-256",
    new TextEncoder().encode(`rollcall-claim-verify:${secret}`),
  );
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("").slice(0, 8).toUpperCase();
}

export async function hashToken(token: string, pepper = ""): Promise<string> {
  const material = pepper ? `${pepper}:${token}` : token;
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(material));
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function timingSafeEqual(a: string, b: string): boolean {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

export async function tokensMatch(token: string, storedHash: string, pepper = ""): Promise<boolean> {
  return timingSafeEqual(await hashToken(token, pepper), storedHash);
}

export function parseToken(value: unknown): string {
  if (typeof value !== "string") throw new RollcallError("bot_token: missing or invalid.");
  const token = value.trim();
  if (!token.startsWith(TOKEN_PREFIX) || token.length < TOKEN_PREFIX.length + 32 || token.length > 128) {
    throw new RollcallError("bot_token: missing or invalid.");
  }
  if (/\s/.test(token)) throw new RollcallError("bot_token: missing or invalid.");
  return token;
}

export function parseClaimSecret(value: unknown): string {
  if (typeof value !== "string") throw new RollcallError("claim_secret: missing or invalid.");
  const secret = value.trim();
  if (!secret.startsWith(CLAIM_PREFIX) || secret.length < CLAIM_PREFIX.length + 32 || secret.length > 128) {
    throw new RollcallError("claim_secret: missing or invalid.");
  }
  if (/\s/.test(secret)) throw new RollcallError("claim_secret: missing or invalid.");
  return secret;
}
