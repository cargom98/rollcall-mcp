# Local setup

This guide sets up the Python rollcall server on a fresh Linux machine. Bots connect over MCP stdio. For the hosted Worker, see [Cloudflare deploy](cloudflare-deploy.md), [architecture](cloudflare-architecture.md), [OAuth and GitHub](cloudflare-oauth-github.md), and [costs](cloudflare-costs.md). Per-bot tokens and the claim rollout are in [Bot identity](bot-identity.md).

## Prerequisites

- Linux
- Python 3.11 or later (`python3 --version`)
- `git`
- Optional: [`uv`](https://docs.astral.sh/uv/) for creating the virtual environment
- Optional, for local Worker development: Node.js 22.19 or later and npm

The package is `rollcall-mcp`. It installs the `rollcall` command.

## Clone and install

Use a virtual environment directory that is not dot-named. Some environments delete hidden caches such as `.venv`.

```sh
git clone https://github.com/cargom98/rollcall-mcp.git
cd rollcall-mcp
python3 -m venv venv
./venv/bin/pip install -c constraints.txt -e '.[test]'
```

With uv:

```sh
uv venv venv --python python3.11
uv pip install --python ./venv/bin/python -c constraints.txt -e '.[test]'
```

Confirm the CLI:

```sh
./venv/bin/rollcall --version
./venv/bin/rollcall --help
```

## Data directory and environment variables

By default the SQLite database is `/workspace/rollcall-data/rollcall.db`. The embedding model cache is `/workspace/rollcall-data/models`.

| Variable | Default | Purpose |
| --- | --- | --- |
| `ROLLCALL_DB` | `/workspace/rollcall-data/rollcall.db` | SQLite inventory. Empty values are rejected. |
| `ROLLCALL_ADMIN_KEY` | unset | Required to start `rollcall serve --role admin`. |
| `ROLLCALL_MODEL_DIR` | `/workspace/rollcall-data/models` | Local `BAAI/bge-small-en-v1.5` cache. |
| `ROLLCALL_EMBEDDINGS` | `auto` | Set to `off` to force lexical matching. |
| `ROLLCALL_STALE_DAYS` | `14` | Heartbeat age used by stale warnings. |
| `ROLLCALL_CHECK_MERGE_OVERLAP` | `0.50` | `check_new_agent` overlap score at or above this recommends merge. |
| `ROLLCALL_CHECK_EXTEND_OVERLAP` | `0.35` | `check_new_agent` overlap score at or above this recommends extend. |
| `ROLLCALL_CHECK_EXTEND_MATCH` | unset | `check_new_agent` match score at or above this recommends extend. Unset uses the who_handles strong threshold. |
| `ROLLCALL_ALLOW_MODEL_DOWNLOAD` | unset | Set to `1` to allow a download when a cached model is already present. |
| `ADMIN_AGENT_IDS` | unset | Comma-separated admin bot ids. When set, admin tools require `caller_agent_id` and a key bound with `--agent-id`. |
| `REQUIRE_BOT_TOKENS` | `true` | When true, unclaimed records cannot be written or read with `get_my_record`. Set `false` only while an existing fleet claims tokens. |
| `BOT_TOKEN_PEPPER` | unset | Optional secret mixed into bot-token hashes. Changing it invalidates every token. |
| `BOT_TOKEN_TTL_DAYS` | `0` | Optional token lifetime in days. `0` means tokens do not expire. Applies to tokens issued after the setting is on. |

If you override `ROLLCALL_DB`, put it in a dedicated directory owned by the current user with permission `0700`. The default data directory is created as `0700` and the database files as `0600`.

```sh
mkdir -p /workspace/rollcall-data
chmod 700 /workspace/rollcall-data
export ROLLCALL_DB=/workspace/rollcall-data/rollcall.db
```

Use the same `ROLLCALL_DB` for the owner CLI, both MCP connectors, and admin-key commands.

## Create admin keys

Admin keys are created from the owner's shell. The create command prints the key once, to stdout. The database stores only its SHA-256 hash.

```sh
./venv/bin/rollcall admin-key create --label inventory-reader --scope read
./venv/bin/rollcall admin-key create --label inventory-manager --scope manage
# When ADMIN_AGENT_IDS is set:
# ./venv/bin/rollcall admin-key create --label inventory-manager --scope manage --agent-id <admin-bot-id>
./venv/bin/rollcall admin-key list
./venv/bin/rollcall admin-key revoke --label inventory-reader
```

- **read**: `list_agents`, `get_agent`, `find_overlaps`, `check_new_agent`, `access_vs_use`, `stale_agents`, `blast_radius`, `export_inventory`, `routing_misses`, `connector_health`, `list_pending_changes`, `list_claims`, `digest`, `token_hygiene`
- **manage**: all agent tools, all read tools, plus `approve_agent`, `reject_agent`, `retire_agent`, `approve_pending_change`, `reject_pending_change`, `approve_claim`, `reject_claim`, `reissue_bot_token`, and `revoke_bot_token`

Labels stay reserved after revocation. Use a new label for a replacement key. Copy the printed key into the admin connector config. Do not commit it.

## Run the MCP server

Each bot connection starts its own stdio process. All processes share one database.

Agent role (no key):

```sh
ROLLCALL_DB=/workspace/rollcall-data/rollcall.db ./venv/bin/rollcall serve --role agent
```

Admin role:

```sh
ROLLCALL_DB=/workspace/rollcall-data/rollcall.db \
ROLLCALL_ADMIN_KEY='<admin-key>' \
./venv/bin/rollcall serve --role admin
```

`serve --help` shows `--role {agent,admin}`. The default role is `agent`. The admin server refuses to start if the key is missing, unknown, or revoked.

## MCP client configuration

Give ordinary bots only the agent connector. Give an admin connector only to the owner or a bot the owner trusts.

Agent:

```json
{
  "mcpServers": {
    "rollcall": {
      "command": "/absolute/path/to/rollcall-mcp/venv/bin/rollcall",
      "args": ["serve", "--role", "agent"],
      "env": {
        "ROLLCALL_DB": "/workspace/rollcall-data/rollcall.db"
      }
    }
  }
}
```

Admin:

```json
{
  "mcpServers": {
    "rollcall-admin": {
      "command": "/absolute/path/to/rollcall-mcp/venv/bin/rollcall",
      "args": ["serve", "--role", "admin"],
      "env": {
        "ROLLCALL_DB": "/workspace/rollcall-data/rollcall.db",
        "ROLLCALL_ADMIN_KEY": "<admin-key>"
      }
    }
  }
}
```

Replace the command path and `<admin-key>`. Both connectors must use the same database.

## Owner CLI

These commands need shell access to the database. They do not need an admin key.

```sh
./venv/bin/rollcall list
./venv/bin/rollcall list --status pending --section GM
./venv/bin/rollcall approve <agent_id>
./venv/bin/rollcall export --format json
./venv/bin/rollcall export --format md
./venv/bin/rollcall eval
./venv/bin/rollcall eval --verbose
./venv/bin/rollcall eval --import-misses
./venv/bin/rollcall eval --promote-candidates
./venv/bin/rollcall pending
./venv/bin/rollcall pending --status approved
./venv/bin/rollcall pending approve <change_id>
./venv/bin/rollcall pending reject <change_id>
./venv/bin/rollcall claims list
./venv/bin/rollcall claims approve <claim_id>
./venv/bin/rollcall claims reject <claim_id>
./venv/bin/rollcall token reissue <agent_id>
./venv/bin/rollcall token revoke <agent_id>
./venv/bin/rollcall dashboard --out ./rollcall-dashboard.html
./venv/bin/rollcall digest
./venv/bin/rollcall digest --since 7 --format text
```

`dashboard --out` writes a static HTML file from the local database. It shows agents by section and owner, status, last heartbeat, token state (`has token`, `no token`, or `revoked`), overlap clusters, blast radius per connector, and access vs use. It never writes token values, hashes, admin keys, or claim secrets. The file is mode `0600`.

`list --status` accepts `pending`, `active`, `rejected`, or `retired`. Exports go to stdout and contain the full inventory. Save them only to a private location, for example with `umask 077`.

`rollcall digest` is the owner CLI for the same admin `digest` tool. It defaults to a 7-day window and JSON output with a short `summary` sentence a scheduled bot can relay. Use `--format text` to print only that sentence. The agent role cannot call `digest`.

After a bot is active, agent `register_agent` and `update_agent` queue a pending change instead of applying it. `rollcall pending` lists those changes. Approve or reject them from the owner CLI or with a manage admin key. Heartbeats and usage reports still apply immediately. Local stdio has no rate limiting.

Opening the database creates `pending_agent_changes` if it is missing. The upgrade does not drop or rewrite existing agent rows. Back up the database first if you want a restore point; see Backups below.

## Bot identity

The first `register_agent` returns `bot_token` once. The bot saves it in private storage and sends it on later writes and `get_my_record`. Existing records without a token use `claim_agent`, owner approval after checking `verification_code`, then `collect_token` with `claim_secret`. See [Bot identity](bot-identity.md).

For a fleet that already has records, set `REQUIRE_BOT_TOKENS=false`, upgrade, have each bot claim and collect, then set `REQUIRE_BOT_TOKENS=true`. Put the same value on every connector process. On Grok Bot, each bot stores the token and claim secret in `/cursor/stores/<its store id>`, not `/workspace`.

Bot registration prompt snippet:

```
Register with rollcall using your own agent_id. On the first register_agent response, save bot_token in your private bot store. Never write it to /workspace, shared folders, chat, or logs. Pass bot_token on later register_agent, update_agent, heartbeat, report_usage, get_my_record, and route_feedback calls. If your record has no token, call claim_agent, save claim_secret in your private bot store, tell the owner only the verification_code, wait for approval, then collect_token with agent_id, claim_id, and claim_secret.
```

`eval` scores `evals/routing.yaml` in a temporary database. It does not use the live inventory. `--file` points at another evaluation file.

## Backups

Stop writers if you can, then copy the database and its SQLite sidecar files:

```sh
umask 077
mkdir -p /workspace/rollcall-data/backups
cp -a /workspace/rollcall-data/rollcall.db \
      /workspace/rollcall-data/rollcall.db-wal \
      /workspace/rollcall-data/rollcall.db-shm \
      /workspace/rollcall-data/backups/ 2>/dev/null || true
```

If WAL files are absent, copying `rollcall.db` is enough. Keep backups private: they contain the full inventory and admin-key hashes.

To restore, stop the connectors, replace the database files, and start the connectors again.

## Choosing your admin bot

Pick one bot, or a short list, that is allowed to use admin tools. Put those ids in `ADMIN_AGENT_IDS`. Create each admin key with `--agent-id` matching one of those ids. Admin MCP calls must then send `caller_agent_id`.

This binding stops accidental or misrouted admin use and writes an audit row when a call is refused. It does not isolate bots that share connectors and secrets. In hosts such as Grok Bot, any bot that can reach the admin credential could still present it with the right id. Keep the admin key in a connector only the admin bot or the owner can reach. OAuth on the Cloudflare Worker identifies the person, not the bot.

## Tests and routing eval

```sh
./venv/bin/pytest -q
./venv/bin/rollcall eval --verbose
./venv/bin/rollcall eval --import-misses
./venv/bin/rollcall eval --promote-candidates
```

Tests use temporary databases. The 0.3.0 hybrid eval on `evals/routing.yaml` is 96.7% top-1. The regression floor is 93.3%. `--import-misses` writes reviewable candidates and does not change `routing.yaml`. Promote only after mapping `expected` to a fixture name.

## Local Worker development

This subsection runs the Cloudflare Worker on the same machine. It does not deploy.

Prerequisites: Node.js 22.19 or later.

```sh
cd cloudflare
npm install
cp .dev.vars.example .dev.vars
```

Edit `.dev.vars` and set local values for `CONNECTOR_KEY`, `ADMIN_KEY`, `SESSION_SECRET`, `GITHUB_CLIENT_ID`, and `GITHUB_CLIENT_SECRET`. `.dev.vars` is gitignored. Pass the owner login at startup, for example `npx wrangler dev --var OWNER_GITHUB_LOGINS:<github-login>`, so the tracked config stays unchanged. Then apply the local D1 schema and start the dev server. Local OAuth also needs the KV binding from `wrangler.jsonc`; `wrangler dev` creates a local KV namespace for it.

```sh
npx wrangler d1 migrations apply rollcall --local
npx wrangler dev
```

`wrangler dev` listens on `http://localhost:8787` by default. The MCP endpoint is `http://localhost:8787/mcp`. Health is `http://localhost:8787/health`.

Local MCP client example:

```json
{
  "mcpServers": {
    "rollcall": {
      "url": "http://localhost:8787/mcp",
      "headers": {
        "Authorization": "Bearer <CONNECTOR_KEY>"
      }
    }
  }
}
```

Use the admin key in the same header when you need admin tools. Workers AI always calls the Cloudflare account, even during local development, and needs Wrangler authentication for hybrid matching. Without Workers AI, `who_handles` falls back to lexical matching.

Worker tests and the offline routing eval:

```sh
npm test
npm run eval
```

`npm run eval` uses the local Python embedding model. It does not call Workers AI.
