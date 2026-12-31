/** Persisted routing index: FTS5 tokens, per-agent embeddings, isolate cache. */
import { contentHash, MODEL_NAME, type EmbedFn } from "./embeddings";
import { document, lexicalDocumentTokens } from "./matching";
import { tokenize } from "./similarity";
import type { AgentRecord } from "./types";

export type StoredRouting = {
  tokens: string[];
  document: number[] | null;
  examples: number[][];
  content_hash: string | null;
};

export type RoutingSnapshot = {
  generation: string;
  fingerprint: string;
  agents: AgentRecord[];
  stored: Record<string, StoredRouting>;
  feedback: { agent_id: string; request: string; outcome: string; created_at: string }[];
};

type CacheEntry = RoutingSnapshot & {
  loadedAt: number;
  feedbackVectors?: number[][] | null;
  health?: Record<string, { errors: number; total: number }>;
};

export function cacheFeedbackVectors(vectors: number[][] | null): void {
  if (cache) cache.feedbackVectors = vectors;
}

export function cachedFeedbackVectors(): number[][] | null | undefined {
  return cache?.feedbackVectors;
}

export function cacheHealth(health: Record<string, { errors: number; total: number }>): void {
  if (cache) cache.health = health;
}

export function cachedHealth(): Record<string, { errors: number; total: number }> | undefined {
  return cache?.health;
}

let cache: CacheEntry | null = null;
const HEARTBEAT_TTL_MS = 60_000;

export function clearRoutingCache(): void {
  cache = null;
}

export function routingHash(agent: AgentRecord): Promise<string> {
  const examples = (agent.example_requests ?? []).map(String).join("\n");
  return contentHash(`${document(agent)}\n${examples}`);
}

export function ftsQuery(tokens: string[]): string | null {
  const cleaned: string[] = [];
  const seen = new Set<string>();
  for (const token of tokens) {
    const value = token.replace(/"/g, " ").trim();
    if (!value || seen.has(value)) continue;
    seen.add(value);
    cleaned.push(`"${value}"`);
  }
  return cleaned.length ? cleaned.join(" OR ") : null;
}

function decodeList(value: unknown): string[] {
  if (value == null) return [];
  if (Array.isArray(value)) return value.map(String);
  try {
    const parsed = JSON.parse(String(value));
    return Array.isArray(parsed) ? parsed.map(String) : [];
  } catch {
    return [];
  }
}

function parseVectors(raw: string | null): number[][] {
  if (!raw) return [];
  try {
    const parsed = JSON.parse(raw) as unknown;
    if (!Array.isArray(parsed)) return [];
    return parsed.map((item) => (Array.isArray(item) ? item.map(Number) : []));
  } catch {
    return [];
  }
}

function parseVector(raw: string | null): number[] | null {
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as unknown;
    return Array.isArray(parsed) ? parsed.map(Number) : null;
  } catch {
    return null;
  }
}

async function bumpGeneration(db: D1Database): Promise<void> {
  await db
    .prepare(
      `INSERT INTO routing_meta(key, value) VALUES ('generation', '1')
       ON CONFLICT(key) DO UPDATE SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT)`,
    )
    .run();
  cache = null;
}

async function embedMissing(
  db: D1Database,
  texts: string[],
  embed: EmbedFn,
  stamp: string,
): Promise<number[][] | null> {
  if (!texts.length) return [];
  const hashes = await Promise.all(texts.map(contentHash));
  const found = new Map<string, number[]>();
  const unique = [...new Set(hashes)];
  for (let start = 0; start < unique.length; start += 80) {
    const chunk = unique.slice(start, start + 80);
    const marks = chunk.map(() => "?").join(", ");
    const rows = await db
      .prepare(`SELECT content_hash, vector FROM embedding_cache WHERE model = ? AND content_hash IN (${marks})`)
      .bind(MODEL_NAME, ...chunk)
      .all<{ content_hash: string; vector: string }>();
    for (const row of rows.results ?? []) found.set(row.content_hash, JSON.parse(row.vector) as number[]);
  }
  const missing: string[] = [];
  const missingText: string[] = [];
  for (let i = 0; i < hashes.length; i++) {
    if (!found.has(hashes[i]) && !missing.includes(hashes[i])) {
      missing.push(hashes[i]);
      missingText.push(texts[i]);
    }
  }
  if (missing.length) {
    const vectors = await embed(missingText);
    if (!vectors) return null;
    const stmts = [];
    for (let i = 0; i < missing.length; i++) {
      found.set(missing[i], vectors[i]);
      stmts.push(
        db
          .prepare(
            "INSERT OR IGNORE INTO embedding_cache(model, content_hash, vector, created_at) VALUES (?, ?, ?, ?)",
          )
          .bind(MODEL_NAME, missing[i], JSON.stringify(vectors[i]), stamp),
      );
    }
    if (stmts.length) await db.batch(stmts);
  }
  return hashes.map((h) => found.get(h)!);
}

export async function indexAgent(
  db: D1Database,
  agent: AgentRecord,
  embed: EmbedFn,
  stamp: string,
  vectorize?: VectorizeIndex | null,
): Promise<void> {
  const digest = await routingHash(agent);
  const tokens = lexicalDocumentTokens(agent);
  const existing = await db
    .prepare("SELECT content_hash, document_vector, example_vectors FROM agent_routing WHERE agent_id = ?")
    .bind(agent.agent_id)
    .first<{ content_hash: string; document_vector: string | null; example_vectors: string }>();
  let documentVector = existing?.content_hash === digest ? parseVector(existing.document_vector) : null;
  let exampleVectors = existing?.content_hash === digest ? parseVectors(existing.example_vectors) : [];
  if (!documentVector) {
    const texts = [document(agent), ...(agent.example_requests ?? []).map(String)];
    const vectors = await embedMissing(db, texts, embed, stamp);
    if (vectors) {
      documentVector = vectors[0];
      exampleVectors = vectors.slice(1);
    }
  }
  await db.batch([
    db
      .prepare(
        `INSERT INTO agent_routing(agent_id, content_hash, tokens, document_vector, example_vectors, updated_at)
         VALUES (?, ?, ?, ?, ?, ?)
         ON CONFLICT(agent_id) DO UPDATE SET
           content_hash = excluded.content_hash,
           tokens = excluded.tokens,
           document_vector = excluded.document_vector,
           example_vectors = excluded.example_vectors,
           updated_at = excluded.updated_at`,
      )
      .bind(
        agent.agent_id,
        digest,
        JSON.stringify(tokens),
        documentVector ? JSON.stringify(documentVector) : null,
        JSON.stringify(exampleVectors),
        stamp,
      ),
    db.prepare("DELETE FROM agent_fts WHERE agent_id = ?").bind(agent.agent_id),
    db.prepare("INSERT INTO agent_fts(agent_id, tokens) VALUES (?, ?)").bind(agent.agent_id, tokens.join(" ")),
  ]);
  if (vectorize && documentVector) {
    try {
      await vectorize.upsert([
        {
          id: agent.agent_id,
          values: documentVector,
          metadata: { agent_id: agent.agent_id },
        },
      ]);
    } catch {
      // Optional binding: routing still works from D1 vectors.
    }
  }
  await bumpGeneration(db);
}

export async function backfillRoutingIndex(
  db: D1Database,
  embed: EmbedFn,
  stamp: string,
  vectorize?: VectorizeIndex | null,
): Promise<number> {
  if (!(await needsBackfill(db))) return 0;
  const agents = await db
    .prepare(
      `SELECT agent_id, name, purpose, section, status, last_heartbeat,
              example_requests, keywords, does_not_handle
       FROM agents`,
    )
    .all<Record<string, unknown>>();
  const existing = await db
    .prepare("SELECT agent_id, content_hash, document_vector FROM agent_routing")
    .all<{ agent_id: string; content_hash: string; document_vector: string | null }>();
  const byId = new Map((existing.results ?? []).map((row) => [row.agent_id, row]));
  let ftsIds = new Set<string>();
  try {
    const fts = await db.prepare("SELECT agent_id FROM agent_fts").all<{ agent_id: string }>();
    ftsIds = new Set((fts.results ?? []).map((row) => row.agent_id));
  } catch {
    ftsIds = new Set();
  }
  let changed = 0;
  for (const row of agents.results ?? []) {
    const agent = {
      agent_id: String(row.agent_id),
      name: String(row.name),
      purpose: String(row.purpose),
      owner: String(row.owner ?? ""),
      section: String(row.section),
      connectors: [],
      accounts: [],
      routines: [],
      data_classes: [],
      can_send_external: false,
      can_spend: false,
      review_by: String(row.review_by ?? ""),
      status: row.status as AgentRecord["status"],
      registered_at: String(row.registered_at ?? ""),
      updated_at: String(row.updated_at ?? ""),
      last_heartbeat: String(row.last_heartbeat ?? ""),
      example_requests: decodeList(row.example_requests),
      keywords: decodeList(row.keywords),
      does_not_handle: decodeList(row.does_not_handle),
    } satisfies AgentRecord;
    const digest = await routingHash(agent);
    const current = byId.get(agent.agent_id);
    const stale = !current || current.content_hash !== digest || !ftsIds.has(agent.agent_id);
    const missingVectors = !current?.document_vector;
    if (stale || missingVectors) {
      await indexAgent(db, agent, embed, stamp, vectorize);
      changed += 1;
    }
  }
  await setBackfillDone(db);
  return changed;
}

async function readGeneration(db: D1Database): Promise<string> {
  const generationRow = await db
    .prepare("SELECT value FROM routing_meta WHERE key = 'generation'")
    .first<{ value: string }>();
  return generationRow?.value ?? "0";
}

export async function needsBackfill(db: D1Database): Promise<boolean> {
  try {
    const row = await db
      .prepare("SELECT value FROM routing_meta WHERE key = 'needs_backfill'")
      .first<{ value: string }>();
    return (row?.value ?? "1") !== "0";
  } catch {
    return true;
  }
}

async function setBackfillDone(db: D1Database): Promise<void> {
  await db
    .prepare(
      `INSERT INTO routing_meta(key, value) VALUES ('needs_backfill', '0')
       ON CONFLICT(key) DO UPDATE SET value = '0'`,
    )
    .run();
}

async function loadSnapshot(db: D1Database): Promise<RoutingSnapshot> {
  const generation = await readGeneration(db);
  const fingerprint = generation;
  const rows = await db
    .prepare(
      `SELECT a.agent_id, a.name, a.purpose, a.section, a.status, a.last_heartbeat,
              a.example_requests, a.keywords, a.does_not_handle,
              r.tokens, r.document_vector, r.example_vectors, r.content_hash
       FROM agents a
       LEFT JOIN agent_routing r ON r.agent_id = a.agent_id
       WHERE a.status = 'active'
       ORDER BY a.section, a.name, a.agent_id`,
    )
    .all<Record<string, unknown>>();
  const agents: AgentRecord[] = [];
  const stored: Record<string, StoredRouting> = {};
  for (const row of rows.results ?? []) {
    const agent: AgentRecord = {
      agent_id: String(row.agent_id),
      name: String(row.name),
      purpose: String(row.purpose),
      owner: "",
      section: String(row.section),
      connectors: [],
      accounts: [],
      routines: [],
      data_classes: [],
      can_send_external: false,
      can_spend: false,
      review_by: "",
      status: "active",
      registered_at: "",
      updated_at: "",
      last_heartbeat: String(row.last_heartbeat),
      example_requests: decodeList(row.example_requests),
      keywords: decodeList(row.keywords),
      does_not_handle: decodeList(row.does_not_handle),
    };
    agents.push(agent);
    stored[agent.agent_id] = {
      tokens: row.tokens ? (JSON.parse(String(row.tokens)) as string[]) : lexicalDocumentTokens(agent),
      document: parseVector(row.document_vector == null ? null : String(row.document_vector)),
      examples: parseVectors(row.example_vectors == null ? null : String(row.example_vectors)),
      content_hash: row.content_hash == null ? null : String(row.content_hash),
    };
  }
  const feedbackRows = await db
    .prepare("SELECT agent_id, request, outcome, created_at FROM route_feedback ORDER BY id")
    .all<{ agent_id: string; request: string; outcome: string; created_at: string }>();
  return {
    generation,
    fingerprint,
    agents,
    stored,
    feedback: feedbackRows.results ?? [],
  };
}

export async function loadRoutingSnapshot(db: D1Database, now = Date.now()): Promise<RoutingSnapshot> {
  const current = await readGeneration(db);
  if (cache && cache.generation === current && now - cache.loadedAt < HEARTBEAT_TTL_MS) {
    return cache;
  }
  const snapshot = await loadSnapshot(db);
  cache = { ...snapshot, loadedAt: now };
  return snapshot;
}

export async function ftsMatch(db: D1Database, request: string): Promise<Set<string> | null> {
  const query = ftsQuery(tokenize(request));
  if (!query) return new Set();
  try {
    const rows = await db
      .prepare("SELECT agent_id FROM agent_fts WHERE agent_fts MATCH ?")
      .bind(query)
      .all<{ agent_id: string }>();
    return new Set((rows.results ?? []).map((row) => row.agent_id));
  } catch {
    return null;
  }
}

export async function semanticCandidates(
  vectorize: VectorizeIndex | null | undefined,
  query: number[] | null,
  topK: number,
): Promise<Set<string> | null> {
  if (!vectorize || !query) return null;
  try {
    const result = await vectorize.query(query, { topK, returnMetadata: "none" });
    return new Set((result.matches ?? []).map((match) => String(match.id)));
  } catch {
    return null;
  }
}

export async function noteRoutingWrite(db: D1Database): Promise<void> {
  await bumpGeneration(db);
}
