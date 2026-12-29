# rollcall

rollcall is a local inventory for AI bots. Each bot connects over MCP stdio, registers its purpose and the access it says it has, and keeps that record current. The owner approves new bots and reviews the fleet. Every connection starts a separate process; all processes share one SQLite database.

Version 0.3.0. Runs on Linux with Python 3.11 or later.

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

- **read**: exposes list_agents, get_agent, find_overlaps, access_vs_use, stale_agents, blast_radius, export_inventory, routing_misses, and connector_health.
- **manage**: exposes all read tools plus approve_agent, reject_agent, and retire_agent.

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

Exports go to stdout. They contain the full inventory, so save them only to a private location, for example with umask 077.

## Tool reference

### Agent role

| Tool | Description |
| --- | --- |
| register_agent(agent_id, name, purpose, owner, section, ...) | Creates a pending record. Optional fields: connectors, accounts, routines, data_classes, can_send_external, can_spend, review_by, example_requests, keywords, does_not_handle. The response adds quality_hints. Re-registering an existing ID updates only the supplied fields and keeps the current status. Omitted optional fields retain their stored values. |
| update_agent(agent_id, fields...) | Partially updates the profile, including example_requests, keywords, and does_not_handle. The response adds quality_hints. Supplied lists replace the previous lists; pass an empty list to clear one. Bots cannot change status or timestamps controlled by the server. |
| heartbeat(agent_id) | Updates last_heartbeat and returns the current status. |
| report_usage(agent_id, connector, tool, count=1, outcome?, error_kind?) | Adds to the usage count for a connector and tool. Send names only, never arguments or results. Optional outcome is ok or error; error_kind is a short label (at most 120 characters) and is only allowed with outcome error. Reports that include an outcome are kept individually for health checks. |
| who_handles(request) | Returns verdict (match, weak_match, or no_match), matching (hybrid or lexical), up to three active bots, and a top-level next_step. Each match has agent_id, name, purpose, score, confidence (strong or weak), matched_terms, reason, next_step, and warnings. It never returns connectors, accounts, or other access. For no_match, next_step is "No registered bot handles this. Ask Carlos before creating a new bot." |
| route_feedback(agent_id, request, outcome) | Records whether a routed request was mine, not_mine, or partial for that bot. Stored and audited; later similar requests boost or penalize that bot. |
| get_my_record(agent_id) | Returns the record for the supplied ID, plus quality_hints. |

The client should send only the fields it intends to set. Null values are rejected.

### Admin role

| Tool | Description |
| --- | --- |
| list_agents(status?, section?) | Starts with summary counts for the whole inventory (by status, by section, stale count, pending approvals), then lists agents, optionally filtered by status and section. Sections match case-insensitively. |
| get_agent(agent_id) | Returns one agent, all of its aggregated usage, and its 100 most recent audit entries. |
| approve_agent(agent_id) | Sets status to active. Also restores a rejected or retired agent. |
| reject_agent(agent_id) | Sets status to rejected. |
| retire_agent(agent_id) | Sets status to retired. Retains the record; does not revoke the bot's actual access. |
| find_overlaps(threshold=0.5) | Compares active and pending agents. Returns pairs whose score is at least the threshold and greater than zero, each with shared_terms, shared connectors and accounts, and a recommendation (merge, split responsibilities, or fine) with a one-sentence why. |
| access_vs_use(days=30) | For active and pending agents, flags declared connectors with no reported usage in the window and connectors used in the window but not declared. Adds concrete actions, such as "Remove connector X from bot Y (declared, no use in 30 days)" and "Declare connector Z on bot Y (used but undeclared)". |
| stale_agents(days=14) | Returns non-retired agents whose last heartbeat is more than days old or whose review date is before today (UTC), each with a suggested_action. |
| blast_radius() | Scores active and pending agents, highest first, and returns the weights. Each bot includes a factors list (data classes, external sending, spending, connectors) whose points add up to its score. |
| export_inventory(format='json') | Exports all agents as md or json. The result contains summary, format, and content, and the content itself starts with the summary counts. |
| routing_misses(days=30) | Lists not_mine routing feedback grouped by bot, with the requests and a hint to fix that bot's purpose, keywords, or examples. |
| connector_health(days=7) | For usage reported with an outcome, shows ok and error counts, error kinds, a status (healthy, degraded, failing), and the bots affected by each connector. |

The admin connector exposes only the admin tools permitted by its key. A read key cannot call approve_agent, reject_agent, or retire_agent, even if the client requests one of those tools directly.

## Data model

- **agents**: agent_id is the bot's unique platform ID. The record stores name, purpose, owner, section, connectors, account labels, routines as {name, schedule}, data_classes, can_send_external, can_spend, and review_by. Status is pending, active, rejected, or retired. The server sets registered_at, updated_at, and last_heartbeat. Review date defaults to 90 days after registration. Re-approving an agent does not change its review date; update review_by to schedule the next review.
- **admin_keys**: stores label, scope, key_hash, created_at, last_used_at, and revoked_at. Existing databases gain this table automatically.
- **audit_log**: records creation, profile changes, heartbeats, and status changes with a timestamp, actor role (agent or admin), and old and new values. CLI approvals are recorded as admin. It also records creation and revocation of admin keys, and each admin tool call before execution, with the key label, tool name, and whether the call was allowed. An allowed entry records authorization; the tool can still fail on invalid input or a missing agent. Audit entries never contain admin keys or their hashes. SQLite triggers prevent updates and deletes through normal SQL.
- **usage**: aggregates count, first_used, and last_used per agent, connector, and tool.
- **usage_outcomes**: one row per usage report that included an outcome, with outcome ok or error and an optional error_kind.
- **route_feedback**: routing feedback with agent_id, request, outcome, and time.
- **embedding_cache**: cached embedding vectors keyed by model and content hash.

Upgrading from 0.2.0 adds the three routing columns to agents with an empty default and creates the new tables. The migration runs automatically when the database is opened, checks the schema before each change, and never drops or rewrites existing rows. 0.2.0 clients keep working because every new field is optional.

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

**Embeddings storage and fallback.** The model cache is ROLLCALL_MODEL_DIR, default /workspace/rollcall-data/models (about 65 MB). Embeddings of bot documents, examples, requests, and feedback requests are cached in the embedding_cache table, keyed by model and SHA-256 of the text. If fastembed or the model is unavailable, who_handles uses lexical matching and returns matching: "lexical" with a matching_note. Set ROLLCALL_EMBEDDINGS=off to force lexical matching. When the model is already cached, rollcall loads it without network access.

## Evaluation

evals/routing.yaml holds 16 fixture bots modeled on the GM bots and 34 requests: 30 with an expected bot (including 7 that name a product or bot and 5 meaning-only paraphrases) and 4 that no bot handles. rollcall eval builds them in a temporary database, never the live one, and reports top-1 accuracy, top-3 accuracy, and no-match precision and recall for the 0.2.0 TF-IDF router, 0.3.0 lexical, and 0.3.0 hybrid. Use --verbose to list misses and --file to point at another set.

    /workspace/rollcall/venv/bin/rollcall eval --verbose

Results measured for 0.3.0:

| Mode | Top-1 | Top-3 | No-match precision | No-match recall |
| --- | --- | --- | --- | --- |
| 0.2.0 lexical (TF-IDF) | 70.0% | 90.0% | 66.7% | 100.0% |
| 0.3.0 lexical | 86.7% | 93.3% | 100.0% | 75.0% |
| 0.3.0 hybrid | 96.7% | 100.0% | 100.0% | 100.0% |

Top-1 and top-3 are measured over the 30 requests with an expected bot; a request answered with no_match counts as a miss. No-match precision is the share of no_match verdicts that were correct. The 0.2.0 router had no verdict, so an empty match list counts as its no_match. The hybrid regression test fails if hybrid top-1 falls below 0.933.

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

## Input limits

| Field | Limit |
| --- | --- |
| agent_id | 128 characters; letters, digits, dots, underscores, colons, hyphens |
| name, routine name | 120 characters |
| purpose | 500 characters, one or two sentences |
| owner, account label | 120 characters |
| section | 60 characters |
| connector, tool, routine schedule | 100, 100, and 120 characters respectively |
| lists | 50 items each; data_classes at most 7; example_requests and does_not_handle at most 10; keywords at most 30 |
| error_kind | 120 characters |
| review_by | 10 characters, YYYY-MM-DD |
| who_handles request | 1,000 characters |
| usage count | 1–1,000,000 per report |
| days | 1–3,650 |
| overlap threshold | 0–1 |
| entire request | 32,000 characters of text |

Text fields must be single-line. Unknown fields and incorrect types are rejected. Duplicate list items are removed. Values that look like secrets and field names that refer to credentials are rejected, and rejected values are not written to the database or logs.

## Security and limitations

**The agent role cannot cryptographically verify which bot is calling.** It is a local stdio server, and the caller supplies agent_id. Any bot connected to the agent connector could therefore read or change another bot's record, report false usage, or register extra bots. Mitigations are the pending-approval gate, the audit log, and the mismatch flags from access_vs_use. Per-bot OAuth identity is on the roadmap.

The approval gate only controls whether a new record appears in routing. Following the registration rules, an approved bot that changes its profile remains active, so later changes are audited but do not require another approval.

All bots on the shared computer run as the same Linux user. File permissions (0700 on the data directory, 0600 on the database and its SQLite sidecar files) keep other users out, but any process running as that user can read or modify the database, change the audit log directly, run the owner CLI, or create an admin key. Launching the admin server requires a valid key, but a process running as that same user may also be able to read the connector's environment. The separation between agent and admin connectors is therefore not an operating-system security boundary.

Usage is self-reported. A missing usage report means rollcall received no report; it does not prove the connector was unused. Secret detection is heuristic and can miss secrets or reject legitimate text. Canonical UUIDs are accepted as agent IDs, but UUID-like values are rejected in other fields because they resemble tokens.

Overlap detection compares every pair of active and pending agents, which is suitable for tens or hundreds of bots. Heartbeats are audited and the audit log grows over time.

## Cloudflare Worker

The `cloudflare/` directory is a remote MCP server for the same registry. The local Python stdio server is unchanged. The Worker uses Streamable HTTP at `/mcp`, D1 for storage, and Workers AI `@cf/baai/bge-small-en-v1.5` for embeddings (same BGE small English model family as local fastembed). Matching still blends 0.20 BM25 with 0.80 semantic score.

### Keys

The Worker has exactly two keys, both sent as `Authorization: Bearer <key>`:

- **CONNECTOR_KEY** unlocks only the agent-role tools: `register_agent`, `update_agent`, `heartbeat`, `report_usage`, `who_handles`, `get_my_record`, `route_feedback`.
- **ADMIN_KEY** unlocks every tool, including admin inventory tools and `approve_agent` / `reject_agent` / `retire_agent`.

Keys are Worker secrets. They are compared in constant time. Every tool call is audited with its role. The connector key cannot list admin tools or call them. `who_handles` never returns connectors or accounts. Full inventory stays admin-only.

**Trade-off:** with one shared connector key, rollcall cannot verify which bot is calling. That is the same limitation as the local agent connector, where the caller supplies `agent_id`. Any bot that has the connector key can read or change another bot's record if it knows the ID. Mitigations remain pending approval, the audit log, and `access_vs_use`.

### Local Worker development

    cd /workspace/rollcall/cloudflare
    npm install
    npx wrangler d1 migrations apply rollcall --local
    # Put local keys in cloudflare/.dev.vars (gitignored):
    # CONNECTOR_KEY=...
    # ADMIN_KEY=...
    npx wrangler dev

Tests:

    cd /workspace/rollcall/cloudflare
    npm test
    npm run eval

`npm run eval` scores `evals/routing.yaml` with the Worker matching code. Workers AI does not run in this local/CI environment, so the eval uses the same local `BAAI/bge-small-en-v1.5` embeddings as Python 0.3.0. After deploy, production `who_handles` calls Workers AI.

### Deploy

Do this from the owner's machine after `npx wrangler login`. The deploy script is idempotent: it creates or reuses the `rollcall` D1 database, writes the database id into `wrangler.jsonc`, applies migrations, generates `CONNECTOR_KEY` and `ADMIN_KEY` only when those secrets are missing, stores them as Worker secrets, deploys, and writes the keys to a 0600 file. Keys are never printed.

    cd /workspace/rollcall/cloudflare
    npm install
    ./deploy.sh

Rotate both keys:

    ./deploy.sh --rotate

The script prints the Worker URL and the path of the keys file (default `~/.rollcall/cloudflare-keys`). Copy keys from that file into connector configs. Do not commit the file.

Account steps Carlos still has to do: create or use a Cloudflare account, enable Workers and Workers AI, run `npx wrangler login`, then run `./deploy.sh`. Placeholder D1 ids in git are replaced on first deploy.

### Migrate the local database

    cd /workspace/rollcall/cloudflare
    ./migrate.sh
    ./migrate.sh --db /path/to/rollcall.db --remote

Default source is `/workspace/rollcall-data/rollcall.db`. The script copies agents, audit, usage, outcomes, routing feedback, and embedding cache rows. Local admin-key rows are not copied.

### Bot connector config

Give ordinary bots only the connector key. Give the admin key only to the owner.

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

Replace the URL with the value printed by `./deploy.sh`. Clients must support Streamable HTTP.

## Roadmap

- Per-bot OAuth identity that binds each caller to its own agent ID.
- Reapproval when an approved bot adds sensitive access, spending, or external sending.
- Automatic usage collection from connectors.
- Hosted storage for bots on multiple machines.
- Review reminders and retirement workflow that revokes access.
