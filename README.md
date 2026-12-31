# rollcall

rollcall is a local inventory for AI bots. Each bot connects over MCP stdio, registers its purpose and the access it says it has, and keeps that record current. The owner approves new bots and reviews the fleet. Every connection starts a separate process; all processes share one SQLite database.

Version 0.6.0. Runs on Linux with Python 3.11 or later.

## Choose how to run rollcall

- **Local stdio (Python).** Bots on this machine start `rollcall serve` and share one SQLite database. Follow [docs/local-setup.md](docs/local-setup.md).
- **Cloudflare remote MCP.** Bots connect over HTTPS to the Worker in `cloudflare/`. Follow [docs/cloudflare-deploy.md](docs/cloudflare-deploy.md). Architecture is in [docs/cloudflare-architecture.md](docs/cloudflare-architecture.md). OAuth, GitHub app setup, and connector URLs are in [docs/cloudflare-oauth-github.md](docs/cloudflare-oauth-github.md). Monthly cost estimates are in [docs/cloudflare-costs.md](docs/cloudflare-costs.md). Local Worker development is covered at the end of the local setup guide.
- **Bot identity.** Per-bot tokens, the claim flow, `REQUIRE_BOT_TOKENS`, and the fleet rollout runbook are in [docs/bot-identity.md](docs/bot-identity.md).

| | Local stdio | Cloudflare Worker |
| --- | --- | --- |
| Transport | MCP stdio; each connector starts its own process | Streamable HTTP at `/mcp` |
| Storage | SQLite file (`ROLLCALL_DB`) | D1 |
| Auth | Agent role needs no key. Admin role needs a hashed `ROLLCALL_ADMIN_KEY`. | OAuth 2.1, or static Bearer keys while `ALLOW_STATIC_KEYS` is true |
| Scopes | Agent tools, admin `read`, admin `manage` | `agent`, `admin:read`, `admin:manage` |
| Approval lock | Agent `register_agent` / `update_agent` on an active bot queues a pending change | Same queue and tools |
| Bot identity | Per-bot `bot_token` required for writes and `get_my_record` once a record has a token | Same tokens, hashes, and claim tools |
| Rate limits | None. Stdio is a local process started by the client. | Per IP and per credential; HTTP 429 with `Retry-After` |
| Embeddings | Local fastembed `BAAI/bge-small-en-v1.5` | Workers AI `@cf/baai/bge-small-en-v1.5` |
| Cost | Local CPU and disk only | Cloudflare Workers, D1, KV, and Workers AI usage |

The rest of this README is the shared reference: tools, data model, routing, and limits.

## Install

Keep the virtual environment in a directory that is not dot-named if your environment removes hidden caches.

    cd /workspace/rollcall
    uv venv /workspace/rollcall/venv --python python3.11
    uv pip install --python /workspace/rollcall/venv/bin/python -c constraints.txt -e '.[test]'

Any Python 3.11+ works. Without uv:

    python3 -m venv /workspace/rollcall/venv
    /workspace/rollcall/venv/bin/pip install -c constraints.txt -e '.[test]'

The installed environment on this machine is /workspace/rollcall/venv. The package is named rollcall-mcp and installs the rollcall command.

Run the tests:

    cd /workspace/rollcall
    /workspace/rollcall/venv/bin/pytest -q

Tests use temporary databases.

## Connectors

Configure separate connectors. Give ordinary bots only the agent connector, which does not need a key. Give an admin connector only to the owner or a specific bot the owner trusts, using a separate key for each bot.

### Agent

    {
      "mcpServers": {
        "rollcall": {
          "command": "/workspace/rollcall/venv/bin/rollcall",
          "args": ["serve", "--role", "agent"],
          "env": {"ROLLCALL_DB": "/workspace/rollcall-data/rollcall.db"}
        }
      }
    }

### Admin

    {
      "mcpServers": {
        "rollcall-admin": {
          "command": "/workspace/rollcall/venv/bin/rollcall",
          "args": ["serve", "--role", "admin"],
          "env": {
            "ROLLCALL_DB": "/workspace/rollcall-data/rollcall.db",
            "ROLLCALL_ADMIN_KEY": "<admin-key>"
          }
        }
      }
    }

Replace <admin-key> with a key created as described below. The admin server refuses to start if the key is missing, unknown, or revoked. It checks the key again on every tool call, so revocation takes effect on the next call without restarting the server.

Whoever can read the connector's environment can use that key. Give each reading bot its own labeled read key and revoke it when it is no longer needed. Do not commit a filled-in connector configuration.

Both connectors must point to the same database. Omitting ROLLCALL_DB uses /workspace/rollcall-data/rollcall.db. If you override it, use a dedicated private directory.

## Admin keys

Create keys from the owner's shell:

    /workspace/rollcall/venv/bin/rollcall admin-key create --label inventory-reader --scope read
    /workspace/rollcall/venv/bin/rollcall admin-key create --label inventory-manager --scope manage
    /workspace/rollcall/venv/bin/rollcall admin-key list
    /workspace/rollcall/venv/bin/rollcall admin-key revoke --label inventory-reader

- **read**: exposes list_agents, get_agent, find_overlaps, check_new_agent, access_vs_use, stale_agents, blast_radius, export_inventory, routing_misses, connector_health, list_pending_changes, list_claims, digest, and token_hygiene.
- **manage**: exposes all agent tools plus all read tools, and approve_agent, reject_agent, retire_agent, approve_pending_change, and reject_pending_change.

The create command prints the new key once, to stdout. Copy it directly into the connector's private configuration. The database stores only its SHA-256 hash, along with the label, scope, creation time, last-used time, and revocation time. A lost key cannot be recovered; revoke it and create another. Listing keys shows labels, scopes, and timestamps only.

Labels are unique and remain reserved after revocation, which keeps the audit history unambiguous. Use a different label for a replacement key. No MCP tool can create or revoke keys.

If you use a custom ROLLCALL_DB, set the same path when creating or revoking keys and when running the connector.

## Owner CLI

These owner commands work without a key. Shell access to the machine and its database is the owner's path, and it is also how the owner creates and revokes admin keys.

    /workspace/rollcall/venv/bin/rollcall list
    /workspace/rollcall/venv/bin/rollcall list --status pending --section GM
    /workspace/rollcall/venv/bin/rollcall approve <agent_id>
    /workspace/rollcall/venv/bin/rollcall export --format md
    /workspace/rollcall/venv/bin/rollcall export --format json
    /workspace/rollcall/venv/bin/rollcall eval
    /workspace/rollcall/venv/bin/rollcall eval --import-misses
    /workspace/rollcall/venv/bin/rollcall eval --promote-candidates
    /workspace/rollcall/venv/bin/rollcall pending
    /workspace/rollcall/venv/bin/rollcall pending approve <change_id>
    /workspace/rollcall/venv/bin/rollcall pending reject <change_id>
    /workspace/rollcall/venv/bin/rollcall claims list
    /workspace/rollcall/venv/bin/rollcall claims approve <claim_id>   # confirm verification_code with the bot first
    /workspace/rollcall/venv/bin/rollcall claims reject <claim_id>
    /workspace/rollcall/venv/bin/rollcall token reissue <agent_id>
    /workspace/rollcall/venv/bin/rollcall token revoke <agent_id>
    /workspace/rollcall/venv/bin/rollcall dashboard --out /tmp/rollcall-dashboard.html
    /workspace/rollcall/venv/bin/rollcall digest
    /workspace/rollcall/venv/bin/rollcall digest --since 7 --format text

Exports go to stdout. They contain the full inventory, so save them only to a private location, for example with umask 077.

`rollcall dashboard --out file.html` writes the same read-only admin view as the Worker `/admin` page: agents grouped by section and owner, token state without token values, overlap clusters, blast radius per connector, and access vs use. The file is written mode `0600`.

`rollcall digest` prints a compact health summary for a scheduler or admin bot. Default `--since` is 7 days. `--format json` (default) includes structured fields plus a short `summary` sentence. `--format text` prints only that sentence. The digest is owner CLI and admin-only; the agent role cannot call it.

## Tool reference

### Agent role

| Tool | Description |
| --- | --- |
| register_agent(agent_id, name, purpose, owner, section, ..., bot_token?) | Creates a pending record and returns a one-time `bot_token`. Optional fields: connectors, accounts, routines, data_classes, can_send_external, can_spend, review_by, example_requests, keywords, does_not_handle. The response adds quality_hints and `bot_token_notice`. Re-registering requires `bot_token` once the record has one. Re-registering a pending, rejected, or retired ID updates only the supplied fields and keeps the current status. Re-registering an active ID queues a pending change instead of applying it. Omitted optional fields retain their stored values. The token is never returned again. |
| update_agent(agent_id, bot_token?, fields...) | Partially updates the profile, including example_requests, keywords, and does_not_handle. Requires `bot_token` once the record has one. Pending records update immediately and the response adds quality_hints. Active records queue a pending change with old-to-new diffs. Supplied lists replace the previous lists; pass an empty list to clear one. Bots cannot change status or timestamps controlled by the server. |
| heartbeat(agent_id, bot_token?) | Updates last_heartbeat and returns the current status. Requires `bot_token` once the record has one. |
| report_usage(agent_id, connector, tool, count=1, outcome?, error_kind?, bot_token?) | Adds to the usage count for a connector and tool. Send names only, never arguments or results. Optional outcome is ok or error; error_kind is a short label (at most 120 characters) and is only allowed with outcome error. Reports that include an outcome are kept individually for health checks. Requires `bot_token` once the record has one. |
| who_handles(request) | Returns verdict (match, weak_match, or no_match), matching (hybrid or lexical), up to three active bots, and a top-level next_step. Each match has agent_id, name, purpose, score, confidence (strong or weak), matched_terms, reason, next_step, and warnings. It never returns connectors, accounts, or other access. For no_match, next_step is "No registered bot handles this. Ask Carlos before creating a new bot." Does not require a bot token. |
| route_feedback(agent_id, request, outcome, bot_token?) | Records whether a routed request was mine, not_mine, or partial for that bot. Stored and audited; later similar requests boost or penalize that bot. Requires `bot_token` once the record has one. |
| get_my_record(agent_id, bot_token?) | Returns the record for the supplied ID, plus quality_hints. Requires `bot_token` once the record has one, so a bot cannot read another bot's connectors. |
| claim_agent(agent_id, note) | For an existing record that has no token, creates its own pending claim and returns `claim_id`, a one-time `claim_secret`, and a short `verification_code`. Each call is independent. At most 3 open claims per agent. |
| collect_token(agent_id, claim_id, claim_secret) | After the owner approves that claim, returns the new `bot_token` once. Requires the matching `claim_secret`. Guessing `claim_id` is not enough. |

The client should send only the fields it intends to set. Null values are rejected.

### Admin role

| Tool | Description |
| --- | --- |
| list_agents(status?, section?) | Starts with summary counts for the whole inventory (by status, by section, stale count, pending approvals), then lists agents, optionally filtered by status and section. Sections match case-insensitively. |
| get_agent(agent_id) | Returns one agent, all of its aggregated usage, and its 100 most recent audit entries. |
| approve_agent(agent_id) | Sets status to active. Also restores a rejected or retired agent. |
| reject_agent(agent_id) | Sets status to rejected. |
| retire_agent(agent_id) | Sets status to retired, revokes the bot token, and rejects open claims and approved claims that have not been collected. Retains the record; does not revoke the bot's actual connector access. |
| find_overlaps(threshold=0.5) | Compares active and pending agents. Returns pairs whose score is at least the threshold and greater than zero, each with shared_terms, shared connectors and accounts, and a recommendation (merge, split responsibilities, or fine) with a one-sentence why. |
| check_new_agent(name, description, handles?, does_not_handle?, merge_threshold?, extend_threshold?, match_threshold?) | Read-only pre-creation check. Ranks existing active and pending bots with the who_handles hybrid score, scores overlap with the find_overlaps formula, and recommends create, extend, or merge. Does not register or update any bot. Admin read and manage only. |
| access_vs_use(days=30) | For active and pending agents, flags declared connectors with no reported usage in the window and connectors used in the window but not declared. Adds concrete actions, such as "Remove connector X from bot Y (declared, no use in 30 days)" and "Declare connector Z on bot Y (used but undeclared)". |
| stale_agents(days=14) | Returns non-retired agents whose last heartbeat is more than days old or whose review date is before today (UTC), each with a suggested_action. |
| blast_radius() | Scores active and pending agents, highest first, and returns the weights. Each bot includes a factors list (data classes, external sending, spending, connectors) whose points add up to its score. |
| export_inventory(format='json') | Exports all agents as md or json. The result contains summary, format, and content, and the content itself starts with the summary counts. |
| routing_misses(days=30) | Lists not_mine routing feedback grouped by bot, with the requests and a hint to fix that bot's purpose, keywords, or examples. Also returns `confirmed` misses: a request plus the bot that later marked it `mine`. |
| connector_health(days=7) | For usage reported with an outcome, shows ok and error counts, error kinds, a status (healthy, degraded, failing), and the bots affected by each connector. |
| digest(since=7) | Compact admin summary for a weekly relay: newly stale agents, connectors in error, top routing misses, pending approvals, pending profile changes, pending bot-token claims, and active agents without a bot token. Returns structured JSON plus a short `summary` sentence. Read and manage. |
| list_pending_changes(status='pending') | Lists queued profile changes. Status may be pending, approved, rejected, or superseded. |
| approve_pending_change(change_id) | Applies a queued profile change to the bot. Manage scope only. |
| reject_pending_change(change_id) | Rejects a queued profile change and leaves the bot record unchanged. Manage scope only. |
| list_claims(status='pending') | Lists bot-token claims, including `verification_code`. Never returns `claim_secret` or its hash. Status may be pending, approved, rejected, or collected. Read and manage. |
| token_hygiene(days=30) | Lists current bot tokens by last use, flags tokens unused for `days`, and lists active agents that still have no token. The missing-token list is a readiness check before setting `REQUIRE_BOT_TOKENS=true`. Never returns hashes or plaintext tokens. Read and manage. |
| approve_claim(claim_id) | Approves one claim so that bot can collect its token once, and rejects the other open claims for the same agent. Confirm `verification_code` with the real bot first. Manage scope only. |
| reject_claim(claim_id) | Rejects a claim and leaves the record without a token. Manage scope only. |
| reissue_bot_token(agent_id) | Revokes the current hash. The bot must file a new `claim_agent` with its own secret. Manage scope only. |
| revoke_bot_token(agent_id) | Revokes the current token without issuing a replacement. Manage scope only. |

The admin connector exposes only the tools permitted by its key. A read key cannot call approve_agent, reject_agent, retire_agent, approve_pending_change, reject_pending_change, approve_claim, reject_claim, reissue_bot_token, or revoke_bot_token, even if the client requests one of those tools directly. A manage key also sees the nine agent tools.

## Data model

- **agents**: agent_id is the bot's unique platform ID. The record stores name, purpose, owner, section, connectors, account labels, routines as {name, schedule}, data_classes, can_send_external, can_spend, and review_by. Status is pending, active, rejected, or retired. The server sets registered_at, updated_at, and last_heartbeat. Review date defaults to 90 days after registration. Re-approving an agent does not change its review date; update review_by to schedule the next review.
- **admin_keys**: stores label, scope, key_hash, created_at, last_used_at, and revoked_at. Existing databases gain this table automatically.
- **audit_log**: records creation, profile changes, heartbeats, and status changes with a timestamp, actor role (agent or admin), and old and new values. CLI approvals are recorded as admin. It also records creation and revocation of admin keys, and each admin tool call before execution, with the key label, tool name, and whether the call was allowed. An allowed entry records authorization; the tool can still fail on invalid input or a missing agent. Audit entries never contain admin keys or their hashes. SQLite triggers prevent updates and deletes through normal SQL.
- **usage**: aggregates count, first_used, and last_used per agent, connector, and tool.
- **usage_outcomes**: one row per usage report that included an outcome, with outcome ok or error and an optional error_kind.
- **route_feedback**: routing feedback with agent_id, request, outcome, and time.
- **embedding_cache**: cached embedding vectors keyed by model and content hash.
- **agent_routing**: per-agent BM25 tokens and precomputed document/example embeddings. Recomputed only when routing text changes.
- **agent_fts**: SQLite FTS5 index of those tokens, used by the BM25 leg of `who_handles`.
- **pending_agent_changes**: queued profile diffs for active bots. Status is pending, approved, rejected, or superseded. Existing databases gain this table automatically.
- **bot_claims**: pending, approved, rejected, or collected token claims. Stores `claim_secret_hash` and the non-secret `verification_code`. Never stores the plaintext secret.
- **agents.bot_token_hash**: SHA-256 of the bot token, optionally mixed with `BOT_TOKEN_PEPPER`. The hash is never returned by tools or exports.
- **agents.bot_token_last_used_at**: set when a matching bot token authenticates a call. The Cloudflare Worker writes this at most about once an hour per token.
- **agents.bot_token_expires_at**: set only when `BOT_TOKEN_TTL_DAYS` is greater than 0 at issue time. Null means the token does not expire.

Upgrading from 0.2.0 adds the three routing columns to agents with an empty default and creates the new tables. The migration runs automatically when the database is opened, checks the schema before each change, and never drops or rewrites existing rows. 0.2.0 clients keep working because every new field is optional. Upgrading to 0.5.0 adds `pending_agent_changes` the same way. Upgrading to 0.6.0 adds token hash columns and `bot_claims`. If the database already has agent rows, rollcall copies it to `backups/<db>.pre-0.6.0` before altering the schema. Opening a later database adds `bot_token_last_used_at` and `bot_token_expires_at`, then revokes leftover tokens and uncollected claims on agents that are already retired.

## Bot identity

The full write-up, enforcement settings, and rollout runbook are in [docs/bot-identity.md](docs/bot-identity.md).

Hosts such as Grok Bot share one MCP connector and one OAuth sign-in across every bot. `agent_id` in a request is only a claim. A per-bot `bot_token` binds later writes and `get_my_record` to the bot that holds the token.

**Issuance.** The first `register_agent` for a new `agent_id` creates the pending record and returns `bot_token` once. The token starts with `rc_bot_` and is 32 random bytes, URL-safe. The server stores only a SHA-256 hash. If `BOT_TOKEN_PEPPER` is set, the hash is SHA-256 of `pepper:token`. Comparison is constant-time. The response tells the bot to save the token in its own private storage and never in shared folders, chat, or logs. Re-registering does not return the token again.

**Enforcement.** After a record has a token, `register_agent` re-registration, `update_agent`, `heartbeat`, `report_usage`, `route_feedback`, and `get_my_record` require a matching `bot_token`. A missing or wrong token is refused and audited as `denied_bot_token`. `who_handles` stays open and does not take a token.

**Existing records.** A record created before 0.6.0 has no token. The bot calls `claim_agent(agent_id, note)`. That creates an independent pending claim and returns `claim_id`, `claim_secret`, and `verification_code` once. Only the SHA-256 hash of the secret is stored. The owner lists claims with `list_claims` or `rollcall claims list`, confirms the verification code with the real bot, then approves or rejects. Approving one claim rejects the other open claims for that agent. After approval the bot calls `collect_token(agent_id, claim_id, claim_secret)` and receives the token once. A missing or wrong secret is refused and audited as `denied_claim_secret`. A second collect is refused.

**Lost tokens.** `reissue_bot_token` or `rollcall token reissue <agent_id>` revokes the old hash. The bot then files a new `claim_agent` with its own secret, the owner approves after checking the verification code, and the bot collects with `collect_token`. `revoke_bot_token` or `rollcall token revoke <agent_id>` revokes without a replacement. A revoked record cannot be written without a token, even when `REQUIRE_BOT_TOKENS` is false.

**REQUIRE_BOT_TOKENS.** Default is true. Unclaimed records that never had a token cannot be written or read with `get_my_record` until they claim. For a live fleet, set `REQUIRE_BOT_TOKENS=false` during rollout so those never-tokened records stay writable, have every bot claim and collect, then set it back to true. Before turning the flag back on, call `token_hygiene` and confirm `active_without_token` is empty. Revoked records still need a collected token.

**Last use and unused tokens.** A successful bot-token check records `bot_token_last_used_at`. Admins read that with `token_hygiene`. Tokens whose last use, or issue time if never used, is older than `days` (default 30) are listed in `unused_tokens`. The Cloudflare Worker writes last-used at most about once an hour per token so D1 is not updated on every call.

**Retire.** `retire_agent` revokes the current token and rejects pending claims plus approved claims that have not been collected, in the same write. The old token cannot authenticate, and `collect_token` is refused for a retired agent.

**Optional expiry.** `BOT_TOKEN_TTL_DAYS` defaults to `0`, which means tokens do not expire. Set it to a positive number of days to stamp `bot_token_expires_at` on tokens issued after the change. Existing tokens keep a null expiry until they are reissued. An expired token is refused with the same `bot_token` error as a mismatch. Rotate with `reissue_bot_token` or `rollcall token reissue`.

**Grok Bot.** Each bot saves its token in its own bot store (`/cursor/stores/<its store id>`), not `/workspace`, and passes it as the `bot_token` argument. The token appears in that bot's own transcript. Host-attested identity would be stronger if a host offers it.

**Limits.** A stolen token is as powerful as the bot. Anyone who can read the bot's private store or transcript can impersonate it. The shared connector credential still lets a bot register extra new ids.

Allowed data classes: public, personal, family, financial, health, business_confidential, credentials_access. Timestamps and review dates use UTC.

## Routing fields and quality hints

Three optional profile fields improve routing. All are lists of strings, screened for secrets like the other fields, and default to empty for records created by earlier versions.

| Field | Limit | Use |
| --- | --- | --- |
| example_requests | 10 items, 300 characters each | Real asks this bot handles, written the way the owner asks. |
| keywords | 30 items, 60 characters each | Product, platform, or account names, such as Buffer or argpin. |
| does_not_handle | 10 items, 300 characters each | Requests this bot does not own. A hit halves the bot's score, drops it unless it still reaches the strong threshold, and is named in the reason. |

register_agent, update_agent, and get_my_record return quality_hints. Hints are warnings, never errors: the purpose has fewer than 8 meaningful words, the purpose is generic (most of its words are filler such as "helps", "stuff", or "tasks"), example_requests is empty, or keywords is empty.

## Routing scores

Only active bots are ranked. Pending, rejected, and retired bots are never returned.

**Lexical score.** BM25 over each bot's document: its name and keywords (counted three times), purpose, section, and example_requests. The raw BM25 score is divided by the BM25 score of the request against itself and capped at 1.

**Semantic score (hybrid only).** Local embeddings from fastembed (ONNX, CPU) with BAAI/bge-small-en-v1.5. Each bot has a document embedding (name, purpose, keywords, example_requests, section) and one embedding per example request. The semantic similarity is the average of the document cosine and the best example cosine; a bot without examples uses the document cosine. It is scaled linearly from 0 at cosine 0.58 to 1 at cosine 0.85.

**Blend.** hybrid score = 0.20 × lexical + 0.80 × semantic. On the evaluation set, ranking by this blend beat reciprocal rank fusion of the lexical and semantic rankings (top-1 90.0% to 93.3% for RRF, depending on the semantic variant). Using only the best example cosine, as opposed to averaging it with the document cosine, reached 93.3% top-1; the document cosine pulls unrelated requests down, which helps no-match detection. Without embeddings the score is the lexical score alone.

**Adjustments, in order.**
- Exact hit: if the request contains the bot's name, a distinctive part of its name, or one of its keywords as a phrase, add 0.30 when that phrase has a capital letter, digit, hyphen, or @ (LinkedIn, Buffer, argpin), otherwise add 0.05 (plain words such as "website").
- Routing feedback: for each earlier feedback entry for this bot whose request is similar to the current one (token Jaccard or scaled embedding similarity of at least 0.5), add 0.06 for mine, add 0.02 for partial, and subtract 0.12 for not_mine. The total adjustment is capped at ±0.15.
- does_not_handle hit: multiply by 0.5.
- Stale: no heartbeat for 14 days (ROLLCALL_STALE_DAYS) subtracts 0.03 and adds a warning.
- Unhealthy: more than half of the bot's usage reports with an outcome in the last 7 days are errors, with at least 2 reports, subtracts 0.03 and adds a warning.

After these adjustments the raw score is divided by 1.30 (1 plus the exact-hit bonus) and capped to 0..1. Without this, exact hits would sit at 1.0 and later penalties would not show in the reported score. The thresholds below are the earlier calibrated values divided by 1.30, so ranking and verdicts are unchanged.

**Thresholds.**

| Mode | Weak (listed) | Strong |
| --- | --- | --- |
| hybrid | 0.154 | 0.346 |
| lexical | 0.092 | 0.231 |

A bot is listed only if it shares a word, has an exact hit, or has a semantic similarity above the floor, and its score reaches the weak threshold. verdict is match when the best listed bot is strong, weak_match when it is weak, and no_match when nothing is listed. Scores are reported rounded to four decimals.

**Embeddings storage and fallback.** The model cache is ROLLCALL_MODEL_DIR, default /workspace/rollcall-data/models (about 65 MB). Register and update store each bot's document and example embeddings in `agent_routing`, and write stemmed tokens to `agent_fts`. `who_handles` embeds the request (and feedback requests) and reuses the stored bot vectors. Embeddings of requests stay in `embedding_cache`, keyed by model and SHA-256 of the text. Opening an older database backfills missing routing rows. If fastembed or the model is unavailable, who_handles uses lexical matching and returns matching: "lexical" with a matching_note. Set ROLLCALL_EMBEDDINGS=off to force lexical matching. When the model is already cached, rollcall loads it without network access.

## Evaluation

evals/routing.yaml holds 16 fixture bots modeled on the GM bots and 34 requests: 30 with an expected bot (including 7 that name a product or bot and 5 meaning-only paraphrases) and 4 that no bot handles. rollcall eval builds them in a temporary database, never the live one, and reports top-1 accuracy, top-3 accuracy, and no-match precision and recall for the 0.2.0 TF-IDF router, 0.3.0 lexical, and 0.3.0 hybrid. Use --verbose to list misses and --file to point at another set.

    /workspace/rollcall/venv/bin/rollcall eval --verbose

Results measured for 0.3.0:

| Mode | Top-1 | Top-3 | No-match precision | No-match recall |
| --- | --- | --- | --- | --- |
| 0.2.0 lexical (TF-IDF) | 70.0% | 90.0% | 66.7% | 100.0% |
| 0.3.0 lexical | 86.7% | 93.3% | 100.0% | 75.0% |
| 0.3.0 hybrid | 96.7% | 100.0% | 100.0% | 100.0% |

Top-1 and top-3 are measured over the 30 requests with an expected bot; a request answered with no_match counts as a miss. No-match precision is the share of no_match verdicts that were correct. The 0.2.0 router had no verdict, so an empty match list counts as its no_match. The hybrid regression test fails if hybrid top-1 falls below 0.933. CI scores `evals/routing.yaml` only.

`rollcall eval --import-misses` reads confirmed misses from the local SQLite database: a request that one bot marked `not_mine` and exactly one other bot marked `mine`. It writes reviewable cases to `evals/routing.candidates.yaml` in the same fixtures-and-cases format as `routing.yaml`. Duplicate requests already in `routing.yaml` or the candidates file are skipped. Token- or key-like spans in request text are replaced with `[redacted]`. Import never edits `routing.yaml`.

For Cloudflare, call admin `routing_misses` and save the JSON, or fetch `GET /export/routing-misses` with an `admin:read` or `admin:manage` credential. Then:

    /workspace/rollcall/venv/bin/rollcall eval --import-misses --from-export misses.json
    ROLLCALL_WORKER_ADMIN_KEY='<admin-key>' \
      /workspace/rollcall/venv/bin/rollcall eval --import-misses --from-worker https://rollcall.<account>.workers.dev

Review each candidate. If `expected` is a live bot name, map it to the matching fixture name in `routing.yaml`. Promote reviewed cases with `rollcall eval --promote-candidates`. Promote appends only cases whose `expected` value is a fixture name or null. Unmapped cases stay in the candidates file. After promotion, `rollcall eval` and the CI gate run on the grown `routing.yaml` set.

## Scoring

Overlap score = 0.7 × TF-IDF cosine similarity of the two purposes + 0.3 × Jaccard similarity of their connectors and accounts. Connectors and accounts are kept as separate kinds, even if labels are identical. Comparisons ignore case.

Blast radius ranges from 0 to 100:

| Component | Weight |
| --- | --- |
| public | 0 |
| personal, family | 10 each |
| business_confidential, financial, health | 15 each |
| credentials_access | 20 |
| can_send_external | 15 |
| can_spend | 25 |
| connectors | 3 per distinct connector |

Data points are capped at 30 and connector points at 30. Scores 0–29 are low, 30–59 medium, and 60–100 high. This is a prioritization heuristic based on self-reported data.

## Pre-creation check

`check_new_agent` is an admin read tool. Call it before registering a new bot. It does not write inventory rows.

Inputs: proposed `name` and `description` (the purpose, one or two sentences), optional `handles` (example requests, same limits as `example_requests`), and optional `does_not_handle`.

The tool builds a routing request from the name, description, and handles, then calls the existing `who_handles` ranker (0.20 BM25 + 0.80 semantic). Pending bots are included by scoring them with that same ranker. Each returned bot also gets a `find_overlaps` score against the proposal. The proposal has no connectors or accounts, so the overlap score is `0.7 ×` purpose cosine.

Default recommendation thresholds, overridable per call or with environment variables:

| Decision | Default | Environment variable | Call argument |
| --- | --- | --- | --- |
| merge | overlap ≥ 0.50 | `ROLLCALL_CHECK_MERGE_OVERLAP` | `merge_threshold` |
| extend | overlap ≥ 0.35, or match ≥ the who_handles strong threshold (0.346 hybrid, 0.231 lexical) | `ROLLCALL_CHECK_EXTEND_OVERLAP`, `ROLLCALL_CHECK_EXTEND_MATCH` | `extend_threshold`, `match_threshold` |
| create | neither merge nor extend | | |

`extend_threshold` must be less than or equal to `merge_threshold`. The response includes the thresholds used, ranked matches with `match_score` and `overlap_score`, `recommendation`, `target_agent_id`, `why`, and `next_step`. The agent role cannot list or call this tool.

## Input limits

| Field | Limit |
| --- | --- |
| agent_id | 128 characters; letters, digits, dots, underscores, colons, hyphens |
| name, routine name | 120 characters |
| purpose, description | 500 characters, one or two sentences |
| owner, account label | 120 characters |
| section | 60 characters |
| connector, tool, routine schedule | 100, 100, and 120 characters respectively |
| lists | 50 items each; data_classes at most 7; example_requests, handles, and does_not_handle at most 10; keywords at most 30 |
| error_kind | 120 characters |
| review_by | 10 characters, YYYY-MM-DD |
| who_handles request | 1,000 characters |
| usage count | 1–1,000,000 per report |
| days | 1–3,650 |
| overlap threshold, merge_threshold, extend_threshold, match_threshold | 0–1 |
| entire request | 32,000 characters of text |

Text fields must be single-line. Unknown fields and incorrect types are rejected. Duplicate list items are removed. Values that look like secrets and field names that refer to credentials are rejected, and rejected values are not written to the database or logs.

## Choosing your admin bot

Set `ADMIN_AGENT_IDS` to a comma-separated list of bot ids that may use admin tools. Use placeholders in configs; do not commit a real id.

When the setting is on:

- Every admin tool, read and manage, requires `caller_agent_id`.
- The call runs only when that id is in `ADMIN_AGENT_IDS` and matches the credential binding.
- A missing id, a wrong id, or an unbound credential is refused and audited as `denied_admin_agent`.
- Agent credentials still cannot see or call admin tools.

Local keys: `rollcall admin-key create --label inventory-manager --scope manage --agent-id <admin-bot-id>`. Keys created without `--agent-id` keep working only while `ADMIN_AGENT_IDS` is unset.

Cloudflare: set the wrangler var `ADMIN_AGENT_IDS`. Bind static keys with `ADMIN_KEY_AGENT_ID` and `ADMIN_READ_KEY_AGENT_ID`. On the owner consent page, granting `admin:read` or `admin:manage` requires choosing which admin bot the token is bound to. At call time `caller_agent_id` must equal that token-bound id. An agent-scope token cannot become admin.

When `ADMIN_AGENT_IDS` is unset, admin tools behave as before and rollcall logs a one-time warning.

The declared id alone is spoofable. In hosts where connectors and secrets are shared across all of one person's bots (for example Grok Bot), any bot that can reach the admin credential could still present it with the right id. The binding stops accidental or misrouted admin use and audits it. For real isolation, keep the admin credential in a connector or secret only the admin bot or the owner can reach, or keep admin tools Cloudflare-only behind owner OAuth. OAuth identifies the person, not the bot.

## Security and limitations

**A bot token binds later calls to the bot that saved it.** The shared connector still cannot prove which process is calling. A bot that steals another bot's token can act as that bot. Keep each token in that bot's private store. Host-attested identity would be stronger if a host offers it.

The approval gate controls whether a new record appears in routing. After a bot is active, agent profile edits wait in the pending-change queue until the owner approves or rejects them. Heartbeats and usage reports still apply immediately.

All bots on the shared computer run as the same Linux user. File permissions (0700 on the data directory, 0600 on the database and its SQLite sidecar files) keep other users out, but any process running as that user can read or modify the database, change the audit log directly, run the owner CLI, or create an admin key. Launching the admin server requires a valid key, but a process running as that same user may also be able to read the connector's environment. The separation between agent and admin connectors is therefore not an operating-system security boundary.

Usage is self-reported. A missing usage report means rollcall received no report; it does not prove the connector was unused. Secret detection is heuristic and can miss secrets or reject legitimate text. Canonical UUIDs are accepted as agent IDs, but UUID-like values are rejected in other fields because they resemble tokens.

Overlap detection compares every pair of active and pending agents, which is suitable for tens or hundreds of bots. Heartbeats are audited and the audit log grows over time.

## Cloudflare Worker

The `cloudflare/` directory is a remote MCP server for the same registry. Setup, deploy, migration, key rotation, logs, and teardown are in [docs/cloudflare-deploy.md](docs/cloudflare-deploy.md). The Worker, D1, KV, and routing internals are in [docs/cloudflare-architecture.md](docs/cloudflare-architecture.md). GitHub OAuth and client URLs are in [docs/cloudflare-oauth-github.md](docs/cloudflare-oauth-github.md). Cost estimates are in [docs/cloudflare-costs.md](docs/cloudflare-costs.md). Per-bot tokens and the claim rollout are in [docs/bot-identity.md](docs/bot-identity.md). Local `wrangler dev` is in [docs/local-setup.md](docs/local-setup.md).

The Worker uses Streamable HTTP at `/mcp`, D1 for storage, and Workers AI `@cf/baai/bge-small-en-v1.5`. Clients authorize with OAuth 2.1. Carlos signs in with GitHub, then grants `agent`, `admin:read`, or `admin:manage`. Static `CONNECTOR_KEY` and `ADMIN_KEY` still work while `ALLOW_STATIC_KEYS` is true.

The read-only admin dashboard is `GET /admin`. The Worker enforces auth itself, including on the `workers.dev` host where Cloudflare Access is bypassed. A browser signs in with the same GitHub owner check as `/authorize` (`OWNER_GITHUB_LOGINS`). An `admin:read` or `admin:manage` Bearer token also works. An `agent` token is refused. The page is server-rendered, mobile-friendly, and sent with a strict Content-Security-Policy. It never shows bot tokens, token hashes, admin keys, or claim secrets.

Worker threat model:

- A bot with an agent credential can still register a new `agent_id` and can still lie about its own record. After a record has a `bot_token`, writes and `get_my_record` need that token. OAuth proves the owner approved that client and scope. It does not prove which bot is calling.
- The assistant platform adds MCP connectors account-wide, so every bot can see every connector configured on that platform.
- `admin:read` can read inventory, the pending-change queue, and the weekly `digest`. Only `admin:manage` can approve, reject, retire, or apply a queued change. The agent role cannot call `digest` or see other bots' connectors.
- After a record is active, agent profile edits wait in that queue. Heartbeats and usage reports still apply.
- Unauthenticated requests are rate-limited more tightly than authenticated ones. A limit returns HTTP 429 with `Retry-After`.
- Static keys do not expire. Leave them enabled only until every connector uses OAuth, then set `ALLOW_STATIC_KEYS=false`.

## Roadmap

- Host-attested bot identity, if a host can prove which bot is calling.
- Reapproval when an approved bot adds sensitive access, spending, or external sending.
- Automatic usage collection from connectors.
- Hosted storage for bots on multiple machines.
- Review reminders and retirement workflow that revokes access.
