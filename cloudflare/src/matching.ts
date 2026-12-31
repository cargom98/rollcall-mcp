/** Explained routing: lexical BM25, optional embedding blend, feedback, and health. */
import { cosine } from "./embeddings";
import { tokenize } from "./similarity";
import type { AgentRecord } from "./types";

export const LEXICAL_WEIGHT = 0.20;
export const SEMANTIC_WEIGHT = 0.80;
export const EXAMPLE_SHARE = 0.5;
export const SEMANTIC_FLOOR = 0.58;
export const SEMANTIC_CEILING = 0.85;
export const STRONG_THRESHOLD = 0.346;
export const WEAK_THRESHOLD = 0.154;
export const LEXICAL_STRONG_THRESHOLD = 0.231;
export const LEXICAL_WEAK_THRESHOLD = 0.092;
export const EXACT_BONUS = 0.30;
export const GENERIC_EXACT_BONUS = 0.05;
export const EXCLUSION_PENALTY = 0.5;
export const FEEDBACK_MINE_BOOST = 0.06;
export const FEEDBACK_PARTIAL_BOOST = 0.02;
export const FEEDBACK_NOT_MINE_PENALTY = 0.12;
export const FEEDBACK_CAP = 0.15;
export const FEEDBACK_SIMILARITY = 0.5;
export const STALE_PENALTY = 0.03;
export const ERROR_PENALTY = 0.03;
export const ERROR_RATIO = 0.5;
export const DEFAULT_STALE_DAYS = 14;
export const HEALTH_DAYS = 7;
const BM25_K1 = 1.2;
const BM25_B = 0.75;

export const NO_MATCH_STEP = "No registered bot handles this. Ask Carlos before creating a new bot.";

const GENERIC_WORDS = new Set(`
help helps helping assist assists assistance stuff things thing general various tasks task
work works anything everything miscellaneous misc support supports manage manages handle
handles bot agent
`.trim().split(/\s+/));

export function staleDays(raw?: string): number {
  const value = Number.parseInt((raw ?? "").trim(), 10);
  if (!Number.isFinite(value)) return DEFAULT_STALE_DAYS;
  return value >= 1 && value <= 3650 ? value : DEFAULT_STALE_DAYS;
}

function list(agent: AgentRecord, key: "keywords" | "example_requests" | "does_not_handle"): string[] {
  return (agent[key] ?? []).map(String);
}

export function document(agent: AgentRecord): string {
  const parts = [agent.name, agent.purpose, agent.section, ...list(agent, "keywords"), ...list(agent, "example_requests")];
  return parts.filter(Boolean).join(". ");
}

export function lexicalDocumentTokens(agent: AgentRecord): string[] {
  let tokens = [...tokenize(agent.name), ...tokenize(agent.name), ...tokenize(agent.name)];
  for (const keyword of list(agent, "keywords")) {
    const t = tokenize(keyword);
    tokens = tokens.concat(t, t, t);
  }
  tokens = tokens.concat(tokenize(agent.purpose), tokenize(agent.section));
  for (const example of list(agent, "example_requests")) tokens = tokens.concat(tokenize(example));
  return tokens;
}

class BM25 {
  docs: string[][];
  n: number;
  avgdl: number;
  df: Map<string, number>;
  tfs: Map<string, number>[];

  constructor(docs: string[][]) {
    this.docs = docs;
    this.n = docs.length;
    this.avgdl = this.n ? docs.reduce((s, d) => s + d.length, 0) / this.n : 0;
    this.df = new Map();
    for (const doc of docs) {
      for (const term of new Set(doc)) this.df.set(term, (this.df.get(term) ?? 0) + 1);
    }
    this.tfs = docs.map((d) => {
      const m = new Map<string, number>();
      for (const t of d) m.set(t, (m.get(t) ?? 0) + 1);
      return m;
    });
  }

  idf(term: string): number {
    const df = this.df.get(term) ?? 0;
    return Math.log(1 + (this.n - df + 0.5) / (df + 0.5));
  }

  score(index: number, query: string[]): number {
    const tf = this.tfs[index];
    const dl = this.docs[index].length;
    let total = 0;
    for (const term of new Set(query)) {
      const freq = tf.get(term) ?? 0;
      if (!freq) continue;
      const denom = freq + BM25_K1 * (1 - BM25_B + BM25_B * dl / (this.avgdl || 1));
      total += this.idf(term) * freq * (BM25_K1 + 1) / denom;
    }
    return total;
  }

  selfScore(query: string[]): number {
    let total = 0;
    for (const term of new Set(query)) total += this.idf(term) * (BM25_K1 + 1) / (1 + BM25_K1);
    return total;
  }
}

function phraseIn(phrase: string, text: string): boolean {
  const phraseTokens = tokenize(phrase);
  if (!phraseTokens.length) return false;
  const textTokens = tokenize(text);
  const n = phraseTokens.length;
  for (let i = 0; i <= textTokens.length - n; i++) {
    if (textTokens.slice(i, i + n).every((t, j) => t === phraseTokens[j])) return true;
  }
  return false;
}

export function distinctive(phrase: string): boolean {
  return /[A-Z0-9@\-]/.test(phrase);
}

export function exactHits(agent: AgentRecord, request: string): string[] {
  const hits: string[] = [];
  const name = agent.name;
  if (phraseIn(name, request)) hits.push(name);
  for (const piece of name.split(/[·|]/).map((p) => p.trim())) {
    if (piece && piece !== name && tokenize(piece).length && phraseIn(piece, request)) {
      if (!hits.includes(piece) && !["gm", "maintainer"].includes(piece.toLowerCase())) hits.push(piece);
    }
  }
  for (const keyword of list(agent, "keywords")) {
    if (phraseIn(keyword, request) && !hits.includes(keyword)) hits.push(keyword);
  }
  return hits;
}

export function exclusionHits(agent: AgentRecord, request: string): string[] {
  const hits: string[] = [];
  const requestTokens = new Set(tokenize(request));
  for (const phrase of list(agent, "does_not_handle")) {
    const tokens = new Set(tokenize(phrase));
    if (!tokens.size) continue;
    const subset = [...tokens].every((t) => requestTokens.has(t));
    if (phraseIn(phrase, request) || subset) hits.push(phrase);
  }
  return hits;
}

export function qualityHints(agent: { purpose?: string; example_requests?: string[]; keywords?: string[] }): string[] {
  const hints: string[] = [];
  const words = tokenize(agent.purpose ?? "");
  const meaningful = words.filter((w) => !GENERIC_WORDS.has(w));
  if (meaningful.length < 8) {
    hints.push(
      `Purpose has ${meaningful.length} meaningful words; aim for at least 8 that name the job, the systems involved, and the outcome.`,
    );
  }
  if (words.length && meaningful.length <= Math.max(1, Math.floor(words.length / 3))) {
    hints.push("Purpose is too generic (for example 'helps with stuff'); say what this bot actually does.");
  }
  if (!(agent.example_requests ?? []).length) {
    hints.push("Add 3 to 5 example_requests: real asks this bot handles, written the way Carlos asks.");
  }
  if (!(agent.keywords ?? []).length) {
    hints.push("Add keywords: product, platform, or account names people use when asking for this bot.");
  }
  return hints;
}

function scaleSemantic(value: number): number {
  return Math.max(0, Math.min(1, (value - SEMANTIC_FLOOR) / (SEMANTIC_CEILING - SEMANTIC_FLOOR)));
}

function similarRequests(a: Set<string>, b: Set<string>): number {
  if (!a.size || !b.size) return 0;
  let inter = 0;
  for (const x of a) if (b.has(x)) inter += 1;
  return inter / new Set([...a, ...b]).size;
}

export type StoredRouting = {
  tokens?: string[];
  document?: number[] | null;
  examples?: number[][];
};

export type RankInput = {
  agents: AgentRecord[];
  request: string;
  vectors?: number[][] | null;
  feedback?: { agent_id: string; request: string; outcome: string }[];
  health?: Record<string, { errors: number; total: number }>;
  now?: Date;
  mode?: "auto" | "lexical" | "hybrid";
  staleDays?: number;
  stored?: Record<string, StoredRouting> | null;
  ftsHits?: Set<string> | null;
};

function storedReady(active: AgentRecord[], stored: Record<string, StoredRouting> | null | undefined): boolean {
  if (!stored) return false;
  for (const agent of active) {
    const item = stored[agent.agent_id];
    if (!item?.document) return false;
    if ((item.examples ?? []).length !== (agent.example_requests ?? []).length) return false;
  }
  return true;
}

export function rank(input: RankInput): Record<string, unknown> {
  const mode = input.mode ?? "auto";
  const active = input.agents.filter((a) => a.status === "active");
  const queryTokens = tokenize(input.request);
  const past = input.feedback ?? [];
  let vectors = mode === "lexical" ? null : input.vectors ?? null;
  let layout: [number, number][] = [];
  let pastStart = 0;
  if (mode !== "lexical" && storedReady(active, input.stored) && input.vectors?.[0]) {
    vectors = [input.vectors[0]];
    for (const agent of active) {
      const item = input.stored![agent.agent_id];
      const start = vectors.length;
      vectors.push(item.document!);
      const examples = item.examples ?? [];
      vectors.push(...examples);
      layout.push([start, examples.length]);
    }
    pastStart = vectors.length;
    vectors.push(...input.vectors.slice(1));
  } else if (vectors) {
    let cursor = 1;
    layout = active.map((agent) => {
      const start = cursor;
      const examples = list(agent, "example_requests");
      cursor += 1 + examples.length;
      return [start, examples.length];
    });
    pastStart = cursor;
  }
  const matching = vectors ? "hybrid" : "lexical";
  const docs = active.map((agent) => input.stored?.[agent.agent_id]?.tokens ?? lexicalDocumentTokens(agent));
  const bm25 = new BM25(docs);
  const norm = queryTokens.length ? bm25.selfScore(queryTokens) : 0;
  const requestSet = new Set(queryTokens);
  const days = input.staleDays ?? DEFAULT_STALE_DAYS;
  const cutoff = input.now ? new Date(input.now.getTime() - days * 86400000) : null;

  type Scored = {
    agent: AgentRecord;
    score: number;
    lexical: number;
    semantic: number;
    semantic_example: string | null;
    matched: string[];
    exact: string[];
    excluded: string[];
    notes: string[];
    warnings: string[];
    signal: boolean;
  };
  const scored: Scored[] = [];

  for (let index = 0; index < active.length; index++) {
    const agent = active[index];
    let raw = queryTokens.length ? bm25.score(index, queryTokens) : 0;
    if (input.ftsHits && queryTokens.length && !input.ftsHits.has(agent.agent_id)) raw = 0;
    const lexical = norm > 0 ? Math.min(1, raw / norm) : 0;
    const docTokens = new Set(docs[index]);
    const matched = [...requestSet].filter((t) => docTokens.has(t)).sort();
    let semantic = 0;
    let semanticExample: string | null = null;
    let base = lexical;
    if (vectors) {
      const [start, count] = layout[index];
      const docSimilarity = cosine(vectors[0], vectors[start]);
      let bestExample = docSimilarity;
      for (let offset = 0; offset < count; offset++) {
        const value = cosine(vectors[0], vectors[start + 1 + offset]);
        if (value > bestExample) {
          bestExample = value;
          semanticExample = list(agent, "example_requests")[offset];
        }
      }
      semantic = count ? EXAMPLE_SHARE * bestExample + (1 - EXAMPLE_SHARE) * docSimilarity : docSimilarity;
      base = LEXICAL_WEIGHT * lexical + SEMANTIC_WEIGHT * scaleSemantic(semantic);
    }
    const exact = exactHits(agent, input.request);
    let score = exact.some(distinctive) ? base + EXACT_BONUS : exact.length ? base + GENERIC_EXACT_BONUS : base;

    const notes: string[] = [];
    let feedbackAdjust = 0;
    for (let position = 0; position < past.length; position++) {
      const item = past[position];
      if (item.agent_id !== agent.agent_id) continue;
      let sim = similarRequests(requestSet, new Set(tokenize(item.request)));
      if (vectors) sim = Math.max(sim, scaleSemantic(cosine(vectors[0], vectors[pastStart + position])));
      if (sim < FEEDBACK_SIMILARITY) continue;
      if (item.outcome === "mine") feedbackAdjust += FEEDBACK_MINE_BOOST;
      else if (item.outcome === "partial") feedbackAdjust += FEEDBACK_PARTIAL_BOOST;
      else feedbackAdjust -= FEEDBACK_NOT_MINE_PENALTY;
    }
    feedbackAdjust = Math.max(-FEEDBACK_CAP, Math.min(FEEDBACK_CAP, feedbackAdjust));
    if (feedbackAdjust > 0) notes.push("past routing feedback confirmed this bot handles similar requests");
    else if (feedbackAdjust < 0) notes.push("past routing feedback said similar requests were not this bot's");
    score += feedbackAdjust;

    const excluded = exclusionHits(agent, input.request);
    if (excluded.length) score *= EXCLUSION_PENALTY;

    const warnings: string[] = [];
    if (cutoff && new Date(agent.last_heartbeat) < cutoff) {
      warnings.push(`stale: no heartbeat in ${days} days`);
      score -= STALE_PENALTY;
    }
    const info = input.health?.[agent.agent_id];
    if (info && info.total >= 2 && info.errors / info.total > ERROR_RATIO) {
      warnings.push(`unhealthy: ${info.errors} of ${info.total} recent connector calls reported errors`);
      score -= ERROR_PENALTY;
    }
    score = Math.max(0, score) / (1 + EXACT_BONUS);
    scored.push({
      agent,
      score,
      lexical,
      semantic,
      semantic_example: semanticExample,
      matched,
      exact,
      excluded,
      notes,
      warnings,
      signal: Boolean(matched.length || exact.length) || Boolean(vectors && scaleSemantic(semantic) > 0),
    });
  }

  const strong = matching === "hybrid" ? STRONG_THRESHOLD : LEXICAL_STRONG_THRESHOLD;
  const weak = matching === "hybrid" ? WEAK_THRESHOLD : LEXICAL_WEAK_THRESHOLD;
  let candidates = scored.filter((s) => s.signal && s.score >= weak);
  candidates = candidates.filter((s) => !s.excluded.length || s.score >= strong);
  candidates.sort((a, b) => {
    const ds = b.score - a.score;
    if (ds) return ds;
    const name = a.agent.name.toLowerCase().localeCompare(b.agent.name.toLowerCase());
    if (name) return name;
    return a.agent.agent_id.localeCompare(b.agent.agent_id);
  });
  const top = candidates.slice(0, 3);
  const matches = top.map((s) => {
    const confidence = s.score >= strong ? "strong" : "weak";
    const terms = [...s.matched];
    const seen = new Set(terms.map((t) => t.toLowerCase()));
    for (const hit of s.exact) {
      if (!seen.has(hit.toLowerCase())) {
        terms.push(hit);
        seen.add(hit.toLowerCase());
      }
    }
    return {
      agent_id: s.agent.agent_id,
      name: s.agent.name,
      purpose: s.agent.purpose.split(/\s+/).join(" "),
      score: Math.round(Math.min(1, s.score) * 10000) / 10000,
      confidence,
      matched_terms: terms,
      reason: reason(s, matching, confidence),
      next_step: `Send this request to agent ${s.agent.agent_id} (${s.agent.name}).`,
      warnings: s.warnings,
    };
  });

  let verdict: string;
  let nextStep: string;
  if (!matches.length) {
    verdict = "no_match";
    nextStep = NO_MATCH_STEP;
  } else if (matches[0].confidence === "strong") {
    verdict = "match";
    nextStep = matches[0].next_step;
  } else {
    verdict = "weak_match";
    nextStep = `Only a weak match. Confirm with Carlos before sending this request to agent ${matches[0].agent_id} (${matches[0].name}).`;
  }
  const result: Record<string, unknown> = { verdict, matching, matches, next_step: nextStep };
  if (matching === "lexical" && mode !== "lexical") {
    result.matching_note = "Embeddings are unavailable, so matching used words only (BM25).";
  }
  return result;
}

function reason(
  s: {
    exact: string[];
    matched: string[];
    semantic_example: string | null;
    semantic: number;
    notes: string[];
    excluded: string[];
    warnings: string[];
  },
  matching: string,
  confidence: string,
): string {
  const parts: string[] = [];
  if (s.exact.length) parts.push("the request names " + s.exact.map((h) => `'${h}'`).join(", "));
  if (s.matched.length) parts.push("shared words: " + s.matched.join(", "));
  if (matching === "hybrid") {
    if (s.semantic_example) parts.push(`similar in meaning to its example '${s.semantic_example}'`);
    else if (scaleSemantic(s.semantic) > 0) parts.push("similar in meaning to its description");
  }
  parts.push(...s.notes);
  let text = `${confidence[0].toUpperCase()}${confidence.slice(1)} match`;
  if (parts.length) text += " because " + parts.join("; ");
  text += ".";
  if (s.excluded.length) {
    text += " Penalized because the bot says it does not handle " + s.excluded.map((e) => `'${e}'`).join(", ") + ".";
  }
  if (s.warnings.length) text += " Check warnings before routing.";
  return text;
}
