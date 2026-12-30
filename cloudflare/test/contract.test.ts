import { env } from "cloudflare:workers";
import { parse } from "yaml";
import { beforeEach, describe, expect, it } from "vitest";
import { ADMIN, ADMIN_READ, CONNECTOR, callTool, listTools, resetDb, toolPayload } from "./helpers";

type Scope = "agent" | "admin_read" | "admin_manage";

type Step = {
  scope: Scope;
  tool: string;
  args?: Record<string, unknown>;
  expect?: Record<string, unknown>;
  save?: Record<string, string>;
};

type Contract = {
  tools_list: Record<Scope, { count: number; tools: string[] }>;
  tools: Record<string, { scopes: Scope[]; required: string[] }>;
  scenarios: { name: string; bind_admin?: string; steps: Step[] }[];
};

const KEYS: Record<Scope, string> = {
  agent: CONNECTOR,
  admin_read: ADMIN_READ,
  admin_manage: ADMIN,
};

const contract = parse((env as Env & { TEST_CONTRACT: string }).TEST_CONTRACT) as Contract;

function lookup(data: unknown, dotted: string): unknown {
  let current: unknown = data;
  for (const part of dotted.split(".")) {
    if (Array.isArray(current)) current = current[Number(part)];
    else if (current && typeof current === "object") current = (current as Record<string, unknown>)[part];
    else throw new Error(`Cannot read ${dotted}`);
  }
  return current;
}

function resolve(value: unknown, saved: Record<string, unknown>): unknown {
  if (typeof value === "string" && value.startsWith("$")) return saved[value.slice(1)];
  if (Array.isArray(value)) return value.map((item) => resolve(item, saved));
  if (value && typeof value === "object") {
    return Object.fromEntries(
      Object.entries(value as Record<string, unknown>).map(([k, v]) => [k, resolve(v, saved)]),
    );
  }
  return value;
}

describe("shared contract", () => {
  beforeEach(async () => {
    await resetDb();
  });

  it("lists the contracted tools for each scope", async () => {
    for (const [scope, spec] of Object.entries(contract.tools_list) as [Scope, { count: number; tools: string[] }][]) {
      const names = await listTools(KEYS[scope]);
      expect(names).toEqual([...spec.tools].sort());
      expect(names).toHaveLength(spec.count);
    }
  });

  it("exposes each tool only on its contracted scopes", async () => {
    const listed = {
      agent: await listTools(CONNECTOR),
      admin_read: await listTools(ADMIN_READ),
      admin_manage: await listTools(ADMIN),
    };
    for (const [name, spec] of Object.entries(contract.tools)) {
      for (const scope of Object.keys(listed) as Scope[]) {
        if (spec.scopes.includes(scope)) expect(listed[scope]).toContain(name);
        else expect(listed[scope]).not.toContain(name);
      }
    }
  });

  for (const scenario of contract.scenarios) {
    it(scenario.name, async () => {
      const original = {
        ids: env.ADMIN_AGENT_IDS,
        admin: env.ADMIN_KEY_AGENT_ID,
        read: env.ADMIN_READ_KEY_AGENT_ID,
      };
      if (scenario.bind_admin) {
        env.ADMIN_AGENT_IDS = scenario.bind_admin;
        env.ADMIN_KEY_AGENT_ID = scenario.bind_admin;
        env.ADMIN_READ_KEY_AGENT_ID = scenario.bind_admin;
      } else {
        env.ADMIN_AGENT_IDS = "";
        env.ADMIN_KEY_AGENT_ID = "";
        env.ADMIN_READ_KEY_AGENT_ID = "";
      }
      try {
        const saved: Record<string, unknown> = {};
        for (const step of scenario.steps) {
          const args = resolve(step.args ?? {}, saved) as Record<string, unknown>;
          const payload = toolPayload(await callTool(KEYS[step.scope], step.tool, args));
          const expectError = Boolean(step.expect?.error);
          if (expectError) {
            expect(payload.isError).toBe(true);
            continue;
          }
          expect(payload.isError).toBeFalsy();
          for (const [key, wanted] of Object.entries(step.expect ?? {})) {
            if (key === "error") continue;
            expect(lookup(payload.data, key)).toEqual(resolve(wanted, saved));
          }
          for (const [key, field] of Object.entries(step.save ?? {})) {
            saved[key] = (payload.data as Record<string, unknown>)[field];
          }
        }
      } finally {
        env.ADMIN_AGENT_IDS = original.ids;
        env.ADMIN_KEY_AGENT_ID = original.admin;
        env.ADMIN_READ_KEY_AGENT_ID = original.read;
      }
    });
  }
});
