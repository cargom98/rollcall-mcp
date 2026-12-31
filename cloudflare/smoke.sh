#!/usr/bin/env bash
# Post-deploy smoke check. Reads keys from the keys file and never prints them.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
KEYS_FILE="${ROLLCALL_KEYS_DIR:-$HOME/.rollcall}/cloudflare-keys"
MCP_URL="${1:-${ROLLCALL_MCP_URL:-}}"

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  echo "Usage: ./smoke.sh [MCP_URL]"
  echo "MCP_URL defaults to ROLLCALL_MCP_URL. A bare Worker host gets /mcp appended."
  echo "Keys are read from the deploy keys file."
  exit 0
fi

if [[ -z "$MCP_URL" ]]; then
  echo "Pass the Worker MCP URL, for example https://rollcall.<account>.workers.dev/mcp" >&2
  echo "A bare host such as https://rollcall.<account>.workers.dev is accepted; /mcp is appended." >&2
  exit 2
fi
if [[ ! -f "$KEYS_FILE" ]]; then
  echo "Keys file not found: $KEYS_FILE" >&2
  exit 1
fi

# shellcheck disable=SC1090
source "$KEYS_FILE"
if [[ -z "${CONNECTOR_KEY:-}" || -z "${ADMIN_KEY:-}" ]]; then
  echo "Keys file is missing CONNECTOR_KEY or ADMIN_KEY." >&2
  exit 1
fi

VERSION="$(python3 -c 'import json, pathlib, sys; print(json.loads(pathlib.Path(sys.argv[1]).read_text())["version"])' "$ROOT/package.json")"

python3 - "$MCP_URL" "$CONNECTOR_KEY" "$ADMIN_KEY" "$VERSION" <<'PY'
import json, sys, urllib.error, urllib.request
from urllib.parse import urlparse, urlunparse

url, connector, admin, version = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
parsed = urlparse(url)
if parsed.path in ("", "/"):
    url = urlunparse(parsed._replace(path="/mcp"))
    parsed = urlparse(url)
    print(f"appended /mcp -> {url}")
UA = f"rollcall-smoke/{version}"
AGENT = {
    "register_agent", "update_agent", "heartbeat", "report_usage",
    "who_handles", "get_my_record", "route_feedback",
    "claim_agent", "collect_token",
}
ADMIN = AGENT | {
    "list_agents", "get_agent", "approve_agent", "reject_agent", "retire_agent",
    "find_overlaps", "access_vs_use", "stale_agents", "blast_radius",
    "export_inventory", "routing_misses", "connector_health",
    "list_pending_changes", "approve_pending_change", "reject_pending_change",
    "list_claims", "approve_claim", "reject_claim",
    "reissue_bot_token", "revoke_bot_token", "digest",
}

def post(key=None):
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "User-Agent": UA,
    }
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(
        url,
        data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode(),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req) as resp:
            body = resp.read().decode()
            return resp.status, body
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()

def tool_names(body: str) -> set[str]:
    raw = body
    for line in body.splitlines():
        if line.startswith("data:"):
            raw = line[5:].strip()
            break
    data = json.loads(raw)
    return {tool["name"] for tool in data.get("result", {}).get("tools", [])}

status, _ = post()
if status != 401:
    raise SystemExit(f"unauthenticated tools/list: expected 401, got {status}")
print("no auth -> 401")

status, body = post(connector)
if status != 200:
    raise SystemExit(f"connector tools/list failed with HTTP {status}")
names = tool_names(body)
if names != AGENT:
    raise SystemExit(f"connector tools/list mismatch: {sorted(names)}")
print("connector key -> 9 agent tools")

status, body = post(admin)
if status != 200:
    raise SystemExit(f"admin tools/list failed with HTTP {status}")
names = tool_names(body)
if names != ADMIN:
    raise SystemExit(f"admin tools/list mismatch: {sorted(names)}")
print("admin key -> all tools")

origin = f"{parsed.scheme}://{parsed.netloc}"
meta_url = origin + "/.well-known/oauth-protected-resource/mcp"
req = urllib.request.Request(meta_url, headers={"User-Agent": UA})
try:
    with urllib.request.urlopen(req) as resp:
        meta = json.loads(resp.read().decode())
        if resp.status != 200 or "authorization_servers" not in meta:
            raise SystemExit("OAuth protected resource metadata missing")
except urllib.error.HTTPError as exc:
    raise SystemExit(f"OAuth metadata failed with HTTP {exc.code}")
print("oauth metadata -> 200")
PY
