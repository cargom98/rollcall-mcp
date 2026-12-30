# Changelog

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
