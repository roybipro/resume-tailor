import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { axe, mockFetch, renderApp } from "../test-utils";

const report = {
  source: "profile",
  job_id: "j1",
  profile_id: "p1",
  profile_version_id: "v1",
  match_score: 62.5,
  keyword_coverage: 50,
  keywords_covered: ["Python"],
  keywords_missing: ["Terraform"],
  must_have_coverage: 75,
  covered_count: 1,
  partial_count: 1,
  missing_count: 1,
  requirements: [
    {
      requirement_id: "m1",
      text: "Strong Python skills",
      priority: "must",
      status: "covered",
      skills: ["Python"],
      matched_skills: ["Python"],
      implied_skills: [],
      missing_skills: [],
      skill_sources: ["Skills: Python"],
      text_similarity: 0,
      supporting: [
        {
          bullet_id: "b1",
          entry_id: "exp1",
          text: "Built the first thing in Python",
          reason: "skill: Python",
        },
      ],
    },
    {
      requirement_id: "m2",
      text: "Python, Rust and Go",
      priority: "must",
      status: "partial",
      skills: ["Python", "Rust", "Go"],
      matched_skills: ["Python"],
      implied_skills: [],
      missing_skills: ["Rust", "Go"],
      skill_sources: [],
      text_similarity: 0,
      supporting: [],
    },
    {
      requirement_id: "n1",
      text: "Terraform for infrastructure",
      priority: "nice",
      status: "missing",
      skills: ["Terraform"],
      matched_skills: [],
      implied_skills: [],
      missing_skills: ["Terraform"],
      skill_sources: [],
      text_similarity: 0,
      supporting: [],
    },
  ],
  gaps: [
    {
      requirement_id: "n1",
      text: "Terraform for infrastructure",
      priority: "nice",
      missing_skills: ["Terraform"],
    },
  ],
};

const profiles = [
  {
    id: "p1",
    name: "Ada",
    current_version_number: 2,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  },
];

describe("Match report", () => {
  it("renders the score meter, grouped requirements, quoted bullets and gaps", async () => {
    mockFetch([{ path: "/jobs/j1/match", body: report }]);
    const { container } = renderApp("/jobs/j1/match?profile=p1");
    const meter = await screen.findByRole("meter", { name: "Match score" });
    expect(meter).toHaveAttribute("aria-valuenow", "63");
    expect(meter).toHaveAttribute("aria-valuemin", "0");
    expect(meter).toHaveAttribute("aria-valuemax", "100");
    expect(screen.getByText("63 / 100")).toBeInTheDocument();
    expect(screen.getByText(/Keyword coverage: 50%/)).toBeInTheDocument();

    for (const name of [/^Covered \(1\)/, /^Partial \(1\)/, /^Missing \(1\)/, /^Gaps \(1\)/]) {
      expect(screen.getByRole("heading", { level: 2, name })).toBeInTheDocument();
    }
    expect(screen.getByText("Built the first thing in Python").tagName).toBe("BLOCKQUOTE");
    expect(screen.getByText(/Bullet b1 · skill: Python/)).toBeInTheDocument();
    expect(screen.getByText(/Skills not in your profile: Rust, Go/)).toBeInTheDocument();
    const gaps = screen.getByRole("heading", { name: /^Gaps/ }).closest("section")!;
    expect(gaps).toHaveTextContent("missing skills: Terraform");
    expect(await axe(container)).toHaveNoViolations();
  });

  it("continues to tailor with progress and navigates to the tailored page", async () => {
    const { calls } = mockFetch([
      { path: "/jobs/j1/match", body: report },
      {
        method: "POST",
        path: "/tailor",
        delay: 30,
        body: {
          tailored_id: "t1",
          resume: { schema_version: 1, basics: { name: "Ada", links: [] }, sections: [] },
          report: {
            status: "ok",
            dropped: [],
            reverted: [],
            rephrased: [],
            unchanged: [],
            summary_source: "none",
          },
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
    ]);
    renderApp("/jobs/j1/match?profile=p1");
    await userEvent.click(await screen.findByRole("button", { name: "Continue to tailor" }));
    expect(await screen.findByText(/Tailoring your resume/)).toBeInTheDocument();
    expect(
      await screen.findByRole("heading", { level: 1, name: "Review tailored changes" }),
    ).toBeInTheDocument();
    const post = calls.find((c) => c.method === "POST" && c.url === "/tailor");
    expect(JSON.parse(String(post?.body))).toEqual({
      profile_id: "p1",
      job_id: "j1",
      max_pages: 1,
    });
  });

  it("shows an error alert when the match cannot be loaded", async () => {
    mockFetch([
      {
        path: "/jobs/j1/match",
        status: 409,
        body: { detail: "The job has no analysis yet. Analyze the job first." },
      },
    ]);
    renderApp("/jobs/j1/match?profile=p1");
    expect(await screen.findByRole("alert")).toHaveTextContent(/no analysis yet/);
  });

  it("asks for a profile when none is given in the URL", async () => {
    const { calls } = mockFetch([
      { path: "/profiles", body: profiles },
      { path: "/jobs/j1/match", body: report },
    ]);
    renderApp("/jobs/j1/match");
    await userEvent.click(await screen.findByRole("button", { name: "Show match report" }));
    expect(await screen.findByRole("meter")).toBeInTheDocument();
    expect(calls.some((c) => c.url === "/jobs/j1/match?profile_id=p1")).toBe(true);
  });
});
