import { SELF } from "cloudflare:test";
import { beforeEach, describe, expect, it } from "vitest";
import { AGENT_TOOLS } from "../src/auth";
import { CONNECTOR, resetDb } from "./helpers";

const ORIGIN = "https://rollcall.test";

async function toolsList(path: string, key: string | null) {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    Accept: "application/json, text/event-stream",
  };
  if (key) headers.Authorization = `Bearer ${key}`;
  const response = await SELF.fetch(`${ORIGIN}${path}`, {
    method: "POST",
    headers,
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/list", params: {} }),
  });
  const text = await response.text();
  const dataLine = text.split("\n").find((line) => line.startsWith("data:"));
  const raw = dataLine ? dataLine.slice(5).trim() : text;
  let body: unknown = raw;
  try {
    body = JSON.parse(raw);
  } catch {
    body = text;
  }
  return { status: response.status, headers: response.headers, body };
}

function toolNames(body: unknown): string[] {
  const parsed = body as { result?: { tools?: { name: string }[] } };
  return (parsed.result?.tools ?? []).map((tool) => tool.name).sort();
}

describe("MCP query string", () => {
  beforeEach(async () => {
    await resetDb();
  });

  it("treats /mcp?c=agent like /mcp for auth and tool listing", async () => {
    const plain = await toolsList("/mcp", CONNECTOR);
    const queried = await toolsList("/mcp?c=agent", CONNECTOR);
    expect(plain.status).toBe(200);
    expect(queried.status).toBe(200);
    expect(toolNames(plain.body)).toEqual([...AGENT_TOOLS].sort());
    expect(toolNames(queried.body)).toEqual(toolNames(plain.body));
  });

  it("returns 401 on /mcp?c=agent without a credential, same as /mcp", async () => {
    const plain = await toolsList("/mcp", null);
    const queried = await toolsList("/mcp?c=agent", null);
    expect(plain.status).toBe(401);
    expect(queried.status).toBe(401);
    expect(queried.headers.get("WWW-Authenticate") ?? "").toMatch(/resource_metadata/i);
  });

  it("keeps OAuth protected-resource metadata on the /mcp resource path", async () => {
    const response = await SELF.fetch(`${ORIGIN}/.well-known/oauth-protected-resource/mcp`);
    expect(response.status).toBe(200);
    const meta = (await response.json()) as { resource?: string; authorization_servers?: string[] };
    expect(meta.resource).toBe(`${ORIGIN}/mcp`);
    expect(meta.authorization_servers).toEqual([ORIGIN]);
  });
});
