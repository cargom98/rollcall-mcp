/** Input validation and secret screening. Errors never include submitted values. */
import { RollcallError } from "./errors";
import type { DataClass } from "./types";

export const TEXT_LIMITS: Record<string, number> = {
  agent_id: 128,
  name: 120,
  purpose: 500,
  description: 500,
  owner: 120,
  section: 60,
  connectors: 100,
  accounts: 120,
  connector: 100,
  tool: 100,
  schedule: 120,
  request: 1000,
  review_by: 10,
  status: 16,
  format: 4,
  example_requests: 300,
  keywords: 60,
  does_not_handle: 300,
  handles: 300,
  error_kind: 120,
  outcome: 16,
  bot_token: 128,
  claim_secret: 128,
  note: 500,
  caller_agent_id: 128,
  change_id: 128,
  admin_agent_id: 128,
};

export const MAX_ITEMS = 50;
export const MAX_DATA_CLASSES = 7;
export const MAX_COUNT = 1_000_000;
export const MAX_DAYS = 3650;
export const MAX_INPUT_CHARS = 32_000;

export const LIST_FIELDS = [
  "connectors",
  "accounts",
  "routines",
  "data_classes",
  "example_requests",
  "keywords",
  "does_not_handle",
] as const;

export const ROUTING_LIMITS: Record<string, number> = {
  example_requests: 10,
  keywords: 30,
  does_not_handle: 10,
  handles: 10,
};

export const PROFILE_FIELDS = [
  "name",
  "purpose",
  "owner",
  "section",
  "connectors",
  "accounts",
  "routines",
  "data_classes",
  "can_send_external",
  "can_spend",
  "review_by",
  "example_requests",
  "keywords",
  "does_not_handle",
] as const;

export const REQUIRED_FIELDS = ["name", "purpose", "owner", "section"] as const;
export const STATUSES = ["pending", "active", "rejected", "retired"] as const;
export const DATA_CLASSES = [
  "public",
  "personal",
  "family",
  "financial",
  "health",
  "business_confidential",
  "credentials_access",
] as const;

const UUID_RE =
  /(?:[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})/;

export const PREFIXES = [
  /(?<![A-Za-z0-9])(?:sk|rk|pk|whsec)[-_](?:live[-_]|test[-_]|proj[-_]|ant[-_])?[A-Za-z0-9_-]+/i,
  /(?<![A-Za-z0-9])gh[pousr]_[A-Za-z0-9_]*/i,
  /(?<![A-Za-z0-9])github_pat_[A-Za-z0-9_]*/i,
  /(?<![A-Za-z0-9])xox[a-z]*-[A-Za-z0-9-]*/i,
  /(?<![A-Za-z0-9])xox[abposr][A-Za-z0-9_-]*/i,
  /(?<![A-Za-z0-9])(?:AKIA|ASIA|ABIA|ACCA)[A-Z0-9]{8,}/,
  /(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{20,}/,
  /(?<![A-Za-z0-9])(?:hf_|glpat-|npm_|xai-|gsk_)[A-Za-z0-9_-]{8,}/,
  /-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----/i,
  /(?<![A-Za-z0-9])eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}/,
  /(?<![A-Za-z0-9])(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}/i,
  /[A-Za-z][A-Za-z0-9+.-]*:\/\/[^\s/@:]+:[^\s/@]+@/,
  /(?:password|passwd|passphrase|pwd|secret|token|api[ _-]?key|private[ _-]?key|client[ _-]?secret|access[ _-]?key|credential|authorization)[A-Za-z0-9_]*["']?\s*[:=]\s*\S*/i,
  /(?<![A-Za-z0-9])(?:password|passwd|passphrase)\s+is\s+\S+/i,
];

const SECRET_WORDS = new Set([
  "password", "passwords", "passwd", "passphrase", "pwd", "secret", "secrets",
  "token", "tokens", "apikey", "apikeys", "credential", "credentials",
  "authorization", "auth", "bearer", "cookie", "cookies", "privatekey",
  "otp", "pin", "ssn", "sessionid",
]);
const SECRET_COMPACT = [
  "password", "passwd", "passphrase", "apikey", "privatekey", "secretkey",
  "accesskey", "clientsecret", "accesstoken", "refreshtoken", "authtoken",
  "connectionstring", "sessionid",
];
const KNOWN_FIELDS = new Set([
  ...Object.keys(TEXT_LIMITS),
  ...PROFILE_FIELDS,
  "agent_id",
  "count",
  "days",
  "since",
  "threshold",
  "merge_threshold",
  "extend_threshold",
  "match_threshold",
  "status",
  "format",
  "outcome",
  "error_kind",
  "change_id",
  "caller_agent_id",
  "admin_agent_id",
  "bot_token",
  "claim_secret",
  "note",
  "claim_id",
]);
const ID_FIELDS = new Set(["agent_id", "caller_agent_id", "change_id", "claim_id", "admin_agent_id"]);
const AGENT_ID_RE = /^[A-Za-z0-9][A-Za-z0-9_.:-]*$/;
const UUID_FULL_RE = /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/;

export function isSecretField(name: string): boolean {
  if (KNOWN_FIELDS.has(name)) return false;
  const spaced = name.replace(/([a-z0-9])([A-Z])/g, "$1_$2");
  const words = spaced.toLowerCase().split(/[^a-z0-9]+/).filter(Boolean);
  const compact = words.join("");
  if (words.some((w) => SECRET_WORDS.has(w))) return true;
  if (SECRET_COMPACT.some((w) => compact.includes(w))) return true;
  if (compact.includes("secret") || compact.includes("token") || compact.includes("credential")) {
    return true;
  }
  return Boolean(words.length && (words[words.length - 1] === "key" || words[words.length - 1] === "keys"));
}

function entropy(value: string): number {
  if (!value) return 0;
  const counts = new Map<string, number>();
  for (const c of value) counts.set(c, (counts.get(c) ?? 0) + 1);
  const n = value.length;
  let total = 0;
  for (const count of counts.values()) {
    const p = count / n;
    total -= p * Math.log2(p);
  }
  return total;
}

function randomChunk(chunk: string): boolean {
  const n = chunk.length;
  if (n < 20) return false;
  const hasDigit = [...chunk].some((c) => c >= "0" && c <= "9");
  const hasAlpha = [...chunk].some((c) => /[A-Za-z]/.test(c));
  const upper = [...chunk].filter((c) => c >= "A" && c <= "Z").length;
  const lower = [...chunk].filter((c) => c >= "a" && c <= "z").length;
  const h = entropy(chunk);
  if (/^[0-9a-fA-F]+$/.test(chunk) && n >= 32 && h >= 3.0) return true;
  if (hasDigit && hasAlpha) return h >= 3.0;
  if (n >= 24 && upper >= 3 && lower >= 3) {
    let transitions = 0;
    for (let i = 0; i < chunk.length - 1; i++) {
      const aLower = chunk[i] >= "a" && chunk[i] <= "z";
      const bLower = chunk[i + 1] >= "a" && chunk[i + 1] <= "z";
      if (aLower !== bLower) transitions += 1;
    }
    return transitions >= 6 && h >= 3.5;
  }
  if (n >= 20 && /^\d+$/.test(chunk)) return true;
  return false;
}

export function isIdField(name: string): boolean {
  return ID_FIELDS.has(name) || (KNOWN_FIELDS.has(name) && name.endsWith("_id"));
}

export function validateIdValue(value: string, field: string): void {
  const textValue = value.trim();
  if (field === "change_id" || field === "claim_id") {
    if (!/^[1-9][0-9]{0,9}$/.test(textValue) || Number(textValue) > 1_000_000_000) {
      throw new RollcallError(`${field}: must be a positive integer id.`);
    }
    return;
  }
  const limit = TEXT_LIMITS[field] ?? 128;
  if (!textValue) throw new RollcallError(`${field}: must not be empty.`);
  if (textValue.length > limit) {
    throw new RollcallError(`${field}: maximum length is ${limit} characters.`);
  }
  if (UUID_FULL_RE.test(textValue) || AGENT_ID_RE.test(textValue)) return;
  throw new RollcallError(
    `${field}: use letters, digits, dots, underscores, colons, or hyphens, starting with a letter or digit.`,
  );
}

export function looksLikeSecret(value: string, allowUuid = false): boolean {
  const text = value.normalize("NFKC");
  if (allowUuid && new RegExp(`^${UUID_RE.source}$`).test(text)) return false;
  if (PREFIXES.some((p) => p.test(text))) return true;
  for (const raw of text.match(/[A-Za-z0-9_+/=.-]+/g) ?? []) {
    const candidate = raw.replace(/^\.+|\.+$/g, "");
    if (!candidate) continue;
    const chunks = candidate.split(/[^A-Za-z0-9]+/);
    if (chunks.some((c) => randomChunk(c))) return true;
    if (UUID_RE.test(candidate)) return true;
    const parts = chunks.filter(Boolean);
    if (parts.length > 1 && candidate.length >= 24) {
      const compact = parts.join("");
      const mixed = parts.filter((p) => /\d/.test(p) && /[A-Za-z]/.test(p));
      const mixedChars = mixed.reduce((n, p) => n + p.length, 0);
      if (
        /\d/.test(compact) &&
        /[A-Za-z]/.test(compact) &&
        entropy(compact) >= 3.5 &&
        mixedChars >= Math.max(12, compact.length * 0.4)
      ) {
        return true;
      }
    }
    if (candidate.includes("/") || candidate.includes("+") || candidate.includes("=")) {
      if (candidate.length >= 32) {
        const compact = candidate.replace(/[^A-Za-z0-9]/g, "");
        if (/\d/.test(compact) && /[A-Za-z]/.test(compact) && entropy(compact) >= 3.8) {
          return true;
        }
      }
    }
  }
  return false;
}

function category(c: string): string {
  // Approximate Unicode categories used by the Python validator.
  if (/\p{Cc}/u.test(c)) return "Cc";
  if (/\p{Cf}/u.test(c)) return "Cf";
  if (/\p{Cs}/u.test(c)) return "Cs";
  return "";
}

export function screen(value: unknown, field = "input"): void {
  const budget = { nodes: 0, chars: 0 };

  const walk = (v: unknown, label: string, depth: number): void => {
    budget.nodes += 1;
    if (depth > 8 || budget.nodes > 2000) {
      throw new RollcallError("Input is too large or too deeply nested.");
    }
    if (typeof v === "string") {
      budget.chars += v.length;
      if (budget.chars > MAX_INPUT_CHARS) {
        throw new RollcallError("Input exceeds the maximum total length.");
      }
      if ([...v].some((c) => ["Cc", "Cf", "Cs"].includes(category(c)))) {
        const cleaned = [...v].filter((c) => !["Cf", "Cs"].includes(category(c))).join("");
        const spaced = [...cleaned].map((c) => (category(c) === "Cc" ? " " : c)).join("");
        if (isIdField(label)) {
          validateIdValue(cleaned, label);
        } else if (
          label !== "bot_token" &&
          label !== "claim_secret" &&
          (looksLikeSecret(cleaned, label === "agent_id") ||
            looksLikeSecret(spaced, label === "agent_id"))
        ) {
          throw new RollcallError(`${label}: possible secret rejected. Store labels only.`);
        }
        throw new RollcallError(`${label}: control characters and line breaks are not allowed.`);
      }
      if (isIdField(label)) {
        validateIdValue(v, label);
      } else if (label !== "bot_token" && label !== "claim_secret" && looksLikeSecret(v, label === "agent_id")) {
        throw new RollcallError(`${label}: possible secret rejected. Store labels only.`);
      }
    } else if (v && typeof v === "object" && !Array.isArray(v)) {
      for (const [k, item] of Object.entries(v as Record<string, unknown>)) {
        budget.chars += k.length;
        if (k.length > 128 || budget.chars > MAX_INPUT_CHARS) {
          throw new RollcallError("Input exceeds the maximum total length.");
        }
        if (isSecretField(k)) {
          throw new RollcallError("Fields that refer to secrets or credentials are not accepted.");
        }
        if (!KNOWN_FIELDS.has(k)) {
          if (looksLikeSecret(k)) {
            throw new RollcallError("Possible secret rejected. Store labels only.");
          }
          walk(item, "unknown field", depth + 1);
          throw new RollcallError("Unknown field rejected.");
        }
        walk(item, k, depth + 1);
      }
    } else if (Array.isArray(v)) {
      if (v.length > 100) throw new RollcallError(`${label}: too many items.`);
      for (const item of v) walk(item, label, depth + 1);
    } else if (typeof v === "number") {
      if (!Number.isFinite(v)) throw new RollcallError(`${label}: number must be finite.`);
      if (Number.isInteger(v) && Math.abs(v) > 1_000_000_000) {
        throw new RollcallError(`${label}: number is outside the allowed range.`);
      }
    } else if (v !== null && v !== undefined && typeof v !== "boolean") {
      throw new RollcallError(`${label}: unsupported value type.`);
    }
  };

  walk(value, field, 0);
}

export function checkKeys(data: unknown, allowed: Iterable<string>): asserts data is Record<string, unknown> {
  if (!data || typeof data !== "object" || Array.isArray(data)) {
    throw new RollcallError("Expected an object.");
  }
  screen(data);
  const allow = new Set(allowed);
  if (Object.keys(data).some((k) => !allow.has(k))) {
    throw new RollcallError("Unknown field rejected.");
  }
}

export function text(value: unknown, field: string): string {
  const limit = TEXT_LIMITS[field];
  if (typeof value !== "string") throw new RollcallError(`${field}: must be a string.`);
  screen(value, field);
  const trimmed = value.trim();
  if (!trimmed) throw new RollcallError(`${field}: must not be empty.`);
  if (trimmed.length > limit) {
    throw new RollcallError(`${field}: maximum length is ${limit} characters.`);
  }
  return trimmed;
}

export function agentId(value: unknown): string {
  const result = text(value, "agent_id");
  if (!/^[A-Za-z0-9][A-Za-z0-9_.:-]*$/.test(result)) {
    throw new RollcallError(
      "agent_id: use letters, digits, dots, underscores, colons, or hyphens, starting with a letter or digit.",
    );
  }
  return result;
}

export function integer(value: unknown, field: string, minimum: number, maximum: number): number {
  if (typeof value !== "number" || !Number.isInteger(value) || value < minimum || value > maximum) {
    throw new RollcallError(`${field}: must be an integer from ${minimum} to ${maximum}.`);
  }
  return value;
}

export function choice(value: unknown, field: string, options: readonly string[]): string {
  const result = text(value, field);
  if (!options.includes(result)) {
    throw new RollcallError(`${field}: must be one of ${options.join(", ")}.`);
  }
  return result;
}

const ABBREVIATIONS = /\b(?:e\.g|i\.e|etc|mr|mrs|ms|dr|vs|inc|u\.s)\./gi;

export function sentenceCount(value: string): number {
  const cleaned = value.replace(ABBREVIATIONS, (m) => m.replace(".", ""));
  const parts = cleaned.split(/[.!?]+(?:["')\]]+)?(?:\s+|$)/);
  return parts.filter((p) => p.trim()).length;
}

function unique<T>(items: T[]): T[] {
  const result: T[] = [];
  for (const item of items) {
    if (!result.some((existing) => JSON.stringify(existing) === JSON.stringify(item))) {
      result.push(item);
    }
  }
  return result;
}

export function profileFields(data: Record<string, unknown>): Record<string, unknown> {
  checkKeys(data, PROFILE_FIELDS);
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(data)) {
    if (key === "name" || key === "owner" || key === "section") {
      out[key] = text(value, key);
    } else if (key === "purpose") {
      const purpose = text(value, key);
      if (sentenceCount(purpose) > 2) {
        throw new RollcallError("purpose: must be one or two sentences.");
      }
      out[key] = purpose;
    } else if ((LIST_FIELDS as readonly string[]).includes(key)) {
      if (!Array.isArray(value)) throw new RollcallError(`${key}: must be a list.`);
      const limit = ROUTING_LIMITS[key] ?? (key === "data_classes" ? MAX_DATA_CLASSES : MAX_ITEMS);
      if (value.length > limit) throw new RollcallError(`${key}: maximum is ${limit} items.`);
      const items: unknown[] = [];
      for (const item of value) {
        if (key === "routines") {
          checkKeys(item, ["name", "schedule"]);
          if (!("name" in item) || !("schedule" in item)) {
            throw new RollcallError("routines: each item needs name and schedule.");
          }
          items.push({ name: text(item.name, "name"), schedule: text(item.schedule, "schedule") });
        } else if (key === "data_classes") {
          if (typeof item !== "string" || !(DATA_CLASSES as readonly string[]).includes(item)) {
            throw new RollcallError(`data_classes: allowed values are ${DATA_CLASSES.join(", ")}.`);
          }
          items.push(item as DataClass);
        } else {
          items.push(text(item, key));
        }
      }
      out[key] = unique(items);
    } else if (key === "can_send_external" || key === "can_spend") {
      if (typeof value !== "boolean") throw new RollcallError(`${key}: must be true or false.`);
      out[key] = value;
    } else if (key === "review_by") {
      const day = text(value, key);
      if (!/^\d{4}-\d{2}-\d{2}$/.test(day) || Number.isNaN(Date.parse(`${day}T00:00:00Z`))) {
        throw new RollcallError("review_by: must be a valid date in YYYY-MM-DD format.");
      }
      const parsed = new Date(`${day}T00:00:00Z`);
      if (parsed.toISOString().slice(0, 10) !== day) {
        throw new RollcallError("review_by: must be a valid date in YYYY-MM-DD format.");
      }
      out[key] = day;
    }
  }
  return out;
}
