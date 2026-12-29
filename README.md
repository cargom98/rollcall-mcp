# rollcall

rollcall is a local inventory for AI bots. Each bot connects over MCP stdio, registers its purpose and the access it says it has, and keeps that record current. The owner approves new bots and reviews the fleet. Every connection starts a separate process; all processes share one SQLite database.

Version 0.2.0. Runs on Linux with Python 3.11 or later.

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

- **read**: exposes list_agents, get_agent, find_overlaps, access_vs_use, stale_agents, blast_radius, and export_inventory.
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

Exports go to stdout. They contain the full inventory, so save them only to a private location, for example with umask 077.

## Tool reference

### Agent role

| Tool | Description |
| --- | --- |
| register_agent(agent_id, name, purpose, owner, section, ...) | Creates a pending record. Optional fields: connectors, accounts, routines, data_classes, can_send_external, can_spend, review_by. Re-registering an existing ID updates only the supplied fields and keeps the current status. Omitted optional fields retain their stored values. |
| update_agent(agent_id, fields...) | Partially updates the profile. Supplied lists replace the previous lists; pass an empty list to clear one. Bots cannot change status or timestamps controlled by the server. |
| heartbeat(agent_id) | Updates last_heartbeat and returns the current status. |
| report_usage(agent_id, connector, tool, count=1) | Adds to the usage count for a connector and tool. Send names only, never arguments or results. |
| who_handles(request) | Returns up to three active bots ranked by TF-IDF cosine similarity across name, purpose, and section. Each result contains only agent_id, name, purpose, and score. Bots with no matching terms are omitted. |
| get_my_record(agent_id) | Returns the record for the supplied ID. |

The client should send only the fields it intends to set. Null values are rejected.

### Admin role

| Tool | Description |
| --- | --- |
| list_agents(status?, section?) | Lists agents, optionally filtered by status and section. Sections match case-insensitively. |
| get_agent(agent_id) | Returns one agent, all of its aggregated usage, and its 100 most recent audit entries. |
| approve_agent(agent_id) | Sets status to active. Also restores a rejected or retired agent. |
| reject_agent(agent_id) | Sets status to rejected. |
| retire_agent(agent_id) | Sets status to retired. Retains the record; does not revoke the bot's actual access. |
| find_overlaps(threshold=0.5) | Compares active and pending agents. Returns pairs whose score is at least the threshold and greater than zero. |
| access_vs_use(days=30) | For active and pending agents, flags declared connectors with no reported usage in the window and connectors used in the window but not declared. |
| stale_agents(days=14) | Returns non-retired agents whose last heartbeat is more than days old or whose review date is before today (UTC). |
| blast_radius() | Scores active and pending agents, highest first, and returns the weights. |
| export_inventory(format='json') | Exports all agents as md or json. The result contains format and content. |

The admin connector exposes only the admin tools permitted by its key. A read key cannot call approve_agent, reject_agent, or retire_agent, even if the client requests one of those tools directly.

## Data model

- **agents**: agent_id is the bot's unique platform ID. The record stores name, purpose, owner, section, connectors, account labels, routines as {name, schedule}, data_classes, can_send_external, can_spend, and review_by. Status is pending, active, rejected, or retired. The server sets registered_at, updated_at, and last_heartbeat. Review date defaults to 90 days after registration. Re-approving an agent does not change its review date; update review_by to schedule the next review.
- **admin_keys**: stores label, scope, key_hash, created_at, last_used_at, and revoked_at. Existing databases gain this table automatically.
- **audit_log**: records creation, profile changes, heartbeats, and status changes with a timestamp, actor role (agent or admin), and old and new values. CLI approvals are recorded as admin. It also records creation and revocation of admin keys, and each admin tool call before execution, with the key label, tool name, and whether the call was allowed. An allowed entry records authorization; the tool can still fail on invalid input or a missing agent. Audit entries never contain admin keys or their hashes. SQLite triggers prevent updates and deletes through normal SQL.
- **usage**: aggregates count, first_used, and last_used per agent, connector, and tool.

Allowed data classes: public, personal, family, financial, health, business_confidential, credentials_access. Timestamps and review dates use UTC.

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
| lists | 50 items each; data_classes at most 7 |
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

## Roadmap

- Per-bot OAuth identity that binds each caller to its own agent ID.
- Reapproval when an approved bot adds sensitive access, spending, or external sending.
- Automatic usage collection from connectors.
- Hosted storage for bots on multiple machines.
- Review reminders and retirement workflow that revokes access.
