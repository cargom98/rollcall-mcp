import { applyD1Migrations, reset, SELF } from "cloudflare:test";
import { env } from "cloudflare:workers";
import { clearRoutingCache } from "../src/routing-index";

export const CONNECTOR = "test-connector-key-value-not-a-real-secret";
export const ADMIN = "test-admin-key-value-not-a-real-secret-xx";
export const ADMIN_READ = "test-admin-read-key-value-not-a-real-secret";

export async function resetDb(): Promise<void> {
  clearRoutingCache();
  await reset();
  await applyD1Migrations(env.DB, env.TEST_MIGRATIONS);
}

type Rpc = { jsonrpc: "2.0"; id: number; method: string; params?: unknown };

export async function mcp(
  key: string | null,
  method: string,
  params?: unknown,
): Promise<{ status: number; body: unknown; text: string }> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    Accept: "application/json, text/event-stream",
  };
  if (key) headers.Authorization = `Bearer ${key}`;
  const payload: Rpc = { jsonrpc: "2.0", id: 1, method, params };
  const response = await SELF.fetch("https://rollcall.test/mcp", {
    method: "POST",
    headers,
    body: JSON.stringify(payload),
  });
  const text = await response.text();
  let body: unknown = text;
  const dataLine = text.split("\n").find((line) => line.startsWith("data:"));
  const raw = dataLine ? dataLine.slice(5).trim() : text;
  try {
    body = JSON.parse(raw);
  } catch {
    body = text;
  }
  return { status: response.status, body, text };
}

export async function callTool(key: string, name: string, args: Record<string, unknown> = {}) {
  return mcp(key, "tools/call", { name, arguments: args });
}

export function toolPayload(result: { body: unknown }): { isError?: boolean; data?: unknown; text: string } {
  const body = result.body as {
    result?: { isError?: boolean; content?: { text?: string }[]; structuredContent?: unknown };
    error?: { message?: string };
  };
  if (body?.error) return { isError: true, text: body.error.message ?? JSON.stringify(body.error) };
  const content = body?.result?.content?.[0]?.text ?? "";
  let data: unknown = body?.result?.structuredContent;
  if (data == null && content) {
    try {
      data = JSON.parse(content);
    } catch {
      data = content;
    }
  }
  return { isError: Boolean(body?.result?.isError), data, text: content };
}

export async function listTools(key: string): Promise<string[]> {
  const result = await mcp(key, "tools/list", {});
  const body = result.body as { result?: { tools?: { name: string }[] } };
  return (body.result?.tools ?? []).map((t) => t.name).sort();
}
