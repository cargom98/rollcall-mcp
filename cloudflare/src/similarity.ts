/** TF-IDF similarity and inventory scoring, matching the Python implementation. */
import type { AgentRecord } from "./types";

export const STOPWORDS = new Set(`
a an and are as at be been by can could do does for from has have how i in into is it
its me my of on or our please should that the their them this to was we what when where
which who will with would you your bot bots agent agents handles handle
`.trim().split(/\s+/));

function stem(word: string): string {
  if (word.length > 4 && word.endsWith("ies")) return word.slice(0, -3) + "y";
  if (word.length > 3 && word.endsWith("s") && !word.endsWith("ss") && !word.endsWith("us") && !word.endsWith("is")) {
    return word.slice(0, -1);
  }
  return word;
}

export function tokenize(text: string): string[] {
  const words = text.toLowerCase().match(/[\p{L}\p{N}]+/gu) ?? [];
  return words.filter((w) => !STOPWORDS.has(w)).map(stem);
}

export class TfIdf {
  n: number;
  df: Map<string, number>;

  constructor(documents: string[]) {
    this.n = documents.length;
    this.df = new Map();
    for (const doc of documents) {
      for (const term of new Set(tokenize(doc))) {
        this.df.set(term, (this.df.get(term) ?? 0) + 1);
      }
    }
  }

  vector(text: string): Map<string, number> {
    const counts = new Map<string, number>();
    for (const term of tokenize(text)) counts.set(term, (counts.get(term) ?? 0) + 1);
    const vec = new Map<string, number>();
    for (const [term, count] of counts) {
      const idf = Math.log((1 + this.n) / (1 + (this.df.get(term) ?? 0))) + 1.0;
      vec.set(term, (1.0 + Math.log(count)) * idf);
    }
    let norm = 0;
    for (const v of vec.values()) norm += v * v;
    norm = Math.sqrt(norm);
    if (norm) {
      for (const [k, v] of vec) vec.set(k, v / norm);
    }
    return vec;
  }
}

export function cosineSparse(a: Map<string, number>, b: Map<string, number>): number {
  if (!a.size || !b.size) return 0;
  if (a.size > b.size) [a, b] = [b, a];
  let sum = 0;
  for (const [k, v] of a) sum += v * (b.get(k) ?? 0);
  return Math.max(0, Math.min(1, sum));
}

export function jaccard(a: Set<string>, b: Set<string>): number {
  const union = new Set([...a, ...b]);
  if (!union.size) return 0;
  let inter = 0;
  for (const x of a) if (b.has(x)) inter += 1;
  return inter / union.size;
}

function access(agent: AgentRecord, kind: "connectors" | "accounts"): Set<string> {
  return new Set(agent[kind].map((v) => `${kind}:${v.trim().toLowerCase()}`));
}

export function overlaps(agents: AgentRecord[], threshold: number): Record<string, unknown>[] {
  const included = agents.filter((a) => a.status === "pending" || a.status === "active");
  const model = new TfIdf(included.map((a) => a.purpose));
  const vectors = included.map((a) => model.vector(a.purpose));
  const acc = included.map((a) => new Set([...access(a, "connectors"), ...access(a, "accounts")]));
  const result: Record<string, unknown>[] = [];
  for (let i = 0; i < included.length; i++) {
    for (let j = i + 1; j < included.length; j++) {
      const p = cosineSparse(vectors[i], vectors[j]);
      const c = jaccard(acc[i], acc[j]);
      const score = 0.7 * p + 0.3 * c;
      if (score > 0 && score >= threshold) {
        const shared = [...acc[i]].filter((s) => acc[j].has(s)).sort();
        const a = included[i];
        const b = included[j];
        result.push({
          agent_a: { agent_id: a.agent_id, name: a.name, status: a.status },
          agent_b: { agent_id: b.agent_id, name: b.name, status: b.status },
          score: round4(score),
          purpose_similarity: round4(p),
          access_jaccard: round4(c),
          shared_connectors: shared.filter((s) => s.startsWith("connectors:")).map((s) => s.split(":", 2)[1]),
          shared_accounts: shared.filter((s) => s.startsWith("accounts:")).map((s) => s.split(":", 2)[1]),
        });
      }
    }
  }
  result.sort((x, y) => {
    const ds = (y.score as number) - (x.score as number);
    if (ds) return ds;
    const a = String((x.agent_a as { agent_id: string }).agent_id).localeCompare(
      String((y.agent_a as { agent_id: string }).agent_id),
    );
    if (a) return a;
    return String((x.agent_b as { agent_id: string }).agent_id).localeCompare(
      String((y.agent_b as { agent_id: string }).agent_id),
    );
  });
  return result;
}

const DATA_WEIGHTS: Record<string, number> = {
  public: 0,
  personal: 10,
  family: 10,
  business_confidential: 15,
  financial: 15,
  health: 15,
  credentials_access: 20,
};
const MAX_DATA_SCORE = 30;
const SEND_WEIGHT = 15;
const SPEND_WEIGHT = 25;
const CONNECTOR_WEIGHT = 3;
const MAX_CONNECTOR_SCORE = 30;

export function blast(agent: AgentRecord): Record<string, unknown> {
  const dataRaw: Record<string, number> = {};
  for (const d of agent.data_classes) dataRaw[d] = DATA_WEIGHTS[d];
  const connectors = new Set(agent.connectors.map((c) => c.trim().toLowerCase()));
  const breakdown = {
    data: Math.min(MAX_DATA_SCORE, Object.values(dataRaw).reduce((a, b) => a + b, 0)),
    can_send_external: agent.can_send_external ? SEND_WEIGHT : 0,
    can_spend: agent.can_spend ? SPEND_WEIGHT : 0,
    connectors: Math.min(MAX_CONNECTOR_SCORE, CONNECTOR_WEIGHT * connectors.size),
  };
  const score = Object.values(breakdown).reduce((a, b) => a + b, 0);
  const level = score >= 60 ? "high" : score >= 30 ? "medium" : "low";
  return {
    agent_id: agent.agent_id,
    name: agent.name,
    status: agent.status,
    score,
    level,
    breakdown,
    data_class_weights: dataRaw,
  };
}

export function blastWeights(): Record<string, unknown> {
  return {
    data_classes: { ...DATA_WEIGHTS },
    data_max: MAX_DATA_SCORE,
    can_send_external: SEND_WEIGHT,
    can_spend: SPEND_WEIGHT,
    per_connector: CONNECTOR_WEIGHT,
    connectors_max: MAX_CONNECTOR_SCORE,
    maximum_score: 100,
    levels: { low: "0-29", medium: "30-59", high: "60-100" },
  };
}

export function round4(value: number): number {
  return Math.round(value * 10000) / 10000;
}
