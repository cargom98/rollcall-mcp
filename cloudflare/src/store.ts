/** D1-backed inventory store. Behavior mirrors the local SQLite Store. */
import {
  CLAIM_SAVE_NOTICE,
  generateClaimSecret,
  generateToken,
  hashToken,
  MAX_OPEN_CLAIMS,
  parseClaimSecret,
  parseToken,
  LAST_USED_THROTTLE_MS,
  requireBotTokens,
  SAVE_NOTICE,
  tokenTtlDays,
  tokensMatch,
  verificationCode,
} from "./bot-tokens";
import { embedCached, embedWithAi, type EmbedFn } from "./embeddings";
import { RollcallError } from "./errors";
import { document, qualityHints, rank, staleDays } from "./matching";
import { confirmedFromFeedback } from "./misses";
import {
  MATCH_FORMULA,
  OVERLAP_FORMULA,
  assembleMatches,
  overlapAgainstProposed,
  parseProposal,
  rankingCandidates,
  rankingRequest,
  recommend,
  resolveMatchThreshold,
} from "./precheck";
import {
  backfillRoutingIndex,
  cacheFeedbackVectors,
  cacheHealth,
  cachedFeedbackVectors,
  cachedHealth,
  ftsMatch,
  indexAgent,
  loadRoutingSnapshot,
  noteRoutingWrite,
  semanticCandidates,
} from "./routing-index";
import { blast, blastWeights, overlaps, tokenize } from "./similarity";
import type { AgentRecord, Role, Routine } from "./types";
import * as v from "./validation";

const LIST_FIELDS = new Set<string>(v.LIST_FIELDS);
const AGENT_COLUMNS = [
  "agent_id", "name", "purpose", "owner", "section", "connectors", "accounts",
  "routines", "data_classes", "can_send_external", "can_spend", "review_by",
  "status", "registered_at", "updated_at", "last_heartbeat",
  "example_requests", "keywords", "does_not_handle",
] as const;

type AgentRow = Record<string, unknown>;

function dump(value: unknown): string {
  return JSON.stringify(value);
}

function encode(key: string, value: unknown): unknown {
  if (LIST_FIELDS.has(key)) return dump(value);
  if (key === "can_send_external" || key === "can_spend") return value ? 1 : 0;
  return value;
}

function decode(row: AgentRow): AgentRecord {
  const result = { ...row } as Record<string, unknown>;
  delete result.bot_token_hash;
  delete result.bot_token_issued_at;
  delete result.bot_token_revoked_at;
  delete result.bot_token_last_used_at;
  delete result.bot_token_expires_at;
  for (const key of v.LIST_FIELDS) {
    result[key] = result[key] != null ? JSON.parse(String(result[key])) : [];
  }
  result.can_send_external = Boolean(result.can_send_external);
  result.can_spend = Boolean(result.can_spend);
  return result as AgentRecord;
}

function iso(now = new Date()): string {
  // Match Python timespec=microseconds as closely as JS allows.
  const ms = now.toISOString();
  return ms.replace("Z", "000+00:00");
}

export class Store {
  db: D1Database;
  ai: Ai | null;
  embedOverride: EmbedFn | null;
  staleDaysValue: number;
  clock: () => Date;
  requireTokens: boolean;
  tokenPepper: string;
  tokenTtlDays: number;
  checkEnv: {
    ROLLCALL_CHECK_MERGE_OVERLAP?: string;
    ROLLCALL_CHECK_EXTEND_OVERLAP?: string;
    ROLLCALL_CHECK_EXTEND_MATCH?: string;
  };
  vectorize: VectorizeIndex | null;
  vectorizeEnabled: boolean;

  constructor(opts: {
    db: D1Database;
    ai?: Ai | null;
    embed?: EmbedFn | null;
    staleDays?: string;
    clock?: () => Date;
    requireBotTokens?: string;
    botTokenPepper?: string;
    botTokenTtlDays?: string;
    checkMergeOverlap?: string;
    checkExtendOverlap?: string;
    checkExtendMatch?: string;
    vectorize?: VectorizeIndex | null;
    vectorizeEnabled?: string | boolean;
  }) {
    this.db = opts.db;
    this.ai = opts.ai ?? null;
    this.embedOverride = opts.embed ?? null;
    this.staleDaysValue = staleDays(opts.staleDays);
    this.clock = opts.clock ?? (() => new Date());
    this.requireTokens = requireBotTokens(opts.requireBotTokens);
    this.tokenPepper = opts.botTokenPepper ?? "";
    this.tokenTtlDays = tokenTtlDays(opts.botTokenTtlDays);
    this.checkEnv = {
      ROLLCALL_CHECK_MERGE_OVERLAP: opts.checkMergeOverlap,
      ROLLCALL_CHECK_EXTEND_OVERLAP: opts.checkExtendOverlap,
      ROLLCALL_CHECK_EXTEND_MATCH: opts.checkExtendMatch,
    };
    this.vectorize = opts.vectorize ?? null;
    const flag = opts.vectorizeEnabled;
    this.vectorizeEnabled = flag === true || String(flag ?? "").trim().toLowerCase() === "true";
  }

  embedFn(): EmbedFn {
    return this.embedOverride ?? (this.ai ? (batch) => embedWithAi(this.ai!, batch) : async () => null);
  }

  async indexRecord(record: AgentRecord): Promise<void> {
    await indexAgent(this.db, record, this.embedFn(), this.stamp(), this.vectorizeEnabled ? this.vectorize : null);
  }

  now(): Date {
    return this.clock();
  }

  stamp(): string {
    return iso(this.now());
  }

  async audit(role: Role, agentId: string, action: string, changes: unknown): Promise<void> {
    await this.db
      .prepare(
        "INSERT INTO audit_log(timestamp, actor_role, agent_id, action, changes) VALUES (?, ?, ?, ?, ?)",
      )
      .bind(this.stamp(), role === "admin" ? "admin" : "agent", agentId, action, dump(changes))
      .run();
  }

  async get(aid: string): Promise<AgentRecord> {
    const id = v.agentId(aid);
    const row = await this.db.prepare("SELECT * FROM agents WHERE agent_id = ?").bind(id).first<AgentRow>();
    if (!row) throw new RollcallError("Agent is not registered.");
    return decode(row);
  }

  async all(): Promise<AgentRecord[]> {
    const rows = await this.db.prepare("SELECT * FROM agents ORDER BY section, name, agent_id").all<AgentRow>();
    return (rows.results ?? []).map(decode);
  }

  async apply(old: AgentRecord, fields: Record<string, unknown>, actor: Role, action: string): Promise<AgentRecord> {
    const changes: Record<string, { old: unknown; new: unknown }> = {};
    for (const [k, value] of Object.entries(fields)) {
      if (JSON.stringify((old as Record<string, unknown>)[k]) !== JSON.stringify(value)) {
        changes[k] = { old: (old as Record<string, unknown>)[k], new: value };
      }
    }
    if (!Object.keys(changes).length) return old;
    const stamp = this.stamp();
    const values = { ...fields };
    if (action !== "heartbeat") values.updated_at = stamp;
    const assignments = Object.keys(values).map((key) => `${key} = ?`).join(", ");
    await this.db
      .prepare(`UPDATE agents SET ${assignments} WHERE agent_id = ?`)
      .bind(...Object.entries(values).map(([k, value]) => encode(k, value)), old.agent_id)
      .run();
    await this.audit(actor, old.agent_id, action, changes);
    const record = await this.get(old.agent_id);
    if (action !== "heartbeat") await this.indexRecord(record);
    return record;
  }

  async register(
    aid: string,
    fields: Record<string, unknown>,
    actor: Role = "connector",
    lockActive = false,
  ): Promise<Record<string, unknown>> {
    const id = v.agentId(aid);
    if ("status" in fields) throw new RollcallError("status: only the owner can change status.");
    const data = v.profileFields(fields);
    const missing = v.REQUIRED_FIELDS.filter((k) => !(k in data));
    if (missing.length) throw new RollcallError(`Missing required fields: ${missing.join(", ")}.`);
    const existing = await this.db.prepare("SELECT 1 FROM agents WHERE agent_id = ?").bind(id).first();
    if (existing) {
      const current = await this.get(id);
      if (lockActive && current.status === "active") {
        return this.queueChange(current, data, actor, "register_update");
      }
      const record = await this.apply(current, data, actor, "register_update");
      return { created: false, agent: record, quality_hints: qualityHints(record) };
    }
    const stamp = this.stamp();
    const review = new Date(this.now().getTime() + 90 * 86400000).toISOString().slice(0, 10);
    const profile: Record<string, unknown> = {
      connectors: [],
      accounts: [],
      routines: [],
      data_classes: [],
      example_requests: [],
      keywords: [],
      does_not_handle: [],
      can_send_external: false,
      can_spend: false,
      review_by: review,
      ...data,
    };
    const record: Record<string, unknown> = {
      agent_id: id,
      ...profile,
      status: "pending",
      registered_at: stamp,
      updated_at: stamp,
      last_heartbeat: stamp,
    };
    const placeholders = AGENT_COLUMNS.map(() => "?").join(", ");
    await this.db
      .prepare(`INSERT INTO agents (${AGENT_COLUMNS.join(", ")}) VALUES (${placeholders})`)
      .bind(...AGENT_COLUMNS.map((k) => encode(k, record[k])))
      .run();
    const changes: Record<string, unknown> = {};
    for (const k of AGENT_COLUMNS) changes[k] = { old: null, new: record[k] };
    await this.audit(actor, id, "create", changes);
    await this.indexRecord({
      ...(record as unknown as AgentRecord),
      example_requests: (record.example_requests as string[]) ?? [],
      keywords: (record.keywords as string[]) ?? [],
      does_not_handle: (record.does_not_handle as string[]) ?? [],
    });
    const token = await this.issueToken(id, actor);
    const stored = await this.get(id);
    return {
      created: true,
      agent: stored,
      quality_hints: qualityHints(stored),
      bot_token: token,
      bot_token_notice: SAVE_NOTICE,
    };
  }

  async update(
    aid: string,
    fields: Record<string, unknown>,
    actor: Role = "connector",
    lockActive = false,
  ): Promise<Record<string, unknown>> {
    const id = v.agentId(aid);
    if ("status" in fields) throw new RollcallError("status: only the owner can change status.");
    const data = v.profileFields(fields);
    if (!Object.keys(data).length) throw new RollcallError("Provide at least one field to update.");
    const current = await this.get(id);
    if (lockActive && current.status === "active") {
      return this.queueChange(current, data, actor, "update");
    }
    const record = await this.apply(current, data, actor, "update");
    return { ...record, quality_hints: qualityHints(record) };
  }

  private diff(old: AgentRecord, fields: Record<string, unknown>): Record<string, { old: unknown; new: unknown }> {
    const changes: Record<string, { old: unknown; new: unknown }> = {};
    for (const [k, value] of Object.entries(fields)) {
      if (JSON.stringify((old as Record<string, unknown>)[k]) !== JSON.stringify(value)) {
        changes[k] = { old: (old as Record<string, unknown>)[k], new: value };
      }
    }
    return changes;
  }

  async queueChange(
    old: AgentRecord,
    fields: Record<string, unknown>,
    actor: Role,
    action: string,
  ): Promise<Record<string, unknown>> {
    const changes = this.diff(old, fields);
    if (!Object.keys(changes).length) {
      return { queued: false, agent: old, quality_hints: qualityHints(old) };
    }
    const stamp = this.stamp();
    await this.db
      .prepare(
        "UPDATE pending_agent_changes SET status = 'superseded', resolved_at = ?, resolved_by = ? WHERE agent_id = ? AND status = 'pending'",
      )
      .bind(stamp, actor, old.agent_id)
      .run();
    const inserted = await this.db
      .prepare(
        `INSERT INTO pending_agent_changes(agent_id, requested_by, changes, proposed, created_at, status)
         VALUES (?, ?, ?, ?, ?, 'pending')`,
      )
      .bind(old.agent_id, actor, dump(changes), dump(fields), stamp)
      .run();
    await this.audit(actor, old.agent_id, "queue_change", { action, changes });
    return {
      queued: true,
      change_id: inserted.meta.last_row_id,
      agent_id: old.agent_id,
      status: old.status,
      changes,
    };
  }

  async listPendingChanges(status = "pending"): Promise<Record<string, unknown>[]> {
    const wanted = v.choice(status, "status", ["pending", "approved", "rejected", "superseded"]);
    const rows = await this.db
      .prepare(
        "SELECT id, agent_id, requested_by, changes, proposed, created_at, status, resolved_at, resolved_by FROM pending_agent_changes WHERE status = ? ORDER BY id",
      )
      .bind(wanted)
      .all<{
        id: number;
        agent_id: string;
        requested_by: string;
        changes: string;
        proposed: string;
        created_at: string;
        status: string;
        resolved_at: string | null;
        resolved_by: string | null;
      }>();
    return (rows.results ?? []).map((row) => ({
      ...row,
      changes: JSON.parse(row.changes),
      proposed: JSON.parse(row.proposed),
    }));
  }

  async resolvePendingChange(changeId: number, decision: "approved" | "rejected"): Promise<Record<string, unknown>> {
    const row = await this.db
      .prepare("SELECT * FROM pending_agent_changes WHERE id = ?")
      .bind(changeId)
      .first<{
        id: number;
        agent_id: string;
        changes: string;
        proposed: string;
        status: string;
      }>();
    if (!row) throw new RollcallError("Pending change was not found.");
    if (row.status !== "pending") throw new RollcallError("Pending change is already resolved.");
    const stamp = this.stamp();
    if (decision === "rejected") {
      await this.db
        .prepare(
          "UPDATE pending_agent_changes SET status = 'rejected', resolved_at = ?, resolved_by = 'admin' WHERE id = ?",
        )
        .bind(stamp, changeId)
        .run();
      await this.audit("admin", row.agent_id, "reject_change", { change_id: changeId, changes: JSON.parse(row.changes) });
      return { change_id: changeId, status: "rejected", agent_id: row.agent_id };
    }
    const proposed = JSON.parse(row.proposed) as Record<string, unknown>;
    const record = await this.apply(await this.get(row.agent_id), proposed, "admin", "approve_change");
    await this.db
      .prepare(
        "UPDATE pending_agent_changes SET status = 'approved', resolved_at = ?, resolved_by = 'admin' WHERE id = ?",
      )
      .bind(stamp, changeId)
      .run();
    return { change_id: changeId, status: "approved", agent: record };
  }

  async heartbeat(aid: string, actor: Role = "connector"): Promise<Record<string, unknown>> {
    const id = v.agentId(aid);
    const record = await this.apply(await this.get(id), { last_heartbeat: this.stamp() }, actor, "heartbeat");
    return { agent_id: id, status: record.status, last_heartbeat: record.last_heartbeat };
  }

  async reportUsage(
    aid: string,
    connector: string,
    tool: string,
    count: unknown = 1,
    outcome: unknown = undefined,
    errorKind: unknown = undefined,
    actor: Role = "connector",
  ): Promise<Record<string, unknown>> {
    const id = v.agentId(aid);
    const conn = v.text(connector, "connector");
    const toolName = v.text(tool, "tool");
    const n = v.integer(count, "count", 1, v.MAX_COUNT);
    let outcomeValue: string | null = null;
    let errorValue: string | null = null;
    if (outcome !== undefined && outcome !== null) outcomeValue = v.choice(outcome, "outcome", ["ok", "error"]);
    if (errorKind !== undefined && errorKind !== null) {
      errorValue = v.text(errorKind, "error_kind");
      if (outcomeValue !== "error") throw new RollcallError("error_kind: only allowed when outcome is error.");
    }
    await this.get(id);
    const stamp = this.stamp();
    await this.db
      .prepare(
        `INSERT INTO usage(agent_id, connector, tool, count, first_used, last_used)
         VALUES (?, ?, ?, ?, ?, ?)
         ON CONFLICT(agent_id, connector, tool) DO UPDATE SET
           count = usage.count + excluded.count,
           last_used = excluded.last_used`,
      )
      .bind(id, conn, toolName, n, stamp, stamp)
      .run();
    if (outcomeValue) {
      await this.db
        .prepare(
          `INSERT INTO usage_outcomes(agent_id, connector, tool, count, outcome, error_kind, reported_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)`,
        )
        .bind(id, conn, toolName, n, outcomeValue, errorValue, stamp)
        .run();
      await this.audit(actor, id, "report_usage", {
        connector: conn, tool: toolName, count: n, outcome: outcomeValue, error_kind: errorValue,
      });
    }
    const row = await this.db
      .prepare("SELECT * FROM usage WHERE agent_id = ? AND connector = ? AND tool = ?")
      .bind(id, conn, toolName)
      .first<Record<string, unknown>>();
    const result = { ...(row ?? {}) };
    if (outcomeValue) {
      result.outcome = outcomeValue;
      result.error_kind = errorValue;
    }
    return result;
  }

  async setStatus(aid: string, status: "active" | "rejected" | "retired"): Promise<AgentRecord> {
    const id = v.agentId(aid);
    if (status !== "retired") {
      const action = { active: "approve", rejected: "reject", retired: "retire" }[status];
      return this.apply(await this.get(id), { status }, "admin", action);
    }
    const current = await this.get(id);
    const stamp = this.stamp();
    const row = await this.db
      .prepare("SELECT bot_token_hash FROM agents WHERE agent_id = ?")
      .bind(id)
      .first<{ bot_token_hash: string | null }>();
    const statements: D1PreparedStatement[] = [];
    if (current.status !== "retired") {
      statements.push(
        this.db
          .prepare("UPDATE agents SET status = 'retired', updated_at = ? WHERE agent_id = ?")
          .bind(stamp, id),
      );
    }
    if (row?.bot_token_hash) {
      statements.push(
        this.db
          .prepare(
            "UPDATE agents SET bot_token_hash = NULL, bot_token_revoked_at = ?, bot_token_expires_at = NULL WHERE agent_id = ?",
          )
          .bind(stamp, id),
      );
    }
    statements.push(
      this.db
        .prepare(
          "UPDATE bot_claims SET status = 'rejected', resolved_at = ?, resolved_by = 'admin' WHERE agent_id = ? AND status IN ('pending', 'approved')",
        )
        .bind(stamp, id),
    );
    await this.db.batch(statements);
    if (current.status !== "retired") {
      await this.audit("admin", id, "retire", { status: { old: current.status, new: "retired" } });
    }
    return this.get(id);
  }

  async myRecord(aid: string): Promise<Record<string, unknown>> {
    const record = await this.get(aid);
    return { ...record, quality_hints: qualityHints(record) };
  }

  async routeFeedback(aid: string, request: string, outcome: string, actor: Role = "connector"): Promise<Record<string, unknown>> {
    const id = v.agentId(aid);
    const req = v.text(request, "request");
    const out = v.choice(outcome, "outcome", ["mine", "not_mine", "partial"]);
    const record = await this.get(id);
    const stamp = this.stamp();
    const inserted = await this.db
      .prepare("INSERT INTO route_feedback(agent_id, request, outcome, created_at) VALUES (?, ?, ?, ?)")
      .bind(id, req, out, stamp)
      .run();
    await this.audit(actor, id, "route_feedback", { request: req, outcome: out });
    await noteRoutingWrite(this.db);
    return {
      feedback_id: inserted.meta.last_row_id,
      agent_id: id,
      name: record.name,
      outcome: out,
      recorded_at: stamp,
    };
  }

  async feedback(): Promise<{ agent_id: string; request: string; outcome: string; created_at: string }[]> {
    const rows = await this.db
      .prepare("SELECT agent_id, request, outcome, created_at FROM route_feedback ORDER BY id")
      .all<{ agent_id: string; request: string; outcome: string; created_at: string }>();
    return rows.results ?? [];
  }

  async health(days = 7): Promise<Record<string, { errors: number; total: number }>> {
    const cutoff = iso(new Date(this.now().getTime() - days * 86400000));
    const rows = await this.db
      .prepare(
        `SELECT agent_id,
                SUM(CASE WHEN outcome = 'error' THEN count ELSE 0 END) AS errors,
                SUM(count) AS total
         FROM usage_outcomes WHERE reported_at >= ? GROUP BY agent_id`,
      )
      .bind(cutoff)
      .all<{ agent_id: string; errors: number; total: number }>();
    const health: Record<string, { errors: number; total: number }> = {};
    for (const row of rows.results ?? []) health[row.agent_id] = { errors: row.errors, total: row.total };
    return health;
  }

  async detail(aid: string): Promise<Record<string, unknown>> {
    const id = v.agentId(aid);
    const record = await this.get(id);
    const usage = await this.db
      .prepare("SELECT * FROM usage WHERE agent_id = ? ORDER BY connector, tool")
      .bind(id)
      .all();
    const auditRows = await this.db
      .prepare("SELECT * FROM audit_log WHERE agent_id = ? ORDER BY id DESC LIMIT 100")
      .bind(id)
      .all<Record<string, unknown>>();
    const recent = (auditRows.results ?? []).map((r) => ({ ...r, changes: JSON.parse(String(r.changes)) }));
    return { agent: record, usage: usage.results ?? [], recent_audit: recent };
  }

  /** issued, revoked, or none for each agent. Never returns hashes or token values. */
  async tokenStates(): Promise<Record<string, "issued" | "revoked" | "none">> {
    const rows = await this.db
      .prepare("SELECT agent_id, bot_token_hash, bot_token_revoked_at FROM agents")
      .all<{ agent_id: string; bot_token_hash: string | null; bot_token_revoked_at: string | null }>();
    const states: Record<string, "issued" | "revoked" | "none"> = {};
    for (const row of rows.results ?? []) {
      if (row.bot_token_hash) states[row.agent_id] = "issued";
      else if (row.bot_token_revoked_at) states[row.agent_id] = "revoked";
      else states[row.agent_id] = "none";
    }
    return states;
  }

  async listAgents(status?: string | null, section?: string | null): Promise<AgentRecord[]> {
    const clauses: string[] = [];
    const params: string[] = [];
    if (status != null) {
      params.push(v.choice(status, "status", v.STATUSES));
      clauses.push("status = ?");
    }
    if (section != null) {
      params.push(v.text(section, "section"));
      clauses.push("section = ? COLLATE NOCASE");
    }
    const where = clauses.length ? " WHERE " + clauses.join(" AND ") : "";
    const rows = await this.db
      .prepare("SELECT * FROM agents" + where + " ORDER BY section, name, agent_id")
      .bind(...params)
      .all<AgentRow>();
    return (rows.results ?? []).map(decode);
  }

  async summary(agents?: AgentRecord[]): Promise<Record<string, unknown>> {
    const everyone = agents ?? (await this.listAgents());
    const byStatus: Record<string, number> = { pending: 0, active: 0, rejected: 0, retired: 0 };
    const bySection: Record<string, number> = {};
    const cutoff = new Date(this.now().getTime() - this.staleDaysValue * 86400000);
    let stale = 0;
    for (const agent of everyone) {
      byStatus[agent.status] = (byStatus[agent.status] ?? 0) + 1;
      bySection[agent.section] = (bySection[agent.section] ?? 0) + 1;
      if (agent.status !== "retired" && new Date(agent.last_heartbeat) < cutoff) stale += 1;
    }
    const sections = Object.fromEntries(
      Object.entries(bySection).sort((a, b) => a[0].toLowerCase().localeCompare(b[0].toLowerCase())),
    );
    return {
      total: everyone.length,
      by_status: byStatus,
      by_section: sections,
      stale_count: stale,
      stale_days: this.staleDaysValue,
      pending_approvals: byStatus.pending ?? 0,
    };
  }

  async embedTexts(texts: string[]): Promise<number[][] | null> {
    const embed: EmbedFn =
      this.embedOverride ??
      (this.ai ? (batch) => embedWithAi(this.ai!, batch) : async () => null);
    return embedCached(this.db, texts, embed, this.stamp());
  }

  async whoHandles(request: string, mode: "auto" | "lexical" | "hybrid" = "auto"): Promise<Record<string, unknown>> {
    const req = v.text(request, "request");
    await backfillRoutingIndex(
      this.db,
      this.embedFn(),
      this.stamp(),
      this.vectorizeEnabled ? this.vectorize : null,
    );
    const snapshot = await loadRoutingSnapshot(this.db);
    const health = cachedHealth() ?? await this.health();
    cacheHealth(health);
    const ftsHits = await ftsMatch(this.db, req);
    let agents = snapshot.agents;
    let stored = snapshot.stored;
    let vectors: number[][] | null = null;
    if (mode !== "lexical") {
      const queryVec = await this.embedTexts([req]);
      let feedbackVecs = cachedFeedbackVectors();
      if (feedbackVecs === undefined) {
        feedbackVecs = snapshot.feedback.length
          ? await this.embedTexts(snapshot.feedback.map((f) => f.request))
          : [];
        cacheFeedbackVectors(feedbackVecs);
      }
      const queryAndFeedback = queryVec && feedbackVecs ? [...queryVec, ...feedbackVecs] : queryVec;
      const ready = agents.every((agent) => stored[agent.agent_id]?.document);
      if (queryAndFeedback && ready) {
        vectors = queryAndFeedback;
      } else {
        const fallback = [req];
        for (const agent of agents) {
          fallback.push(document(agent));
          fallback.push(...(agent.example_requests ?? []));
        }
        fallback.push(...snapshot.feedback.map((f) => f.request));
        vectors = await this.embedTexts(fallback);
        stored = {};
      }
      if (this.vectorizeEnabled && this.vectorize && vectors?.[0] && agents.length > 100) {
        const semantic = await semanticCandidates(this.vectorize, vectors[0], 50);
        if (semantic) {
          const keep = new Set<string>([...(ftsHits ?? []), ...semantic]);
          agents = agents.filter((agent) => keep.has(agent.agent_id));
        }
      }
    }
    return rank({
      agents,
      request: req,
      vectors,
      feedback: snapshot.feedback,
      health,
      now: this.now(),
      mode: mode === "hybrid" && !vectors ? "auto" : mode,
      staleDays: this.staleDaysValue,
      stored: Object.keys(stored).length ? stored : null,
      ftsHits,
    });
  }

  async rankAgents(
    agents: AgentRecord[],
    request: string,
    mode: "auto" | "lexical" | "hybrid" = "auto",
  ): Promise<Record<string, unknown>> {
    const feedback = await this.feedback();
    const health = await this.health();
    let vectors: number[][] | null = null;
    if (mode !== "lexical") {
      const active = agents.filter((a) => a.status === "active");
      const texts = [request];
      for (const agent of active) {
        texts.push(document(agent));
        texts.push(...(agent.example_requests ?? []));
      }
      texts.push(...feedback.map((f) => f.request));
      vectors = active.length ? await this.embedTexts(texts) : await this.embedTexts([request]);
    }
    return rank({
      agents,
      request,
      vectors,
      feedback,
      health,
      now: this.now(),
      mode: mode === "hybrid" && !vectors ? "auto" : mode,
      staleDays: this.staleDaysValue,
    });
  }

  async checkNewAgent(args: Record<string, unknown>): Promise<Record<string, unknown>> {
    const proposal = parseProposal(
      {
        name: args.name,
        description: args.description,
        handles: args.handles,
        does_not_handle: args.does_not_handle,
        merge_threshold: args.merge_threshold,
        extend_threshold: args.extend_threshold,
        match_threshold: args.match_threshold,
      },
      this.checkEnv,
    );
    const request = rankingRequest(proposal);
    const agents = await this.all();
    const records = new Map(
      agents.filter((a) => a.status === "active" || a.status === "pending").map((a) => [a.agent_id, a]),
    );
    const ranked = await this.rankAgents(rankingCandidates(agents), request);
    const overlapById = overlapAgainstProposed(agents, proposal);
    const extra: Record<string, unknown>[] = [];
    const rankedIds = new Set(((ranked.matches as { agent_id: string }[]) ?? []).map((m) => m.agent_id));
    for (const [aid, overlap] of Object.entries(overlapById)) {
      if (rankedIds.has(aid) || Number(overlap.score ?? 0) < proposal.extend_overlap) continue;
      const agent = records.get(aid);
      if (!agent) continue;
      const one = await this.rankAgents(rankingCandidates([agent]), request);
      extra.push(...((one.matches as Record<string, unknown>[]) ?? []));
    }
    const matches = assembleMatches(
      (ranked.matches as Record<string, unknown>[]) ?? [],
      extra,
      records,
      overlapById,
      proposal.extend_overlap,
    );
    const matching = String(ranked.matching ?? "lexical");
    const extendMatch = resolveMatchThreshold(proposal.extend_match, matching);
    const decision = recommend(matches, {
      merge_overlap: proposal.merge_overlap,
      extend_overlap: proposal.extend_overlap,
      extend_match: extendMatch,
    });
    const result: Record<string, unknown> = {
      proposed: {
        name: proposal.name,
        description: proposal.description,
        handles: proposal.handles,
        does_not_handle: proposal.does_not_handle,
      },
      matching,
      match_formula: MATCH_FORMULA,
      overlap_formula: OVERLAP_FORMULA,
      thresholds: {
        merge_overlap: proposal.merge_overlap,
        extend_overlap: proposal.extend_overlap,
        extend_match: extendMatch,
      },
      matches,
      ...decision,
    };
    if (ranked.matching_note) result.matching_note = ranked.matching_note;
    return result;
  }

  async findOverlaps(threshold: unknown = 0.5): Promise<Record<string, unknown>> {
    if (typeof threshold !== "number" || !Number.isFinite(threshold) || threshold < 0 || threshold > 1) {
      throw new RollcallError("threshold: must be a number from 0 to 1.");
    }
    const agents = await this.listAgents();
    const pairs = overlaps(agents, threshold);
    const records = new Map(agents.map((a) => [a.agent_id, a]));
    for (const pair of pairs) {
      const a = records.get((pair.agent_a as { agent_id: string }).agent_id)!;
      const b = records.get((pair.agent_b as { agent_id: string }).agent_id)!;
      pair.shared_terms = [...new Set(tokenize(a.purpose + " " + a.name))].filter((t) =>
        new Set(tokenize(b.purpose + " " + b.name)).has(t),
      ).sort();
      const p = pair.purpose_similarity as number;
      const c = pair.access_jaccard as number;
      const names = `${a.name} and ${b.name}`;
      if (p >= 0.6 && c >= 0.5) {
        pair.recommendation = "merge";
        pair.why = `${names} describe nearly the same job and share most of their connectors and accounts.`;
      } else if (p >= 0.35 || c >= 0.5) {
        pair.recommendation = "split responsibilities";
        pair.why =
          `${names} overlap on ` +
          (p >= 0.35 ? "purpose" : "access") +
          " but not both; give each a distinct scope in its purpose and does_not_handle.";
      } else {
        pair.recommendation = "fine";
        pair.why = `${names} share little purpose or access; no change needed.`;
      }
    }
    return {
      threshold,
      formula: "0.7 * purpose TF-IDF cosine + 0.3 * Jaccard of connectors and accounts",
      overlaps: pairs,
    };
  }

  async accessVsUse(days: unknown = 30): Promise<Record<string, unknown>> {
    const window = v.integer(days, "days", 1, v.MAX_DAYS);
    const cutoff = iso(new Date(this.now().getTime() - window * 86400000));
    const agents = await this.all();
    const usage = await this.db
      .prepare("SELECT * FROM usage WHERE last_used >= ? ORDER BY agent_id, connector, tool")
      .bind(cutoff)
      .all<{ agent_id: string; connector: string }>();
    const byAgent = new Map<string, { connector: string }[]>();
    for (const item of usage.results ?? []) {
      const list = byAgent.get(item.agent_id) ?? [];
      list.push(item);
      byAgent.set(item.agent_id, list);
    }
    const results = [];
    for (const agent of agents) {
      if (agent.status === "retired" || agent.status === "rejected") continue;
      const declared = new Map<string, string>();
      for (const c of agent.connectors) if (!declared.has(c.toLowerCase())) declared.set(c.toLowerCase(), c);
      const used = new Map<string, string>();
      for (const item of byAgent.get(agent.agent_id) ?? []) {
        if (!used.has(item.connector.toLowerCase())) used.set(item.connector.toLowerCase(), item.connector);
      }
      const unused = [...declared.keys()].filter((k) => !used.has(k)).map((k) => declared.get(k)!).sort();
      const undeclared = [...used.keys()].filter((k) => !declared.has(k)).map((k) => used.get(k)!).sort();
      const flags = [
        ...unused.map((c) => ({ type: "unused_declared_connector", connector: c })),
        ...undeclared.map((c) => ({ type: "undeclared_connector_usage", connector: c })),
      ];
      const actions = [
        ...unused.map((c) => `Remove connector ${c} from bot ${agent.name} (declared, no use in ${window} days)`),
        ...undeclared.map((c) => `Declare connector ${c} on bot ${agent.name} (used but undeclared)`),
      ];
      results.push({
        agent_id: agent.agent_id,
        name: agent.name,
        status: agent.status,
        unused_declared_connectors: unused,
        undeclared_connector_usage: undeclared,
        flags,
        actions,
      });
    }
    return {
      days: window,
      since: cutoff,
      flagged_agents: results.filter((r) => r.flags.length).length,
      actions: results.flatMap((r) => r.actions),
      agents: results,
    };
  }

  async staleAgents(days: unknown = 14): Promise<Record<string, unknown>> {
    const window = v.integer(days, "days", 1, v.MAX_DAYS);
    const now = this.now();
    const cutoff = new Date(now.getTime() - window * 86400000);
    const results = [];
    for (const agent of await this.listAgents()) {
      if (agent.status === "retired") continue;
      const reasons: string[] = [];
      if (new Date(agent.last_heartbeat) < cutoff) reasons.push("stale_heartbeat");
      if (agent.review_by < now.toISOString().slice(0, 10)) reasons.push("review_overdue");
      if (reasons.length) {
        results.push({
          agent_id: agent.agent_id,
          name: agent.name,
          owner: agent.owner,
          section: agent.section,
          status: agent.status,
          last_heartbeat: agent.last_heartbeat,
          review_by: agent.review_by,
          reasons,
          suggested_action: staleAction(agent, reasons),
        });
      }
    }
    return { days: window, agents: results };
  }

  async blastRadius(): Promise<Record<string, unknown>> {
    const agents = [];
    for (const record of await this.listAgents()) {
      if (record.status !== "pending" && record.status !== "active") continue;
      const item = blast(record);
      item.factors = blastFactors(record, item);
      agents.push(item);
    }
    agents.sort((a, b) => (b.score as number) - (a.score as number) || String(a.agent_id).localeCompare(String(b.agent_id)));
    return { weights: blastWeights(), agents };
  }

  async exportInventory(format: unknown = "json"): Promise<Record<string, unknown>> {
    const fmt = v.choice(format, "format", ["md", "json"]);
    const agents = await this.listAgents();
    const generated = this.stamp();
    const summary = await this.summary(agents);
    const content =
      fmt === "json"
        ? JSON.stringify({ summary, generated_at: generated, agents }, null, 2)
        : markdown(agents, generated, summary);
    return { summary, format: fmt, content };
  }

  async routingMisses(days: unknown = 30): Promise<Record<string, unknown>> {
    const window = v.integer(days, "days", 1, v.MAX_DAYS);
    const cutoff = iso(new Date(this.now().getTime() - window * 86400000));
    const rows = await this.db
      .prepare(
        `SELECT f.agent_id, a.name, f.request, f.outcome, f.created_at
         FROM route_feedback f JOIN agents a ON a.agent_id = f.agent_id
         WHERE f.created_at >= ? ORDER BY f.id`,
      )
      .bind(cutoff)
      .all<{ agent_id: string; name: string; request: string; outcome: string; created_at: string }>();
    const grouped = new Map<string, { agent_id: string; name: string; not_mine_count: number; requests: { request: string; reported_at: string }[]; hint?: string }>();
    const outcomes = { mine: 0, not_mine: 0, partial: 0 };
    for (const row of rows.results ?? []) {
      outcomes[row.outcome as keyof typeof outcomes] += 1;
      if (row.outcome !== "not_mine") continue;
      const item = grouped.get(row.agent_id) ?? {
        agent_id: row.agent_id, name: row.name, not_mine_count: 0, requests: [],
      };
      item.not_mine_count += 1;
      item.requests.push({ request: row.request, reported_at: row.created_at });
      grouped.set(row.agent_id, item);
    }
    const bots = [...grouped.values()].sort(
      (a, b) => b.not_mine_count - a.not_mine_count || a.name.toLowerCase().localeCompare(b.name.toLowerCase()),
    );
    for (const bot of bots) {
      bot.hint =
        `${bot.name} was routed ${bot.not_mine_count} request(s) it said were not its own. ` +
        "Review its purpose, keywords, and example_requests, and add these requests to does_not_handle " +
        "or to the bot that actually handles them.";
    }
    return {
      days: window,
      since: cutoff,
      feedback_counts: outcomes,
      bots,
      confirmed: confirmedFromFeedback(rows.results ?? []),
    };
  }

  async confirmedRoutingMisses(days: unknown = 3650): Promise<Record<string, unknown>> {
    const window = v.integer(days, "days", 1, v.MAX_DAYS);
    const cutoff = iso(new Date(this.now().getTime() - window * 86400000));
    const rows = await this.db
      .prepare(
        `SELECT f.agent_id, a.name, f.request, f.outcome, f.created_at
         FROM route_feedback f JOIN agents a ON a.agent_id = f.agent_id
         WHERE f.created_at >= ? ORDER BY f.id`,
      )
      .bind(cutoff)
      .all<{ agent_id: string; name: string; request: string; outcome: string; created_at: string }>();
    return { days: window, since: cutoff, confirmed: confirmedFromFeedback(rows.results ?? []) };
  }

  async connectorHealth(days: unknown = 7): Promise<Record<string, unknown>> {
    const window = v.integer(days, "days", 1, v.MAX_DAYS);
    const cutoff = iso(new Date(this.now().getTime() - window * 86400000));
    const rows = await this.db
      .prepare(
        `SELECT u.agent_id, a.name, u.connector, u.outcome, u.error_kind, u.count
         FROM usage_outcomes u JOIN agents a ON a.agent_id = u.agent_id
         WHERE u.reported_at >= ? ORDER BY u.connector, a.name`,
      )
      .bind(cutoff)
      .all<{ agent_id: string; name: string; connector: string; outcome: string; error_kind: string | null; count: number }>();
    const connectors = new Map<string, {
      connector: string; ok: number; errors: number; error_kinds: Record<string, number>;
      bots: Map<string, { agent_id: string; name: string; ok: number; errors: number }>;
    }>();
    for (const row of rows.results ?? []) {
      const key = row.connector.toLowerCase();
      const item = connectors.get(key) ?? {
        connector: row.connector, ok: 0, errors: 0, error_kinds: {} as Record<string, number>, bots: new Map(),
      };
      const field = row.outcome === "error" ? "errors" : "ok";
      item[field] += row.count;
      if (row.outcome === "error" && row.error_kind) {
        item.error_kinds[row.error_kind] = (item.error_kinds[row.error_kind] ?? 0) + row.count;
      }
      const bot = item.bots.get(row.agent_id) ?? { agent_id: row.agent_id, name: row.name, ok: 0, errors: 0 };
      bot[field] += row.count;
      item.bots.set(row.agent_id, bot);
      connectors.set(key, item);
    }
    const result = [...connectors.values()]
      .sort((a, b) => b.errors - a.errors || a.connector.toLowerCase().localeCompare(b.connector.toLowerCase()))
      .map((item) => {
        const bots = [...item.bots.values()].sort((a, b) => a.name.toLowerCase().localeCompare(b.name.toLowerCase()));
        const total = item.ok + item.errors;
        let status = "healthy";
        if (item.errors && item.errors / total > 0.5) status = "failing";
        else if (item.errors) status = "degraded";
        return {
          connector: item.connector,
          ok: item.ok,
          errors: item.errors,
          status,
          error_kinds: Object.fromEntries(Object.entries(item.error_kinds).sort()),
          affected_bots: bots.filter((b) => b.errors),
          bots,
        };
      });
    return {
      days: window,
      since: cutoff,
      note: "Only usage reported with an outcome is counted. Reports without outcome are not classified.",
      connectors: result,
    };
  }

  async agentExists(aid: string): Promise<boolean> {
    const id = v.agentId(aid);
    const row = await this.db.prepare("SELECT 1 FROM agents WHERE agent_id = ?").bind(id).first();
    return Boolean(row);
  }

  async tokenHash(aid: string): Promise<string | null> {
    const row = await this.db
      .prepare("SELECT bot_token_hash FROM agents WHERE agent_id = ?")
      .bind(aid)
      .first<{ bot_token_hash: string | null }>();
    return row?.bot_token_hash ?? null;
  }

  private tokenExpiresAt(): string | null {
    if (!this.tokenTtlDays) return null;
    return iso(new Date(this.now().getTime() + this.tokenTtlDays * 86400000));
  }

  async issueToken(aid: string, actor: Role): Promise<string> {
    const token = generateToken();
    const stamp = this.stamp();
    await this.db
      .prepare(
        "UPDATE agents SET bot_token_hash = ?, bot_token_issued_at = ?, bot_token_revoked_at = NULL, bot_token_last_used_at = NULL, bot_token_expires_at = ? WHERE agent_id = ?",
      )
      .bind(await hashToken(token, this.tokenPepper), stamp, this.tokenExpiresAt(), aid)
      .run();
    await this.audit(actor, aid, "bot_token_issue", { issued: true });
    return token;
  }

  private async touchTokenUse(aid: string, lastUsed: string | null): Promise<void> {
    if (lastUsed) {
      const previous = Date.parse(lastUsed);
      if (Number.isFinite(previous) && this.now().getTime() - previous < LAST_USED_THROTTLE_MS) {
        return;
      }
    }
    await this.db
      .prepare("UPDATE agents SET bot_token_last_used_at = ? WHERE agent_id = ?")
      .bind(this.stamp(), aid)
      .run();
  }

  async authorizeBotToken(
    aid: string,
    token: unknown,
    tool: string,
    actor: Role,
  ): Promise<void> {
    const id = v.agentId(aid);
    let parsed: string | null = null;
    let invalid = false;
    if (token !== undefined && token !== null) {
      try {
        parsed = parseToken(token);
      } catch {
        invalid = true;
      }
    }
    const row = await this.db
      .prepare(
        "SELECT bot_token_hash, bot_token_revoked_at, bot_token_expires_at, bot_token_last_used_at FROM agents WHERE agent_id = ?",
      )
      .bind(id)
      .first<{
        bot_token_hash: string | null;
        bot_token_revoked_at: string | null;
        bot_token_expires_at: string | null;
        bot_token_last_used_at: string | null;
      }>();
    if (!row) throw new RollcallError("Agent is not registered.");
    const stored = row.bot_token_hash;
    let reason: string | null = null;
    if (stored) {
      if (!parsed) reason = invalid ? "mismatch" : "missing";
      else if (!(await tokensMatch(parsed, stored, this.tokenPepper))) reason = "mismatch";
      else if (row.bot_token_expires_at && Date.parse(row.bot_token_expires_at) <= this.now().getTime()) {
        reason = "expired";
      }
    } else if (row.bot_token_revoked_at || this.requireTokens) {
      reason = !parsed && !invalid ? "unclaimed" : "mismatch";
    }
    if (!reason) {
      if (stored && parsed) await this.touchTokenUse(id, row.bot_token_last_used_at);
      return;
    }
    await this.audit(actor, id, "bot_token", { decision: "denied_bot_token", tool, reason });
    throw new RollcallError("bot_token is required and must match this agent.");
  }

  async claimAgent(aid: string, note: string, actor: Role = "connector"): Promise<Record<string, unknown>> {
    const id = v.agentId(aid);
    const text = v.text(note, "note");
    await this.get(id);
    if (await this.tokenHash(id)) throw new RollcallError("This agent already has a bot token.");
    const open = await this.db
      .prepare("SELECT COUNT(*) AS n FROM bot_claims WHERE agent_id = ? AND status IN ('pending', 'approved')")
      .bind(id)
      .first<{ n: number }>();
    if ((open?.n ?? 0) >= MAX_OPEN_CLAIMS) {
      throw new RollcallError("This agent already has the maximum number of open claims.");
    }
    const secret = generateClaimSecret();
    const code = await verificationCode(secret);
    const stamp = this.stamp();
    const inserted = await this.db
      .prepare(
        "INSERT INTO bot_claims(agent_id, note, kind, status, created_at, claim_secret_hash, verification_code) VALUES (?, ?, 'claim', 'pending', ?, ?, ?)",
      )
      .bind(id, text, stamp, await hashToken(secret, this.tokenPepper), code)
      .run();
    await this.audit(actor, id, "claim_agent", {
      claim_id: inserted.meta.last_row_id,
      kind: "claim",
      verification_code: code,
    });
    return {
      claim_id: inserted.meta.last_row_id,
      agent_id: id,
      status: "pending",
      kind: "claim",
      claim_secret: secret,
      verification_code: code,
      claim_secret_notice: CLAIM_SAVE_NOTICE,
    };
  }

  async listClaims(status = "pending"): Promise<Record<string, unknown>[]> {
    const wanted = v.choice(status, "status", ["pending", "approved", "rejected", "collected"]);
    const rows = await this.db
      .prepare(
        "SELECT id, agent_id, note, kind, status, verification_code, created_at, resolved_at, resolved_by, collected_at FROM bot_claims WHERE status = ? ORDER BY id",
      )
      .bind(wanted)
      .all<Record<string, unknown>>();
    return rows.results ?? [];
  }

  async resolveClaim(claimId: number, decision: "approved" | "rejected"): Promise<Record<string, unknown>> {
    const id = v.integer(claimId, "claim_id", 1, 1_000_000_000);
    const row = await this.db
      .prepare("SELECT * FROM bot_claims WHERE id = ?")
      .bind(id)
      .first<{ id: number; agent_id: string; kind: string; status: string; claim_secret_hash: string | null }>();
    if (!row) throw new RollcallError("Claim was not found.");
    if (row.status !== "pending") throw new RollcallError("Claim is already resolved.");
    if (decision === "approved" && (await this.tokenHash(row.agent_id))) {
      throw new RollcallError("This agent already has a bot token.");
    }
    if (decision === "approved" && !row.claim_secret_hash) {
      throw new RollcallError("Claim is missing a collect secret.");
    }
    const stamp = this.stamp();
    await this.db
      .prepare("UPDATE bot_claims SET status = ?, resolved_at = ?, resolved_by = 'admin' WHERE id = ?")
      .bind(decision, stamp, id)
      .run();
    if (decision === "approved") {
      await this.db
        .prepare(
          "UPDATE bot_claims SET status = 'rejected', resolved_at = ?, resolved_by = 'admin' WHERE agent_id = ? AND id != ? AND status IN ('pending', 'approved')",
        )
        .bind(stamp, row.agent_id, id)
        .run();
    }
    await this.audit("admin", row.agent_id, decision === "approved" ? "approve_claim" : "reject_claim", {
      claim_id: id,
      kind: row.kind,
    });
    return { claim_id: id, agent_id: row.agent_id, status: decision, kind: row.kind };
  }

  async collectToken(
    aid: string,
    claimId: number,
    claimSecret: unknown,
    actor: Role = "connector",
  ): Promise<Record<string, unknown>> {
    const id = v.agentId(aid);
    const cid = v.integer(claimId, "claim_id", 1, 1_000_000_000);
    let parsed: string | null = null;
    let invalid = false;
    if (claimSecret !== undefined && claimSecret !== null) {
      try {
        parsed = parseClaimSecret(claimSecret);
      } catch {
        invalid = true;
      }
    }
    const agent = await this.get(id);
    if (agent.status === "retired") throw new RollcallError("Retired agents cannot collect a bot token.");
    const row = await this.db
      .prepare("SELECT * FROM bot_claims WHERE id = ?")
      .bind(cid)
      .first<{
        id: number;
        agent_id: string;
        kind: string;
        status: string;
        claim_secret_hash: string | null;
      }>();
    let reason: string | null = null;
    if (!row || row.agent_id !== id) reason = "missing_claim";
    else if (!row.claim_secret_hash) reason = "missing_secret";
    else if (!parsed) reason = invalid ? "mismatch" : "missing";
    else if (!(await tokensMatch(parsed, row.claim_secret_hash, this.tokenPepper))) reason = "mismatch";
    else if (row.status === "collected") throw new RollcallError("This token was already collected.");
    else if (row.status !== "approved") throw new RollcallError("Claim is not approved.");
    else if (await this.tokenHash(id)) throw new RollcallError("This agent already has a bot token.");
    if (reason) {
      await this.audit(actor, id, "claim_secret", {
        decision: "denied_claim_secret",
        claim_id: cid,
        reason,
      });
      throw new RollcallError("claim_secret is required and must match this claim.");
    }
    const stamp = this.stamp();
    const claimed = await this.db
      .prepare(
        "UPDATE bot_claims SET status = 'collected', collected_at = ? WHERE id = ? AND agent_id = ? AND status = 'approved'",
      )
      .bind(stamp, cid, id)
      .run();
    if ((claimed.meta.changes ?? 0) !== 1) {
      throw new RollcallError("This token was already collected.");
    }
    const token = await this.issueToken(id, actor);
    await this.audit(actor, id, "collect_token", { claim_id: cid, kind: row!.kind });
    return { agent_id: id, claim_id: cid, bot_token: token, bot_token_notice: SAVE_NOTICE };
  }

  async reissueBotToken(aid: string): Promise<Record<string, unknown>> {
    const id = v.agentId(aid);
    await this.get(id);
    const stamp = this.stamp();
    await this.db
      .prepare(
        "UPDATE agents SET bot_token_hash = NULL, bot_token_revoked_at = ?, bot_token_expires_at = NULL WHERE agent_id = ?",
      )
      .bind(stamp, id)
      .run();
    await this.db
      .prepare(
        "UPDATE bot_claims SET status = 'rejected', resolved_at = ?, resolved_by = 'admin' WHERE agent_id = ? AND status IN ('pending', 'approved')",
      )
      .bind(stamp, id)
      .run();
    await this.audit("admin", id, "reissue_bot_token", { revoked: true });
    return {
      agent_id: id,
      revoked: true,
      next: "The bot must call claim_agent, wait for owner approval, then collect_token with its claim_secret.",
    };
  }

  async revokeBotToken(aid: string): Promise<Record<string, unknown>> {
    const id = v.agentId(aid);
    await this.get(id);
    const stamp = this.stamp();
    await this.db
      .prepare(
        "UPDATE agents SET bot_token_hash = NULL, bot_token_revoked_at = ?, bot_token_expires_at = NULL WHERE agent_id = ?",
      )
      .bind(stamp, id)
      .run();
    await this.db
      .prepare(
        "UPDATE bot_claims SET status = 'rejected', resolved_at = ?, resolved_by = 'admin' WHERE agent_id = ? AND status IN ('pending', 'approved')",
      )
      .bind(stamp, id)
      .run();
    await this.audit("admin", id, "revoke_bot_token", { revoked: true });
    return { agent_id: id, revoked: true };
  }

  async tokenHygiene(days: unknown = 30): Promise<Record<string, unknown>> {
    const window = v.integer(days, "days", 1, v.MAX_DAYS);
    const now = this.now();
    const cutoff = new Date(now.getTime() - window * 86400000);
    const rows = await this.db
      .prepare(
        `SELECT agent_id, name, owner, section, status,
                bot_token_hash, bot_token_issued_at, bot_token_last_used_at, bot_token_expires_at
         FROM agents`,
      )
      .all<{
        agent_id: string;
        name: string;
        owner: string;
        section: string;
        status: string;
        bot_token_hash: string | null;
        bot_token_issued_at: string | null;
        bot_token_last_used_at: string | null;
        bot_token_expires_at: string | null;
      }>();
    const tokens: Record<string, unknown>[] = [];
    const unused: Record<string, unknown>[] = [];
    const missing: Record<string, unknown>[] = [];
    for (const row of rows.results ?? []) {
      if (row.bot_token_hash) {
        const lastUsed = row.bot_token_last_used_at;
        const issued = row.bot_token_issued_at;
        const activity = lastUsed || issued;
        const unusedFlag = !activity || Date.parse(activity) < cutoff.getTime();
        const expires = row.bot_token_expires_at;
        const item = {
          agent_id: row.agent_id,
          name: row.name,
          status: row.status,
          issued_at: issued,
          last_used_at: lastUsed,
          expires_at: expires,
          unused: unusedFlag,
          expired: Boolean(expires && Date.parse(expires) <= now.getTime()),
        };
        tokens.push(item);
        if (unusedFlag) unused.push(item);
      } else if (row.status === "active") {
        missing.push({
          agent_id: row.agent_id,
          name: row.name,
          owner: row.owner,
          section: row.section,
          status: row.status,
        });
      }
    }
    const byLastUse = (a: Record<string, unknown>, b: Record<string, unknown>) => {
      const aUsed = a.last_used_at != null;
      const bUsed = b.last_used_at != null;
      if (aUsed !== bUsed) return aUsed ? 1 : -1;
      const stamp = String(a.last_used_at ?? "").localeCompare(String(b.last_used_at ?? ""));
      return stamp || String(a.agent_id).localeCompare(String(b.agent_id));
    };
    tokens.sort(byLastUse);
    unused.sort(byLastUse);
    missing.sort((a, b) => String(a.agent_id).localeCompare(String(b.agent_id)));
    const ready = missing.length === 0;
    return {
      days: window,
      since: iso(cutoff),
      tokens,
      unused_tokens: unused,
      active_without_token: missing,
      ready_for_require_bot_tokens: ready,
      readiness: ready
        ? "Every active agent has a bot token. REQUIRE_BOT_TOKENS=true is safe to keep on."
        : "Readiness check before REQUIRE_BOT_TOKENS=true: these active agents have no token and would be locked out of writes and get_my_record.",
    };
  }

  async digest(since: unknown = 7): Promise<Record<string, unknown>> {
    const window = v.integer(since, "since", 1, v.MAX_DAYS);
    const now = this.now();
    const cutoffDate = new Date(now.getTime() - window * 86400000);
    const cutoff = iso(cutoffDate);
    const staleWindow = this.staleDaysValue;
    const newlyStale = [];
    for (const agent of ((await this.staleAgents(staleWindow)).agents as Record<string, unknown>[])) {
      const reasons: string[] = [];
      const currentReasons = agent.reasons as string[];
      if (currentReasons.includes("stale_heartbeat")) {
        const becameStale = new Date(new Date(String(agent.last_heartbeat)).getTime() + staleWindow * 86400000);
        if (becameStale >= cutoffDate) reasons.push("stale_heartbeat");
      }
      if (currentReasons.includes("review_overdue")) {
        if (String(agent.review_by) >= cutoffDate.toISOString().slice(0, 10)) reasons.push("review_overdue");
      }
      if (reasons.length) {
        newlyStale.push({
          agent_id: agent.agent_id,
          name: agent.name,
          status: agent.status,
          last_heartbeat: agent.last_heartbeat,
          review_by: agent.review_by,
          reasons,
          suggested_action: agent.suggested_action,
        });
      }
    }

    const health = (await this.connectorHealth(window)).connectors as Record<string, unknown>[];
    const connectorsInError = health
      .filter((item) => Number(item.errors) > 0)
      .map((item) => ({
        connector: item.connector,
        status: item.status,
        ok: item.ok,
        errors: item.errors,
        error_kinds: item.error_kinds,
        affected_bots: ((item.affected_bots as { agent_id: string; name: string }[]) ?? []).map((bot) => ({
          agent_id: bot.agent_id,
          name: bot.name,
        })),
      }));

    const missBots = (await this.routingMisses(window)).bots as {
      agent_id: string;
      name: string;
      not_mine_count: number;
      requests: { request: string }[];
      hint: string;
    }[];
    const routingMisses = missBots.slice(0, 5).map((bot) => ({
      agent_id: bot.agent_id,
      name: bot.name,
      not_mine_count: bot.not_mine_count,
      sample_requests: bot.requests.slice(0, 3).map((row) => row.request),
      hint: bot.hint,
    }));

    const pendingApprovals = (await this.listAgents("pending")).map((agent) => ({
      agent_id: agent.agent_id,
      name: agent.name,
      section: agent.section,
      registered_at: agent.registered_at,
    }));
    const pendingChanges = (await this.listPendingChanges("pending")).map((item) => ({
      change_id: item.id,
      agent_id: item.agent_id,
      created_at: item.created_at,
    }));
    const pendingClaims = (await this.listClaims("pending")).map((item) => ({
      claim_id: item.id,
      agent_id: item.agent_id,
      kind: item.kind,
      verification_code: item.verification_code,
      created_at: item.created_at,
    }));
    const missing = await this.db
      .prepare(
        `SELECT agent_id, name, owner, section FROM agents
         WHERE status = 'active' AND (bot_token_hash IS NULL OR bot_token_hash = '')
         ORDER BY section, name, agent_id`,
      )
      .all<{ agent_id: string; name: string; owner: string; section: string }>();
    const missingTokens = missing.results ?? [];

    const counts = {
      newly_stale_agents: newlyStale.length,
      connectors_in_error: connectorsInError.length,
      routing_miss_bots: missBots.length,
      pending_approvals: pendingApprovals.length,
      pending_changes: pendingChanges.length,
      pending_claims: pendingClaims.length,
      active_without_token: missingTokens.length,
    };
    return {
      generated_at: this.stamp(),
      since_days: window,
      since: cutoff,
      stale_days: staleWindow,
      counts,
      newly_stale_agents: newlyStale.slice(0, 20),
      connectors_in_error: connectorsInError.slice(0, 20),
      routing_misses: routingMisses,
      pending_approvals: pendingApprovals.slice(0, 20),
      pending_changes: pendingChanges.slice(0, 20),
      pending_claims: pendingClaims.slice(0, 20),
      active_without_token: missingTokens.slice(0, 20),
      summary: digestSummary(window, counts),
    };
  }
}

function digestSummary(since: number, counts: Record<string, number>): string {
  const parts: [number, string, string][] = [
    [counts.newly_stale_agents, "newly stale bot", "newly stale bots"],
    [counts.connectors_in_error, "connector in error", "connectors in error"],
    [counts.routing_miss_bots, "routing-miss bot", "routing-miss bots"],
    [counts.pending_approvals, "pending approval", "pending approvals"],
    [counts.pending_changes, "pending change", "pending changes"],
    [counts.pending_claims, "pending claim", "pending claims"],
    [counts.active_without_token, "active bot without a token", "active bots without a token"],
  ];
  const items = parts
    .filter(([count]) => count)
    .map(([count, singular, plural]) => `${count} ${count === 1 ? singular : plural}`);
  const prefix = `Rollcall digest for the last ${since} day${since === 1 ? "" : "s"}`;
  if (!items.length) return `${prefix}: nothing needs attention.`;
  return `${prefix}: ${items.join(", ")}.`;
}

function staleAction(agent: AgentRecord, reasons: string[]): string {
  const name = agent.name;
  if (agent.status === "pending") return `Approve or reject ${name}; it is still waiting for owner approval.`;
  if (reasons.includes("stale_heartbeat") && reasons.includes("review_overdue")) {
    return `Ask ${name} to check in; if it is no longer used, retire it. Its review date has also passed, so review its access.`;
  }
  if (reasons.includes("stale_heartbeat")) {
    return `Ask ${name} to send a heartbeat; if it is no longer used, retire it.`;
  }
  return `Review ${name}'s access and purpose, then set a new review_by date.`;
}

function blastFactors(record: AgentRecord, item: Record<string, unknown>): Record<string, unknown>[] {
  const breakdown = item.breakdown as Record<string, number>;
  const classes = [...record.data_classes].sort().join(", ") || "none";
  const connectors = [...new Set(record.connectors.map((c) => c.trim()))].sort();
  return [
    { factor: "data_classes", points: breakdown.data, detail: `Data classes: ${classes}.` },
    {
      factor: "can_send_external",
      points: breakdown.can_send_external,
      detail: record.can_send_external ? "Can send to people outside." : "Does not send externally.",
    },
    {
      factor: "can_spend",
      points: breakdown.can_spend,
      detail: record.can_spend ? "Can spend money." : "Does not spend money.",
    },
    { factor: "connectors", points: breakdown.connectors, detail: `${connectors.length} declared connector(s).` },
  ];
}

function cell(value: unknown): string {
  let text: string;
  if (typeof value === "boolean") text = value ? "yes" : "no";
  else if (Array.isArray(value)) {
    text = value.map((x) => (x && typeof x === "object" && "name" in x ? `${(x as Routine).name} (${(x as Routine).schedule})` : String(x))).join("; ");
  } else text = String(value);
  text = text.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
  for (const char of ["\\", "`", "*", "_", "[", "]", "|"]) text = text.replaceAll(char, "\\" + char);
  return text.split(/\r?\n/).join(" ");
}

function markdown(agents: AgentRecord[], generated: string, summary: Record<string, unknown>): string {
  const columns: [keyof AgentRecord, string][] = [
    ["agent_id", "Agent ID"], ["name", "Name"], ["section", "Section"],
    ["owner", "Owner"], ["status", "Status"], ["purpose", "Purpose"],
    ["connectors", "Connectors"], ["accounts", "Accounts"],
    ["routines", "Routines"], ["data_classes", "Data classes"],
    ["can_send_external", "Sends externally"], ["can_spend", "Spends money"],
    ["review_by", "Review by"], ["last_heartbeat", "Last heartbeat"],
  ];
  const lines = ["# rollcall agent inventory", "", `Generated: ${generated}`, "", "## Summary", ""];
  const byStatus = summary.by_status as Record<string, number>;
  const bySection = summary.by_section as Record<string, number>;
  lines.push(`- Total agents: ${summary.total}`);
  lines.push("- By status: " + Object.entries(byStatus).map(([k, n]) => `${k}: ${n}`).join(", "));
  lines.push("- By section: " + (Object.entries(bySection).map(([k, n]) => `${cell(k)}: ${n}`).join(", ") || "none"));
  lines.push(`- Stale (no heartbeat in ${summary.stale_days} days, not retired): ${summary.stale_count}`);
  lines.push(`- Pending approvals: ${summary.pending_approvals}`, "");
  lines.push("| " + columns.map(([, title]) => title).join(" | ") + " |");
  lines.push("| " + columns.map(() => "---").join(" | ") + " |");
  for (const agent of agents) {
    lines.push("| " + columns.map(([key]) => cell(agent[key])).join(" | ") + " |");
  }
  return lines.join("\n") + "\n";
}
