# Cloudflare deploy

This guide deploys the remote MCP Worker in `cloudflare/`. The local Python server is unchanged; see [Local setup](local-setup.md).

Read these with this page:

- [Cloudflare architecture](cloudflare-architecture.md) — Worker, D1, KV, Workers AI, routing, approval lock, rate limits, audit log
- [Cloudflare OAuth and GitHub](cloudflare-oauth-github.md) — scopes, static keys, GitHub OAuth app, distinct connector URLs
- [Cloudflare costs](cloudflare-costs.md) — Free vs Paid estimates
- [Bot identity](bot-identity.md) — per-bot tokens, claim flow, `REQUIRE_BOT_TOKENS`, rollout runbook

Do not commit keys. `./deploy.sh` never prints them. Never put a real key, token, secret, Cloudflare account id, or personal `workers.dev` subdomain in the repository. Use placeholders such as `https://rollcall.<account>.workers.dev`, `<ACCOUNT_ID>`, and `$CLOUDFLARE_API_TOKEN`.

## Prerequisites

- A Cloudflare account with **Workers**, **D1**, **Workers KV**, and **Workers AI** enabled
- A GitHub OAuth app, used only to sign the owner in before an MCP client is granted a scope. Setup: [Cloudflare OAuth and GitHub](cloudflare-oauth-github.md)
- Node.js 22.19 or later and npm (`node --version`)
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
# CLOUDFLARE_API_TOKEN must already be set in the environment. Do not paste the token into the repo.
export CLOUDFLARE_ACCOUNT_ID="<ACCOUNT_ID>"
npx wrangler whoami
```

Set both variables. A token that has only account-level permissions works when `CLOUDFLARE_ACCOUNT_ID` is set. Without that account id, Wrangler may try to list memberships and fail if the token has no User-level permissions. Do not paste a real token or account id into docs, commits, or chat.

Create a custom token scoped to the target account. `./deploy.sh` needs permission to create or reuse the Worker, manage Worker secrets, manage D1, and manage the OAuth KV namespace. Grant at least:

| Permission | Why |
| --- | --- |
| Account · Workers Scripts · Edit | Create and deploy the `rollcall` Worker, and put Worker secrets. The first deploy of a new Worker needs permission to create Workers. Attaching the D1, KV, AI, and rate-limit bindings is part of this deploy. |
| Account · D1 · Edit | `wrangler d1 list`, `d1 create`, `d1 migrations apply --remote`, and `d1 execute --remote`. Workers roles do not grant D1 access. |
| Account · Workers KV Storage · Edit | Required since 0.4.0 for the `rollcall-oauth` namespace. `./deploy.sh` runs `wrangler kv namespace list` and `kv namespace create`. Without this permission the list call fails with **Authentication error code 10000**. 0.4.1 stops with a clear message instead of a Python JSON traceback from `scripts/kv-id.py`. |
| Account · Workers AI · Read | Not required to upload the Worker. `./deploy.sh` does not call Workers AI. Runtime embeddings use the `AI` binding after Workers AI is enabled on the account. Grant **Workers AI · Read** if you want the token to inspect Workers AI; **Workers AI · Edit** is for the Workers AI REST API, which this deploy path does not use. |
| Account · Account Settings · Read | Optional when `CLOUDFLARE_ACCOUNT_ID` is set. Helps Wrangler resolve the account when that variable is unset. |

For `npx wrangler tail rollcall`, the token also needs permission to read that Worker's logs (Workers Metadata Read-Only or broader).

Do not put the API token in the repository. Sources: [Workers roles and permissions](https://developers.cloudflare.com/workers/authorization/workers/), [Wrangler system environment variables](https://developers.cloudflare.com/workers/wrangler/system-environment-variables/), [API token permissions](https://developers.cloudflare.com/fundamentals/api/reference/permissions/).

## Deploy

Create the GitHub OAuth app first, then export `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, and `OWNER_GITHUB_LOGINS` as described in [Cloudflare OAuth and GitHub](cloudflare-oauth-github.md). Then:

```sh
./deploy.sh
```

`./deploy.sh --help` prints `Usage: ./deploy.sh [--rotate]`.

The script is verified against Wrangler 4.177.0, the version pinned in `cloudflare/package.json`. It is idempotent. It:

1. Checks that `npx wrangler --version` is 4.177.0
2. Checks Wrangler authentication with `npx wrangler whoami`
3. Looks up the D1 database named `rollcall` with `npx wrangler d1 list --json`
4. If it is missing, creates it with `npx wrangler d1 create rollcall --update-config=false`, then runs `d1 list --json` again to read the uuid. Wrangler 4.177.0 does not accept `d1 create --json`.
5. Creates or reuses the KV namespace `rollcall-oauth` for OAuth clients, grants, and tokens. If `kv namespace list` fails, deploy exits with the KV permission message above.
6. Writes gitignored `wrangler.local.jsonc` with the D1 id, the KV id, and any owner settings from the environment (`OWNER_GITHUB_LOGINS`, `OWNER_AUTH_MODE`, `ALLOW_STATIC_KEYS`, `STATIC_ADMIN_SCOPE`, `ADMIN_AGENT_IDS`, `ADMIN_KEY_AGENT_ID`, `ADMIN_READ_KEY_AGENT_ID`). The tracked `wrangler.jsonc` keeps placeholder ids and is not modified.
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

The MCP URL is the Worker URL plus `/mcp`, for example `https://rollcall.<account>.workers.dev/mcp`. Clients must support Streamable HTTP. Prefer OAuth. Distinct connector URLs and the query-string rule are in [Cloudflare OAuth and GitHub](cloudflare-oauth-github.md).

During migration, static keys still work while `ALLOW_STATIC_KEYS` is `true`. Send the key as `Authorization: Bearer <key>`. Also send a descriptive `User-Agent`; `workers.dev` Browser Integrity Check can reject default library user agents with error 1010.

Ordinary bots, static key during migration:

```json
{
  "mcpServers": {
    "rollcall": {
      "url": "https://rollcall.<account>.workers.dev/mcp?c=agent",
      "headers": {
        "Authorization": "Bearer <CONNECTOR_KEY>"
      }
    }
  }
}
```

Owner connector, static key during migration:

```json
{
  "mcpServers": {
    "rollcall-admin": {
      "url": "https://rollcall.<account>.workers.dev/mcp?c=admin",
      "headers": {
        "Authorization": "Bearer <ADMIN_KEY>"
      }
    }
  }
}
```

After cutover, drop the static headers and sign in with OAuth on those same distinct URLs. Choose `agent` for `?c=agent` and `admin:manage` for `?c=admin`.

A missing or unknown credential returns HTTP 401.

## Migrate the local database

After the Worker is deployed, copy records from the local SQLite inventory into D1:

```sh
./migrate.sh
./migrate.sh --db /path/to/rollcall.db
./migrate.sh --db /workspace/rollcall-data/rollcall.db --remote
```

`./migrate.sh --help` prints `Usage: ./migrate.sh [--db PATH] [--local|--remote]`.

The default source is `ROLLCALL_DB` if set, otherwise `/workspace/rollcall-data/rollcall.db`. The default target is `--remote`. `--local` writes to the local Wrangler D1 state used by `wrangler dev`. Remote migrate uses `wrangler.local.jsonc` from `./deploy.sh`.

The script copies `agents`, `audit_log`, `usage`, `usage_outcomes`, `route_feedback`, and `embedding_cache`. It does not copy local `admin_keys` rows. The Worker uses secrets and OAuth instead. Pending-change rows are not in the local SQLite schema; they start empty on D1.

## Approve pending bots

Migrated records keep their status. Pending bots stay out of `who_handles` until they are approved.

Connect with `admin:manage` and call `approve_agent` for each pending `agent_id`. `list_agents` with `"status": "pending"` shows the queue. Reject or retire with `reject_agent` and `retire_agent`. After a bot is active, further agent profile edits wait in `list_pending_changes`.

There is no Worker equivalent of `rollcall approve`. That CLI command talks only to the local SQLite database.

To turn Cloudflare routing misses into eval candidates, call admin `routing_misses` or `GET /export/routing-misses` with an admin credential, then run `rollcall eval --import-misses --from-export` or `--from-worker`. Agent credentials cannot read that export.

## Rotate keys

```sh
./deploy.sh --rotate
```

This generates new connector and admin keys, updates both Worker secrets, redeploys, and rewrites the `0600` keys file. Update every remaining static-key bot config afterward. Old keys stop working as soon as the secrets change. `--rotate` also replaces `SESSION_SECRET`, which signs the owner out of `/authorize`.

## Update and redeploy

After pulling new code:

```sh
cd cloudflare
npm install
./deploy.sh
```

A normal `./deploy.sh` reuses existing secrets. It still applies any new D1 migrations and deploys the current Worker code.

Migration `0006_routing_index.sql` creates the routing index tables. After it is applied, the first `who_handles` backfills `agent_routing` and `agent_fts` for existing bots and embeds any missing document vectors with Workers AI. No new Cloudflare resource is required. Vectorize stays optional: create an index yourself only if you also set `ROLLCALL_VECTORIZE=true` and bind `VECTORIZE`.

To compile without uploading:

```sh
npx wrangler deploy --dry-run --config wrangler.local.jsonc
```

After a successful deploy you can check auth and tool lists without printing keys:

```sh
./smoke.sh https://rollcall.<account>.workers.dev/mcp
```

`./smoke.sh` also accepts the bare host `https://rollcall.<account>.workers.dev` and appends `/mcp`. Passing the bare host used to POST to `/`, which returns 200, so the check reported a misleading `expected 401, got 200`. `./smoke.sh --help` shows the usage. It reads `CONNECTOR_KEY` and `ADMIN_KEY` from the keys file, sends `User-Agent: rollcall-smoke/<version>` from `cloudflare/package.json`, and checks: no auth returns 401, the connector key lists only the 9 agent tools, the admin key lists every tool, and OAuth protected-resource metadata returns 200.

## Cut over from static keys

1. Deploy with OAuth secrets set (`GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, `SESSION_SECRET`) and `ALLOW_STATIC_KEYS` left at `true`. Existing connector and admin headers keep working.
2. Finish GitHub OAuth setup. Connect OAuth connectors on distinct URLs: `/mcp?c=agent` with scope `agent`, and `/mcp?c=admin` with scope `admin:manage`.
3. Run `./smoke.sh`. Confirm an OAuth client can call `tools/list`.
4. Set `ALLOW_STATIC_KEYS=false` in the environment and run `./deploy.sh` again. Static Bearer keys then return 401. Manage actions require an OAuth token with `admin:manage`.
5. Rotate or delete the old static keys after every client has moved.

To turn static keys back on during a rollback, set `ALLOW_STATIC_KEYS=true` and redeploy.

## Weekly digest

Admin connectors with `admin:read` or `admin:manage` can call `digest`. Optional `since` is a day window and defaults to 7. The agent role cannot call it.

A Cron Trigger is optional and disabled by default. `wrangler.jsonc` has no `triggers.crons`, and `ENABLE_DIGEST_CRON` is `"false"`. To schedule it later, set `ENABLE_DIGEST_CRON` to `"true"`, add a cron such as `"0 14 * * 1"`, and deploy. The scheduled handler logs only the short summary sentence. Do not put keys in that log.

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
| `Could not list KV namespaces` or Authentication error code 10000 | The token needs Account · Workers KV Storage · Edit. 0.4.0 could surface this as a Python JSON traceback from `scripts/kv-id.py`. |
| `Unknown argument: json` | You are on Wrangler 4.177.0. Do not pass `--json` to `d1 create`. Use `./deploy.sh`, which lists databases after create. |
| Deploy fails on a new Worker | The token needs permission to create Workers, not only edit an existing script. |
| Headless `whoami` fails with an account-list error | Export both `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID`. A token without User-level permissions works when the account id is set. |
| `Missing required secrets: CONNECTOR_KEY, ADMIN_KEY` | Run `./deploy.sh`, or for local dev copy `.dev.vars.example` to `.dev.vars` and set both keys. |
| HTTP 401 from `/mcp` | Send an OAuth access token, or while `ALLOW_STATIC_KEYS` is true, the connector or admin key from the keys file. |
| HTTP 429 from `/mcp` | A rate limit tripped. Wait for `Retry-After`, then retry. |
| `/authorize` returns 503 | Set `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, and `SESSION_SECRET`, and set `OWNER_GITHUB_LOGINS` in `wrangler.local.jsonc`. |
| GitHub login returns 403 | The GitHub login is not listed in `OWNER_GITHUB_LOGINS`. |
| Two connectors share one OAuth sign-in | The host keyed credentials by URL. Use `/mcp?c=agent` and `/mcp?c=admin`. |
| Host stops sending the static Bearer header | The Worker advertised OAuth. Reconnect that connector with OAuth. |
| HTTP 403 error code 1050 | The account has Zero Trust **Require Cloudflare Access protection** turned on, and this hostname has no matching Access policy. Create a self-hosted Access application for the Worker hostname with a Bypass policy, because the Worker already enforces its own tokens. Or turn that account setting off. See [Require Access protection](https://developers.cloudflare.com/cloudflare-one/access-controls/access-settings/require-access-protection/) and [Workers error 1050](https://developers.cloudflare.com/workers/observability/errors/). |
| Error 1010 | Browser Integrity Check on `workers.dev` rejected the client User-Agent. Send a descriptive `User-Agent`, for example `my-bot/1.0`. Default library agents such as Python `urllib` are blocked before the Worker runs. See [error 1010](https://developers.cloudflare.com/support/troubleshooting/http-status-codes/cloudflare-1xxx-errors/error-1010/). |
| `./smoke.sh` says `expected 401, got 200` | The URL was the bare host. Use `/mcp`, or pass the bare host to 0.4.1 `smoke.sh`, which appends `/mcp`. |
| Connector client cannot see admin tools | That is expected for `agent` and `admin:read`. Use `admin:manage` for approve, reject, retire, and pending-change decisions. |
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

`wrangler delete --help` documents `--force` and `--dry-run`. `wrangler d1 delete --help` documents `--skip-confirmation`. After teardown, remove `~/.rollcall/cloudflare-keys` if you no longer need the old keys. Delete the GitHub OAuth app if you no longer need owner login.

## Shared credentials

OAuth agent tokens and the migration connector key are not bound to one `agent_id`. The caller still supplies `agent_id`. After a record has a `bot_token`, writes and `get_my_record` need that token. A bot can still lie about its own purpose, connectors, and accounts. The assistant platform adds MCP connectors account-wide, so every bot can see every connector that platform holds.

Apply D1 migrations `0003_bot_tokens.sql`, `0004_claim_secrets.sql`, `0005_token_hygiene.sql`, and `0006_routing_index.sql` with the usual `wrangler d1 migrations apply`. `0005` adds last-used and expiry columns and closes leftover tokens and claims on already-retired agents. `0006` adds the routing index tables. For an existing fleet, set `REQUIRE_BOT_TOKENS=false` and run `./deploy.sh`, have each bot `claim_agent`, confirm the verification code, approve, then `collect_token` with `claim_secret`. Call `token_hygiene` and confirm `active_without_token` is empty before setting `REQUIRE_BOT_TOKENS=true` and redeploying. `./deploy.sh` copies `REQUIRE_BOT_TOKENS` from the environment into gitignored `wrangler.local.jsonc` when it is set. Optional `BOT_TOKEN_TTL_DAYS` defaults to `0` (no expiry). The full claim flow and runbook are in [Bot identity](bot-identity.md). On Grok Bot, each bot stores the token and claim secret in `/cursor/stores/<its store id>`, not `/workspace`.

Mitigations are bot tokens, pending approval, the approval lock on active records, scoped admin tokens, short-lived OAuth tokens, rate limits, the audit log, and `access_vs_use`. Agent credentials cannot call admin tools. `who_handles` never returns connectors or accounts. Full inventory stays admin-only.
