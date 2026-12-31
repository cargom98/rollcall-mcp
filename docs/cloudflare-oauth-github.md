# Cloudflare OAuth and GitHub

This page is the auth model for the remote Worker. Architecture is in [Cloudflare architecture](cloudflare-architecture.md). Deploy commands are in [Cloudflare deploy](cloudflare-deploy.md). Per-bot tokens, which bind writes to the bot that holds them, are in [Bot identity](bot-identity.md).

The Worker is both the MCP resource server and the OAuth 2.1 authorization server, using `@cloudflare/workers-oauth-provider`. GitHub is used only to identify the owner. rollcall then issues its own access and refresh tokens.

## Scopes and tools

The consent page grants exactly one rollcall scope, plus `offline_access` so the client can refresh.

| Scope | Tool count | Tools |
| --- | --- | --- |
| `agent` | 9 | `register_agent`, `update_agent`, `heartbeat`, `report_usage`, `who_handles`, `get_my_record`, `route_feedback`, `claim_agent`, `collect_token` |
| `admin:read` | 14 | `list_agents`, `get_agent`, `find_overlaps`, `check_new_agent`, `access_vs_use`, `stale_agents`, `blast_radius`, `export_inventory`, `routing_misses`, `connector_health`, `list_pending_changes`, `list_claims`, `digest`, `token_hygiene` |
| `admin:manage` | 32 | every `agent` tool, every `admin:read` tool, plus `approve_agent`, `reject_agent`, `retire_agent`, `approve_pending_change`, `reject_pending_change`, `approve_claim`, `reject_claim`, `reissue_bot_token`, `revoke_bot_token` |

`admin:read` cannot call agent write tools or manage tools. `admin:manage` is the owner connector.

Give ordinary bots an `agent` token. Use `admin:read` for inventory review. Use `admin:manage` only for a connector the owner controls.

## Choosing your admin bot

Set the wrangler var `ADMIN_AGENT_IDS` to the bot ids allowed to use admin tools. `./deploy.sh` copies `ADMIN_AGENT_IDS`, `ADMIN_KEY_AGENT_ID`, and `ADMIN_READ_KEY_AGENT_ID` from the environment into gitignored `wrangler.local.jsonc`. Use placeholders in the repository.

When `ADMIN_AGENT_IDS` is set:

- Admin tools require `caller_agent_id`.
- Static `ADMIN_KEY` is bound with `ADMIN_KEY_AGENT_ID`. Static `ADMIN_READ_KEY` is bound with `ADMIN_READ_KEY_AGENT_ID`. An unbound static admin key is refused.
- The owner consent page asks which admin bot an `admin:read` or `admin:manage` token is bound to. The token stores that id. A later call must send the same `caller_agent_id`.
- An agent-scope token still cannot list or call admin tools.

The declared id alone is spoofable. If the host shares connectors and secrets across one person's bots, any bot that can reach the admin credential could still present it with the right id. The binding stops accidental or misrouted admin use and audits `denied_admin_agent`. For real isolation, keep the admin credential where only the admin bot or the owner can reach it, or keep admin tools behind owner OAuth. OAuth identifies the person, not the bot. Agent writes after a record has a token also need that bot's `bot_token`; see [Bot identity](bot-identity.md). When `ADMIN_AGENT_IDS` is set, `list_claims`, `approve_claim`, `reject_claim`, `reissue_bot_token`, and `revoke_bot_token` also require the bound `caller_agent_id`.

## Static keys

While `ALLOW_STATIC_KEYS` is `true` (the default during migration):

| Secret | Scope |
| --- | --- |
| `CONNECTOR_KEY` | `agent` |
| `ADMIN_KEY` | `admin:manage`, or `admin:read` when `STATIC_ADMIN_SCOPE=read` |
| `ADMIN_READ_KEY` | optional; always `admin:read` |

Keys are compared in constant time. `./deploy.sh` writes `CONNECTOR_KEY` and `ADMIN_KEY` to a mode `0600` file and never prints them. Static keys do not expire. After every connector uses OAuth, set `ALLOW_STATIC_KEYS=false` and redeploy.

## OAuth 2.1

| Setting | Value in `src/oauth.ts` |
| --- | --- |
| Dynamic client registration | `/oauth/register` |
| PKCE | required by the provider |
| Access token lifetime | 15 minutes (`accessTokenTTL: 900`) |
| Refresh token lifetime | 7 days, rotated on use |
| Resource | `{origin}/mcp` |
| Client ID metadata documents | enabled |

Clients register themselves, open `/authorize`, and the owner signs in. The consent page lists `agent`, `admin:read`, and `admin:manage`. The owner picks one.

## Owner allowlist

Default `OWNER_AUTH_MODE` is `github`.

1. `/authorize` redirects to GitHub with scope `read:user`.
2. `/callback` exchanges the code, reads `GET /user`, and lowercases the login.
3. The login must appear in `OWNER_GITHUB_LOGINS` (comma-separated). An empty allowlist rejects every GitHub account.
4. A one-hour `__Host-rollcall-owner` session cookie is set. The GitHub access token is not stored.

`OWNER_AUTH_MODE=access` uses Cloudflare Access instead. `/authorize` then requires `Cf-Access-Jwt-Assertion`, `ACCESS_TEAM_DOMAIN`, `ACCESS_AUD`, and `OWNER_EMAILS`. The production hostname currently uses an Access Bypass policy so bots can reach `/mcp`. Bypass does not send that JWT, so GitHub login is the mode that works with Bypass left in place.

## Admin dashboard

`GET /admin` is a read-only HTML view of the inventory. Because Access Bypass can apply to the `workers.dev` host, the Worker checks auth on this route itself:

- No credential: GitHub owner login (`OWNER_GITHUB_LOGINS`), then the same session cookie as `/authorize`. After login the browser returns to `/admin`.
- `Authorization: Bearer` with `admin:read` or `admin:manage` (OAuth or a static admin key while those keys are enabled).
- An `agent` token, including `CONNECTOR_KEY`, receives HTTP 403 and no inventory.
- An unknown Bearer token receives HTTP 401.

The page groups agents by section and owner and shows status, last heartbeat, and token state. It also shows overlap clusters from `find_overlaps`, blast radius per connector, and `access_vs_use`. It never renders bot tokens, hashes, admin keys, or claim secrets. Responses use a strict Content-Security-Policy with no scripts.

## GitHub OAuth app

Create one OAuth app. GitHub OAuth apps are free.

1. GitHub → **Settings** → **Developer settings** → **OAuth Apps** → **New OAuth App**.
2. Fill the form with these values:

| Field | Value |
| --- | --- |
| Application name | `rollcall` |
| Homepage URL | `https://rollcall.<account>.workers.dev` |
| Authorization callback URL | `https://rollcall.<account>.workers.dev/callback` |

3. Leave **wildcard** matching, **Enable Device Flow**, and **Expire user access tokens** unchecked. rollcall only uses GitHub to identify the owner via `read:user` and issues its own tokens. For local `wrangler dev`, add a second callback `http://localhost:8787/callback`.
4. Register the application. Copy the client id. Generate a client secret.

Pass the client id and secret to `./deploy.sh` as environment variables. Do not put them on the command line, where they land in shell history:

```sh
read -r GITHUB_CLIENT_ID
read -r -s GITHUB_CLIENT_SECRET
echo
export GITHUB_CLIENT_ID GITHUB_CLIENT_SECRET
export OWNER_GITHUB_LOGINS='<your-github-login>'
./deploy.sh
```

`./deploy.sh` stores `GITHUB_CLIENT_ID` and `GITHUB_CLIENT_SECRET` as Worker secrets. Confirm `OWNER_GITHUB_LOGINS` landed in gitignored `wrangler.local.jsonc`.

GitHub announced that newly registered OAuth apps on GitHub.com will only support expiring user access tokens starting 5 January 2027. That does not change rollcall's own 15-minute and 7-day tokens. If the GitHub form no longer offers the expire checkbox, leave GitHub's default in place.

Source: [Creating an OAuth app](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/creating-an-oauth-app) (checked 2026-12-30).

## Connecting MCP clients

IMPORTANT: some MCP hosts, including Grok Bot and Cursor, key stored OAuth credentials by server URL. Two connectors that point at the same `/mcp` URL share one sign-in and one scope. Give each connector a distinct URL with a harmless query string:

| Connector | URL | Consent scope |
| --- | --- | --- |
| Ordinary bots | `https://rollcall.<account>.workers.dev/mcp?c=agent` | `agent` |
| Owner / admin | `https://rollcall.<account>.workers.dev/mcp?c=admin` | `admin:manage` |

The Worker routes on the path `/mcp` and ignores the query string. `/mcp?c=agent` lists the same tools as `/mcp` for the presented credential. OAuth protected-resource metadata stays at `/.well-known/oauth-protected-resource/mcp` and still advertises resource `{origin}/mcp`. Worker tests cover `/mcp?c=agent`.

Once the Worker advertises OAuth (`WWW-Authenticate` with `resource_metadata`), some hosts stop sending static `Authorization` headers for that URL. Prefer OAuth connectors. Keep static keys only until those connectors work, then set `ALLOW_STATIC_KEYS=false`.

Send a descriptive `User-Agent`. `workers.dev` Browser Integrity Check can reject default library agents with error 1010.

## Access Bypass

If the account has Zero Trust **Require Cloudflare Access protection** turned on, `/mcp` returns HTTP 403 error 1050 until a matching Access policy exists. Create a self-hosted Access application for the Worker hostname with a Bypass policy, because the Worker already enforces its own tokens. Keep Bypass on `/authorize`, `/callback`, `/oauth/token`, `/oauth/register`, `/.well-known/oauth-*`, and `/admin` as well, or bots, the OAuth client, and the owner dashboard cannot complete login. The Worker still requires a token, a static key during migration, or the owner session on `/admin`.

Zero Trust Free includes Access for teams under 50 users. See [Cloudflare costs](cloudflare-costs.md).
