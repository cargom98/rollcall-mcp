# Cloudflare deploy

This guide deploys the remote MCP Worker in `cloudflare/`. The local Python server is unchanged; see [Local setup](local-setup.md).

Do not commit keys. `./deploy.sh` never prints them.

## Prerequisites

- A Cloudflare account with **Workers**, **D1**, **Workers KV**, and **Workers AI** enabled
- A GitHub OAuth app, used only to sign Carlos in before an MCP client is granted a scope
- Node.js 20 or later and npm (`node --version`)
- Python 3 and OpenSSL (`python3` and `openssl` are required by `./deploy.sh`)
- Git clone of this repository

Workers AI must be available on the account so production `who_handles` can embed with `@cf/baai/bge-small-en-v1.5`. If embeddings fail, matching falls back to BM25.

## Install

```sh
cd cloudflare
npm install
```

## Authenticate Wrangler

Interactive login:

```sh
npx wrangler login
npx wrangler whoami
```

On a machine where the browser cannot reach `localhost:8976`, use the device flow:

```sh
npx wrangler login --device
```

Headless or CI login uses an API token instead of `wrangler login`:

```sh
export CLOUDFLARE_API_TOKEN='<token>'
export CLOUDFLARE_ACCOUNT_ID='<account-id>'
npx wrangler whoami
```

Set both variables. A token that has only account-level permissions works when `CLOUDFLARE_ACCOUNT_ID` is set. Without that account id, Wrangler may try to list memberships and fail if the token has no User-level permissions.

Create a custom token scoped to the target account. `./deploy.sh` needs permission to create or reuse the Worker, manage Worker secrets, and manage D1. Grant at least:

| Permission | Why |
| --- | --- |
| Account · Workers Scripts · Edit | Create and deploy the `rollcall` Worker, and put `CONNECTOR_KEY` / `ADMIN_KEY` secrets. The first deploy of a new Worker needs permission to create Workers. |
| Account · D1 · Edit | `wrangler d1 list`, `d1 create`, `d1 migrations apply --remote`, and `d1 execute --remote`. Workers roles do not grant D1 access. |
| Account · Workers KV Storage · Edit | `wrangler kv namespace list` and `kv namespace create` for the OAuth token store. |
| Account · Account Settings · Read | Optional when `CLOUDFLARE_ACCOUNT_ID` is set. Helps Wrangler resolve the account when that variable is unset. |

For `npx wrangler tail rollcall`, the token also needs permission to read that Worker's logs (Workers Metadata Read-Only or broader). Enable Workers AI on the account; the Worker uses the `AI` binding at runtime.

Do not put the API token in the repository. Sources: [Workers roles and permissions](https://developers.cloudflare.com/workers/authorization/workers/), [Wrangler system environment variables](https://developers.cloudflare.com/workers/wrangler/system-environment-variables/), [D1 import API token](https://developers.cloudflare.com/d1/best-practices/import-export-data/).

## Deploy

```sh
./deploy.sh
```

`./deploy.sh --help` prints `Usage: ./deploy.sh [--rotate]`.

The script is verified against Wrangler 4.177.0, the version pinned in `cloudflare/package.json`. It is idempotent. It:

1. Checks that `npx wrangler --version` is 4.177.0
2. Checks Wrangler authentication with `npx wrangler whoami`
3. Looks up the D1 database named `rollcall` with `npx wrangler d1 list --json`
4. If it is missing, creates it with `npx wrangler d1 create rollcall --update-config=false`, then runs `d1 list --json` again to read the uuid. Wrangler 4.177.0 does not accept `d1 create --json`.
5. Creates or reuses the KV namespace `rollcall-oauth` for OAuth clients, grants, and tokens
6. Writes gitignored `wrangler.local.jsonc` with the D1 id, the KV id, and any owner settings from the environment (`OWNER_GITHUB_LOGINS`, `OWNER_AUTH_MODE`, `ALLOW_STATIC_KEYS`, `STATIC_ADMIN_SCOPE`). The tracked `wrangler.jsonc` keeps placeholder ids and is not modified.
7. Applies `migrations/` to remote D1 with `npx wrangler d1 migrations apply rollcall --remote --force --config wrangler.local.jsonc`
8. Creates `CONNECTOR_KEY`, `ADMIN_KEY`, and `SESSION_SECRET` only when those Worker secrets are missing, unless you pass `--rotate`
9. Stores `GITHUB_CLIENT_ID` and `GITHUB_CLIENT_SECRET` from the environment, or prompts without echoing them. If they are absent, deploy still finishes and `/authorize` returns 503 until the secrets are set.
10. Deploys with `npx wrangler deploy --config wrangler.local.jsonc`
11. Writes the keys to a mode `0600` file and prints the Worker URL and the file path

Default keys file: `~/.rollcall/cloudflare-keys`. Override the directory with `ROLLCALL_KEYS_DIR`. The directory is created as `0700`. The file looks like:

```sh
CONNECTOR_KEY=rc_conn_...
ADMIN_KEY=rc_admin_...
SESSION_SECRET=rc_sess_...
```

The script prints `Keys were not printed. Copy them from that file into bot connector configs.` Read the keys from that file. Do not commit it.

If the secrets already exist and `--rotate` is not set, the script leaves them unchanged. If the local keys file is missing, it generates replacement keys and updates the secrets so the file and the Worker stay in sync.

## Point bots at the Worker

The MCP URL is the Worker URL plus `/mcp`, for example `https://rollcall.<account>.workers.dev/mcp`. Clients must support Streamable HTTP. Send the key as `Authorization: Bearer <key>`. Also send a descriptive `User-Agent`; `workers.dev` Browser Integrity Check can reject default library user agents with error 1010.

Ordinary bots get only the connector key:

```json
{
  "mcpServers": {
    "rollcall": {
      "url": "https://rollcall.<account>.workers.dev/mcp",
      "headers": {
        "Authorization": "Bearer <CONNECTOR_KEY>"
      }
    }
  }
}
```

The owner uses the admin key:

```json
{
  "mcpServers": {
    "rollcall-admin": {
      "url": "https://rollcall.<account>.workers.dev/mcp",
      "headers": {
        "Authorization": "Bearer <ADMIN_KEY>"
      }
    }
  }
}
```

While `ALLOW_STATIC_KEYS` is `true` (the default, for migration):

- **CONNECTOR_KEY** unlocks only the agent tools.
- **ADMIN_KEY** unlocks agent tools plus every admin tool, including approve, reject, retire, and the pending-change queue. Set `STATIC_ADMIN_SCOPE=read` to make this key `admin:read` only.
- **ADMIN_READ_KEY**, if you set that secret, unlocks read and report tools only.

A missing or unknown credential returns HTTP 401. OAuth access tokens are the replacement for these keys. See [OAuth setup](#oauth-setup) and [Cut over from static keys](#cut-over-from-static-keys).

## Migrate the local database

After the Worker is deployed, copy records from the local SQLite inventory into D1:

```sh
./migrate.sh
./migrate.sh --db /path/to/rollcall.db
./migrate.sh --db /workspace/rollcall-data/rollcall.db --remote
```

`./migrate.sh --help` prints `Usage: ./migrate.sh [--db PATH] [--local|--remote]`.

The default source is `ROLLCALL_DB` if set, otherwise `/workspace/rollcall-data/rollcall.db`. The default target is `--remote`. `--local` writes to the local Wrangler D1 state used by `wrangler dev`. Remote migrate uses `wrangler.local.jsonc` from `./deploy.sh`.

The script copies `agents`, `audit_log`, `usage`, `usage_outcomes`, `route_feedback`, and `embedding_cache`. It does not copy local `admin_keys` rows. The Worker uses the two secrets instead.

## Approve pending bots

Migrated records keep their status. Pending bots stay out of `who_handles` until they are approved.

Connect with the admin key and call `approve_agent` for each pending `agent_id`. `list_agents` with `"status": "pending"` shows the queue. Reject or retire with `reject_agent` and `retire_agent`.

There is no Worker equivalent of `rollcall approve`. That CLI command talks only to the local SQLite database.

## Rotate keys

```sh
./deploy.sh --rotate
```

This generates new connector and admin keys, updates both Worker secrets, redeploys, and rewrites the `0600` keys file. Update every bot config afterward. Old keys stop working as soon as the secrets change.

## Update and redeploy

After pulling new code:

```sh
cd cloudflare
npm install
./deploy.sh
```

A normal `./deploy.sh` reuses existing secrets. It still applies any new D1 migrations and deploys the current Worker code.

To compile without uploading:

```sh
npx wrangler deploy --dry-run --config wrangler.local.jsonc
```

After a successful deploy you can check auth and tool lists without printing keys:

```sh
./smoke.sh https://rollcall.<account>.workers.dev/mcp
```

`./smoke.sh --help` shows the usage. It reads `CONNECTOR_KEY` and `ADMIN_KEY` from the keys file, sends `User-Agent: rollcall-smoke/0.3.0`, and checks: no auth returns 401, the connector key lists only the 7 agent tools, the admin key lists every tool, and OAuth protected-resource metadata returns 200.

## Logs

```sh
npx wrangler tail rollcall
npx wrangler tail rollcall --format pretty
```

`wrangler tail --help` lists `--format`, `--status`, `--search`, and the other filters. Observability logs and traces are enabled in `wrangler.jsonc`.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| `Wrangler is not authenticated` | Run `npx wrangler login`, or export `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID`. Then `npx wrangler whoami`. |
| `Could not determine the D1 database id` | The token needs Account · D1 · Edit. Run `npx wrangler d1 list --json`. Wrangler 4.177.0 has no `d1 create --json`; the script creates the database, then lists it. |
| `Unknown argument: json` | You are on Wrangler 4.177.0. Do not pass `--json` to `d1 create`. Use `./deploy.sh`, which lists databases after create. |
| Deploy fails on a new Worker | The token needs permission to create Workers, not only edit an existing script. |
| Headless `whoami` fails with an account-list error | Export both `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID`. A token without User-level permissions works when the account id is set. |
| `Missing required secrets: CONNECTOR_KEY, ADMIN_KEY` | Run `./deploy.sh`, or for local dev copy `.dev.vars.example` to `.dev.vars` and set both keys. |
| HTTP 401 from `/mcp` | Send an OAuth access token, or while `ALLOW_STATIC_KEYS` is true, the connector or admin key from the keys file. |
| HTTP 429 from `/mcp` | A rate limit tripped. Wait for `Retry-After`, then retry. |
| `/authorize` returns 503 | Set `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, and `SESSION_SECRET`, and set `OWNER_GITHUB_LOGINS` in `wrangler.local.jsonc`. |
| GitHub login returns 403 | The GitHub login is not listed in `OWNER_GITHUB_LOGINS`. |
| HTTP 403 error code 1050 | The account has Zero Trust **Require Cloudflare Access protection** turned on, and this hostname has no matching Access policy. Create a self-hosted Access application for the Worker hostname with a Bypass policy, because the Worker already enforces its own bearer keys. Or turn that account setting off. See [Require Access protection](https://developers.cloudflare.com/cloudflare-one/access-controls/access-settings/require-access-protection/) and [Workers error 1050](https://developers.cloudflare.com/workers/observability/errors/). |
| Error 1010 | Browser Integrity Check on `workers.dev` rejected the client User-Agent. Send a descriptive `User-Agent`, for example `my-bot/1.0`. Default library agents such as Python `urllib` are blocked before the Worker runs. See [error 1010](https://developers.cloudflare.com/support/troubleshooting/http-status-codes/cloudflare-1xxx-errors/error-1010/). |
| Connector client cannot see admin tools | That is expected. Use the admin key for inventory and approval tools. |
| `who_handles` returns `"matching": "lexical"` | Workers AI is unavailable. Confirm Workers AI is enabled and check `npx wrangler tail rollcall`. |
| `./migrate.sh` says the local database was not found | Pass `--db` with the real SQLite path. The default is `/workspace/rollcall-data/rollcall.db`. |
| Remote migrate asks for `wrangler.local.jsonc` | Run `./deploy.sh` first so the real D1 id is written to that gitignored file. |
| `wrangler dev` warns that AI must run remotely | Expected. Local hybrid matching needs Cloudflare authentication and Workers AI. |
| Wrangler warns that `workers_dev` or `preview_urls` is unset | Current `wrangler.jsonc` sets `workers_dev: true` and `preview_urls: false`. Pull the latest config. |

## Teardown

These commands delete remote resources. They are irreversible for the Worker and the D1 data.

```sh
cd cloudflare
npx wrangler delete rollcall
npx wrangler d1 delete rollcall
npx wrangler kv namespace delete --namespace-id <oauth-kv-id> --skip-confirmation
```

`wrangler delete --help` documents `--force` and `--dry-run`. `wrangler d1 delete --help` documents `--skip-confirmation`. After teardown, remove `~/.rollcall/cloudflare-keys` if you no longer need the old keys.

## OAuth setup

The Worker is both the MCP resource server and the OAuth 2.1 authorization server, using `@cloudflare/workers-oauth-provider`. Clients can register with dynamic client registration at `/oauth/register`. Authorization uses PKCE. Access tokens last 15 minutes. Refresh tokens last 7 days and rotate on use.

Owner sign-in defaults to GitHub, not Cloudflare Access. The production hostname currently uses an Access Bypass policy so bots can reach `/mcp`. A Bypass policy does not send `Cf-Access-Jwt-Assertion`, so Access cannot identify Carlos on `/authorize` until that policy changes. GitHub login works with Bypass left in place. Set `OWNER_AUTH_MODE=access` only after `/authorize` and `/callback` are covered by an Access policy that allows only the owner, and set `ACCESS_TEAM_DOMAIN`, `ACCESS_AUD`, and `OWNER_EMAILS`.

1. Create a GitHub OAuth app. Homepage URL: the Worker origin, for example `https://rollcall.<account>.workers.dev`. Callback URL: `https://rollcall.<account>.workers.dev/callback`. For local `wrangler dev`, add `http://localhost:8787/callback`.
2. Export the client id and secret in the shell that runs deploy. Do not put them in the repo.

```sh
export GITHUB_CLIENT_ID='<client-id>'
export GITHUB_CLIENT_SECRET='<client-secret>'
export OWNER_GITHUB_LOGINS='<your-github-login>'
./deploy.sh
```

3. Confirm `OWNER_GITHUB_LOGINS` landed in gitignored `wrangler.local.jsonc`. An empty allowlist rejects every GitHub login.
4. If the account requires Access protection, keep a Bypass policy on the Worker hostname, or add Bypass for `/authorize`, `/callback`, `/oauth/token`, `/oauth/register`, and the `/.well-known/oauth-*` paths. `/mcp` must stay reachable by bots. The Worker still requires a token or, during migration, a static key.
5. Point the assistant platform at `https://rollcall.<account>.workers.dev/mcp` and choose OAuth. The client registers itself, then opens `/authorize`. Carlos signs in with GitHub, then picks one scope: `agent`, `admin:read`, or `admin:manage`.

Scopes:

| Scope | Tools |
| --- | --- |
| `agent` | `register_agent`, `update_agent`, `heartbeat`, `report_usage`, `who_handles`, `get_my_record`, `route_feedback` |
| `admin:read` | `list_agents`, `get_agent`, `find_overlaps`, `access_vs_use`, `stale_agents`, `blast_radius`, `export_inventory`, `routing_misses`, `connector_health`, `list_pending_changes` |
| `admin:manage` | everything in `agent` and `admin:read`, plus `approve_agent`, `reject_agent`, `retire_agent`, `approve_pending_change`, `reject_pending_change` |

Give ordinary bots an `agent` token. Use `admin:read` for inventory review. Use `admin:manage` only for a connector Carlos controls.

## Approval lock

After a bot is `active`, an agent-role `register_agent` or `update_agent` does not change the live record. The Worker stores a pending change with the old and new values. `heartbeat` and `report_usage` still apply immediately. Pending, rejected, and retired records can still be updated by the agent role. An agent-role call cannot change `status`.

Review the queue with an `admin:read` or `admin:manage` credential:

- `list_pending_changes`
- `approve_pending_change` with `change_id` (`admin:manage`)
- `reject_pending_change` with `change_id` (`admin:manage`)

## Cut over from static keys

1. Deploy this version with `ALLOW_STATIC_KEYS` left at `true`. Existing connector and admin headers keep working.
2. Finish GitHub OAuth setup and reconnect each platform connector with OAuth. Grant `agent` to bot connectors and `admin:manage` only to the owner connector.
3. Confirm `./smoke.sh` still passes, then confirm an OAuth client can call `tools/list`.
4. Set `ALLOW_STATIC_KEYS=false` in the environment and run `./deploy.sh` again. Static Bearer keys then return 401. Manage actions require an OAuth token with `admin:manage`.
5. Rotate or delete the old static keys after every client has moved. `./deploy.sh --rotate` replaces `CONNECTOR_KEY`, `ADMIN_KEY`, and `SESSION_SECRET`. Rotating `SESSION_SECRET` signs the owner out of `/authorize`.

To turn static keys back on during a rollback, set `ALLOW_STATIC_KEYS=true` and redeploy.

## Rate limits

`wrangler.jsonc` sets three Workers Rate Limiting bindings. Limits are per Cloudflare location and approximate.

| Binding | Default | Key |
| --- | --- | --- |
| `UNAUTH_RATE_LIMITER` | 20 requests / 60 seconds | client IP, when no Bearer token is sent |
| `IP_RATE_LIMITER` | 300 requests / 60 seconds | client IP, when a Bearer token is sent |
| `CREDENTIAL_RATE_LIMITER` | 300 requests / 60 seconds | SHA-256 of the Bearer token |

A tripped limit returns HTTP 429 with `Retry-After: 60`. Change `limit` in `wrangler.jsonc` and redeploy. `period` must be 10 or 60.

## Shared connector key

During migration, one connector key is still shared by every ordinary bot. OAuth agent tokens are also not bound to one `agent_id`. rollcall cannot verify which bot is calling. The caller supplies `agent_id`. Any bot that has an agent credential can read or change another bot's record if it knows the ID. A bot can still lie about its own purpose, connectors, and accounts. The assistant platform adds MCP connectors account-wide, so every bot can see every connector that platform holds.

Mitigations are pending approval, the approval lock on active records, scoped admin tokens, short-lived OAuth tokens, rate limits, the audit log, and `access_vs_use`. Agent credentials cannot call admin tools. `who_handles` never returns connectors or accounts. Full inventory stays admin-only.
