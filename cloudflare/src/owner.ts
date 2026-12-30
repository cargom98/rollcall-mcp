/** Owner sign-in for /authorize: GitHub login allowlist, or Cloudflare Access JWT. */
import type { AuthProps } from "./types";

const SESSION_COOKIE = "__Host-rollcall-owner";
const STATE_COOKIE = "__Host-rollcall-oauth-state";

export type OwnerEnv = {
  OWNER_AUTH_MODE?: string;
  OWNER_GITHUB_LOGINS?: string;
  OWNER_EMAILS?: string;
  ACCESS_TEAM_DOMAIN?: string;
  ACCESS_AUD?: string;
  GITHUB_CLIENT_ID?: string;
  GITHUB_CLIENT_SECRET?: string;
  SESSION_SECRET?: string;
  GITHUB_AUTHORIZE_URL?: string;
  GITHUB_TOKEN_URL?: string;
  GITHUB_API_URL?: string;
};

function mode(env: OwnerEnv): "github" | "access" {
  return env.OWNER_AUTH_MODE === "access" ? "access" : "github";
}

function allowlist(raw: string | undefined): string[] {
  return (raw ?? "")
    .split(",")
    .map((item) => item.trim().toLowerCase())
    .filter(Boolean);
}

function b64url(bytes: ArrayBuffer | Uint8Array): string {
  const view = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  let bin = "";
  for (const b of view) bin += String.fromCharCode(b);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}

function b64urlDecode(value: string): Uint8Array {
  const padded = value.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((value.length + 3) % 4);
  const bin = atob(padded);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

async function hmac(secret: string, value: string): Promise<string> {
  const key = await crypto.subtle.importKey(
    "raw",
    new TextEncoder().encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  return b64url(await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(value)));
}

function cookie(name: string, value: string, maxAge: number): string {
  return `${name}=${value}; Path=/; Max-Age=${maxAge}; Secure; HttpOnly; SameSite=Lax`;
}

function readCookie(request: Request, name: string): string | null {
  const header = request.headers.get("Cookie") ?? "";
  for (const part of header.split(";")) {
    const [key, ...rest] = part.trim().split("=");
    if (key === name) return rest.join("=");
  }
  return null;
}

export async function issueSession(login: string, secret: string): Promise<string> {
  const exp = Math.floor(Date.now() / 1000) + 3600;
  const payload = `${login}|${exp}`;
  return `${b64url(new TextEncoder().encode(payload))}.${await hmac(secret, payload)}`;
}

export async function readSession(request: Request, secret: string | undefined): Promise<string | null> {
  if (!secret) return null;
  const raw = readCookie(request, SESSION_COOKIE);
  if (!raw) return null;
  const [payloadB64, sig] = raw.split(".");
  if (!payloadB64 || !sig) return null;
  const payload = new TextDecoder().decode(b64urlDecode(payloadB64));
  const expected = await hmac(secret, payload);
  if (expected.length !== sig.length) return null;
  let diff = 0;
  for (let i = 0; i < expected.length; i++) diff |= expected.charCodeAt(i) ^ sig.charCodeAt(i);
  if (diff !== 0) return null;
  const [login, expText] = payload.split("|");
  if (!login || Number(expText) < Math.floor(Date.now() / 1000)) return null;
  return login;
}

export function sessionCookie(value: string): string {
  return cookie(SESSION_COOKIE, value, 3600);
}

function githubUrls(env: OwnerEnv) {
  return {
    authorize: env.GITHUB_AUTHORIZE_URL || "https://github.com/login/oauth/authorize",
    token: env.GITHUB_TOKEN_URL || "https://github.com/login/oauth/access_token",
    api: env.GITHUB_API_URL || "https://api.github.com",
  };
}

export async function startGithubLogin(request: Request, env: OwnerEnv): Promise<Response> {
  if (!env.GITHUB_CLIENT_ID || !env.SESSION_SECRET) {
    return new Response("Owner GitHub login is not configured.", { status: 503 });
  }
  const url = new URL(request.url);
  const state = crypto.randomUUID();
  const returnTo = url.pathname + url.search;
  const signed = `${state}.${await hmac(env.SESSION_SECRET, `${state}|${returnTo}`)}`;
  const redirect = new URL(githubUrls(env).authorize);
  redirect.searchParams.set("client_id", env.GITHUB_CLIENT_ID);
  redirect.searchParams.set("redirect_uri", `${url.origin}/callback`);
  redirect.searchParams.set("scope", "read:user");
  redirect.searchParams.set("state", state);
  const headers = new Headers({ Location: redirect.toString() });
  headers.append("Set-Cookie", cookie(STATE_COOKIE, `${signed}|${b64url(new TextEncoder().encode(returnTo))}`, 600));
  return new Response(null, { status: 302, headers });
}

export async function finishGithubLogin(request: Request, env: OwnerEnv): Promise<Response> {
  if (!env.GITHUB_CLIENT_ID || !env.GITHUB_CLIENT_SECRET || !env.SESSION_SECRET) {
    return new Response("Owner GitHub login is not configured.", { status: 503 });
  }
  const url = new URL(request.url);
  const code = url.searchParams.get("code");
  const state = url.searchParams.get("state");
  const stored = readCookie(request, STATE_COOKIE);
  if (!code || !state || !stored) return new Response("GitHub login failed.", { status: 400 });
  const [signed, returnB64] = stored.split("|");
  const [storedState, sig] = (signed ?? "").split(".");
  const returnTo = new TextDecoder().decode(b64urlDecode(returnB64 ?? ""));
  const expected = await hmac(env.SESSION_SECRET, `${storedState}|${returnTo}`);
  if (storedState !== state || expected !== sig) return new Response("GitHub login state mismatch.", { status: 400 });

  const tokenRes = await fetch(githubUrls(env).token, {
    method: "POST",
    headers: { Accept: "application/json", "Content-Type": "application/json", "User-Agent": "rollcall-worker" },
    body: JSON.stringify({
      client_id: env.GITHUB_CLIENT_ID,
      client_secret: env.GITHUB_CLIENT_SECRET,
      code,
      redirect_uri: `${url.origin}/callback`,
    }),
  });
  const tokenBody = (await tokenRes.json()) as { access_token?: string };
  if (!tokenBody.access_token) return new Response("GitHub token exchange failed.", { status: 401 });

  const userRes = await fetch(`${githubUrls(env).api}/user`, {
    headers: {
      Authorization: `Bearer ${tokenBody.access_token}`,
      Accept: "application/vnd.github+json",
      "User-Agent": "rollcall-worker",
    },
  });
  const user = (await userRes.json()) as { login?: string };
  const login = (user.login ?? "").toLowerCase();
  if (!login || !allowlist(env.OWNER_GITHUB_LOGINS).includes(login)) {
    return new Response("This GitHub account is not allowed to authorize rollcall.", { status: 403 });
  }
  const session = await issueSession(login, env.SESSION_SECRET);
  const headers = new Headers({ Location: returnTo.startsWith("/") ? returnTo : "/authorize" });
  headers.append("Set-Cookie", sessionCookie(session));
  headers.append("Set-Cookie", cookie(STATE_COOKIE, "", 0));
  return new Response(null, { status: 302, headers });
}

type Jwk = JsonWebKey & { kid?: string };

async function verifyAccessJwt(token: string, env: OwnerEnv): Promise<string | null> {
  const team = env.ACCESS_TEAM_DOMAIN;
  const aud = env.ACCESS_AUD;
  if (!team || !aud) return null;
  const parts = token.split(".");
  if (parts.length !== 3) return null;
  const header = JSON.parse(new TextDecoder().decode(b64urlDecode(parts[0]))) as { kid?: string; alg?: string };
  if (header.alg !== "RS256") return null;
  const certsUrl = `https://${team.replace(/^https?:\/\//, "")}/cdn-cgi/access/certs`;
  const certs = (await (await fetch(certsUrl)).json()) as { keys?: Jwk[] };
  const jwk = (certs.keys ?? []).find((key) => key.kid === header.kid) ?? certs.keys?.[0];
  if (!jwk) return null;
  const key = await crypto.subtle.importKey("jwk", jwk, { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, ["verify"]);
  const ok = await crypto.subtle.verify(
    "RSASSA-PKCS1-v1_5",
    key,
    b64urlDecode(parts[2]),
    new TextEncoder().encode(`${parts[0]}.${parts[1]}`),
  );
  if (!ok) return null;
  const payload = JSON.parse(new TextDecoder().decode(b64urlDecode(parts[1]))) as {
    aud?: string | string[];
    email?: string;
    exp?: number;
  };
  const audiences = Array.isArray(payload.aud) ? payload.aud : payload.aud ? [payload.aud] : [];
  if (!audiences.includes(aud)) return null;
  if ((payload.exp ?? 0) < Math.floor(Date.now() / 1000)) return null;
  const email = (payload.email ?? "").toLowerCase();
  if (!email || !allowlist(env.OWNER_EMAILS).includes(email)) return null;
  return email;
}

/** Returns the signed-in owner identity, or a Response that starts sign-in / rejects the caller. */
export async function requireOwner(request: Request, env: OwnerEnv): Promise<string | Response> {
  if (mode(env) === "access") {
    const jwt = request.headers.get("Cf-Access-Jwt-Assertion");
    if (!jwt) return new Response("Cloudflare Access login required.", { status: 401 });
    const email = await verifyAccessJwt(jwt, env);
    if (!email) return new Response("Cloudflare Access identity is not allowed.", { status: 403 });
    return email;
  }
  const session = await readSession(request, env.SESSION_SECRET);
  if (session && allowlist(env.OWNER_GITHUB_LOGINS).includes(session)) return session;
  return startGithubLogin(request, env);
}

export function ownerProps(
  subject: string,
  scope: AuthProps["scope"],
  adminAgentId: string | null = null,
): AuthProps {
  return { scope, subject, via: "oauth", adminAgentId };
}
