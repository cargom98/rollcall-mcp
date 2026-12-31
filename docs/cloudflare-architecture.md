# Cloudflare architecture

This page describes the remote MCP Worker in `cloudflare/` as implemented in 0.4.1. Deploy steps are in [Cloudflare deploy](cloudflare-deploy.md). Auth and GitHub OAuth are in [Cloudflare OAuth and GitHub](cloudflare-oauth-github.md). Cost estimates are in [Cloudflare costs](cloudflare-costs.md). Per-bot tokens are in [Bot identity](bot-identity.md).

The local Python stdio server is a separate process model. The Worker reuses the same inventory fields, hybrid routing blend, and tool names, and adds remote auth, D1, KV, and Workers AI.

## Components

```mermaid
flowchart LR
  bots["MCP clients<br/>bots and owner"]
  github["GitHub OAuth<br/>owner identity only"]
  worker["Worker rollcall<br/>Streamable HTTP /mcp"]
  oauth["workers-oauth-provider<br/>DCR, PKCE, tokens"]
  kv["KV rollcall-oauth<br/>clients, grants, tokens"]
  d1["D1 rollcall<br/>inventory and audit"]
  ai["Workers AI<br/>@cf/baai/bge-small-en-v1.5"]
  rl["Rate limit bindings"]

  bots -->|"HTTPS /mcp"| worker
  bots -->|"/authorize /oauth/*"| oauth
  oauth --> github
  oauth --> kv
  worker --> oauth
  worker --> rl
  worker --> d1
  worker --> ai
```

| Piece | Binding / path | Role |
| --- | --- | --- |
| Worker `rollcall` | `src/index.ts` | One isolate handles every request. Rate limits run first, then the OAuth provider. |
| MCP resource | `/mcp` | Streamable HTTP via `agents/mcp/server`. Query strings such as `?c=agent` are ignored; routing uses the path. |
| Authorization server | `/authorize`, `/oauth/token`, `/oauth/register`, `/callback` | Same Worker. Dynamic client registration, PKCE, consent page. |
| D1 database `rollcall` | `DB` | Inventory, usage, feedback, embedding cache, pending changes, append-only audit log. |
| KV namespace `rollcall-oauth` | `OAUTH_KV` | OAuth clients, grants, and tokens for `@cloudflare/workers-oauth-provider`. |
| Workers AI | `AI` | Embeddings for hybrid `who_handles`. Failure falls back to BM25. |
| Rate limiters | `UNAUTH_RATE_LIMITER`, `IP_RATE_LIMITER`, `CREDENTIAL_RATE_LIMITER` | Approximate per-location limits. Over limit returns HTTP 429 and `Retry-After: 60`. |

`wrangler.jsonc` enables `workers_dev`, disables preview URLs, and turns on Workers Logs and traces. Tracked config keeps placeholder D1 and KV ids. `./deploy.sh` writes the real ids to gitignored `wrangler.local.jsonc`.

Health is `GET /health` and `GET /`. Both return `{ ok: true, service: "rollcall", transport: "mcp-streamable-http" }`.

The read-only admin dashboard is `GET /admin`. It is not an MCP tool. The Worker requires the GitHub owner session or an admin Bearer token, and it refuses the agent role. Access Bypass on `workers.dev` does not open this page.

`GET /export/routing-misses` is an admin-only read of confirmed routing misses for `rollcall eval --import-misses`. It requires an `admin:read` or `admin:manage` Bearer token (OAuth or a static admin key). Agent credentials receive HTTP 403. Optional `days` defaults to 3650. The JSON body matches the `confirmed` list on `routing_misses`.

## Request path

1. `enforceRateLimit` reads `Authorization`. No Bearer token uses the unauthenticated IP limiter (20 requests / 60 seconds). A Bearer token uses the IP limiter and the credential-hash limiter (300 / 60 seconds each).
2. `OAuthProvider` matches `apiRoute: "/mcp"` on the pathname. A request to `/mcp?c=agent` is still the MCP resource.
3. Unauthenticated `/mcp` returns 401 with `WWW-Authenticate` that points at `/.well-known/oauth-protected-resource`. The advertised resource is `{origin}/mcp`.
4. A valid OAuth access token, or a static key while `ALLOW_STATIC_KEYS` is not `false`, becomes a scope: `agent`, `admin:read`, or `admin:manage`.
5. `handleMcp` builds a D1 `Store` and an MCP server that registers only the tools for that scope.
6. `GET /admin` is handled outside `/mcp`. Unauthenticated browsers start GitHub owner login. Admin Bearer tokens (`admin:read` or `admin:manage`) can fetch the HTML. Agent tokens receive 403.
7. `GET /export/routing-misses` is handled outside `/mcp`. It still requires an admin credential and never returns data to the agent role.

The Worker does not bind the OAuth client to an `agent_id`. After a record has a `bot_token`, writes and `get_my_record` require that token. See [Bot identity](bot-identity.md).

## D1 schema and migrations

Migrations live in `cloudflare/migrations/`. `./deploy.sh` applies them with `wrangler d1 migrations apply rollcall --remote`.

**`0001_init.sql`** creates the 0.3.0 inventory:

| Table | Purpose |
| --- | --- |
| `agents` | One row per bot. Status is `pending`, `active`, `rejected`, or `retired`. List fields are JSON text. |
| `audit_log` | Append-only. Triggers abort `UPDATE` and `DELETE`. |
| `usage` | Aggregated count per agent, connector, and tool. |
| `usage_outcomes` | One row per usage report that included `ok` or `error`. |
| `route_feedback` | `mine` / `not_mine` / `partial` for later routing. |
| `embedding_cache` | Vectors keyed by model and SHA-256 of the text. D1 stores JSON arrays. |
| `agent_routing` | Per-agent content hash, BM25 tokens, and document/example vectors. |
| `agent_fts` | FTS5 index of the stemmed routing tokens. |
| `routing_meta` | Index generation and backfill flag. |

Admin keys are Worker secrets, not D1 rows. Local `admin_keys` are not copied by `./migrate.sh`.

**`0002_approval_lock.sql`** adds `pending_agent_changes`: queued profile diffs for `active` bots, with status `pending`, `approved`, `rejected`, or `superseded`.

**`0003_bot_tokens.sql`** adds `bot_token_hash`, `bot_token_issued_at`, and `bot_token_revoked_at` on `agents`, plus `bot_claims`. Existing rows keep a NULL hash until the bot claims a token.

**`0004_claim_secrets.sql`** adds `claim_secret_hash` and `verification_code` on `bot_claims`.

**`0005_token_hygiene.sql`** adds `bot_token_last_used_at` and `bot_token_expires_at` on `agents`. Existing rows keep NULL until a token is used or issued with expiry. The same migration revokes leftover tokens and uncollected claims on agents that are already retired.

**`0006_routing_index.sql`** adds `agent_routing`, `agent_fts`, and `routing_meta`. Existing agents are backfilled on the first `who_handles` after the migration. Register and update write the index immediately.

Warm `who_handles` reads the routing generation, runs an FTS5 `MATCH` for the BM25 leg, looks up the query embedding, and aggregates recent `usage_outcomes`. It reuses an isolate cache of active routing rows, stored vectors, and feedback. The cache reloads when the generation changes or after 60 seconds so heartbeat freshness stays bounded. It does not `SELECT * FROM agents`. See [Cloudflare costs](cloudflare-costs.md).

## Hybrid routing

Only `active` bots are ranked. The Worker uses the same blend as the Python 0.3.0 router:

- Lexical: BM25 over name and keywords (counted three times), purpose, section, and `example_requests`.
- Semantic: Workers AI `@cf/baai/bge-small-en-v1.5`, 384-dimensional vectors, CLS pooling, L2-normalized. Document cosine is averaged with the best example cosine.
- Blend: `0.20 * lexical + 0.80 * semantic`, then exact-hit, feedback, `does_not_handle`, stale, and unhealthy adjustments.

`register_agent` and `update_agent` embed the bot document and example requests when routing text changes, then store those vectors in `agent_routing`. Unchanged text reuses the stored vectors. `who_handles` embeds the request and feedback requests, using `embedding_cache` for repeats. The BM25 leg reads `agent_fts` and scores with the same 0.20 / 0.80 hybrid as the local server.

Optional Vectorize: if a `VECTORIZE` binding is present **and** `ROLLCALL_VECTORIZE=true`, the Worker upserts document vectors and, only when more than 100 active bots are loaded, unions Vectorize neighbors with FTS hits before scoring. The default deployment needs no Vectorize index. Leave the flag unset to keep exact full-fleet scoring from D1 vectors.

If Workers AI is unavailable, matching falls back to BM25 and the response includes `matching: "lexical"`.

## Approval lock and pending-change queue

After a bot is `active`, an agent-scope `register_agent` or `update_agent` does not change the live row. The Worker writes a pending change with old and new values. A newer agent edit marks the previous pending row `superseded`. `heartbeat` and `report_usage` still apply immediately. Pending, rejected, and retired records can still be updated by the agent role. Agent calls cannot change `status`.

`check_new_agent` (`admin:read` and `admin:manage`) is a read-only pre-creation check. It reuses the hybrid ranker and the overlap formula, includes pending bots, and recommends create, extend, or merge. Thresholds come from `ROLLCALL_CHECK_MERGE_OVERLAP`, `ROLLCALL_CHECK_EXTEND_OVERLAP`, and `ROLLCALL_CHECK_EXTEND_MATCH`, or from the call arguments. The agent scope cannot list or call it.

Admin review:

- `list_pending_changes` (`admin:read` and `admin:manage`)
- `approve_pending_change` / `reject_pending_change` (`admin:manage` only)
- `digest` (`admin:read` and `admin:manage`) returns one compact weekly summary. Agent credentials cannot call it.

## Weekly digest

`digest` reuses `stale_agents`, `connector_health`, and `routing_misses`, then adds pending approvals, pending profile changes, pending bot-token claims, and active agents without a token. Optional `since` is a day window (default 7). Newly stale means the heartbeat or review date crossed the stale threshold inside that window. The result is structured JSON plus a short `summary` sentence.

A Cloudflare Cron Trigger is optional and disabled by default: `wrangler.jsonc` has no `triggers.crons`, and `ENABLE_DIGEST_CRON` is `"false"`. The scheduled handler logs only the summary sentence when both are enabled. This repository change does not deploy the Worker.

Approving applies the proposed fields as `admin` and records `approve_change` in the audit log.

## Bot identity

The first `register_agent` returns a one-time `bot_token`. D1 stores only the hash. Later writes and `get_my_record` require that token. A successful check updates `bot_token_last_used_at` at most about once an hour per token. `token_hygiene` lists tokens by last use and active agents that still have no token. `retire_agent` revokes the token and rejects uncollected claims. `BOT_TOKEN_TTL_DAYS` defaults to 0 (no expiry). Existing rows with a NULL hash use `claim_agent`, owner approval after checking `verification_code`, and `collect_token` with `claim_secret`. `REQUIRE_BOT_TOKENS` defaults to true. Set it false only while an existing fleet claims tokens. See [Bot identity](bot-identity.md).

## Rate limiting

`wrangler.jsonc` sets three Workers Rate Limiting bindings. Limits are per Cloudflare location and approximate.

| Binding | Default | Key |
| --- | --- | --- |
| `UNAUTH_RATE_LIMITER` | 20 requests / 60 seconds | client IP, when no Bearer token is sent |
| `IP_RATE_LIMITER` | 300 requests / 60 seconds | client IP, when a Bearer token is sent |
| `CREDENTIAL_RATE_LIMITER` | 300 requests / 60 seconds | SHA-256 of the Bearer token |

A tripped limit returns HTTP 429 with `Retry-After: 60`. Change `limit` in `wrangler.jsonc` and redeploy. `period` must be 10 or 60.

## Audit log

Every tool call writes an `audit_log` row with actor role, tool name, and `allowed`, `denied`, or `error`. Inventory mutations also write create, update, heartbeat, usage, feedback, status, and pending-change actions. Audit rows never contain Bearer tokens or OAuth secrets. D1 triggers keep the table append-only.

## Source map

| Path | What it implements |
| --- | --- |
| `cloudflare/src/index.ts` | Rate limit, then OAuth provider. Optional digest cron stays off unless `ENABLE_DIGEST_CRON=true` and a cron trigger is added. |
| `cloudflare/src/oauth.ts` | Provider config, consent page, MCP API handler |
| `cloudflare/src/owner.ts` | GitHub login allowlist, or Access JWT when `OWNER_AUTH_MODE=access` |
| `cloudflare/src/auth.ts` | Scopes, tool lists, static-key mapping |
| `cloudflare/src/mcp.ts` | Role-gated tools and per-call audit |
| `cloudflare/src/store.ts` | D1 queries |
| `cloudflare/src/matching.ts` | Hybrid ranking |
| `cloudflare/src/embeddings.ts` | Workers AI plus D1 cache |
| `cloudflare/src/ratelimit.ts` | 429 handling |
| `cloudflare/migrations/` | D1 schema |
| `cloudflare/deploy.sh`, `migrate.sh`, `smoke.sh` | Deploy, SQLite import, post-deploy checks |
