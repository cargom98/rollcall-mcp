import { env } from "cloudflare:workers";
import { beforeEach, describe, expect, it } from "vitest";
import { ADMIN, CONNECTOR, callTool, resetDb, toolPayload } from "./helpers";

const SAMPLE = {
  agent_id: "hotel-one",
  name: "Hotel Finder",
  purpose: "Find and compare hotel rooms for trips.",
  owner: "Carlos Gomez",
  section: "Family",
  connectors: ["marriott"],
  accounts: ["Personal Marriott"],
};

describe("approval lock", () => {
  beforeEach(async () => {
    await resetDb();
  });

  it("lets an agent update a pending record directly", async () => {
    const created = toolPayload(await callTool(CONNECTOR, "register_agent", SAMPLE));
    const botToken = (created.data as { bot_token: string }).bot_token;
    const updated = toolPayload(await callTool(CONNECTOR, "update_agent", { agent_id: "hotel-one", bot_token: botToken, name: "Hotel Desk" }));
    expect(updated.isError).toBeFalsy();
    expect((updated.data as { name: string; status: string }).name).toBe("Hotel Desk");
    expect((updated.data as { status: string }).status).toBe("pending");
  });

  it("queues agent changes to an active record and keeps the old profile until approval", async () => {
    const created = toolPayload(await callTool(CONNECTOR, "register_agent", SAMPLE));
    const botToken = (created.data as { bot_token: string }).bot_token;
    toolPayload(await callTool(ADMIN, "approve_agent", { agent_id: "hotel-one" }));

    const queued = toolPayload(
      await callTool(CONNECTOR, "update_agent", { agent_id: "hotel-one", bot_token: botToken, purpose: "Book hotel rooms for family trips." }),
    );
    expect(queued.isError).toBeFalsy();
    const body = queued.data as { queued: boolean; change_id: number; changes: { purpose: { old: string; new: string } } };
    expect(body.queued).toBe(true);
    expect(body.changes.purpose.old).toBe(SAMPLE.purpose);
    expect(body.changes.purpose.new).toBe("Book hotel rooms for family trips.");

    const still = toolPayload(await callTool(CONNECTOR, "get_my_record", { agent_id: "hotel-one", bot_token: botToken }));
    expect((still.data as { purpose: string }).purpose).toBe(SAMPLE.purpose);

    const beat = toolPayload(await callTool(CONNECTOR, "heartbeat", { agent_id: "hotel-one", bot_token: botToken }));
    expect(beat.isError).toBeFalsy();

    const pending = toolPayload(await callTool(ADMIN, "list_pending_changes", {}));
    expect((pending.data as { changes: { id: number }[] }).changes[0].id).toBe(body.change_id);

    const approved = toolPayload(await callTool(ADMIN, "approve_pending_change", { change_id: body.change_id }));
    expect(approved.isError).toBeFalsy();
    const after = toolPayload(await callTool(CONNECTOR, "get_my_record", { agent_id: "hotel-one", bot_token: botToken }));
    expect((after.data as { purpose: string }).purpose).toBe("Book hotel rooms for family trips.");

    const audits = await env.DB.prepare(
      "SELECT action, changes FROM audit_log WHERE agent_id = 'hotel-one' AND action IN ('queue_change', 'approve_change') ORDER BY id",
    ).all<{ action: string; changes: string }>();
    const rows = audits.results ?? [];
    expect(rows.map((row) => row.action)).toEqual(["queue_change", "approve_change"]);
    const queuedAudit = JSON.parse(rows[0].changes) as { changes: { purpose: { old: string; new: string } } };
    expect(queuedAudit.changes.purpose.old).toBe(SAMPLE.purpose);
    const applied = JSON.parse(rows[1].changes) as { purpose: { old: string; new: string } };
    expect(applied.purpose.new).toBe("Book hotel rooms for family trips.");
  });

  it("rejecting a queued change leaves the active record unchanged", async () => {
    const created = toolPayload(await callTool(CONNECTOR, "register_agent", SAMPLE));
    const botToken = (created.data as { bot_token: string }).bot_token;
    toolPayload(await callTool(ADMIN, "approve_agent", { agent_id: "hotel-one" }));
    const queued = toolPayload(await callTool(CONNECTOR, "update_agent", { agent_id: "hotel-one", bot_token: botToken, name: "Changed" }));
    const changeId = (queued.data as { change_id: number }).change_id;
    const rejected = toolPayload(await callTool(ADMIN, "reject_pending_change", { change_id: changeId }));
    expect((rejected.data as { status: string }).status).toBe("rejected");
    const record = toolPayload(await callTool(CONNECTOR, "get_my_record", { agent_id: "hotel-one", bot_token: botToken }));
    expect((record.data as { name: string }).name).toBe("Hotel Finder");
  });
});
