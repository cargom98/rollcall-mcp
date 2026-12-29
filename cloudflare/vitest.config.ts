import path from "node:path";
import { cloudflareTest, readD1Migrations } from "@cloudflare/vitest-plugin";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [
    cloudflareTest(async () => {
      const migrations = await readD1Migrations(path.join(import.meta.dirname, "migrations"));
      return {
        remoteBindings: false,
        wrangler: { configPath: "./wrangler.jsonc" },
        miniflare: {
          bindings: {
            TEST_MIGRATIONS: migrations,
            CONNECTOR_KEY: "test-connector-key-value-not-a-real-secret",
            ADMIN_KEY: "test-admin-key-value-not-a-real-secret-xx",
            ROLLCALL_STALE_DAYS: "14",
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
