/** Workers AI embeddings with a D1 cache. Falls back to lexical matching. */
import type { Env } from "./types";

export const MODEL_NAME = "@cf/baai/bge-small-en-v1.5";
const BATCH = 50;

export type EmbedFn = (texts: string[]) => Promise<number[][] | null>;

export function cosine(a: number[], b: number[]): number {
  let sum = 0;
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i++) sum += a[i] * b[i];
  return Math.max(-1, Math.min(1, sum));
}

function normalize(vec: number[]): number[] {
  let norm = 0;
  for (const x of vec) norm += x * x;
  norm = Math.sqrt(norm);
  return norm ? vec.map((x) => x / norm) : vec;
}

export async function contentHash(text: string): Promise<string> {
  const data = new TextEncoder().encode(`${MODEL_NAME}\n${text}`);
  const digest = await crypto.subtle.digest("SHA-256", data);
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

export async function embedWithAi(ai: Ai, texts: string[]): Promise<number[][] | null> {
  try {
    const out: number[][] = [];
    for (let i = 0; i < texts.length; i += BATCH) {
      const chunk = texts.slice(i, i + BATCH);
      const result = (await ai.run(MODEL_NAME, {
        text: chunk,
        pooling: "cls",
      })) as { data?: number[][] };
      if (!result?.data || result.data.length !== chunk.length) return null;
      for (const vec of result.data) out.push(normalize(vec.map(Number)));
    }
    return out;
  } catch {
    return null;
  }
}

export async function embedCached(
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
      .prepare(
        `SELECT content_hash, vector FROM embedding_cache WHERE model = ? AND content_hash IN (${marks})`,
      )
      .bind(MODEL_NAME, ...chunk)
      .all<{ content_hash: string; vector: string }>();
    for (const row of rows.results ?? []) {
      found.set(row.content_hash, JSON.parse(row.vector) as number[]);
    }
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
      const vec = vectors[i];
      found.set(missing[i], vec);
      stmts.push(
        db
          .prepare(
            "INSERT OR IGNORE INTO embedding_cache(model, content_hash, vector, created_at) VALUES (?, ?, ?, ?)",
          )
          .bind(MODEL_NAME, missing[i], JSON.stringify(vec), stamp),
      );
    }
    if (stmts.length) await db.batch(stmts);
  }
  return hashes.map((h) => found.get(h)!);
}
