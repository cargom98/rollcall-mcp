# Changelog

## 0.7.0 (2026-12-31)

### Added
- Token hygiene on the local server and the Cloudflare Worker: `bot_token_last_used_at` is recorded when a bot token authenticates a call. The Worker writes last-used at most about once an hour per token.
- Admin read tool `token_hygiene(days=30)` lists tokens by last use, flags tokens unused for N days, and lists active agents that still have no token as a readiness check before `REQUIRE_BOT_TOKENS=true`.
- Optional `BOT_TOKEN_TTL_DAYS` (default 0, expiry off). New tokens issued while it is set receive `bot_token_expires_at`. Existing tokens stay valid until reissued.
- SQLite upgrade adds the new columns on open. D1 migration `0005_token_hygiene.sql`.
- Read-only admin dashboard at Worker `GET /admin`, gated by the GitHub owner session or an `admin:read` / `admin:manage` Bearer token. Agent credentials receive 403. The page shows agents by section and owner, token state without token values, overlap clusters, blast radius per connector, and access vs use, with a strict Content-Security-Policy.
- Local owner CLI `rollcall dashboard --out file.html`, which writes the same view from the SQLite inventory.
- `rollcall eval --import-misses` writes confirmed routing misses to `evals/routing.candidates.yaml` for owner review. A miss is confirmed when one bot marked the request `not_mine` and exactly one other bot marked it `mine`. Duplicates against `evals/routing.yaml` and the candidates file are skipped. Import never edits `routing.yaml`.
- `rollcall eval --promote-candidates` appends reviewed cases whose `expected` value matches a fixture name. Unmapped live bot names stay in the candidates file.
- Admin `routing_misses` now includes a `confirmed` list. Cloudflare also serves admin-only `GET /export/routing-misses` for the same payload. The owner CLI can import from the local SQLite database, a saved JSON export, or that Worker path.
- Imported request text has token- or key-like spans replaced with `[redacted]`. The hybrid regression gate (top-1 >= 0.933) still runs on `evals/routing.yaml`.
- Admin `digest` tool (read scope) and owner CLI `rollcall digest` on the local Python server and the Cloudflare Worker. One call returns newly stale agents, connectors in error, top routing misses, pending approvals, pending profile changes, pending bot-token claims, and active agents without a bot token. Optional `since` window defaults to 7 days. Output is structured JSON plus a short `summary` sentence.
- Optional Cloudflare Cron Trigger for the digest, disabled by default (`ENABLE_DIGEST_CRON=false`, no cron in `wrangler.jsonc`).
- Admin read tool `check_new_agent` on the local server and the Cloudflare Worker. It takes a proposed name and description, optional handles and does_not_handle lists, and returns ranked existing active and pending bots, who_handles match scores, find_overlaps scores, and a create, extend, or merge recommendation. It does not write inventory rows.
- Configurable recommendation thresholds: `ROLLCALL_CHECK_MERGE_OVERLAP` (default 0.50), `ROLLCALL_CHECK_EXTEND_OVERLAP` (default 0.35), and `ROLLCALL_CHECK_EXTEND_MATCH` (default: the who_handles strong threshold). Call arguments `merge_threshold`, `extend_threshold`, and `match_threshold` override those defaults.

### Changed
- `who_handles` uses a persisted routing index: FTS5 for the BM25 leg and embeddings stored on register/update. Existing databases backfill on open (local) or on the first routing call after D1 migration `0006_routing_index.sql`. Hybrid weights, `does_not_handle`, feedback boosts, and stale/error warnings are unchanged.
- `retire_agent` revokes the bot token and rejects pending claims plus approved claims that have not been collected. Retired agents cannot collect a token.
- Opening an existing database, or applying `0005`, also closes leftover tokens and uncollected claims on agents that are already retired.
- Agent tools/list stays 9. Admin read is 14. Admin manage is 32.

## 0.6.0 (2026-12-30)

### Added
- Per-bot identity tokens on the local server and the Cloudflare Worker. The first `register_agent` returns a one-time `bot_token` (`rc_bot_` prefix). Only a SHA-256 hash is stored, with optional `BOT_TOKEN_PEPPER`.
- Token checks on re-registration, `update_agent`, `heartbeat`, `report_usage`, `route_feedback`, and `get_my_record`. Failures are audited as `denied_bot_token`. `who_handles` stays open.
- Claim flow for records that have no token: `claim_agent`, `collect_token`, `list_claims`, `approve_claim`, `reject_claim`. Each `claim_agent` returns a one-time `claim_secret` (`rc_claim_` prefix) and a short `verification_code`. `collect_token` requires that secret. Only the secret hash is stored.
- Competing claims stay independent, capped at 3 open claims per agent. Approving one claim rejects the other open claims for that agent. `list_claims` shows the verification code so the owner can confirm it with the real bot.
- Admin `reissue_bot_token` and `revoke_bot_token`. Reissue revokes the current token; the bot must file a new claim with its own secret. Owner CLI: `rollcall token reissue|revoke <agent_id>` and `rollcall claims list|approve|reject`.
- `REQUIRE_BOT_TOKENS` (default true). Set it false during rollout of an existing fleet, then true. Revoked records still cannot be written without a token.
- SQLite upgrade adds token columns and `bot_claims`, and copies an existing database to `backups/<db>.pre-0.6.0` first. D1 migrations `0003_bot_tokens.sql` and `0004_claim_secrets.sql`.
- Shared contract scenarios for issuance, wrong or missing tokens, `who_handles` without a token, claim secrets, competing claims, and reissue.

### Changed
- Agent tools/list is 9. Admin read is 11. Admin manage is 29.

### Known limits
- The token appears in the registering bot's transcript. A stolen token impersonates that bot. Host-attested identity would be stronger if a host offers it.

## 0.5.1 (2026-12-29)

### Fixed
- CI on Python 3.11: `constraints.txt` now pins the latest 3.11-compatible `numpy` and `rpds-py` (`2.4.6` and `2026.9.1`) and keeps `2.6.0` / `2026.12.2` on Python 3.12+. `requires-python` stays `>=3.11`.
- CI and docs for the Cloudflare Worker: Node 20 is removed from the test matrix, `cloudflare/package.json` requires Node `>=22.19` (Wrangler 4.177 and undici 8.13), and the setup docs say Node.js 22.19 or later.
- GitHub Actions updated to Node 24 majors: `actions/checkout@v7`, `actions/setup-python@v7`, and `actions/setup-node@v7`.
- Admin binding with UUID bot ids: the free-text secret heuristic is no longer applied to id fields (`caller_agent_id`, `agent_id`, `change_id`, claim ids). Those values are validated as ids (UUID or the existing agent_id format, bounded length) in both the local Python server and the Cloudflare Worker.

## 0.5.0 (2026-12-29)

### Added
- Local Python approval lock matching the Worker: agent `register_agent` / `update_agent` on an active bot queues a pending change with old-to-new audit diffs. Agent calls cannot change status.
- Local admin tools `list_pending_changes`, `approve_pending_change`, and `reject_pending_change`, with the same names, arguments, and result shapes as the Worker.
- Owner CLI `rollcall pending` and `rollcall pending approve|reject <id>`.
- Shared contract fixture in `tests/contract/rollcall.yaml`, run by pytest and vitest.
- GitHub Actions CI for Python 3.11/3.12 and Node 20/22.
- Optional `ADMIN_AGENT_IDS` binding: admin tools require `caller_agent_id`, local keys can be created with `--agent-id`, Cloudflare OAuth admin tokens are bound on the consent page, and refused calls are audited as `denied_admin_agent`.

### Changed
- Local admin `read` scope now includes `list_pending_changes` (10 tools). Local admin `manage` now includes the seven agent tools plus all admin tools (22), matching the Worker.
- SQLite schema upgrade creates `pending_agent_changes` on open. Existing rows are kept.

### Known limits
- Local stdio has no rate limiting. The Worker still rate-limits by IP and credential.

## 0.4.1 (2026-12-30)

### Added
- Cloudflare documentation split across `docs/cloudflare-deploy.md`, `docs/cloudflare-architecture.md`, `docs/cloudflare-oauth-github.md`, and `docs/cloudflare-costs.md`, linked from the README. Architecture includes a mermaid diagram of the Worker, D1, KV, and Workers AI.
- Cost analysis for the current ~110-bot fleet and 10x / 100x growth, with official Cloudflare pricing URLs checked on 2026-12-30.
- Worker test that `/mcp?c=agent` behaves like `/mcp` and that OAuth protected-resource metadata still advertises `{origin}/mcp`.

### Changed
- `./smoke.sh` reads its User-Agent version from `cloudflare/package.json` and appends `/mcp` when the URL has no path.
- `./deploy.sh` fails early with a KV permission message when `wrangler kv namespace list` fails, including Authentication error code 10000, instead of a Python JSON traceback.

### Fixed
- Documented that MCP hosts which key OAuth credentials by server URL need distinct connector URLs such as `/mcp?c=agent` and `/mcp?c=admin`.

## 0.4.0 (2026-12-29)

### Added
- Cloudflare Workers deployment in `cloudflare/`: remote MCP over Streamable HTTP at `/mcp`, D1 storage, Workers AI `@cf/baai/bge-small-en-v1.5` embeddings, same hybrid routing as 0.3.0 (96.7% top-1 on `evals/routing.yaml`).
- One-command, idempotent `cloudflare/deploy.sh` (D1, migrations, secrets, deploy; keys written to a 0600 file, never printed), `migrate.sh` to copy a local SQLite registry into D1, and `smoke.sh`.
- Two static Bearer keys (connector = agent tools, admin = all tools), constant-time comparison, per-call role audit.
- OAuth 2.1 for MCP clients (dynamic client registration, PKCE, 15-minute access tokens, 7-day refresh) with owner-only GitHub sign-in (`OWNER_GITHUB_LOGINS`) and scopes `agent`, `admin:read`, `admin:manage`.
- Read-only admin scope (`ADMIN_READ_KEY`, `STATIC_ADMIN_SCOPE=read`).
- Approval lock: edits to approved bots go to a pending-change queue (`list_pending_changes` and approve/reject), with old-to-new audit diffs; agent calls cannot change status.
- Rate limiting per IP and per credential (HTTP 429 with `Retry-After`).
- Docs: `docs/local-setup.md`, `docs/cloudflare-deploy.md` (deploy, OAuth cutover, Access error 1050, BIC error 1010, rotation, teardown).

### Changed
- Static keys stay enabled by default (`ALLOW_STATIC_KEYS=true`) for migration; disable after moving connectors to OAuth.

### Known limits
- A bot can still describe itself inaccurately or supply another bot's `agent_id`; the approval lock limits changes to approved records.

## 0.3.0
- Explained hybrid routing (0.20 BM25 + 0.80 semantic), route feedback, connector health, and the routing eval set.
