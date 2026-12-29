/**
 * Score evals/routing.yaml with the Worker matching implementation.
 * Embeddings come from the local Python fastembed model (same BAAI/bge-small-en-v1.5
 * family as Workers AI). Workers AI itself cannot run inside this CI environment.
 */
import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import YAML from "yaml";
import { document, rank } from "../src/matching.ts";
import type { AgentRecord } from "../src/types.ts";

const root = join(dirname(fileURLToPath(import.meta.url)), "..", "..");
const evalPath = join(root, "evals", "routing.yaml");

type Fixture = {
  name: string;
  section?: string;
  purpose: string;
  keywords?: string[];
  example_requests?: string[];
  does_not_handle?: string[];
};
type Case = { request: string; expected: string | null; kind?: string };

function embed(texts: string[]): number[][] {
  const run = spawnSync("python3", [join(dirname(fileURLToPath(import.meta.url)), "embed.py")], {
    input: JSON.stringify(texts),
    encoding: "utf8",
    maxBuffer: 64 * 1024 * 1024,
  });
  if (run.status !== 0) {
    throw new Error(run.stderr || "embedding failed");
  }
  return JSON.parse(run.stdout) as number[][];
}

function fixtureAgent(index: number, fixture: Fixture): AgentRecord {
  const stamp = "2026-12-29T00:00:00.000000+00:00";
  return {
    agent_id: `fixture-${String(index).padStart(2, "0")}`,
    name: fixture.name,
    purpose: fixture.purpose,
    owner: "Carlos Gomez",
    section: fixture.section ?? "GM",
    connectors: [],
    accounts: [],
    routines: [],
    data_classes: [],
    can_send_external: false,
    can_spend: false,
    review_by: "2027-03-29",
    status: "active",
    registered_at: stamp,
    updated_at: stamp,
    last_heartbeat: stamp,
    example_requests: fixture.example_requests ?? [],
    keywords: fixture.keywords ?? [],
    does_not_handle: fixture.does_not_handle ?? [],
  };
}

function vectorsFor(agents: AgentRecord[], request: string): number[][] {
  const texts = [request];
  for (const agent of agents) {
    texts.push(document(agent));
    texts.push(...agent.example_requests);
  }
  return embed(texts);
}

const data = YAML.parse(readFileSync(evalPath, "utf8")) as { fixtures: Fixture[]; cases: Case[] };
const agents = data.fixtures.map((fixture, index) => fixtureAgent(index, fixture));
const names = new Map(agents.map((a) => [a.agent_id, a.name]));

const positives = data.cases.filter((c) => c.expected);
const negatives = data.cases.filter((c) => !c.expected);
let top1 = 0;
let top3 = 0;
let predictedNone = 0;
let correctNone = 0;
const misses: string[] = [];

for (const item of data.cases) {
  const answer = rank({
    agents,
    request: item.request,
    vectors: vectorsFor(agents, item.request),
    now: new Date("2026-12-29T00:00:00Z"),
    mode: "hybrid",
  }) as { verdict: string; matches: { agent_id: string; name: string }[] };
  const ranked = answer.matches.map((m) => m.name);
  const none = answer.verdict === "no_match";
  if (none) {
    predictedNone += 1;
    if (!item.expected) correctNone += 1;
  }
  if (item.expected) {
    const hit1 = Boolean(ranked[0] === item.expected && !none);
    const hit3 = ranked.slice(0, 3).includes(item.expected) && !none;
    if (hit1) top1 += 1;
    if (hit3) top3 += 1;
    if (!hit1) misses.push(`${item.request} expected ${item.expected} got ${ranked[0] ?? "none"}`);
  } else if (!none) {
    misses.push(`${item.request} expected none got ${ranked[0]}`);
  }
}

const top1Rate = top1 / positives.length;
const top3Rate = top3 / positives.length;
console.log(`worker hybrid top-1 ${(top1Rate * 100).toFixed(1)}% (${top1}/${positives.length})`);
console.log(`worker hybrid top-3 ${(top3Rate * 100).toFixed(1)}% (${top3}/${positives.length})`);
console.log(
  `no-match precision ${predictedNone ? ((correctNone / predictedNone) * 100).toFixed(1) : "n/a"}%  recall ${
    negatives.length ? ((correctNone / negatives.length) * 100).toFixed(1) : "n/a"
  }%`,
);
if (misses.length) {
  console.log("misses:");
  for (const miss of misses) console.log(`  - ${miss}`);
}
if (top1Rate < 0.933) {
  console.error("top-1 fell below 93.3%");
  process.exit(1);
}
void names;
