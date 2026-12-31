"""Read-only admin dashboard HTML. Never includes token values, hashes, or keys."""
from __future__ import annotations

import base64
import hashlib
from html import escape
from typing import Any

from .storage import Store

TOKEN_LABELS = {"issued": "has token", "revoked": "revoked", "none": "no token"}

DASHBOARD_CSS = """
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
""".strip()


def _style_hash(css: str) -> str:
    digest = hashlib.sha256(css.encode("utf-8")).digest()
    return "sha256-" + base64.b64encode(digest).decode("ascii")


def content_security_policy(css: str = DASHBOARD_CSS) -> str:
    return (
        "default-src 'none'; "
        f"style-src '{_style_hash(css)}'; "
        "base-uri 'none'; "
        "form-action 'none'; "
        "frame-ancestors 'none'"
    )


def _h(value: Any) -> str:
    return escape("" if value is None else str(value), quote=True)


def overlap_clusters(pairs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    parent: dict[str, str] = {}

    def find(item: str) -> str:
        parent.setdefault(item, item)
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    def union(left: str, right: str) -> None:
        root_l, root_r = find(left), find(right)
        if root_l != root_r:
            parent[root_r] = root_l

    names: dict[str, str] = {}
    for pair in pairs:
        a = pair["agent_a"]["agent_id"]
        b = pair["agent_b"]["agent_id"]
        names[a] = pair["agent_a"]["name"]
        names[b] = pair["agent_b"]["name"]
        union(a, b)

    grouped: dict[str, list[str]] = {}
    for agent_id in names:
        grouped.setdefault(find(agent_id), []).append(agent_id)

    clusters = []
    for members in grouped.values():
        members = sorted(members)
        member_set = set(members)
        clusters.append({
            "agents": [{"agent_id": aid, "name": names[aid]} for aid in members],
            "pairs": [
                pair for pair in pairs
                if pair["agent_a"]["agent_id"] in member_set and pair["agent_b"]["agent_id"] in member_set
            ],
        })
    clusters.sort(key=lambda item: (-len(item["agents"]), item["agents"][0]["agent_id"]))
    return clusters


def connector_blast_radius(agents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_connector: dict[str, dict[str, Any]] = {}
    for agent in agents:
        if agent["status"] not in ("pending", "active"):
            continue
        seen: set[str] = set()
        for raw in agent.get("connectors") or []:
            key = raw.strip().casefold()
            if not key or key in seen:
                continue
            seen.add(key)
            item = by_connector.setdefault(key, {"connector": raw, "agents": []})
            item["agents"].append({
                "agent_id": agent["agent_id"],
                "name": agent["name"],
                "status": agent["status"],
                "section": agent["section"],
                "owner": agent["owner"],
            })
    results = []
    for item in by_connector.values():
        item["agents"].sort(key=lambda a: (a["section"].casefold(), a["name"].casefold(), a["agent_id"]))
        item["agent_count"] = len(item["agents"])
        results.append(item)
    results.sort(key=lambda item: (-item["agent_count"], item["connector"].casefold()))
    return results


def collect_dashboard(store: Store) -> dict[str, Any]:
    agents = store.list_agents()
    tokens = store.token_states()
    overlaps = store.find_overlaps()
    access = store.access_vs_use()
    grouped: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for agent in agents:
        view = {
            "agent_id": agent["agent_id"],
            "name": agent["name"],
            "status": agent["status"],
            "section": agent["section"],
            "owner": agent["owner"],
            "last_heartbeat": agent["last_heartbeat"],
            "token_state": tokens.get(agent["agent_id"], "none"),
        }
        grouped.setdefault(agent["section"], {}).setdefault(agent["owner"], []).append(view)
    sections = []
    for section in sorted(grouped, key=str.casefold):
        owners = []
        for owner in sorted(grouped[section], key=str.casefold):
            owners.append({"owner": owner, "agents": grouped[section][owner]})
        sections.append({"section": section, "owners": owners})
    return {
        "generated_at": store.stamp(),
        "summary": store.summary(agents),
        "sections": sections,
        "overlap_threshold": overlaps["threshold"],
        "overlap_clusters": overlap_clusters(overlaps["overlaps"]),
        "connector_blast_radius": connector_blast_radius(agents),
        "access_vs_use": {
            "days": access["days"],
            "flagged_agents": access["flagged_agents"],
            "agents": [item for item in access["agents"] if item["flags"]],
        },
    }


def render_dashboard(data: dict[str, Any], css: str = DASHBOARD_CSS) -> str:
    summary = data["summary"]
    by_status = summary.get("by_status") or {}
    pills = [
        f'<span class="pill">{_h(summary.get("total", 0))} agents</span>',
        f'<span class="pill">{_h(by_status.get("active", 0))} active</span>',
        f'<span class="pill">{_h(by_status.get("pending", 0))} pending</span>',
        f'<span class="pill">{_h(summary.get("stale_count", 0))} stale</span>',
        f'<span class="pill">{_h(data["access_vs_use"]["flagged_agents"])} access flags</span>',
    ]
    sections_html = []
    if not data["sections"]:
        sections_html.append('<p class="muted">No agents registered.</p>')
    for section in data["sections"]:
        owners_html = []
        for owner in section["owners"]:
            agents_html = []
            for agent in owner["agents"]:
                status = agent["status"]
                token = TOKEN_LABELS.get(agent["token_state"], "no token")
                agents_html.append(
                    '<article class="agent">'
                    f'<div class="row"><strong>{_h(agent["name"])}</strong>'
                    f'<span class="muted">{_h(agent["agent_id"])}</span></div>'
                    f'<div class="row"><span class="status-{_h(status)}">{_h(status)}</span>'
                    f'<span>heartbeat {_h(agent["last_heartbeat"])}</span>'
                    f'<span>{_h(token)}</span></div>'
                    "</article>"
                )
            owners_html.append(
                f'<div class="group"><h3>{_h(owner["owner"])}</h3>{"".join(agents_html)}</div>'
            )
        sections_html.append(
            f'<div class="group"><h3>{_h(section["section"])}</h3>{"".join(owners_html)}</div>'
        )

    clusters_html = []
    if not data["overlap_clusters"]:
        clusters_html.append('<p class="muted">No overlap clusters at the current threshold.</p>')
    for index, cluster in enumerate(data["overlap_clusters"], start=1):
        members = ", ".join(f'{_h(a["name"])} ({_h(a["agent_id"])})' for a in cluster["agents"])
        pairs = []
        for pair in cluster["pairs"]:
            pairs.append(
                "<li>"
                f'{_h(pair["agent_a"]["name"])} and {_h(pair["agent_b"]["name"])}: '
                f'score {_h(pair["score"])}, {_h(pair.get("recommendation", ""))}. '
                f'{_h(pair.get("why", ""))}'
                "</li>"
            )
        clusters_html.append(
            f'<div class="cluster"><strong>Cluster {index}</strong>'
            f"<p>{members}</p><ul>{''.join(pairs)}</ul></div>"
        )

    blast_html = []
    if not data["connector_blast_radius"]:
        blast_html.append('<p class="muted">No declared connectors on pending or active agents.</p>')
    for item in data["connector_blast_radius"]:
        bots = ", ".join(
            f'{_h(a["name"])} ({_h(a["status"])}, {_h(a["section"])})' for a in item["agents"]
        )
        blast_html.append(
            f'<div class="connector"><strong>{_h(item["connector"])}</strong>'
            f'<p class="muted">{_h(item["agent_count"])} pending or active bots would lose this connector.</p>'
            f"<p>{bots}</p></div>"
        )

    access_html = []
    flagged = data["access_vs_use"]["agents"]
    if not flagged:
        access_html.append('<p class="muted">No access-versus-use flags in the current window.</p>')
    for item in flagged:
        unused = ", ".join(_h(c) for c in item["unused_declared_connectors"]) or "none"
        undeclared = ", ".join(_h(c) for c in item["undeclared_connector_usage"]) or "none"
        actions = "".join(f"<li>{_h(action)}</li>" for action in item["actions"])
        access_html.append(
            f'<div class="flag"><strong>{_h(item["name"])}</strong>'
            f'<p>Declared, unused: {unused}</p>'
            f'<p>Used, undeclared: {undeclared}</p>'
            f"<ul>{actions}</ul></div>"
        )

    policy = content_security_policy(css)
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{_h(policy)}">
<title>rollcall admin dashboard</title>
<style>{css}</style>
</head>
<body>
<header>
<h1>rollcall admin dashboard</h1>
<p class="muted">Read-only inventory. Generated {_h(data["generated_at"])}. Token values are never shown.</p>
<div class="summary">{"".join(pills)}</div>
</header>
<main>
<section>
<h2>Agents by section and owner</h2>
{"".join(sections_html)}
</section>
<section>
<h2>Overlap clusters</h2>
<p class="muted">From find_overlaps at threshold {_h(data["overlap_threshold"])}.</p>
{"".join(clusters_html)}
</section>
<section>
<h2>Blast radius per connector</h2>
<p class="muted">Pending and active bots that declare each connector. If the connector goes down, these bots lose that access.</p>
{"".join(blast_html)}
</section>
<section>
<h2>Access vs use</h2>
<p class="muted">Window: {_h(data["access_vs_use"]["days"])} days.</p>
{"".join(access_html)}
</section>
</main>
</body>
</html>
"""


def write_dashboard(store: Store, path: str) -> str:
    html = render_dashboard(collect_dashboard(store))
    from pathlib import Path

    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(html, encoding="utf-8")
    dest.chmod(0o600)
    return html
