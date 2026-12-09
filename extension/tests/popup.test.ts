import { beforeEach, describe, expect, it, vi } from "vitest";

import { initPopup, buildPayload } from "../src/popup-core";
import { DEFAULTS, normalizeBackendUrl, normalizeBaseUrl } from "../src/settings";

const popupHtml = `
<div id="status" role="status"></div><div id="error" role="alert" hidden></div>
<section id="result" hidden><p id="source"></p><p id="count"></p><pre id="preview"></pre></section>
<button id="send" disabled>Send</button>`;

const longText = Array.from({ length: 80 }, (_, i) => `word${i}`).join(" ");

interface Mocks {
  executeScript: ReturnType<typeof vi.fn>;
  tabsCreate: ReturnType<typeof vi.fn>;
}

function setup(page: unknown, executeError = false): Mocks {
  const executeScript = executeError
    ? vi.fn().mockRejectedValue(new Error("Cannot access"))
    : vi.fn().mockResolvedValue([{ result: page }]);
  const tabsCreate = vi.fn().mockResolvedValue({});
  vi.stubGlobal("chrome", {
    tabs: { query: vi.fn().mockResolvedValue([{ id: 7 }]), create: tabsCreate },
    scripting: { executeScript },
    storage: { sync: { get: vi.fn().mockResolvedValue({}), set: vi.fn() } },
  });
  return { executeScript, tabsCreate };
}

const load = () => Promise.resolve(DEFAULTS);
const flush = () => new Promise((r) => setTimeout(r, 0));

describe("popup flow", () => {
  beforeEach(() => {
    document.body.innerHTML = popupHtml;
    vi.unstubAllGlobals();
  });

  it("captures, previews, posts the draft and opens the app", async () => {
    const m = setup({ text: longText, title: "Backend Engineer", url: "https://jobs.example.com/1", fromSelection: false });
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ draft_id: "d 1" }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const close = vi.fn();
    await initPopup(document, load, close);

    expect(m.executeScript).toHaveBeenCalledWith(expect.objectContaining({ target: { tabId: 7 } }));
    expect(document.getElementById("count")?.textContent).toBe("80 words");
    expect(document.getElementById("preview")?.textContent).toContain("word0");
    const send = document.getElementById("send") as HTMLButtonElement;
    expect(send.disabled).toBe(false);

    send.click();
    await flush();
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("http://localhost:8010/jobs/drafts");
    expect(init.method).toBe("POST");
    expect(new Headers(init.headers).get("X-RT-Client")).toBe("extension");
    expect(JSON.parse(init.body as string)).toEqual({
      jd_text: longText,
      title: "Backend Engineer",
      url: "https://jobs.example.com/1",
    });
    expect(m.tabsCreate).toHaveBeenCalledWith({ url: "http://localhost:5174/jobs/new?draft=d%201" });
    expect(close).toHaveBeenCalled();
  });

  it("refuses text under 50 words and never posts", async () => {
    setup({ text: "too few words here", title: "", url: "", fromSelection: true });
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    await initPopup(document, load, vi.fn());
    expect(document.getElementById("error")?.textContent).toMatch(/Only 4 words.*at least 50/);
    expect((document.getElementById("send") as HTMLButtonElement).disabled).toBe(true);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("explains when the backend is unreachable and lets the user retry", async () => {
    const m = setup({ text: longText, title: "T", url: "", fromSelection: false });
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    await initPopup(document, load, vi.fn());
    const send = document.getElementById("send") as HTMLButtonElement;
    send.click();
    await flush();
    const err = document.getElementById("error") as HTMLElement;
    expect(err.hidden).toBe(false);
    expect(err.textContent).toContain("Cannot reach the Resume Tailor backend at http://localhost:8010");
    expect(m.tabsCreate).not.toHaveBeenCalled();
    expect(send.disabled).toBe(false);
  });

  it("shows the backend's validation message", async () => {
    setup({ text: longText, title: "T", url: "", fromSelection: false });
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: "The job description is too short." }), { status: 422 })),
    );
    await initPopup(document, load, vi.fn());
    (document.getElementById("send") as HTMLButtonElement).click();
    await flush();
    expect(document.getElementById("error")?.textContent).toBe("The job description is too short.");
  });

  it("reports pages that cannot be read", async () => {
    setup(null, true);
    await initPopup(document, load, vi.fn());
    expect(document.getElementById("error")?.textContent).toMatch(/cannot be read/);
  });
});

describe("helpers", () => {
  it("drops non-http URLs and caps the title", () => {
    const p = buildPayload({ text: "x", title: "t".repeat(300), url: "chrome://settings", fromSelection: false });
    expect(p.url).toBeUndefined();
    expect(p.title).toHaveLength(200);
  });

  it("normalizes configured base URLs", () => {
    expect(normalizeBaseUrl("http://localhost:8010/")).toBe("http://localhost:8010");
    expect(normalizeBaseUrl("javascript:alert(1)")).toBeNull();
    expect(normalizeBaseUrl("nope")).toBeNull();
  });
});

describe("payload url hygiene and backend validation", () => {
  it("drops urls with whitespace or control characters", () => {
    for (const url of ["https://x.example/a b", "https://x.example/a\nb", "https://x.example/\u0000"]) {
      expect(buildPayload({ text: "x", title: "t", url, fromSelection: false }).url).toBeUndefined();
    }
    expect(buildPayload({ text: "x", title: "t", url: "https://x.example/ok", fromSelection: false }).url).toBe(
      "https://x.example/ok",
    );
  });

  it("only accepts the local backend on port 8010", () => {
    expect(normalizeBackendUrl("http://localhost:8010/")).toBe("http://localhost:8010");
    expect(normalizeBackendUrl("http://127.0.0.1:8010")).toBe("http://127.0.0.1:8010");
    for (const bad of ["http://localhost:9000", "http://localhost", "https://localhost:8010", "http://evil.example:8010"]) {
      expect(normalizeBackendUrl(bad)).toBeNull();
    }
  });
});
