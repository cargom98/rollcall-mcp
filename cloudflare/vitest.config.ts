import { readFileSync } from "node:fs";
import path from "node:path";
import { cloudflareTest, readD1Migrations } from "@cloudflare/vitest-plugin";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [
    cloudflareTest(async () => {
      const migrations = await readD1Migrations(path.join(import.meta.dirname, "migrations"));
      const contract = readFileSync(path.join(import.meta.dirname, "../tests/contract/rollcall.yaml"), "utf8");
      const routingEval = readFileSync(path.join(import.meta.dirname, "../evals/routing.yaml"), "utf8");
      return {
        remoteBindings: false,
        wrangler: { configPath: "./wrangler.jsonc" },
        miniflare: {
          bindings: {
            TEST_MIGRATIONS: migrations,
            TEST_CONTRACT: contract,
            TEST_EVAL: routingEval,
            CONNECTOR_KEY: "test-connector-key-value-not-a-real-secret",
            ADMIN_KEY: "test-admin-key-value-not-a-real-secret-xx",
            ADMIN_READ_KEY: "test-admin-read-key-value-not-a-real-secret",
            ROLLCALL_STALE_DAYS: "14",
            ROLLCALL_CHECK_MERGE_OVERLAP: "0.50",
            ROLLCALL_CHECK_EXTEND_OVERLAP: "0.35",
            ROLLCALL_CHECK_EXTEND_MATCH: "",
            ALLOW_STATIC_KEYS: "true",
            STATIC_ADMIN_SCOPE: "manage",
            OWNER_AUTH_MODE: "github",
            OWNER_GITHUB_LOGINS: "carlos-owner",
            GITHUB_CLIENT_ID: "test-github-client",
            GITHUB_CLIENT_SECRET: "test-github-secret",
            SESSION_SECRET: "test-session-secret-value-not-real",
            GITHUB_AUTHORIZE_URL: "https://github.test/login/oauth/authorize",
            GITHUB_TOKEN_URL: "https://github.test/login/oauth/access_token",
            GITHUB_API_URL: "https://github.test",
            ADMIN_AGENT_IDS: "",
            ADMIN_KEY_AGENT_ID: "",
            ADMIN_READ_KEY_AGENT_ID: "",
            REQUIRE_BOT_TOKENS: "true",
            BOT_TOKEN_TTL_DAYS: "0",
            ENABLE_DIGEST_CRON: "false",
          },
        },
      };
    }),
  ],
  test: {
    setupFiles: ["./test/apply-migrations.ts"],
    exclude: ["test/eval.test.ts", "node_modules/**"],
  },
});
