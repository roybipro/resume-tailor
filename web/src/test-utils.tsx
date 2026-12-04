import { render } from "@testing-library/react";
import type { ReactElement } from "react";
import { MemoryRouter, type InitialEntry } from "react-router-dom";
import { vi } from "vitest";
import { configureAxe } from "vitest-axe";

import App from "./App";

export interface MockRoute {
  method?: string;
  path: string | RegExp;
  status?: number;
  body?: unknown;
  /** Delay in ms before responding. */
  delay?: number;
  blob?: Blob;
}

export interface FetchCall {
  method: string;
  url: string;
  body: BodyInit | null | undefined;
}

/** Stub global `fetch`. Paths are matched against the URL without the `/api` prefix. */
export function mockFetch(routes: MockRoute[]) {
  const calls: FetchCall[] = [];
  const fn = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input).replace(/^\/api/, "");
    const method = (init?.method ?? "GET").toUpperCase();
    calls.push({ method, url, body: init?.body });
    const route = routes.find(
      (r) =>
        (r.method ?? "GET").toUpperCase() === method &&
        (typeof r.path === "string" ? url === r.path || url.startsWith(`${r.path}?`) : r.path.test(url)),
    );
    if (!route) {
      return new Response(JSON.stringify({ detail: `unmocked ${method} ${url}` }), { status: 404 });
    }
    if (route.delay) await new Promise((r) => setTimeout(r, route.delay));
    const status = route.status ?? 200;
    if (route.blob) {
      // jsdom's Blob is not the runtime's Blob, and some Node versions reject it in
      // `new Response(...)`; return a minimal Response-like object instead.
      const blob = route.blob;
      return {
        ok: status >= 200 && status < 300,
        status,
        headers: new Headers({ "content-type": blob.type }),
        blob: () => Promise.resolve(blob),
        json: () => Promise.reject(new Error("not JSON")),
        text: () => Promise.resolve(""),
      } as unknown as Response;
    }
    return new Response(JSON.stringify(route.body ?? null), {
      status,
      headers: { "Content-Type": "application/json" },
    });
  });
  vi.stubGlobal("fetch", fn);
  return { calls, fn };
}

export function renderApp(entry: InitialEntry = "/", ui?: ReactElement) {
  return render(<MemoryRouter initialEntries={[entry]}>{ui ?? <App />}</MemoryRouter>);
}

export const emptyProfile = {
  schema_version: 1,
  basics: { name: "Ada Lovelace", email: "ada@example.com", phone: null, location: null, links: [] },
  summary: "Engineer.",
  experience: [
    {
      id: "exp1",
      company: "Acme",
      title: "Engineer",
      location: null,
      start: "2020",
      end: "2022",
      needs_review: false,
      bullets: [
        { id: "b1", text: "Built the first thing", skills: ["Python"], metrics: [], confidence: 1, needs_review: false },
        { id: "b2", text: "Shipped the second thing", skills: [], metrics: [], confidence: 0.55, needs_review: true },
      ],
    },
  ],
  projects: [],
  skills: [{ id: "s1", category: "Languages", items: ["Python"], needs_review: false }],
  education: [],
  publications: [],
};

/** axe with colour-contrast off: jsdom has no layout/canvas, so it cannot compute contrast. */
export const axe = configureAxe({ rules: { "color-contrast": { enabled: false } } });
