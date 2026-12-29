import { SELF } from "cloudflare:test";
import { describe, expect, it } from "vitest";

describe("rate limiting", () => {
  it("returns 429 and Retry-After after the unauthenticated limit", async () => {
    let limited: Response | null = null;
    for (let i = 0; i < 25; i++) {
      const response = await SELF.fetch("https://rollcall.test/mcp", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "CF-Connecting-IP": "203.0.113.9",
        },
        body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/list", params: {} }),
      });
      if (response.status === 429) {
        limited = response;
        break;
      }
    }
    expect(limited).not.toBeNull();
    expect(limited?.headers.get("Retry-After")).toBe("60");
  });
});
