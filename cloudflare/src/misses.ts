/** Confirmed routing misses: a not_mine report plus exactly one mine report. */
import * as v from "./validation";

const REDACTED = "[redacted]";
const BOT_TOKEN_RE = /(?<![A-Za-z0-9])rc_(?:bot|claim)_[A-Za-z0-9_-]+/gi;
const TOKEN_CHUNK_RE = /[A-Za-z0-9_+/=.-]{16,}/g;

export type FeedbackRow = {
  agent_id: string;
  name: string;
  request: string;
  outcome: string;
  created_at?: string;
};

export type ConfirmedMiss = {
  request: string;
  expected: string;
  expected_agent_id: string;
  not_mine: { agent_id: string; name: string }[];
};

export function normalizeRequest(request: string): string {
  return request.trim().split(/\s+/).join(" ").toLowerCase();
}

export function redactRequest(text: string): string | null {
  let cleaned = text.trim().split(/\s+/).join(" ");
  if (!cleaned) return null;
  for (const pattern of v.PREFIXES) {
    cleaned = cleaned.replace(new RegExp(pattern.source, pattern.flags.includes("g") ? pattern.flags : `${pattern.flags}g`), REDACTED);
  }
  cleaned = cleaned.replace(BOT_TOKEN_RE, REDACTED);
  cleaned = cleaned.replace(TOKEN_CHUNK_RE, (chunk) => (v.looksLikeSecret(chunk) ? REDACTED : chunk));
  cleaned = cleaned.trim().split(/\s+/).join(" ");
  if (!cleaned || cleaned === REDACTED) return null;
  const remainder = cleaned.replaceAll(REDACTED, " ");
  if (v.looksLikeSecret(cleaned) || (remainder.trim() && v.looksLikeSecret(remainder))) return null;
  if (cleaned.length > v.TEXT_LIMITS.request) cleaned = cleaned.slice(0, v.TEXT_LIMITS.request).trimEnd();
  return cleaned || null;
}

export function confirmedFromFeedback(rows: FeedbackRow[]): ConfirmedMiss[] {
  const grouped = new Map<string, { request: string; mine: Map<string, string>; notMine: Map<string, string> }>();
  for (const row of rows) {
    const request = (row.request ?? "").trim();
    if (!request) continue;
    const key = normalizeRequest(request);
    const item = grouped.get(key) ?? { request, mine: new Map(), notMine: new Map() };
    if (row.outcome === "mine") item.mine.set(row.agent_id, row.name || row.agent_id);
    if (row.outcome === "not_mine") item.notMine.set(row.agent_id, row.name || row.agent_id);
    grouped.set(key, item);
  }
  const confirmed: ConfirmedMiss[] = [];
  for (const item of grouped.values()) {
    if (!item.notMine.size || item.mine.size !== 1) continue;
    const [expectedId, expectedName] = [...item.mine.entries()][0];
    if (item.notMine.has(expectedId)) continue;
    const request = redactRequest(item.request);
    const expected = redactRequest(expectedName);
    if (!request || !expected) continue;
    confirmed.push({
      request,
      expected,
      expected_agent_id: expectedId,
      not_mine: [...item.notMine.entries()]
        .map(([agent_id, name]) => ({ agent_id, name }))
        .sort((a, b) => a.name.toLowerCase().localeCompare(b.name.toLowerCase())),
    });
  }
  confirmed.sort(
    (a, b) => a.expected.toLowerCase().localeCompare(b.expected.toLowerCase())
      || a.request.toLowerCase().localeCompare(b.request.toLowerCase()),
  );
  return confirmed;
}
