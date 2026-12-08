import { afterEach, describe, expect, it, vi } from "vitest";

import { deleteApplication } from "./client";

describe("api client", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("sends the X-RT-Client header on every request", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetchMock);
    await deleteApplication("a1");
    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(new Headers(init.headers).get("X-RT-Client")).toBe("web");
    expect(init.method).toBe("DELETE");
  });
});
