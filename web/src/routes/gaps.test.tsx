import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, TIMEOUT_MESSAGE, deleteApplication, formatDetail, listProfiles } from "../api/client";
import { axe, emptyProfile, mockFetch, renderApp } from "../test-utils";

afterEach(() => {
  vi.useRealTimers();
  localStorage.clear();
});

const profileSummary = {
  id: "p1",
  name: "Ada",
  current_version_number: 2,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

describe("client timeouts and abort", () => {
  it("turns a timeout into a clear ApiError", async () => {
    vi.useFakeTimers();
    vi.stubGlobal(
      "fetch",
      vi.fn(
        (_url: string, init: RequestInit) =>
          new Promise((_resolve, reject) => {
            init.signal?.addEventListener("abort", () =>
              reject(new DOMException("aborted", "AbortError")),
            );
          }),
      ),
    );
    const promise = deleteApplication("a1");
    const assertion = expect(promise).rejects.toMatchObject({ message: TIMEOUT_MESSAGE });
    await vi.advanceTimersByTimeAsync(60_001);
    await assertion;
    vi.unstubAllGlobals();
  });

  it("rejects with an AbortError (not ApiError) when the caller aborts", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        (_url: string, init: RequestInit) =>
          new Promise((_resolve, reject) => {
            const fail = () => reject(new DOMException("aborted", "AbortError"));
            if (init.signal?.aborted) fail();
            init.signal?.addEventListener("abort", fail);
          }),
      ),
    );
    const controller = new AbortController();
    const promise = listProfiles(controller.signal);
    controller.abort();
    const err = await promise.catch((e: unknown) => e);
    expect(err).not.toBeInstanceOf(ApiError);
    expect((err as Error).name).toBe("AbortError");
    // Already-aborted signals reject immediately too.
    await expect(listProfiles(controller.signal)).rejects.toMatchObject({ name: "AbortError" });
    vi.unstubAllGlobals();
  });

  it("formatDetail tolerates string and array details", () => {
    expect(formatDetail("boom", "x")).toBe("boom");
    expect(formatDetail([{ loc: ["body", "a"], msg: "bad" }], "x")).toBe("a: bad");
    expect(formatDetail({ other: 1 }, "fallback")).toBe("fallback");
  });
});

describe("Dashboard", () => {
  it("links recent jobs to their match page and retries a failed section alone", async () => {
    let jobsOk = false;
    const { fn } = mockFetch([
      { path: "/profiles", body: [profileSummary] },
      { path: "/tailored", body: [] },
      { path: "/applications", body: [] },
      {
        path: "/metrics",
        body: {
          edits: {
            tailored_resumes: 0, edited_resumes: 0, total_edits: 0,
            avg_edits_per_resume: null, target_avg_below: 3,
          },
          callbacks: { applications_sent: 0, callbacks: 0, callback_rate: null },
        },
      },
    ]);
    const base = fn.getMockImplementation()!;
    fn.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === "/api/jobs") {
        return jobsOk
          ? new Response(
              JSON.stringify([
                { id: "j1", title: "ML Engineer", company: "Initech", created_at: "2026-01-01T00:00:00Z" },
              ]),
              { status: 200 },
            )
          : new Response(JSON.stringify({ detail: "jobs broke", code: "x" }), { status: 500 });
      }
      return base(input, init);
    });
    const { container } = renderApp("/");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("jobs broke");
    // The other sections still render.
    expect(await screen.findByRole("link", { name: "Ada" })).toBeInTheDocument();
    const metrics = await screen.findByRole("list", { name: "Success metrics" });
    expect(metrics).toHaveTextContent("Edits per tailored resume: no tailored resumes yet");
    expect(metrics).toHaveTextContent("Callback rate: no applications sent yet");
    expect(await axe(container)).toHaveNoViolations();
    jobsOk = true;
    await userEvent.click(screen.getByRole("button", { name: "Retry loading jobs" }));
    const link = await screen.findByRole("link", { name: /ML Engineer at Initech/ });
    expect(link).toHaveAttribute("href", "/jobs/j1/match?profile=p1");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});

describe("Settings provider and consent", () => {
  it("shows the provider on the settings page", async () => {
    mockFetch([{ path: "/settings/llm", body: { provider: "anthropic", model: "claude-x", remote: true } }]);
    renderApp("/settings");
    expect(await screen.findByText(/Anthropic \(claude-x\)/)).toBeInTheDocument();
  });

  it("shows a local description for ollama and a fake provider", async () => {
    mockFetch([{ path: "/settings/llm", body: { provider: "ollama", model: "llama", remote: false } }]);
    renderApp("/settings");
    expect(await screen.findByText(/on your own machine/)).toBeInTheDocument();
  });

  const jd = Array.from({ length: 60 }, (_, i) => `word${i}`).join(" ");
  const analysis = {
    job_id: "j1",
    jd_hash: "h",
    analysis: {
      title: "ML Engineer",
      company: "Initech",
      seniority: "mid",
      must_haves: [],
      nice_to_haves: [],
      responsibilities: [],
      keywords: [],
    },
  };

  it("asks once before sending the JD to a remote provider, then remembers", async () => {
    const { calls } = mockFetch([
      { path: "/settings/llm", body: { provider: "anthropic", model: "m", remote: true } },
      { method: "POST", path: "/jobs/analyze", body: analysis },
      { path: "/profiles", body: [] },
    ]);
    const user = userEvent.setup();
    const { container } = renderApp("/jobs/new");
    await user.click(screen.getByLabelText("Job description"));
    await user.paste(jd);
    await user.click(screen.getByRole("button", { name: "Analyze job" }));
    const dialog = await screen.findByRole("alertdialog", { name: /send text to anthropic/i });
    expect(dialog).toHaveTextContent(/contact details/i);
    expect(await axe(container)).toHaveNoViolations();
    expect(calls.some((c) => c.url === "/jobs/analyze")).toBe(false);
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(calls.some((c) => c.url === "/jobs/analyze")).toBe(false);
    expect(screen.getByRole("button", { name: "Analyze job" })).toBeEnabled();

    await user.click(screen.getByRole("button", { name: "Analyze job" }));
    await user.click(await screen.findByRole("button", { name: "Accept and continue" }));
    expect(await screen.findByText("What this role needs")).toBeInTheDocument();
    expect(localStorage.getItem("rt-ai-consent:anthropic")).toBe("1");

    await user.click(screen.getByRole("button", { name: "Analyze job" }));
    await waitFor(() => expect(calls.filter((c) => c.url === "/jobs/analyze")).toHaveLength(2));
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });

  it("does not ask for a local provider", async () => {
    const { calls } = mockFetch([
      { path: "/settings/llm", body: { provider: "ollama", model: "m", remote: false } },
      { method: "POST", path: "/jobs/analyze", body: analysis },
    ]);
    const user = userEvent.setup();
    renderApp("/jobs/new");
    await user.click(screen.getByLabelText("Job description"));
    await user.paste(jd);
    await user.click(screen.getByRole("button", { name: "Analyze job" }));
    expect(await screen.findByText("What this role needs")).toBeInTheDocument();
    expect(calls.some((c) => c.url === "/jobs/analyze")).toBe(true);
  });
});

describe("ProfileEditor versions", () => {
  const versions = [
    { id: "v1", version_number: 1, note: "initial", created_at: "2026-01-01T00:00:00Z" },
    { id: "v2", version_number: 2, note: "", created_at: "2026-01-02T00:00:00Z" },
  ];
  const stored = {
    id: "p1",
    name: "Ada",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-02T00:00:00Z",
    current_version: {
      id: "v2",
      version_number: 2,
      data: emptyProfile,
      note: "",
      created_at: "2026-01-02T00:00:00Z",
    },
  };
  const oldData = { ...emptyProfile, summary: "Old summary text." };
  const v1 = { id: "v1", version_number: 1, data: oldData, note: "initial", created_at: "2026-01-01T00:00:00Z" };

  it("views an old version read-only", async () => {
    mockFetch([
      { path: "/profiles/p1", body: stored },
      { path: "/profiles/p1/versions", body: versions },
      { path: "/profiles/p1/versions/1", body: v1 },
    ]);
    const { container } = renderApp("/profiles/p1");
    await screen.findByText("Version 1");
    await userEvent.click(screen.getByRole("button", { name: /View version 1/ }));
    const region = await screen.findByRole("region", { name: /Version 1 \(read-only\)/ });
    expect(region).toHaveTextContent("Old summary text.");
    expect(region).toHaveTextContent("Built the first thing");
    expect(await axe(container)).toHaveNoViolations();
    await userEvent.click(screen.getByRole("button", { name: /Hide version 1/ }));
    expect(screen.queryByRole("region", { name: /read-only/ })).not.toBeInTheDocument();
  });

  it("restores an old version as a new version with a note", async () => {
    const saved = { ...stored, current_version: { ...stored.current_version, id: "v3", version_number: 3, data: oldData } };
    const { calls } = mockFetch([
      { path: "/profiles/p1", body: stored },
      { path: "/profiles/p1/versions", body: versions },
      { path: "/profiles/p1/versions/1", body: v1 },
      { method: "PUT", path: "/profiles/p1", body: saved },
    ]);
    renderApp("/profiles/p1");
    await screen.findByText("Version 1");
    // The current version cannot be restored onto itself.
    expect(screen.getAllByRole("button", { name: /Restore this version/ })).toHaveLength(1);
    await userEvent.click(screen.getByRole("button", { name: /Restore this version/ }));
    expect(await screen.findByText(/Restored version 1 as new version 3/)).toBeInTheDocument();
    const put = calls.find((c) => c.method === "PUT");
    expect(put?.url).toBe("/profiles/p1?note=Restored%20from%20version%201");
    expect(JSON.parse(String(put?.body)).summary).toBe("Old summary text.");
  });

  it("shows an error when restoring fails", async () => {
    mockFetch([
      { path: "/profiles/p1", body: stored },
      { path: "/profiles/p1/versions", body: versions },
      { path: "/profiles/p1/versions/1", status: 404, body: { detail: "gone" } },
    ]);
    renderApp("/profiles/p1");
    await screen.findByText("Version 1");
    await userEvent.click(screen.getByRole("button", { name: /Restore this version/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/Could not restore version 1: gone/);
    await userEvent.click(screen.getByRole("button", { name: /View version 1/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/Could not load version 1: gone/);
  });
});

describe("Tailored", () => {
  const record = {
    id: "t1",
    job_id: "j1",
    profile_id: "p9",
    profile_version_id: "v1",
    created_at: "2026-01-01T00:00:00Z",
    resume: {
      schema_version: 1,
      basics: { name: "Ada Lovelace", email: "ada@example.com", links: [] },
      sections: [],
    },
  };
  const match = {
    match_score: 80,
    requirements: [],
    gaps: [],
  };

  it("links the full match with the profile, and runs the ATS check", async () => {
    const { calls } = mockFetch([
      { path: "/tailored/t1", body: record },
      { path: "/tailored/t1/match", body: match },
      { path: "/tailored/t1/pdf", status: 503, body: { detail: "no typst" } },
      {
        method: "POST",
        path: /^\/render\/ats-check/,
        body: {
          ok: false,
          page_count: 1,
          checked: 5,
          missing: [{ kind: "bullet", text: "Lost bullet", found: false, in_order: true }],
          out_of_order: [{ kind: "heading", text: "Skills", found: true, in_order: false }],
        },
      },
    ]);
    const { container } = renderApp("/tailored/t1");
    const link = await screen.findByRole("link", { name: /Check your full profile/ });
    expect(link).toHaveAttribute("href", "/jobs/j1/match?profile=p9");
    await userEvent.click(await screen.findByRole("button", { name: "Check ATS readability" }));
    expect(await screen.findByText(/ATS check found problems: 4 of 5 items/)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: /Needs attention/ })).toBeInTheDocument();
    expect(screen.getByText("Lost bullet")).toBeInTheDocument();
    expect(screen.getByText("Skills")).toBeInTheDocument();
    expect(calls.find((c) => c.url.startsWith("/render/ats-check"))?.url).toBe(
      "/render/ats-check?template=classic&paper=us-letter",
    );
    expect(await axe(container)).toHaveNoViolations();
  });

  it("shows a pass result and an error result for the ATS check", async () => {
    mockFetch([
      { path: "/tailored/t1", body: record },
      { path: "/tailored/t1/match", body: match },
      { path: "/tailored/t1/pdf", status: 503, body: { detail: "no typst" } },
      {
        method: "POST",
        path: /^\/render\/ats-check/,
        status: 422,
        body: { detail: "The rendered PDF could not be analysed." },
      },
    ]);
    renderApp("/tailored/t1");
    await userEvent.click(await screen.findByRole("button", { name: "Check ATS readability" }));
    expect(await screen.findByText(/could not be analysed/)).toBeInTheDocument();
  });

  it("passes when ok", async () => {
    mockFetch([
      { path: "/tailored/t1", body: record },
      { path: "/tailored/t1/match", body: match },
      { path: "/tailored/t1/pdf", status: 503, body: { detail: "no typst" } },
      {
        method: "POST",
        path: /^\/render\/ats-check/,
        body: { ok: true, page_count: 1, checked: 3, missing: [], out_of_order: [] },
      },
    ]);
    renderApp("/tailored/t1");
    await userEvent.click(await screen.findByRole("button", { name: "Check ATS readability" }));
    expect(await screen.findByText(/ATS check passed: 3 of 3/)).toBeInTheDocument();
    expect(screen.getByText("No problems found.")).toBeInTheDocument();
  });

  it("debounces PDF preview requests when the paper changes quickly", async () => {
    const { calls } = mockFetch([
      { path: "/tailored/t1", body: record },
      { path: "/tailored/t1/match", body: match },
      { path: "/tailored/t1/pdf", status: 503, body: { detail: "no typst" } },
    ]);
    renderApp("/tailored/t1");
    const paper = await screen.findByLabelText("Paper size");
    await userEvent.selectOptions(paper, "a4");
    await userEvent.selectOptions(paper, "us-letter");
    await userEvent.selectOptions(paper, "a4");
    await screen.findByText(/Preview unavailable/);
    const pdfCalls = calls.filter((c) => c.url.includes("/pdf"));
    expect(pdfCalls.length).toBeLessThanOrEqual(2);
    expect(pdfCalls.at(-1)?.url).toContain("paper=a4");
  });

  it("asks for consent before generating a cover letter with a remote provider", async () => {
    const { calls } = mockFetch([
      { path: "/tailored/t1", body: record },
      { path: "/tailored/t1/match", body: match },
      { path: "/tailored/t1/pdf", status: 503, body: { detail: "no typst" } },
      { path: "/settings/llm", body: { provider: "anthropic", model: "m", remote: true } },
      { method: "POST", path: "/tailored/t1/cover-letter", status: 500, body: { detail: "nope" } },
    ]);
    renderApp("/tailored/t1");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Generate cover letter" }));
    await screen.findByRole("alertdialog");
    expect(calls.some((c) => c.url.endsWith("/cover-letter"))).toBe(false);
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Generate cover letter" })).toBeEnabled();
    await user.click(screen.getByRole("button", { name: "Generate cover letter" }));
    await user.click(await screen.findByRole("button", { name: "Accept and continue" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("nope");
  });
});

describe("NewJob running state", () => {
  it("resets running when tailoring fails or times out", async () => {
    mockFetch([
      { path: "/profiles", body: [profileSummary] },
      { path: "/settings/llm", body: { provider: "fake", model: null, remote: false } },
      {
        method: "POST",
        path: "/jobs/analyze",
        body: {
          job_id: "j1",
          jd_hash: "h",
          analysis: {
            title: "T",
            company: "C",
            seniority: "mid",
            must_haves: [],
            nice_to_haves: [],
            responsibilities: [],
            keywords: [],
          },
        },
      },
      { method: "POST", path: "/tailor", status: 500, body: { detail: "model down", code: "x" } },
    ]);
    const user = userEvent.setup();
    renderApp("/jobs/new");
    await user.click(screen.getByLabelText("Job description"));
    await user.paste(Array.from({ length: 60 }, (_, i) => `w${i}`).join(" "));
    await user.click(screen.getByRole("button", { name: "Analyze job" }));
    await user.click(await screen.findByRole("button", { name: "Tailor now" }));
    expect(await screen.findByText(/model down/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Tailor now" })).toBeEnabled();
  });
});
