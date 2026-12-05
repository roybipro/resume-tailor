import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { axe, mockFetch, renderApp } from "../test-utils";

const letter = {
  id: "cover1234567",
  tailored_resume_id: "abcdef123456",
  created_at: "2026-01-01T00:00:00Z",
  letter: {
    job_title: "Data Engineer",
    company: "Acme",
    name: "Ada Lovelace",
    greeting: "Dear Hiring Manager,",
    paragraphs: [
      {
        sentences: [
          { kind: "template", text: "I am applying for the Data Engineer role at Acme.", source_ids: [] },
        ],
      },
      {
        sentences: [
          { kind: "factual", text: "I built the first thing.", source_ids: ["b1"] },
          { kind: "factual", text: "I shipped the second thing.", source_ids: ["b2", "exp1"] },
        ],
      },
      { sentences: [{ kind: "template", text: "Thank you for considering my application.", source_ids: [] }] },
    ],
    closing: "Sincerely,",
    signature: "Ada Lovelace",
  },
  report: {
    status: "ok",
    fallback_reason: null,
    method: "lexical",
    proposed: 3,
    verified: 2,
    dropped: [
      {
        index: 1,
        text: "I led a team that built Kubernetes clusters.",
        source_ids: ["b1"],
        reasons: ["skills: skill 'Kubernetes' is not in the source"],
      },
    ],
  },
};

const tailored = {
  id: "abcdef123456",
  job_id: "j1",
  profile_version_id: "v1",
  created_at: "2026-01-01T00:00:00Z",
  resume: {
    schema_version: 1,
    basics: { name: "Ada Lovelace", links: [] },
    sections: [
      {
        kind: "experience",
        title: "Experience",
        entries: [
          {
            source_entry_id: "exp1",
            title: "Acme",
            skills: [],
            bullets: [
              {
                source_bullet_id: "b1",
                text: "Built the first thing",
                original_text: "Built the first thing",
                status: "unchanged",
                flags: [],
              },
            ],
          },
        ],
      },
    ],
  },
};

describe("CoverLetter", () => {
  it("shows sentences with their sources, the dropped report and downloads", async () => {
    mockFetch([{ path: "/cover-letters/cover1234567", body: letter }]);
    const { container } = renderApp("/cover-letters/cover1234567");
    expect(await screen.findByText("I built the first thing.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: "Cover letter" })).toBeInTheDocument();
    expect(screen.getByText("I am applying for the Data Engineer role at Acme.")).toBeInTheDocument();
    expect(screen.getByText(/\(source: b1\)/)).toBeInTheDocument();
    expect(screen.getByText(/\(sources: b2, exp1\)/)).toBeInTheDocument();
    expect(screen.getByText("I led a team that built Kubernetes clusters.")).toBeInTheDocument();
    expect(screen.getByText("skills: skill 'Kubernetes' is not in the source")).toBeInTheDocument();
    expect(screen.getByText("Sentences dropped: 1")).toBeInTheDocument();

    expect(screen.getByRole("link", { name: "Download PDF" })).toHaveAttribute(
      "href",
      "/api/cover-letters/cover1234567/pdf?paper=us-letter",
    );
    expect(screen.getByRole("link", { name: "Download text" })).toHaveAttribute(
      "href",
      "/api/cover-letters/cover1234567/txt",
    );
    await userEvent.selectOptions(screen.getByLabelText("Paper size"), "a4");
    expect(screen.getByRole("link", { name: "Download PDF" })).toHaveAttribute(
      "href",
      "/api/cover-letters/cover1234567/pdf?paper=a4",
    );
    expect(screen.getByRole("link", { name: "Back to the tailored resume" })).toHaveAttribute(
      "href",
      "/tailored/abcdef123456",
    );

    await userEvent.click(screen.getByLabelText("Show sources"));
    expect(screen.queryByText(/\(source: b1\)/)).not.toBeInTheDocument();
    expect(await axe(container)).toHaveNoViolations();
  });

  it("explains a fallback letter", async () => {
    mockFetch([
      {
        path: "/cover-letters/cover1234567",
        body: {
          ...letter,
          report: { ...letter.report, status: "fallback", fallback_reason: "llm_error", dropped: [] },
        },
      },
    ]);
    const { container } = renderApp("/cover-letters/cover1234567");
    expect(await screen.findByText(/Fallback used:/)).toBeInTheDocument();
    expect(screen.getByText(/could not be reached/)).toBeInTheDocument();
    expect(await axe(container)).toHaveNoViolations();
  });

  it("shows an error when the letter is not found", async () => {
    mockFetch([{ path: "/cover-letters/zzz", status: 404, body: { detail: "Cover letter not found." } }]);
    renderApp("/cover-letters/zzz");
    expect(await screen.findByRole("alert")).toHaveTextContent("Cover letter not found.");
  });

  it("is generated from the tailored resume screen", async () => {
    const { calls } = mockFetch([
      { path: "/tailored/abcdef123456", body: tailored },
      { path: "/tailored/abcdef123456/pdf", status: 503, body: { detail: "typst is not installed" } },
      {
        method: "POST",
        path: "/tailored/abcdef123456/cover-letter",
        body: { cover_letter_id: "cover1234567", letter: letter.letter, report: letter.report },
      },
      { path: "/cover-letters/cover1234567", body: letter },
    ]);
    const { container } = renderApp("/tailored/abcdef123456");
    const button = await screen.findByRole("button", { name: "Generate cover letter" });
    expect(await axe(container)).toHaveNoViolations();
    await userEvent.click(button);
    expect(await screen.findByText("I built the first thing.")).toBeInTheDocument();
    await waitFor(() =>
      expect(calls.some((c) => c.method === "POST" && c.url === "/tailored/abcdef123456/cover-letter")).toBe(true),
    );
  });

  it("shows an error when generation fails", async () => {
    mockFetch([
      { path: "/tailored/abcdef123456", body: tailored },
      { path: "/tailored/abcdef123456/pdf", status: 503, body: { detail: "typst is not installed" } },
      {
        method: "POST",
        path: "/tailored/abcdef123456/cover-letter",
        status: 409,
        body: { detail: "The job has no analysis yet. Analyze the job first." },
      },
    ]);
    renderApp("/tailored/abcdef123456");
    await userEvent.click(await screen.findByRole("button", { name: "Generate cover letter" }));
    expect(await screen.findByText(/no analysis yet/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Generate cover letter" })).toBeEnabled();
  });
});
