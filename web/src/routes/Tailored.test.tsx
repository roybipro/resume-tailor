import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { mockFetch, renderApp, axe } from "../test-utils";

const tailored = {
  id: "abcdef123456",
  job_id: "j1",
  profile_version_id: "v1",
  created_at: "2026-01-01T00:00:00Z",
  resume: {
    schema_version: 1,
    basics: { name: "Ada Lovelace", email: "ada@example.com", links: [] },
    summary: { text: "Backend engineer.", source_ids: ["summary"] },
    sections: [
      {
        kind: "experience",
        title: "Experience",
        entries: [
          {
            source_entry_id: "exp1",
            title: "Acme",
            subtitle: "Engineer",
            start: "2020",
            end: "2022",
            skills: [],
            bullets: [
              {
                source_bullet_id: "b1",
                text: "Built the first thing",
                original_text: "Built the first thing",
                status: "unchanged",
                flags: [],
              },
              {
                source_bullet_id: "b2",
                text: "Shipped the second thing",
                original_text: "Shipped the second thing",
                status: "reverted",
                flags: ["number 45% not in source"],
              },
              {
                source_bullet_id: "b3",
                text: "Led the third thing with Python",
                original_text: "Led the third thing",
                status: "rephrased",
                flags: [],
              },
            ],
          },
        ],
      },
    ],
  },
};

describe("Tailored", () => {
  it("renders bullets with source ids, status badges and a download link", async () => {
    mockFetch([
      { path: "/tailored/abcdef123456", body: tailored },
      {
        path: "/tailored/abcdef123456/pdf",
        status: 503,
        body: { detail: "typst is not installed" },
      },
    ]);
    const { container } = renderApp("/tailored/abcdef123456");
    expect(
      await screen.findByText("Built the first thing"),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Review changes" }),
    ).toHaveAttribute("href", "/tailored/abcdef123456/review");
    expect(screen.getByText("Source: b1")).toBeInTheDocument();
    expect(screen.getByText("Source: b2")).toBeInTheDocument();
    expect(screen.getByText(/Reverted to original/)).toBeInTheDocument();
    expect(screen.getByText("Rephrased")).toBeInTheDocument();
    expect(screen.getByText("number 45% not in source")).toBeInTheDocument();

    const link = screen.getByRole("link", { name: "Download PDF" });
    expect(link).toHaveAttribute(
      "href",
      "/api/tailored/abcdef123456/pdf?paper=us-letter&template=classic",
    );
    await userEvent.selectOptions(screen.getByLabelText("Paper size"), "a4");
    await waitFor(() =>
      expect(
        screen.getByRole("link", { name: "Download PDF" }),
      ).toHaveAttribute(
        "href",
        "/api/tailored/abcdef123456/pdf?paper=a4&template=classic",
      ),
    );
    expect(
      await screen.findByText(/Preview unavailable: typst is not installed/),
    ).toBeInTheDocument();
    expect(await axe(container)).toHaveNoViolations();
  });

  it("lets the user pick a template and download DOCX", async () => {
    const { calls } = mockFetch([
      { path: "/tailored/abcdef123456", body: tailored },
      {
        path: "/render/templates",
        body: [
          { name: "classic", description: "Serif default." },
          { name: "modern", description: "Sans with accent rule." },
          { name: "compact", description: "Dense one-pagers." },
        ],
      },
      {
        path: "/tailored/abcdef123456/pdf",
        status: 503,
        body: { detail: "typst is not installed" },
      },
    ]);
    const { container } = renderApp("/tailored/abcdef123456");
    const modern = await screen.findByRole("radio", { name: "Modern" });
    expect(screen.getByRole("radio", { name: "Classic" })).toBeChecked();
    expect(modern).toHaveAccessibleDescription("Sans with accent rule.");
    await userEvent.click(modern);
    expect(modern).toBeChecked();
    await waitFor(() =>
      expect(
        calls.some(
          (c) =>
            c.url ===
            "/tailored/abcdef123456/pdf?paper=us-letter&template=modern",
        ),
      ).toBe(true),
    );
    expect(screen.getByRole("link", { name: "Download PDF" })).toHaveAttribute(
      "href",
      "/api/tailored/abcdef123456/pdf?paper=us-letter&template=modern",
    );
    await userEvent.selectOptions(screen.getByLabelText("Paper size"), "a4");
    expect(screen.getByRole("link", { name: "Download DOCX" })).toHaveAttribute(
      "href",
      "/api/tailored/abcdef123456/docx?paper=a4",
    );
    expect(await axe(container)).toHaveNoViolations();
  });

  it("embeds a titled PDF preview when rendering succeeds", async () => {
    // jsdom has no URL.createObjectURL
    URL.createObjectURL = () => "blob:preview";
    URL.revokeObjectURL = () => undefined;
    mockFetch([
      { path: "/tailored/abcdef123456", body: tailored },
      {
        path: "/tailored/abcdef123456/pdf",
        blob: new Blob(["%PDF-1.4"], { type: "application/pdf" }),
      },
    ]);
    const { container } = renderApp("/tailored/abcdef123456");
    const preview = await screen.findByTitle("Tailored resume PDF preview");
    expect(preview).toHaveAttribute("data", "blob:preview");
    expect(screen.getByRole("link", { name: "Download PDF" })).toHaveAttribute(
      "href",
      "blob:preview",
    );
    expect(await axe(container)).toHaveNoViolations();
  });

  it("shows an error when the resume is not found", async () => {
    mockFetch([
      {
        path: "/tailored/zzz",
        status: 404,
        body: { detail: "Tailored resume not found." },
      },
    ]);
    renderApp("/tailored/zzz");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Tailored resume not found.",
    );
  });

  it("shows a match summary with a link to the full report", async () => {
    mockFetch([
      { path: "/tailored/abcdef123456", body: tailored },
      {
        path: "/tailored/abcdef123456/pdf",
        status: 503,
        body: { detail: "typst is not installed" },
      },
      {
        path: "/tailored/abcdef123456/match",
        body: {
          source: "tailored",
          match_score: 71.4,
          requirements: [
            {
              requirement_id: "m1",
              text: "Python",
              priority: "must",
              status: "covered",
            },
            {
              requirement_id: "m2",
              text: "Rust",
              priority: "must",
              status: "missing",
            },
          ],
          gaps: [
            {
              requirement_id: "m2",
              text: "Rust",
              priority: "must",
              missing_skills: ["Rust"],
            },
          ],
          covered_count: 1,
          partial_count: 0,
          missing_count: 1,
        },
      },
    ]);
    renderApp("/tailored/abcdef123456");
    expect(await screen.findByText("71 / 100")).toBeInTheDocument();
    expect(screen.getByText(/1 of 2 must-haves covered/)).toBeInTheDocument();
    expect(
      screen.getByRole("link", {
        name: "Check your full profile against this job",
      }),
    ).toHaveAttribute("href", "/jobs/j1/match");
  });
});
