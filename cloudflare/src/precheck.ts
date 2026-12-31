/** Pre-creation overlap check. Reuses who_handles ranking and find_overlaps scoring. */
import { LEXICAL_STRONG_THRESHOLD, STRONG_THRESHOLD } from "./matching";
import { overlaps, tokenize } from "./similarity";
import type { AgentRecord } from "./types";
import * as v from "./validation";
import { RollcallError } from "./errors";

export const PROPOSED_ID = "__rollcall_proposed__";
export const DEFAULT_MERGE_OVERLAP = 0.5;
export const DEFAULT_EXTEND_OVERLAP = 0.35;
export const OVERLAP_FORMULA =
  "0.7 * purpose TF-IDF cosine + 0.3 * Jaccard of connectors and accounts";
export const MATCH_FORMULA =
  "0.20 * BM25 + 0.80 * semantic (who_handles hybrid); lexical BM25 when embeddings are unavailable";

export type Proposal = {
  name: string;
  description: string;
  handles: string[];
  does_not_handle: string[];
  merge_overlap: number;
  extend_overlap: number;
  extend_match: number | null;
};

function envUnit(raw: string | undefined, fallback: number | null): number | null {
  const text = (raw ?? "").trim();
  if (!text) return fallback;
  const value = Number(text);
  if (!Number.isFinite(value) || value < 0 || value > 1) return fallback;
  return value;
}

export function defaultThresholds(env?: {
  ROLLCALL_CHECK_MERGE_OVERLAP?: string;
  ROLLCALL_CHECK_EXTEND_OVERLAP?: string;
  ROLLCALL_CHECK_EXTEND_MATCH?: string;
}): { merge_overlap: number; extend_overlap: number; extend_match: number | null } {
  return {
    merge_overlap: envUnit(env?.ROLLCALL_CHECK_MERGE_OVERLAP, DEFAULT_MERGE_OVERLAP) ?? DEFAULT_MERGE_OVERLAP,
    extend_overlap: envUnit(env?.ROLLCALL_CHECK_EXTEND_OVERLAP, DEFAULT_EXTEND_OVERLAP) ?? DEFAULT_EXTEND_OVERLAP,
    extend_match: envUnit(env?.ROLLCALL_CHECK_EXTEND_MATCH, null),
  };
}

export function unitInterval(value: unknown, field: string): number {
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0 || value > 1) {
    throw new RollcallError(`${field}: must be a number from 0 to 1.`);
  }
  return value;
}

export function stringList(value: unknown, field: string): string[] {
  if (!Array.isArray(value)) throw new RollcallError(`${field}: must be a list.`);
  const limit = v.ROUTING_LIMITS[field];
  if (value.length > limit) throw new RollcallError(`${field}: maximum is ${limit} items.`);
  const items = value.map((item) => v.text(item, field));
  const result: string[] = [];
  for (const item of items) if (!result.includes(item)) result.push(item);
  return result;
}

export function parseProposal(
  args: {
    name: unknown;
    description: unknown;
    handles?: unknown;
    does_not_handle?: unknown;
    merge_threshold?: unknown;
    extend_threshold?: unknown;
    match_threshold?: unknown;
  },
  env?: {
    ROLLCALL_CHECK_MERGE_OVERLAP?: string;
    ROLLCALL_CHECK_EXTEND_OVERLAP?: string;
    ROLLCALL_CHECK_EXTEND_MATCH?: string;
  },
): Proposal {
  const name = v.text(args.name, "name");
  const description = v.text(args.description, "description");
  if (v.sentenceCount(description) > 2) {
    throw new RollcallError("description: must be one or two sentences.");
  }
  const handles = args.handles == null ? [] : stringList(args.handles, "handles");
  const doesNotHandle = args.does_not_handle == null ? [] : stringList(args.does_not_handle, "does_not_handle");
  const defaults = defaultThresholds(env);
  const merge = args.merge_threshold == null ? defaults.merge_overlap : unitInterval(args.merge_threshold, "merge_threshold");
  const extend =
    args.extend_threshold == null ? defaults.extend_overlap : unitInterval(args.extend_threshold, "extend_threshold");
  const match = args.match_threshold == null ? defaults.extend_match : unitInterval(args.match_threshold, "match_threshold");
  if (extend > merge) {
    throw new RollcallError("extend_threshold: must be less than or equal to merge_threshold.");
  }
  return {
    name,
    description,
    handles,
    does_not_handle: doesNotHandle,
    merge_overlap: merge,
    extend_overlap: extend,
    extend_match: match,
  };
}

export function rankingRequest(proposal: Proposal): string {
  const text = [proposal.name, proposal.description, ...proposal.handles].filter(Boolean).join(" ");
  const limit = v.TEXT_LIMITS.request;
  return text.length <= limit ? text : text.slice(0, limit);
}

export function rankingCandidates(agents: AgentRecord[]): AgentRecord[] {
  return agents
    .filter((agent) => agent.status === "active" || agent.status === "pending")
    .map((agent) => ({ ...agent, status: "active" as const }));
}

export function proposedRecord(proposal: Proposal): AgentRecord {
  const stamp = "1970-01-01T00:00:00.000000+00:00";
  return {
    agent_id: PROPOSED_ID,
    name: proposal.name,
    purpose: proposal.description,
    owner: "",
    section: "",
    connectors: [],
    accounts: [],
    routines: [],
    data_classes: [],
    can_send_external: false,
    can_spend: false,
    review_by: "1970-01-01",
    status: "pending",
    registered_at: stamp,
    updated_at: stamp,
    last_heartbeat: stamp,
    example_requests: [...proposal.handles],
    keywords: [],
    does_not_handle: [...proposal.does_not_handle],
  };
}

export function overlapAgainstProposed(
  agents: AgentRecord[],
  proposal: Proposal,
): Record<string, Record<string, unknown>> {
  const included = agents.filter((a) => a.status === "pending" || a.status === "active");
  const proposed = proposedRecord(proposal);
  const pairs = overlaps([...included, proposed], 0);
  const byId: Record<string, Record<string, unknown>> = {};
  const records = new Map(included.map((a) => [a.agent_id, a]));
  for (const pair of pairs) {
    const a = (pair.agent_a as { agent_id: string }).agent_id;
    const b = (pair.agent_b as { agent_id: string }).agent_id;
    if (a !== PROPOSED_ID && b !== PROPOSED_ID) continue;
    const otherId = a === PROPOSED_ID ? b : a;
    const other = records.get(otherId)!;
    byId[otherId] = {
      ...pair,
      shared_terms: [...new Set(tokenize(proposed.purpose + " " + proposed.name))]
        .filter((t) => new Set(tokenize(other.purpose + " " + other.name)).has(t))
        .sort(),
    };
  }
  for (const agent of included) {
    if (byId[agent.agent_id]) continue;
    byId[agent.agent_id] = {
      score: 0,
      purpose_similarity: 0,
      access_jaccard: 0,
      shared_connectors: [],
      shared_accounts: [],
      shared_terms: [...new Set(tokenize(proposed.purpose + " " + proposed.name))]
        .filter((t) => new Set(tokenize(agent.purpose + " " + agent.name)).has(t))
        .sort(),
    };
  }
  return byId;
}

export function resolveMatchThreshold(configured: number | null, matching: string): number {
  if (configured != null) return configured;
  return matching === "hybrid" ? STRONG_THRESHOLD : LEXICAL_STRONG_THRESHOLD;
}

type MatchRow = {
  agent_id: string;
  name: string;
  status: string;
  purpose: string;
  match_score: number;
  confidence: string | null;
  matched_terms: string[];
  reason: string;
  overlap_score: number;
  purpose_similarity: number;
  access_jaccard: number;
  shared_terms: string[];
  shared_connectors: string[];
  shared_accounts: string[];
};

export function recommend(
  matches: MatchRow[],
  thresholds: { merge_overlap: number; extend_overlap: number; extend_match: number },
): { recommendation: string; target_agent_id: string | null; why: string; next_step: string } {
  const mergeHits = matches.filter((m) => m.overlap_score >= thresholds.merge_overlap);
  if (mergeHits.length) {
    const best = [...mergeHits].sort((a, b) => {
      const overlap = b.overlap_score - a.overlap_score;
      if (overlap) return overlap;
      const match = b.match_score - a.match_score;
      if (match) return match;
      return a.name.toLowerCase().localeCompare(b.name.toLowerCase());
    })[0];
    return {
      recommendation: "merge",
      target_agent_id: best.agent_id,
      why:
        `${best.name} already covers this job ` +
        `(overlap ${best.overlap_score.toFixed(4)} >= merge threshold ${thresholds.merge_overlap.toFixed(2)}). ` +
        "Merge the proposal into that bot instead of creating a new one.",
      next_step: `Do not create a new bot. Merge this proposal into agent ${best.agent_id} (${best.name}).`,
    };
  }
  const extendHits = matches.filter(
    (m) => m.overlap_score >= thresholds.extend_overlap || m.match_score >= thresholds.extend_match,
  );
  if (extendHits.length) {
    const best = [...extendHits].sort((a, b) => {
      const match = b.match_score - a.match_score;
      if (match) return match;
      const overlap = b.overlap_score - a.overlap_score;
      if (overlap) return overlap;
      return a.name.toLowerCase().localeCompare(b.name.toLowerCase());
    })[0];
    return {
      recommendation: "extend",
      target_agent_id: best.agent_id,
      why:
        `${best.name} is close enough to extend ` +
        `(match ${best.match_score.toFixed(4)}, overlap ${best.overlap_score.toFixed(4)}; ` +
        `extend when match >= ${thresholds.extend_match.toFixed(3)} or overlap >= ${thresholds.extend_overlap.toFixed(2)}). ` +
        "Add the new work to that bot's purpose, handles, or does_not_handle.",
      next_step: `Do not create a new bot. Extend agent ${best.agent_id} (${best.name}).`,
    };
  }
  return {
    recommendation: "create",
    target_agent_id: null,
    why:
      "No existing active or pending bot reached the extend or merge thresholds. " +
      "Creating a new bot is reasonable after owner review.",
    next_step: "No existing bot covers this job. Ask Carlos before creating a new bot.",
  };
}

export function assembleMatches(
  ranked: Record<string, unknown>[],
  extraRanked: Record<string, unknown>[],
  records: Map<string, AgentRecord>,
  overlapById: Record<string, Record<string, unknown>>,
  extendOverlap: number,
): MatchRow[] {
  const seen = new Set<string>();
  const rows: MatchRow[] = [];
  const push = (item: Record<string, unknown>, fallbackReason?: string) => {
    const aid = String(item.agent_id);
    if (seen.has(aid) || !records.has(aid)) return;
    seen.add(aid);
    const agent = records.get(aid)!;
    const overlap = overlapById[aid] ?? {
      score: 0,
      purpose_similarity: 0,
      access_jaccard: 0,
      shared_connectors: [],
      shared_accounts: [],
      shared_terms: [],
    };
    rows.push({
      agent_id: aid,
      name: agent.name,
      status: agent.status,
      purpose: agent.purpose.split(/\s+/).join(" "),
      match_score: Number(item.score ?? 0),
      confidence: (item.confidence as string | undefined) ?? null,
      matched_terms: (item.matched_terms as string[] | undefined) ?? [],
      reason: String(item.reason ?? fallbackReason ?? ""),
      overlap_score: Number(overlap.score ?? 0),
      purpose_similarity: Number(overlap.purpose_similarity ?? 0),
      access_jaccard: Number(overlap.access_jaccard ?? 0),
      shared_terms: (overlap.shared_terms as string[] | undefined) ?? [],
      shared_connectors: (overlap.shared_connectors as string[] | undefined) ?? [],
      shared_accounts: (overlap.shared_accounts as string[] | undefined) ?? [],
    });
  };
  for (const item of [...ranked, ...extraRanked]) push(item);
  for (const [aid, overlap] of Object.entries(overlapById)) {
    if (seen.has(aid) || Number(overlap.score ?? 0) < extendOverlap) continue;
    const agent = records.get(aid);
    if (!agent) continue;
    push(
      { agent_id: aid, score: 0, matched_terms: [], reason: "Listed because purpose overlap reached the extend threshold." },
      "Listed because purpose overlap reached the extend threshold.",
    );
  }
  rows.sort((a, b) => {
    const match = b.match_score - a.match_score;
    if (match) return match;
    const overlap = b.overlap_score - a.overlap_score;
    if (overlap) return overlap;
    const name = a.name.toLowerCase().localeCompare(b.name.toLowerCase());
    if (name) return name;
    return a.agent_id.localeCompare(b.agent_id);
  });
  return rows;
}
