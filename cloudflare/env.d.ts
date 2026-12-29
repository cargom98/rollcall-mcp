interface Env {
  TEST_MIGRATIONS: D1Migration[];
}

declare namespace Cloudflare {
  interface Env {
    TEST_MIGRATIONS: D1Migration[];
    GITHUB_CLIENT_ID?: string;
    GITHUB_CLIENT_SECRET?: string;
    SESSION_SECRET?: string;
    ADMIN_READ_KEY?: string;
    GITHUB_AUTHORIZE_URL?: string;
    GITHUB_TOKEN_URL?: string;
    GITHUB_API_URL?: string;
  }
}

interface Env {
  GITHUB_CLIENT_ID?: string;
  GITHUB_CLIENT_SECRET?: string;
  SESSION_SECRET?: string;
  ADMIN_READ_KEY?: string;
  GITHUB_AUTHORIZE_URL?: string;
  GITHUB_TOKEN_URL?: string;
  GITHUB_API_URL?: string;
}
