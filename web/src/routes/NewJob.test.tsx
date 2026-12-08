import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { mockFetch, renderApp, axe } from "../test-utils";

const jd = Array.from({ length: 60 }, (_, i) => `word${i}`).join(" ");

const analysis = {
  job_id: "j1",
  jd_hash: "h",
  analysis: {
    title: "ML Engineer",
    company: "Initech",
    seniority: "mid",
    must_haves: [{ id: "m1", text: "3+ years of Python", skills: ["Python"] }],
    nice_to_haves: [{ id: "n1", text: "Kubernetes experience", skills: [] }],
    responsibilities: [],
    keywords: ["Python", "PyTorch"],
  },
};

const profiles = [
  {
    id: "p1",
    name: "Ada",
    current_version_number: 3,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  },
];

describe("NewJob", () => {
  it("shows a message for a JD that is too short and does not call the API", async () => {
    const { fn } = mockFetch([]);
    const { container } = renderApp("/jobs/new");
    await userEvent.type(screen.getByLabelText("Job description"), "just a few words");
    expect(screen.getByText(/4 words/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Analyze job" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/too short.*at least 50 words/i);
    expect(fn).not.toHaveBeenCalled();
    const jd = screen.getByLabelText("Job description");
    expect(jd).toHaveFocus();
    expect(jd).toHaveAttribute("aria-invalid", "true");
    expect(jd).toHaveAccessibleDescription(/4 words.*too short/i);
    expect(await axe(container)).toHaveNoViolations();
  });

  it("analyzes the JD and renders chips, then tailors with a progress status and navigates", async () => {
    const { calls } = mockFetch([
      { method: "POST", path: "/jobs/analyze", body: analysis },
      { path: "/profiles", body: profiles },
      {
        method: "POST",
        path: "/tailor",
        delay: 50,
        body: {
          tailored_id: "t1",
          resume: {
            schema_version: 1,
            basics: { name: "Ada", links: [] },
            sections: [],
          },
          report: { status: "ok", dropped: [], reverted: [], rephrased: [], unchanged: ["b1"], summary_source: "none" },
        },
      },
      {
        path: "/tailored/t1/diff",
        body: {
          tailored_id: "t1",
          summary: null,
          sections: [],
          counts: { bullets: 0, unchanged: 0, rephrased: 0, flagged: 0, reverted: 0, accepted: 0, rejected: 0, undecided: 0 },
        },
      },
      {
        path: "/tailored/t1",
        body: {
          id: "t1",
          job_id: "j1",
          profile_version_id: "v1",
          created_at: "2026-01-01T00:00:00Z",
          resume: { schema_version: 1, basics: { name: "Ada", links: [] }, sections: [] },
        },
      },
      { path: "/tailored/t1/pdf", status: 503, body: { detail: "no typst" } },
    ]);
    const { container } = renderApp("/jobs/new");
    await userEvent.type(screen.getByLabelText("Job description"), jd);
    await userEvent.type(screen.getByLabelText("Company (optional)"), "Initech");
    await userEvent.click(screen.getByRole("button", { name: "Analyze job" }));

    expect(await screen.findByRole("heading", { name: "What this role needs" })).toBeInTheDocument();
    expect(screen.getByText("3+ years of Python")).toBeInTheDocument();
    expect(screen.getByText("Kubernetes experience")).toBeInTheDocument();
    expect(screen.getByText("PyTorch")).toBeInTheDocument();
    expect(screen.getByText("mid")).toBeInTheDocument();
    expect(await axe(container)).toHaveNoViolations();

    const analyzeBody = JSON.parse(String(calls.find((c) => c.url === "/jobs/analyze")?.body)) as Record<string, string>;
    expect(analyzeBody).toMatchObject({ company: "Initech" });
    expect(analyzeBody).not.toHaveProperty("title");

    await screen.findByRole("option", { name: /Ada \(version 3\)/ });
    await userEvent.selectOptions(screen.getByLabelText("Maximum pages"), "2");
    await userEvent.click(screen.getByRole("button", { name: "Tailor now" }));
    expect(await screen.findByText(/Tailoring your resume… 0 s elapsed/)).toBeInTheDocument();

    expect(
      await screen.findByRole("heading", { level: 1, name: "Review tailored changes" }),
    ).toBeInTheDocument();
    const tailorBody = JSON.parse(String(calls.find((c) => c.url === "/tailor")?.body)) as unknown;
    expect(tailorBody).toEqual({ profile_id: "p1", job_id: "j1", max_pages: 2 });
    // The button renders once the diff has loaded, after the heading.
    await userEvent.click(await screen.findByRole("button", { name: "Continue to export" }));
    expect(await screen.findByRole("heading", { level: 1, name: "Tailored resume" })).toBeInTheDocument();
  });

  it("shows an API error when analysis fails", async () => {
    mockFetch([{ method: "POST", path: "/jobs/analyze", status: 503, body: { detail: "The language model is currently unavailable." } }]);
    renderApp("/jobs/new");
    await userEvent.click(screen.getByLabelText("Job description"));
    await userEvent.paste(jd);
    await userEvent.click(screen.getByRole("button", { name: "Analyze job" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/currently unavailable/);
  });

  it("lets the user open the match report for the selected profile after analysis", async () => {
    mockFetch([
      { method: "POST", path: "/jobs/analyze", body: analysis },
      { path: "/profiles", body: profiles },
      {
        path: "/jobs/j1/match",
        body: {
          source: "profile",
          match_score: 40,
          keyword_coverage: null,
          keywords_covered: [],
          keywords_missing: [],
          must_have_coverage: null,
          covered_count: 0,
          partial_count: 0,
          missing_count: 0,
          requirements: [],
          gaps: [],
        },
      },
    ]);
    renderApp("/jobs/new");
    await userEvent.type(screen.getByLabelText("Job description"), jd, { delay: null });
    await userEvent.click(screen.getByRole("button", { name: "Analyze job" }));
    await screen.findByRole("option", { name: /Ada/ });
    await userEvent.click(screen.getByRole("button", { name: "See match report" }));
    expect(await screen.findByRole("heading", { level: 1, name: "Match report" })).toBeInTheDocument();
    expect(await screen.findByRole("meter", { name: "Match score" })).toHaveAttribute(
      "aria-valuenow",
      "40",
    );
  });

  it("prefills the form from an extension draft and shows where it came from", async () => {
    const { calls } = mockFetch([
      {
        path: "/jobs/drafts/d1",
        body: {
          id: "d1",
          jd_text: jd,
          title: "Staff Engineer",
          company: "Globex",
          url: "https://jobs.example.com/p/1",
          expires_at: "2030-01-01T00:00:00Z",
        },
      },
    ]);
    const { container } = renderApp("/jobs/new?draft=d1");
    expect(await screen.findByText(/Imported from jobs\.example\.com/)).toBeInTheDocument();
    expect(screen.getByLabelText("Job description")).toHaveValue(jd);
    expect(screen.getByLabelText("Job title (optional)")).toHaveValue("Staff Engineer");
    expect(screen.getByLabelText("Company (optional)")).toHaveValue("Globex");
    expect(screen.getByLabelText("Job URL (optional)")).toHaveValue("https://jobs.example.com/p/1");
    expect(calls.map((c) => c.url)).toEqual(["/jobs/drafts/d1"]);
    expect(await axe(container)).toHaveNoViolations();
  });

  it("explains an expired draft", async () => {
    mockFetch([{ path: "/jobs/drafts/old", status: 404, body: { detail: "Draft not found or expired." } }]);
    renderApp("/jobs/new?draft=old");
    expect(await screen.findByRole("alert")).toHaveTextContent(/already opened, has expired/i);
  });
});
