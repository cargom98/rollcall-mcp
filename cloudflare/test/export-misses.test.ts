import { SELF } from "cloudflare:test";
import { beforeEach, describe, expect, it } from "vitest";
import { ADMIN, ADMIN_READ, CONNECTOR, callTool, resetDb, toolPayload } from "./helpers";

async function register(id: string, name: string) {
  const created = toolPayload(
    await callTool(CONNECTOR, "register_agent", {
      agent_id: id,
      name,
      purpose: `${name} handles its own work for the fleet.`,
      owner: "Carlos Gomez",
      section: "GM",
    }),
  );
  expect(created.isError).toBeFalsy();
  const token = (created.data as { bot_token: string }).bot_token;
  toolPayload(await callTool(ADMIN, "approve_agent", { agent_id: id }));
  return token;
}

describe("routing miss export", () => {
  beforeEach(async () => {
    await resetDb();
  });

  it("returns confirmed misses to admin credentials and hides them from agents", async () => {
    const facebook = await register("facebook", "GM · Facebook");
    const linkedin = await register("linkedin", "GM · LinkedIn");
    expect(
      toolPayload(
        await callTool(CONNECTOR, "route_feedback", {
          agent_id: "facebook",
          request: "Draft a LinkedIn post about hiring",
          outcome: "not_mine",
          bot_token: facebook,
        }),
      ).isError,
    ).toBeFalsy();
    expect(
      toolPayload(
        await callTool(CONNECTOR, "route_feedback", {
          agent_id: "linkedin",
          request: "Draft a LinkedIn post about hiring",
          outcome: "mine",
          bot_token: linkedin,
        }),
      ).isError,
    ).toBeFalsy();

    const denied = await SELF.fetch("https://rollcall.test/export/routing-misses", {
      headers: { Authorization: `Bearer ${CONNECTOR}` },
    });
    expect(denied.status).toBe(403);

    const missing = await SELF.fetch("https://rollcall.test/export/routing-misses");
    expect(missing.status).toBe(401);

    const exported = await SELF.fetch("https://rollcall.test/export/routing-misses", {
      headers: { Authorization: `Bearer ${ADMIN_READ}` },
    });
    expect(exported.status).toBe(200);
    const body = (await exported.json()) as {
      confirmed: { request: string; expected: string }[];
    };
    expect(body.confirmed).toEqual([
      expect.objectContaining({
        request: "Draft a LinkedIn post about hiring",
        expected: "GM · LinkedIn",
      }),
    ]);
    const misses = toolPayload(await callTool(ADMIN_READ, "routing_misses", { days: 30 }));
    expect((misses.data as { confirmed: { expected: string }[] }).confirmed[0].expected).toBe("GM · LinkedIn");
  });
});
