/** Read-only admin dashboard. Never renders token values, hashes, or keys. */
import type { OAuthHelpers } from "@cloudflare/workers-oauth-provider";
import { bearerToken, isScope, resolveStaticKey, scopeFromList } from "./auth";
import { requireOwner } from "./owner";
import { Store } from "./store";
import type { AgentRecord, AuthProps, Scope } from "./types";

const TOKEN_LABELS: Record<string, string> = {
  issued: "has token",
  revoked: "revoked",
  none: "no token",
};

export const DASHBOARD_CSS = `
:root { color-scheme: light; --ink: #1b1f24; --muted: #5c6570; --line: #d8dee6; --bg: #f4f6f8; --card: #fff; --accent: #1f4e79; }
* { box-sizing: border-box; }
body { margin: 0; font: 16px/1.45 system-ui, sans-serif; color: var(--ink); background: var(--bg); }
header, main { max-width: 960px; margin: 0 auto; padding: 1rem; }
header { padding-bottom: 0; }
h1 { font-size: 1.4rem; margin: 0 0 0.35rem; }
h2 { font-size: 1.1rem; margin: 1.4rem 0 0.6rem; }
h3 { font-size: 1rem; margin: 0.9rem 0 0.4rem; }
p, li { margin: 0.25rem 0; }
.muted { color: var(--muted); }
.summary { display: flex; flex-wrap: wrap; gap: 0.5rem; margin: 0.75rem 0 0; }
.pill { background: var(--card); border: 1px solid var(--line); border-radius: 999px; padding: 0.2rem 0.7rem; font-size: 0.9rem; }
section { background: var(--card); border: 1px solid var(--line); border-radius: 10px; padding: 0.85rem 1rem 1rem; margin: 0.85rem 0; }
.group { margin: 0.6rem 0 0.2rem; }
.agent { border-top: 1px solid var(--line); padding: 0.55rem 0; }
.agent:first-child { border-top: 0; }
.row { display: flex; flex-wrap: wrap; gap: 0.35rem 0.9rem; }
.status-pending { color: #8a5a00; }
.status-active { color: #0d6b3d; }
.status-rejected, .status-retired { color: #8a2430; }
.cluster, .connector, .flag { border-top: 1px solid var(--line); padding: 0.55rem 0; }
.cluster:first-child, .connector:first-child, .flag:first-child { border-top: 0; }
@media (max-width: 640px) {
  header, main { padding: 0.75rem; }
  h1 { font-size: 1.25rem; }
  .row { flex-direction: column; gap: 0.15rem; }
}
`.trim();

type DashboardAgent = {
  agent_id: string;
  name: string;
  status: string;
  section: string;
  owner: string;
  last_heartbeat: string;
  token_state: string;
};

type OverlapPair = {
  agent_a: { agent_id: string; name: string; status: string };
  agent_b: { agent_id: string; name: string; status: string };
  score: number;
  recommendation?: string;
  why?: string;
};

type DashboardData = {
  generated_at: string;
  summary: Record<string, unknown>;
  sections: { section: string; owners: { owner: string; agents: DashboardAgent[] }[] }[];
  overlap_threshold: number;
  overlap_clusters: { agents: { agent_id: string; name: string }[]; pairs: OverlapPair[] }[];
  connector_blast_radius: {
    connector: string;
    agent_count: number;
    agents: { agent_id: string; name: string; status: string; section: string; owner: string }[];
  }[];
  access_vs_use: {
    days: number;
    flagged_agents: number;
    agents: {
      agent_id: string;
      name: string;
      unused_declared_connectors: string[];
      undeclared_connector_usage: string[];
      flags: unknown[];
      actions: string[];
    }[];
  };
};

function escapeHtml(value: unknown): string {
  return String(value ?? "").replace(/[&<>"']/g, (char) => `&#${char.charCodeAt(0)};`);
}

async function styleHash(css: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(css));
  const bytes = new Uint8Array(digest);
  let bin = "";
  for (const b of bytes) bin += String.fromCharCode(b);
  return `sha256-${btoa(bin)}`;
}

export async function contentSecurityPolicy(css: string = DASHBOARD_CSS): Promise<string> {
  return (
    "default-src 'none'; " +
    `style-src '${await styleHash(css)}'; ` +
    "base-uri 'none'; " +
    "form-action 'none'; " +
    "frame-ancestors 'none'"
  );
}

function overlapClusters(pairs: OverlapPair[]): DashboardData["overlap_clusters"] {
  const parent = new Map<string, string>();
  const find = (item: string): string => {
    if (!parent.has(item)) parent.set(item, item);
    let current = item;
    while (parent.get(current) !== current) {
      const next = parent.get(current)!;
      parent.set(current, parent.get(next) ?? next);
      current = parent.get(current)!;
    }
    return current;
  };
  const union = (left: string, right: string) => {
    const rootL = find(left);
    const rootR = find(right);
    if (rootL !== rootR) parent.set(rootR, rootL);
  };
  const names = new Map<string, string>();
  for (const pair of pairs) {
    names.set(pair.agent_a.agent_id, pair.agent_a.name);
    names.set(pair.agent_b.agent_id, pair.agent_b.name);
    union(pair.agent_a.agent_id, pair.agent_b.agent_id);
  }
  const grouped = new Map<string, string[]>();
  for (const agentId of names.keys()) {
    const root = find(agentId);
    const list = grouped.get(root) ?? [];
    list.push(agentId);
    grouped.set(root, list);
  }
  const clusters: DashboardData["overlap_clusters"] = [];
  for (const members of grouped.values()) {
    members.sort();
    const memberSet = new Set(members);
    clusters.push({
      agents: members.map((agent_id) => ({ agent_id, name: names.get(agent_id)! })),
      pairs: pairs.filter(
        (pair) => memberSet.has(pair.agent_a.agent_id) && memberSet.has(pair.agent_b.agent_id),
      ),
    });
  }
  clusters.sort(
    (a, b) => b.agents.length - a.agents.length || a.agents[0].agent_id.localeCompare(b.agents[0].agent_id),
  );
  return clusters;
}

function connectorBlastRadius(agents: AgentRecord[]): DashboardData["connector_blast_radius"] {
  const byConnector = new Map<
    string,
    { connector: string; agents: DashboardData["connector_blast_radius"][0]["agents"] }
  >();
  for (const agent of agents) {
    if (agent.status !== "pending" && agent.status !== "active") continue;
    const seen = new Set<string>();
    for (const raw of agent.connectors ?? []) {
      const key = raw.trim().toLowerCase();
      if (!key || seen.has(key)) continue;
      seen.add(key);
      const item = byConnector.get(key) ?? { connector: raw, agents: [] };
      item.agents.push({
        agent_id: agent.agent_id,
        name: agent.name,
        status: agent.status,
        section: agent.section,
        owner: agent.owner,
      });
      byConnector.set(key, item);
    }
  }
  const results: DashboardData["connector_blast_radius"] = [];
  for (const item of byConnector.values()) {
    item.agents.sort(
      (a, b) =>
        a.section.toLowerCase().localeCompare(b.section.toLowerCase()) ||
        a.name.toLowerCase().localeCompare(b.name.toLowerCase()) ||
        a.agent_id.localeCompare(b.agent_id),
    );
    results.push({ connector: item.connector, agent_count: item.agents.length, agents: item.agents });
  }
  results.sort(
    (a, b) => b.agent_count - a.agent_count || a.connector.toLowerCase().localeCompare(b.connector.toLowerCase()),
  );
  return results;
}

export async function collectDashboard(store: Store): Promise<DashboardData> {
  const agents = await store.listAgents();
  const tokens = await store.tokenStates();
  const overlaps = await store.findOverlaps();
  const access = (await store.accessVsUse()) as DashboardData["access_vs_use"] & {
    agents: DashboardData["access_vs_use"]["agents"];
  };
  const grouped = new Map<string, Map<string, DashboardAgent[]>>();
  for (const agent of agents) {
    const view: DashboardAgent = {
      agent_id: agent.agent_id,
      name: agent.name,
      status: agent.status,
      section: agent.section,
      owner: agent.owner,
      last_heartbeat: agent.last_heartbeat,
      token_state: tokens[agent.agent_id] ?? "none",
    };
    const owners = grouped.get(agent.section) ?? new Map<string, DashboardAgent[]>();
    const list = owners.get(agent.owner) ?? [];
    list.push(view);
    owners.set(agent.owner, list);
    grouped.set(agent.section, owners);
  }
  const sections = [...grouped.keys()]
    .sort((a, b) => a.toLowerCase().localeCompare(b.toLowerCase()))
    .map((section) => {
      const owners = grouped.get(section)!;
      return {
        section,
        owners: [...owners.keys()]
          .sort((a, b) => a.toLowerCase().localeCompare(b.toLowerCase()))
          .map((owner) => ({ owner, agents: owners.get(owner)! })),
      };
    });
  return {
    generated_at: store.stamp(),
    summary: await store.summary(agents),
    sections,
    overlap_threshold: Number(overlaps.threshold ?? 0.5),
    overlap_clusters: overlapClusters((overlaps.overlaps as OverlapPair[]) ?? []),
    connector_blast_radius: connectorBlastRadius(agents),
    access_vs_use: {
      days: access.days,
      flagged_agents: access.flagged_agents,
      agents: (access.agents ?? []).filter((item) => item.flags.length),
    },
  };
}

export async function renderDashboard(data: DashboardData, css: string = DASHBOARD_CSS): Promise<string> {
  const summary = data.summary;
  const byStatus = (summary.by_status as Record<string, number>) ?? {};
  const pills = [
    `<span class="pill">${escapeHtml(summary.total ?? 0)} agents</span>`,
    `<span class="pill">${escapeHtml(byStatus.active ?? 0)} active</span>`,
    `<span class="pill">${escapeHtml(byStatus.pending ?? 0)} pending</span>`,
    `<span class="pill">${escapeHtml(summary.stale_count ?? 0)} stale</span>`,
    `<span class="pill">${escapeHtml(data.access_vs_use.flagged_agents)} access flags</span>`,
  ];
  const sectionsHtml: string[] = [];
  if (!data.sections.length) sectionsHtml.push('<p class="muted">No agents registered.</p>');
  for (const section of data.sections) {
    const ownersHtml: string[] = [];
    for (const owner of section.owners) {
      const agentsHtml = owner.agents
        .map((agent) => {
          const token = TOKEN_LABELS[agent.token_state] ?? "no token";
          return (
            '<article class="agent">' +
            `<div class="row"><strong>${escapeHtml(agent.name)}</strong>` +
            `<span class="muted">${escapeHtml(agent.agent_id)}</span></div>` +
            `<div class="row"><span class="status-${escapeHtml(agent.status)}">${escapeHtml(agent.status)}</span>` +
            `<span>heartbeat ${escapeHtml(agent.last_heartbeat)}</span>` +
            `<span>${escapeHtml(token)}</span></div>` +
            "</article>"
          );
        })
        .join("");
      ownersHtml.push(`<div class="group"><h3>${escapeHtml(owner.owner)}</h3>${agentsHtml}</div>`);
    }
    sectionsHtml.push(`<div class="group"><h3>${escapeHtml(section.section)}</h3>${ownersHtml.join("")}</div>`);
  }

  const clustersHtml: string[] = [];
  if (!data.overlap_clusters.length) {
    clustersHtml.push('<p class="muted">No overlap clusters at the current threshold.</p>');
  }
  data.overlap_clusters.forEach((cluster, index) => {
    const members = cluster.agents
      .map((agent) => `${escapeHtml(agent.name)} (${escapeHtml(agent.agent_id)})`)
      .join(", ");
    const pairs = cluster.pairs
      .map(
        (pair) =>
          "<li>" +
          `${escapeHtml(pair.agent_a.name)} and ${escapeHtml(pair.agent_b.name)}: ` +
          `score ${escapeHtml(pair.score)}, ${escapeHtml(pair.recommendation ?? "")}. ` +
          `${escapeHtml(pair.why ?? "")}` +
          "</li>",
      )
      .join("");
    clustersHtml.push(
      `<div class="cluster"><strong>Cluster ${index + 1}</strong><p>${members}</p><ul>${pairs}</ul></div>`,
    );
  });

  const blastHtml: string[] = [];
  if (!data.connector_blast_radius.length) {
    blastHtml.push('<p class="muted">No declared connectors on pending or active agents.</p>');
  }
  for (const item of data.connector_blast_radius) {
    const bots = item.agents
      .map((agent) => `${escapeHtml(agent.name)} (${escapeHtml(agent.status)}, ${escapeHtml(agent.section)})`)
      .join(", ");
    blastHtml.push(
      `<div class="connector"><strong>${escapeHtml(item.connector)}</strong>` +
        `<p class="muted">${escapeHtml(item.agent_count)} pending or active bots would lose this connector.</p>` +
        `<p>${bots}</p></div>`,
    );
  }

  const accessHtml: string[] = [];
  if (!data.access_vs_use.agents.length) {
    accessHtml.push('<p class="muted">No access-versus-use flags in the current window.</p>');
  }
  for (const item of data.access_vs_use.agents) {
    const unused = item.unused_declared_connectors.map(escapeHtml).join(", ") || "none";
    const undeclared = item.undeclared_connector_usage.map(escapeHtml).join(", ") || "none";
    const actions = item.actions.map((action) => `<li>${escapeHtml(action)}</li>`).join("");
    accessHtml.push(
      `<div class="flag"><strong>${escapeHtml(item.name)}</strong>` +
        `<p>Declared, unused: ${unused}</p>` +
        `<p>Used, undeclared: ${undeclared}</p>` +
        `<ul>${actions}</ul></div>`,
    );
  }

  const policy = await contentSecurityPolicy(css);
  return `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="${escapeHtml(policy)}">
<title>rollcall admin dashboard</title>
<style>${css}</style>
</head>
<body>
<header>
<h1>rollcall admin dashboard</h1>
<p class="muted">Read-only inventory. Generated ${escapeHtml(data.generated_at)}. Token values are never shown.</p>
<div class="summary">${pills.join("")}</div>
</header>
<main>
<section>
<h2>Agents by section and owner</h2>
${sectionsHtml.join("")}
</section>
<section>
<h2>Overlap clusters</h2>
<p class="muted">From find_overlaps at threshold ${escapeHtml(data.overlap_threshold)}.</p>
${clustersHtml.join("")}
</section>
<section>
<h2>Blast radius per connector</h2>
<p class="muted">Pending and active bots that declare each connector. If the connector goes down, these bots lose that access.</p>
${blastHtml.join("")}
</section>
<section>
<h2>Access vs use</h2>
<p class="muted">Window: ${escapeHtml(data.access_vs_use.days)} days.</p>
${accessHtml.join("")}
</section>
</main>
</body>
</html>
`;
}

function dashboardHeaders(policy: string): Headers {
  return new Headers({
    "Content-Type": "text/html; charset=utf-8",
    "Content-Security-Policy": policy,
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
  });
}

function deny(status: number, message: string): Response {
  return new Response(message, {
    status,
    headers: {
      "Content-Type": "text/plain; charset=utf-8",
      "Cache-Control": "no-store",
      "X-Content-Type-Options": "nosniff",
    },
  });
}

async function resolveAdminBearer(token: string, env: Env): Promise<Scope | "agent" | null> {
  const staticAuth = await resolveStaticKey(token, env);
  if (staticAuth) return staticAuth.scope;
  const helpers = (env as Env & { OAUTH_PROVIDER?: OAuthHelpers }).OAUTH_PROVIDER;
  if (!helpers) return null;
  const summary = await helpers.unwrapToken<AuthProps>(token);
  if (!summary) return null;
  const propsScope = summary.grant.props?.scope;
  if (propsScope && isScope(propsScope)) return propsScope;
  return scopeFromList(summary.grant.scope);
}

async function renderAuthorized(env: Env, method: string): Promise<Response> {
  const store = new Store({
    db: env.DB,
    ai: env.AI,
    staleDays: env.ROLLCALL_STALE_DAYS,
    requireBotTokens: env.REQUIRE_BOT_TOKENS,
    botTokenPepper: env.BOT_TOKEN_PEPPER,
  });
  const html = await renderDashboard(await collectDashboard(store));
  const policy = await contentSecurityPolicy();
  const headers = dashboardHeaders(policy);
  if (method === "HEAD") return new Response(null, { status: 200, headers });
  return new Response(html, { status: 200, headers });
}

/** Owner GitHub/Access session, or an admin Bearer token. Agent credentials never see this page. */
export async function handleDashboard(request: Request, env: Env): Promise<Response> {
  if (request.method !== "GET" && request.method !== "HEAD") {
    return deny(405, "Method not allowed.");
  }
  const token = bearerToken(request);
  if (token) {
    const scope = await resolveAdminBearer(token, env);
    if (!scope) return deny(401, "Admin authentication required.");
    if (scope === "agent") return deny(403, "The agent role cannot open the admin dashboard.");
    return renderAuthorized(env, request.method);
  }
  const owner = await requireOwner(request, env);
  if (owner instanceof Response) return owner;
  return renderAuthorized(env, request.method);
}
