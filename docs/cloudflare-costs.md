# Cloudflare costs

This estimate covers running the rollcall Worker on Cloudflare. Pricing was checked on **2026-12-30**. GitHub OAuth apps are free. Cloudflare does not charge for egress or bandwidth on Workers, D1, or KV.

The Worker uses Workers, D1, KV, Workers AI, Workers Rate Limiting, and optionally Zero Trust Access. Rate Limiting has no separate price on the Workers pricing page; it is part of the Worker invocation.

## Pricing sources

| Product | What was used | URL | Checked |
| --- | --- | --- | --- |
| Workers Free / Paid | Free: 100,000 requests/day, 10 ms CPU/invocation. Paid: $5/month minimum, 10 million requests and 30 million CPU-ms included, then $0.30/million requests and $0.02/million CPU-ms. No egress charge. | https://developers.cloudflare.com/workers/platform/pricing/ | 2026-12-30 |
| Workers limits | Free daily request cap and 10 ms CPU; Paid CPU default 30 seconds. | https://developers.cloudflare.com/workers/platform/limits/ | 2026-12-30 |
| D1 | Free: 5 million rows read/day, 100,000 rows written/day, 5 GB. Paid: 25 billion rows read/month and 50 million rows written/month included, then $0.001/million reads and $1.00/million writes; 5 GB included. No egress charge. | https://developers.cloudflare.com/d1/platform/pricing/ | 2026-12-30 |
| Workers KV | Free: 100,000 reads/day, 1,000 writes/day, 1 GB. Paid: 10 million reads/month and 1 million writes/month included, then $0.50/million reads and $5.00/million writes. No egress charge. | https://developers.cloudflare.com/kv/platform/pricing/ | 2026-12-30 |
| Workers AI | $0.011 per 1,000 Neurons. 10,000 Neurons/day free on both plans. Paid is required to go above that daily free allocation. | https://developers.cloudflare.com/workers-ai/platform/pricing/ | 2026-12-30 |
| `@cf/baai/bge-small-en-v1.5` | 1,841 Neurons per million input tokens; $0.020 per million input tokens. | https://developers.cloudflare.com/workers-ai/platform/pricing/ | 2026-12-30 |
| Same model card | 384 dimensions, 512 max input tokens, unit price $0.0202 per million input tokens. | https://developers.cloudflare.com/workers-ai/models/bge-small-en-v1.5/ | 2026-12-30 |
| Zero Trust Access | Free plan: $0, teams under 50 users. | https://www.cloudflare.com/plans/zero-trust-services/ | 2026-12-30 |
| Zero Trust setup note | Free plan includes up to 50 users. | https://developers.cloudflare.com/changelog/post/2026-11-25-activate-pay-as-you-go-cli-mcp/ | 2026-12-30 |
| Observability | Logs and traces: Free 0.5 GB/day ingestion; Paid 50 GB/cycle. Current fleet log volume is far below those caps. | https://developers.cloudflare.com/observability/pricing/ | 2026-12-30 |
| GitHub OAuth apps | Creating an OAuth app has no GitHub fee. | https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/creating-an-oauth-app | 2026-12-30 |

Neuron math uses the pricing table (1,841 Neurons per million tokens), not the model-card dollar figure.

## Assumptions

These are estimates from the queries in `cloudflare/src/store.ts`, not measured production bills.

**Month.** 30 days.

**Scenarios.**

| | (a) current | (b) 10x | (c) 100x |
| --- | --- | --- | --- |
| Bots | 110 | 1,100 | 11,000 |
| Heartbeats / bot / day | 4 | 4 | 4 |
| `who_handles` / bot / day | 5 | 5 | 5 |
| `report_usage` / bot / day | 5 | 5 | 5 |
| `register_agent` + `update_agent` / day | 20 | 200 | 2,000 |
| Admin reads / day | 50 | 500 | 5,000 |

"~10 `who_handles` + `report_usage` calls per bot per day" is split evenly: 5 routing calls and 5 usage reports. 10x and 100x scale bots and every call count.

**80% of bots are `active`.** Warm `who_handles` does not scan `agents`. It reads routing metadata, FTS matches, and the query embedding. An isolate cache holds active routing rows, stored vectors, feedback, and health, and reloads when the routing generation changes or after 60 seconds.

**MCP overhead.** Each bot opens a session once a day: one `initialize` and one `tools/list`. The admin connector does the same. Each connector refreshes its OAuth token once a day. Token refresh hits `/oauth/token`, which is still a Worker request.

**OAuth KV.** Each authenticated MCP request reads two KV keys (access token and grant). Each refresh reads two keys and writes two keys. Static-key requests skip KV; this estimate assumes OAuth after cutover.

**D1 rows read, from the actual queries.**

| Call | Rows read (estimate) |
| --- | --- |
| `heartbeat` | 1 (`SELECT` by primary key) |
| `report_usage` | 2 (agent lookup + usage row) |
| `register_agent` / `update_agent` | 2, plus routing-index reads for that one agent |
| admin read | `bots + 20` (inventory scan plus a small extra query) |
| `who_handles` (warm isolate) | 1 backfill flag + 1 generation + FTS `MATCH` hits (about 10) + 1 query embedding-cache row |
| `who_handles` (cache reload) | active routing rows (`0.8 * bots`) + feedback (`2 * bots`) + 7-day outcomes (`7 * bots`) + feedback embedding-cache hits |

Warm `who_handles` no longer runs `SELECT * FROM agents`. Cache reloads still read active routing rows, but that cost is per isolate reload, not per routing call. Optional Vectorize is off by default and is not required for this read pattern.

**D1 rows written.** Each tool call writes one `tool_call` audit row. Heartbeat also updates the agent and writes a heartbeat audit. Usage writes the usage row, sometimes an outcome row, and audits. Register/update writes the agent or pending-change row, the `agent_routing` row, the FTS row, and audits. Indexes add extra written rows; this estimate already counts more than one write per mutation.

**CPU.** Waiting on D1, KV, or Workers AI does not count as CPU. Estimates: heartbeat 3 ms, usage 4 ms, register 6 ms, admin 5 ms, overhead 2 ms, warm `who_handles` `4 + 0.008 * bots` ms. Scoring still walks active bots in the isolate, so CPU grows with fleet size, but the D1 scan is gone. At 110 bots that is about 4.9 ms, under the Free 10 ms cap. At 1,100 bots it is about 12.8 ms, over the Free cap.

**Workers AI.** Warm cache: one embed of the query per `who_handles` (80 tokens). Register/update embeds the new document and examples immediately (about 200 tokens) and only when routing text changes. Cached bot documents are not re-billed. The first `who_handles` after migration `0006` backfills missing vectors once.

**Storage.** Inventory, audit, and 384-float JSON vectors for a few hundred bots stay well under 5 GB.

## Per-request counts

| Call | Worker requests | CPU ms (a) | D1 rows read (a) | D1 rows written | KV reads | KV writes | AI Neurons (warm) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `heartbeat` | 1 | 3 | 1 | 3 | 2 | 0 | 0 |
| `report_usage` | 1 | 4 | 2 | 4 | 2 | 0 | 0 |
| `who_handles` | 1 | 4.9 | 13 | 1 | 2 | 0 | ~0.15 |
| register/update | 1 | 6 | 4 | 8 | 2 | 0 | ~0.37 |
| admin read | 1 | 5 | 130 | 1 | 2 | 0 | 0 |
| token refresh | 1 | 2 | 0 | 0 | 2 | 2 | 0 |

`who_handles` Neurons: `80 / 1,000,000 * 1841 ≈ 0.147`. Register/update: `200 / 1,000,000 * 1841 ≈ 0.368`.

## Daily and monthly totals

| Metric | (a) current | (b) 10x | (c) 100x |
| --- | --- | --- | --- |
| Worker requests / day | 1,943 | 19,403 | 194,003 |
| Worker requests / month | 58,290 | 582,090 | 5,820,090 |
| CPU ms / day | 7,204 | 143,756 | 8,603,006 |
| CPU ms / month | 216,120 | 4,312,680 | 258,090,180 |
| D1 rows read / day | 790,000 | 7,900,000 | 86,000,000 |
| D1 rows read / month | 23,700,000 | 237,000,000 | 2,580,000,000 |
| D1 rows written / day | 4,200 | 42,000 | 420,000 |
| D1 rows written / month | 126,000 | 1,260,000 | 12,600,000 |
| KV reads / day | 3,886 | 38,806 | 388,006 |
| KV reads / month | 116,580 | 1,164,180 | 11,640,180 |
| KV writes / day | 222 | 2,202 | 22,002 |
| KV writes / month | 6,660 | 66,060 | 660,060 |
| Neurons / day | 88 | 884 | 8,837 |
| Neurons / month | 2,651 | 26,510 | 265,104 |

Worked D1 example for (a): 550 warm `who_handles` × 13 rows ≈ 7,150, plus about 720 isolate reloads/day × ~1,078 rows ≈ 776,000, plus heartbeats, usage, register, and admin scans ≈ 790,000 rows/day. Reloads, not per-call agent scans, dominate routing reads.

## Free plan versus Workers Paid

Free limits that matter here: 100,000 Worker requests/day, 10 ms CPU/invocation, 5 million D1 rows read/day, 100,000 D1 rows written/day, 100,000 KV reads/day, 1,000 KV writes/day, 10,000 Neurons/day. Hitting a Free daily cap fails those operations until 00:00 UTC. There is no Free overage bill.

Paid is **$5/month minimum**. Included monthly: 10 million Worker requests, 30 million CPU-ms, 25 billion D1 rows read, 50 million D1 rows written, 10 million KV reads, 1 million KV writes. Workers AI still includes 10,000 Neurons/day; Paid is required to exceed that, then $0.011 per 1,000 Neurons.

| Scenario | Free plan | Paid plan | First Free limit hit |
| --- | --- | --- | --- |
| (a) current, 110 bots | **$0**. All daily totals fit. | **$5.00**. Usage is inside included amounts. | none |
| (b) 10x, 1,100 bots | **Does not fit.** D1 reads ≈ 7.9 million/day vs 5 million. KV writes ≈ 2,202/day vs 1,000. `who_handles` CPU ≈ 12.8 ms vs 10 ms. | **$5.00**. Monthly D1 reads ≈ 237 million, under 25 billion. Other meters also fit. | **D1 rows read**, then KV writes and Free CPU |
| (c) 100x, 11,000 bots | **Does not fit.** Requests, D1 reads, KV reads and writes, and CPU exceed Free caps. Neurons stay under 10,000/day. | **$5.00**. Monthly D1 reads ≈ 2.6 billion, under 25 billion. CPU stays near the old 100x figure if scoring still walks every active bot. | Worker requests, then KV |

Paid overage math for (c):

| Item | Included | Used | Charge |
| --- | --- | --- | --- |
| Subscription | | | $5.00 |
| Worker requests | 10 million | 5.82 million | $0.00 |
| CPU ms | 30 million | 258.1 million | $4.56 |
| D1 rows read | 25 billion | 2.6 billion | $0.00 |
| D1 rows written | 50 million | 12.6 million | $0.00 |
| KV reads | 10 million | 11.64 million | $0.82 |
| KV writes | 1 million | 0.66 million | $0.00 |
| Workers AI | 10,000 Neurons/day | 8,837/day | $0.00 |
| **Total** | | | **about $10.38** |

GitHub OAuth: $0. Zero Trust Access Free: $0 for this owner-only Bypass or Access app. Egress: $0.

## Which limit hits first

On the Free plan, **D1 rows read** is still the first hard stop at 10x, but the growth is from isolate cache reloads and admin inventory scans, not from a per-call `agents` table scan. Warm `who_handles` reads stay roughly constant as the fleet grows. KV writes from daily token refresh and the Free 10 ms CPU cap fail next. Worker request count is still under 100,000/day at 10x.

Workers AI Neurons stay inside the 10,000/day free allocation even at 100x under the warm-cache assumption, because each routing call embeds one short query.

## Bottom line

- **Current fleet (~110 bots): stay on Workers Free.** Expected Cloudflare bill is **$0**. Workers Paid would be **$5/month** with no overage, and is only needed if you want the higher CPU and daily caps.
- **10x: move to Workers Paid.** Free D1 reads and KV writes will fail. Paid stays at the **$5** minimum on these estimates.
- **100x: Workers Paid, about $10.38/month** on these estimates, mostly CPU and KV read overage. D1 reads stay inside the Paid included amount because warm `who_handles` no longer scans every agent. Optional Vectorize can shrink isolate memory at that scale; it is not required for the default path.

These numbers ignore log volume, which stays inside Observability Free/Paid included ingestion at this size, and they assume one OAuth refresh per connector per day. A host that refreshes every 15 minutes would raise KV writes; at current size that still fits Free (1,000 writes/day) unless every bot refreshes many times a day.
