# Bot identity

This page documents per-bot identity tokens, added in 0.6.0, on both the local Python server and the Cloudflare Worker. Setup is in [Local setup](local-setup.md) and [Cloudflare deploy](cloudflare-deploy.md). Tool names and limits also appear in the [README](../README.md).

Never put a real `bot_token`, `claim_secret`, admin key, or pepper in the repository, chat, or logs. Use placeholders such as `rc_bot_...` and `rc_claim_...`.

## Purpose

Every bot on a shared host uses one MCP connector and one OAuth sign-in. The `agent_id` in a request is only a claim. Without a per-bot token, any bot that can reach the connector could pass another bot's `agent_id` and change, heartbeat, or read that record.

A per-bot `bot_token` ties later writes and `get_my_record` to the bot that holds the token. The shared connector still cannot prove which process is calling. A stolen token is as powerful as the bot that saved it.

## How it works

The local server and the Worker use the same tools, prefixes, hashes, and limits.

### New records

The first `register_agent` for a new `agent_id` creates the pending record and returns `bot_token` once, plus `bot_token_notice`. The token starts with `rc_bot_` and is 32 random bytes, URL-safe. Re-registering the same id does not return the token again.

Save the token in that bot's own private storage. Pass it as the `bot_token` argument on later identity tools.

### Existing records: claim, approve, collect

A record created before 0.6.0, or a record whose token was revoked, has no current token. The bot calls `claim_agent(agent_id, note)`.

`claim_agent` requires an existing record that has no current token. `note` is a single-line string of at most 500 characters. Each call is independent and returns:

| Field | Meaning |
| --- | --- |
| `claim_id` | Integer id of this claim. |
| `claim_secret` | One-time secret starting with `rc_claim_`. Shown only once. |
| `verification_code` | Eight uppercase hex characters derived from the secret. Safe to show the owner. |
| `claim_secret_notice` | Instruction to save the secret privately and tell the owner only the code. |
| `status` | `pending` |
| `kind` | `claim` |

The bot stores `claim_secret` privately and tells the owner only `claim_id` and `verification_code`. The owner, or an admin bot with manage scope, lists claims with `list_claims` (default `status` is `pending`; other values are `approved`, `rejected`, and `collected`). Each row includes `id`, `agent_id`, `note`, `kind`, `status`, `verification_code`, and timestamps. `list_claims` never returns `claim_secret` or its hash.

The admin compares the code from the real bot with the code on the claim, then:

- `approve_claim(claim_id)` approves that pending claim so the bot can collect once, and rejects the other open claims for the same agent (`pending` and `approved`).
- `reject_claim(claim_id)` rejects a pending claim and leaves the record without a token.

Only a pending claim can be approved or rejected. Approving a claim is refused if the agent already has a token, or if the claim has no collect secret.

After approval the bot calls `collect_token(agent_id, claim_id, claim_secret)`. A matching secret on an approved claim returns `bot_token` once. A second collect is refused. A missing or wrong secret is refused and audited as `denied_claim_secret`. Guessing `claim_id` is not enough.

An approved claim is useless without its secret. Approval only marks that claim collectable. `collect_token` still requires the `claim_secret` that was shown once to the bot that filed the claim. The server stores only the SHA-256 hash of that secret. Anyone who sees `claim_id` and `verification_code` in `list_claims` still cannot collect the token.

At most 3 claims per agent may be open at once. Open means `pending` or `approved`. A fourth `claim_agent` is refused until an open claim is rejected, collected, or cleared by reissue or revoke.

### After a token exists

Once a record has a token, these tools require a matching `bot_token`:

- `register_agent` on an existing record
- `update_agent`
- `heartbeat`
- `report_usage`
- `route_feedback`
- `get_my_record`

A missing or wrong token is refused and audited as `denied_bot_token`. `who_handles` stays open and does not take a token. `claim_agent` and `collect_token` also do not take a bot token.

`bot_token` and `claim_secret` are at most 128 characters, must use the expected prefix, and must not contain whitespace.

### Storage

The database stores only hashes:

- `agents.bot_token_hash` is SHA-256 of the token. If `BOT_TOKEN_PEPPER` is set, the hash is SHA-256 of `pepper:token`.
- `bot_claims.claim_secret_hash` uses the same hash function.
- `bot_claims.verification_code` is stored in the clear so the owner can match it. It is not the secret.
- Comparison is constant-time. Tools, exports, and the audit log never return a token, a claim secret, or a hash.

Changing `BOT_TOKEN_PEPPER` invalidates every token and claim secret hash.

### Reissue and revoke

`reissue_bot_token(agent_id)` revokes the current hash and rejects that agent's remaining open claims. It does not return a new token. The bot must file a new `claim_agent` with its own secret, wait for approval, then `collect_token`. Until a new token is collected, identity tools on that record are refused, including when `REQUIRE_BOT_TOKENS` is false.

`revoke_bot_token(agent_id)` does the same revocation and claim cleanup, and does not tell the bot to collect a replacement. A revoked record cannot be written without a newly collected token.

Local owner CLI, no admin key required:

```sh
./venv/bin/rollcall claims list
./venv/bin/rollcall claims approve <claim_id>
./venv/bin/rollcall claims reject <claim_id>
./venv/bin/rollcall token reissue <agent_id>
./venv/bin/rollcall token revoke <agent_id>
```

The Worker has no equivalent CLI. Use the admin MCP tools.

`list_claims` is available to admin `read` and `manage`. `approve_claim`, `reject_claim`, `reissue_bot_token`, and `revoke_bot_token` need manage scope.

When `ADMIN_AGENT_IDS` is set, every admin tool, including the claim tools, requires `caller_agent_id` matching the credential binding. See [Choosing your admin bot](../README.md#choosing-your-admin-bot) and [Cloudflare OAuth and GitHub](cloudflare-oauth-github.md).

## Enforcement

`REQUIRE_BOT_TOKENS` defaults to true on both servers. Values `0`, `false`, `no`, and `off` turn it off. Any other value, including unset, leaves it on.

| Mode | Record with a current token | Record that never had a token | Record whose token was revoked |
| --- | --- | --- | --- |
| `REQUIRE_BOT_TOKENS` true (default) | Matching `bot_token` required | Identity tools refused until the bot claims and collects | Identity tools refused until the bot claims and collects |
| `REQUIRE_BOT_TOKENS` false (rollout) | Matching `bot_token` required | Identity tools allowed without a token | Identity tools refused until the bot claims and collects |

`REQUIRE_BOT_TOKENS=false` is the rollout mode for a fleet that already has records. Unclaimed records that never had a token stay writable while each bot claims and collects. Records that already have a token still need it. After every bot has a token, set the flag back to true and restart or redeploy.

### Local Python

Set the variable on every MCP connector process. Both the agent connector and the admin connector must see the same value. The owner CLI claim and token commands do not read this flag.

Rollout:

```sh
export REQUIRE_BOT_TOKENS=false
```

In the connector config:

```json
{
  "mcpServers": {
    "rollcall": {
      "command": "/absolute/path/to/rollcall-mcp/venv/bin/rollcall",
      "args": ["serve", "--role", "agent"],
      "env": {
        "ROLLCALL_DB": "/workspace/rollcall-data/rollcall.db",
        "REQUIRE_BOT_TOKENS": "false"
      }
    }
  }
}
```

After every bot has collected a token, set `"REQUIRE_BOT_TOKENS": "true"` (or omit it) and restart the connectors. Optional `BOT_TOKEN_PEPPER` belongs in the same private environment. Do not commit it.

See the environment table in [Local setup](local-setup.md).

### Cloudflare Worker

Tracked `cloudflare/wrangler.jsonc` sets `"REQUIRE_BOT_TOKENS": "true"`. `./deploy.sh` copies `REQUIRE_BOT_TOKENS` from the environment into gitignored `wrangler.local.jsonc` when the variable is set.

Rollout:

```sh
export REQUIRE_BOT_TOKENS=false
cd cloudflare
./deploy.sh
```

After every bot has collected a token:

```sh
export REQUIRE_BOT_TOKENS=true
cd cloudflare
./deploy.sh
```

A normal `./deploy.sh` without that export leaves the tracked default `true`. For local `wrangler dev`, set the same flag in `.dev.vars` as shown in `.dev.vars.example`. Apply D1 migrations `0003_bot_tokens.sql` and `0004_claim_secrets.sql` with the usual `wrangler d1 migrations apply`.

`BOT_TOKEN_PEPPER` is optional. For local Worker development it belongs in gitignored `.dev.vars`. For a deployed Worker, store it as a Worker secret or another private binding. Do not put it in `wrangler.jsonc`.

## Rollout runbook

This is the procedure used on 2026-12-30, written for any template fleet. Keep `REQUIRE_BOT_TOKENS=false` until the last step.

1. Message every bot. Tell each bot its own `agent_id`, to call `claim_agent`, to save `claim_secret` in its own private per-bot storage, and to reply with only `claim_id` and `verification_code`.
2. Each bot saves `claim_secret` in that private store. The secret does not go in a shared folder, chat, memory, or logs. The bot replies with only `claim_id` and `verification_code`.
3. The owner keeps a non-secret log of `agent_id`, name, `claim_id`, and `verification_code`.
4. The admin agent calls `list_claims`, compares each row to the log, approves exact matches with `approve_claim`, and rejects lost-secret claims and any mismatch with `reject_claim`. Confirm the code with the real bot before approving. Approving one claim rejects that agent's other open claims.
5. Each bot whose claim was approved calls `collect_token` with `agent_id`, `claim_id`, and `claim_secret`, saves `bot_token` in the same private store, reads the token back to verify the write, then deletes the claim secret.
6. Confirm every live bot can `heartbeat` or `get_my_record` with its token. Then set `REQUIRE_BOT_TOKENS` to true and restart local connectors or redeploy the Worker.

Where the MCP client supports file substitution for argument values, pass secrets from a file and write tool results to a file, so `claim_secret` and `bot_token` do not land in the conversation.

On hosts that give each bot a private store, keep the token and claim secret there. Do not write them to a shared workspace path.

## Troubleshooting and lessons learned

**Lost claim secret.** Reject that pending claim with `reject_claim`. Verify the private storage path by writing a test value, then reading it back in a separate step. File a new `claim_agent`. At most 3 claims can be open per agent. If the lost-secret claim was already approved, `reject_claim` cannot resolve it, because only pending claims can be approved or rejected. Call `revoke_bot_token` or `reissue_bot_token` to reject remaining open claims, then file a new claim.

**Retired bots.** `retire_agent` keeps the record and does not revoke the token or close claims. An approved claim on a retired bot can still collect a token. Reject pending claims, or revoke the token, when a bot is retired and should not collect.

**Private storage permissions.** Some hosted agent environments show per-bot storage files as `rw-rw-rw-` and do not allow `chmod`. Secrecy then depends on the storage mount's isolation. Treat a shared mount as public.

**Tool-call history.** Tokens and claim secrets also show up in a bot's own tool-call history. They stop accidental or casual cross-bot edits. They do not stop someone who can read that bot's history or share its credentials.

**Other refusals.**

| Symptom | What to check |
| --- | --- |
| `bot_token is required and must match this agent.` | The record has a token, the token was revoked, or `REQUIRE_BOT_TOKENS` is true and the record is still unclaimed. Pass the matching `bot_token`, or finish claim and collect. |
| `This agent already has a bot token.` | `claim_agent` and `approve_claim` refuse a record that already has a current hash. Use `reissue_bot_token` if the bot needs a replacement. |
| `This agent already has the maximum number of open claims.` | Three `pending` or `approved` claims already exist. Reject unused pending claims, or collect the approved one. |
| `claim_secret is required and must match this claim.` | `collect_token` needs the secret from that same `claim_agent` response. |
| `Claim is not approved.` | Wait for `approve_claim`, or file a new claim if this one was rejected. |
| `This token was already collected.` | `collect_token` runs once. Use the saved `bot_token`. If it was lost, reissue and claim again. |
| Admin claim tools refuse the call | Manage scope is required for approve, reject, reissue, and revoke. When `ADMIN_AGENT_IDS` is set, send the bound `caller_agent_id`. |

A bot with the shared agent credential can still register extra new ids and can still lie about its own record. Host-attested identity would be stronger if a host offers it.
