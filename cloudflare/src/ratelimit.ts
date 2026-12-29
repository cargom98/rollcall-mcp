/** Per-IP and per-credential rate limits. Returns a 429 response when a limit trips. */
import { bearerToken, sha256Hex } from "./auth";

export type RateLimitEnv = {
  UNAUTH_RATE_LIMITER?: RateLimit;
  IP_RATE_LIMITER?: RateLimit;
  CREDENTIAL_RATE_LIMITER?: RateLimit;
};

function clientIp(request: Request): string {
  return request.headers.get("CF-Connecting-IP") || request.headers.get("X-Forwarded-For")?.split(",")[0]?.trim() || "unknown";
}

function tooMany(periodSeconds: number): Response {
  return new Response(JSON.stringify({ error: "Rate limit exceeded" }), {
    status: 429,
    headers: {
      "Content-Type": "application/json",
      "Retry-After": String(periodSeconds),
    },
  });
}

async function hit(limiter: RateLimit | undefined, key: string): Promise<boolean> {
  if (!limiter) return true;
  const { success } = await limiter.limit({ key });
  return success;
}

/** Unauthenticated traffic uses the tighter limiter. Authenticated traffic is limited by IP and credential. */
export async function enforceRateLimit(request: Request, env: RateLimitEnv): Promise<Response | null> {
  const ip = clientIp(request);
  const token = bearerToken(request);
  if (!token) {
    if (!(await hit(env.UNAUTH_RATE_LIMITER, `unauth:${ip}`))) return tooMany(60);
    return null;
  }
  if (!(await hit(env.IP_RATE_LIMITER, `ip:${ip}`))) return tooMany(60);
  const credential = await sha256Hex(token);
  if (!(await hit(env.CREDENTIAL_RATE_LIMITER, `cred:${credential}`))) return tooMany(60);
  return null;
}
