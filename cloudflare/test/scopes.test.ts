import { beforeEach, describe, expect, it } from "vitest";
import { ADMIN_MANAGE_TOOLS, ADMIN_READ_TOOLS, AGENT_TOOLS } from "../src/auth";
import { resolveStaticKey } from "../src/auth";
import { ADMIN, ADMIN_READ, CONNECTOR, callTool, listTools, resetDb, toolPayload } from "./helpers";

describe("scope enforcement", () => {
  beforeEach(async () => {
    await resetDb();
  });

  it("agent scope lists only agent tools", async () => {
    expect(await listTools(CONNECTOR)).toEqual([...AGENT_TOOLS].sort());
  });

  it("admin read key lists only read tools", async () => {
    expect(await listTools(ADMIN_READ)).toEqual([...ADMIN_READ_TOOLS].sort());
  });

  it("admin manage key lists agent, read, and manage tools", async () => {
    expect(await listTools(ADMIN)).toEqual([...AGENT_TOOLS, ...ADMIN_READ_TOOLS, ...ADMIN_MANAGE_TOOLS].sort());
  });

  it("admin read cannot approve or call agent write tools", async () => {
    const approve = toolPayload(await callTool(ADMIN_READ, "approve_agent", { agent_id: "hotel-one" }));
    expect(approve.isError).toBe(true);
    const listed = await listTools(ADMIN_READ);
    expect(listed).not.toContain("register_agent");
    expect(listed).not.toContain("approve_pending_change");
    const inventory = toolPayload(await callTool(ADMIN_READ, "list_agents", {}));
    expect(inventory.isError).toBeFalsy();
  });

  it("maps static keys and honors ALLOW_STATIC_KEYS and STATIC_ADMIN_SCOPE", async () => {
    const env = {
      ALLOW_STATIC_KEYS: "true",
      STATIC_ADMIN_SCOPE: "manage",
      CONNECTOR_KEY: CONNECTOR,
      ADMIN_KEY: ADMIN,
      ADMIN_READ_KEY: ADMIN_READ,
    };
    expect((await resolveStaticKey(CONNECTOR, env))?.scope).toBe("agent");
    expect((await resolveStaticKey(ADMIN, env))?.scope).toBe("admin:manage");
    expect((await resolveStaticKey(ADMIN_READ, env))?.scope).toBe("admin:read");
    expect((await resolveStaticKey(ADMIN, { ...env, STATIC_ADMIN_SCOPE: "read" }))?.scope).toBe("admin:read");
    expect(await resolveStaticKey(ADMIN, { ...env, ALLOW_STATIC_KEYS: "false" })).toBeNull();
    expect(await resolveStaticKey(CONNECTOR, { ...env, ALLOW_STATIC_KEYS: "false" })).toBeNull();
  });
});
