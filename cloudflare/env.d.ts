interface Env {
  TEST_MIGRATIONS: D1Migration[];
  TEST_CONTRACT: string;
  TEST_EVAL: string;
}

declare namespace Cloudflare {
  interface Env {
    TEST_MIGRATIONS: D1Migration[];
    TEST_CONTRACT: string;
    TEST_EVAL: string;
    GITHUB_CLIENT_ID?: string;
    GITHUB_CLIENT_SECRET?: string;
    SESSION_SECRET?: string;
    ADMIN_READ_KEY?: string;
    ADMIN_AGENT_IDS?: string;
    ADMIN_KEY_AGENT_ID?: string;
    ADMIN_READ_KEY_AGENT_ID?: string;
    REQUIRE_BOT_TOKENS?: string;
    ENABLE_DIGEST_CRON?: string;
    BOT_TOKEN_PEPPER?: string;
    BOT_TOKEN_TTL_DAYS?: string;
    ROLLCALL_CHECK_MERGE_OVERLAP?: string;
    ROLLCALL_CHECK_EXTEND_OVERLAP?: string;
    ROLLCALL_CHECK_EXTEND_MATCH?: string;
    GITHUB_AUTHORIZE_URL?: string;
    GITHUB_TOKEN_URL?: string;
    GITHUB_API_URL?: string;
    VECTORIZE?: VectorizeIndex;
    ROLLCALL_VECTORIZE?: string;
  }
}

interface Env {
  GITHUB_CLIENT_ID?: string;
  GITHUB_CLIENT_SECRET?: string;
  SESSION_SECRET?: string;
  ADMIN_READ_KEY?: string;
  ADMIN_AGENT_IDS?: string;
  ADMIN_KEY_AGENT_ID?: string;
  ADMIN_READ_KEY_AGENT_ID?: string;
  REQUIRE_BOT_TOKENS?: string;
  ENABLE_DIGEST_CRON?: string;
  BOT_TOKEN_PEPPER?: string;
  BOT_TOKEN_TTL_DAYS?: string;
  ROLLCALL_CHECK_MERGE_OVERLAP?: string;
  ROLLCALL_CHECK_EXTEND_OVERLAP?: string;
  ROLLCALL_CHECK_EXTEND_MATCH?: string;
  GITHUB_AUTHORIZE_URL?: string;
  GITHUB_TOKEN_URL?: string;
  GITHUB_API_URL?: string;
  VECTORIZE?: VectorizeIndex;
  ROLLCALL_VECTORIZE?: string;
}
