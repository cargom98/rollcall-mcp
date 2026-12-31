import { applyD1Migrations } from "cloudflare:test";
import { env } from "cloudflare:workers";
import { clearRoutingCache } from "../src/routing-index";

clearRoutingCache();
await applyD1Migrations(env.DB, env.TEST_MIGRATIONS);
