import { env } from "cloudflare:workers";
import { parse } from "yaml";
import { beforeEach, describe, expect, it } from "vitest";
import { ADMIN, ADMIN_READ, CONNECTOR, callTool, listTools, resetDb, toolPayload } from "./helpers";

type Fixture = {
  name: string;
  section?: string;
  purpose: string;
  keywords?: string[];
  example_requests?: string[];
  does_not_handle?: string[];
};

const routing = parse((env as Env & { TEST_EVAL: string }).TEST_EVAL) as { fixtures: Fixture[] };

function fixture(name: string): Fixture {
  const found = routing.fixtures.find((item) => item.name === name);
  if (!found) throw new Error(`missing fixture ${name}`);
  return found;
}

async function registerFixture(item: Fixture, agentId: string, approve = true) {
  const created = toolPayload(
    await callTool(CONNECTOR, "register_agent", {
      agent_id: agentId,
      name: item.name,
      purpose: item.purpose,
      owner: "Carlos Gomez",
      section: item.section ?? "GM",
      keywords: item.keywords,
      example_requests: item.example_requests,
      does_not_handle: item.does_not_handle,
      connectors: ["buffer"],
      accounts: ["Carlos Buffer"],
    }),
  );
  expect(created.isError).toBeFalsy();
  if (approve) {
    const approved = toolPayload(await callTool(ADMIN, "approve_agent", { agent_id: agentId }));
    expect(approved.isError).toBeFalsy();
  }
}

describe("check_new_agent", () => {
  beforeEach(async () => {
    await resetDb();
  });

  it("is admin-only and hidden from the agent role", async () => {
    expect(await listTools(CONNECTOR)).not.toContain("check_new_agent");
    expect(await listTools(ADMIN_READ)).toContain("check_new_agent");
    const denied = await callTool(CONNECTOR, "check_new_agent", {
      name: "GM · LinkedIn",
      description: "Curates LinkedIn posts.",
    });
    const payload = toolPayload(denied);
    expect(payload.isError || denied.status >= 400 || Boolean((denied.body as { error?: unknown }).error)).toBe(true);
    const blob = JSON.stringify(denied.body);
    expect(blob).not.toContain("buffer");
    expect(blob).not.toContain("Carlos Buffer");
  });

  it("recommends merge or extend for a duplicate eval fixture and writes nothing", async () => {
    const linkedin = fixture("GM · LinkedIn");
    await registerFixture(linkedin, "linkedin");
    const before = toolPayload(await callTool(ADMIN, "list_agents", {}));
    const result = toolPayload(
      await callTool(ADMIN_READ, "check_new_agent", {
        name: linkedin.name,
        description: linkedin.purpose,
        handles: linkedin.example_requests,
        does_not_handle: linkedin.does_not_handle,
      }),
    );
    expect(result.isError).toBeFalsy();
    const data = result.data as {
      recommendation: string;
      target_agent_id: string;
      matches: { agent_id: string; overlap_score: number; connectors?: unknown }[];
      thresholds: { extend_overlap: number };
    };
    expect(data.matches[0].agent_id).toBe("linkedin");
    expect(data.matches[0].overlap_score).toBeGreaterThanOrEqual(data.thresholds.extend_overlap);
    expect(["merge", "extend"]).toContain(data.recommendation);
    expect(data.target_agent_id).toBe("linkedin");
    expect(data.matches[0].connectors).toBeUndefined();
    const after = toolPayload(await callTool(ADMIN, "list_agents", {}));
    expect((after.data as { summary: { total: number } }).summary.total).toBe(
      (before.data as { summary: { total: number } }).summary.total,
    );
  });

  it("recommends create for an unrelated eval-style proposal", async () => {
    await registerFixture(fixture("GM · LinkedIn"), "linkedin");
    await registerFixture(fixture("GM · Disk Health"), "disk");
    const result = toolPayload(
      await callTool(ADMIN, "check_new_agent", {
        name: "Dinner Reservations",
        description: "Books restaurant tables for Friday dinners and confirms the reservation.",
        handles: ["Book a dinner reservation for Friday"],
      }),
    );
    expect(result.isError).toBeFalsy();
    expect((result.data as { recommendation: string }).recommendation).toBe("create");
  });

  it("includes pending fixtures and honors configurable thresholds", async () => {
    const disk = fixture("GM · Disk Health");
    await registerFixture(disk, "disk-pending", false);
    const pending = toolPayload(
      await callTool(ADMIN, "check_new_agent", {
        name: disk.name,
        description: disk.purpose,
      }),
    );
    expect(pending.isError).toBeFalsy();
    const pendingData = pending.data as {
      recommendation: string;
      matches: { agent_id: string; status: string }[];
    };
    expect(pendingData.matches[0].agent_id).toBe("disk-pending");
    expect(pendingData.matches[0].status).toBe("pending");
    expect(["merge", "extend"]).toContain(pendingData.recommendation);

    const linkedin = fixture("GM · LinkedIn");
    await registerFixture(linkedin, "linkedin");
    const loose = toolPayload(
      await callTool(ADMIN, "check_new_agent", {
        name: linkedin.name,
        description: linkedin.purpose,
        merge_threshold: 0.01,
        extend_threshold: 0.01,
      }),
    );
    expect((loose.data as { recommendation: string; thresholds: { merge_overlap: number } }).recommendation).toBe("merge");
    expect((loose.data as { thresholds: { merge_overlap: number } }).thresholds.merge_overlap).toBe(0.01);
  });
});
