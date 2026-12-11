import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { mockFetch, renderApp, axe } from "./test-utils";

describe("App", () => {
  it("renders landmarks, a skip link and the dashboard empty state", async () => {
    mockFetch([
      { path: "/profiles", body: [] },
      { path: "/jobs", body: [] },
      { path: "/tailored", body: [] },
      { path: "/applications", body: [] },
    ]);
    const { container } = renderApp("/");
    expect(screen.getByRole("link", { name: /skip to main content/i })).toHaveAttribute(
      "href",
      "#main",
    );
    expect(screen.getByRole("banner")).toBeInTheDocument();
    expect(screen.getByRole("main")).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "Primary" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Dashboard");
    expect(await screen.findByRole("link", { name: "Upload a resume" })).toBeInTheDocument();
    expect(within(screen.getByRole("main")).getByRole("link", { name: "New job" })).toHaveAttribute(
      "href",
      "/jobs/new",
    );
    expect(await axe(container)).toHaveNoViolations();
  });

  it("lists profiles, jobs and tailored resumes", async () => {
    mockFetch([
      {
        path: "/profiles",
        body: [
          {
            id: "p1",
            name: "Ada",
            current_version_number: 2,
            created_at: "2026-01-01T00:00:00Z",
            updated_at: "2026-01-02T00:00:00Z",
          },
        ],
      },
      {
        path: "/jobs",
        body: [
          { id: "j1", title: "ML Engineer", company: "Initech", url: null, jd_hash: "h", created_at: "2026-01-03T00:00:00Z" },
        ],
      },
      {
        path: "/tailored",
        body: [{ id: "t1", job_id: "j1", profile_version_id: "v1", created_at: "2026-01-04T00:00:00Z" }],
      },
      {
        path: "/applications",
        body: [
          {
            id: "a1", job_id: "j1", job_title: "ML Engineer", job_company: "Initech",
            tailored_resume_id: "t1", profile_version_number: 2, status: "interviewing",
            applied_at: "2026-01-05T12:00:00Z", callback: true, notes: "",
            created_at: "2026-01-05T00:00:00Z",
          },
        ],
      },
      {
        path: "/metrics",
        body: {
          edits: {
            tailored_resumes: 4, edited_resumes: 2, total_edits: 5,
            avg_edits_per_resume: 1.25, target_avg_below: 3,
          },
          callbacks: { applications_sent: 3, callbacks: 1, callback_rate: 0.333 },
        },
      },
    ]);
    const { container } = renderApp("/");
    expect(await screen.findByText("Interviewing: 1")).toBeInTheDocument();
    const metrics = await screen.findByRole("list", { name: "Success metrics" });
    expect(metrics).toHaveTextContent("Edits per tailored resume: 1.3 on average");
    expect(metrics).toHaveTextContent("5 edits on 4 resumes; goal: under 3");
    expect(metrics).toHaveTextContent("Callback rate: 33% (1 of 3 sent applications)");
    expect(screen.getByText("Applied: 0")).toBeInTheDocument();
    expect(
      screen.getAllByRole("link", { name: "ML Engineer at Initech" }).map((l) => l.getAttribute("href")),
    ).toContain("/applications/a1");
    expect(await screen.findByRole("link", { name: "Ada" })).toHaveAttribute("href", "/profiles/p1");
    expect(
      screen.getAllByRole("link", { name: "ML Engineer at Initech" }).map((l) => l.getAttribute("href")),
    ).toContain("/tailored/t1");
    expect(await axe(container)).toHaveNoViolations();
  });

  it("moves focus to the page heading on route change", async () => {
    mockFetch([
      { path: "/profiles", body: [] },
      { path: "/jobs", body: [] },
      { path: "/tailored", body: [] },
      { path: "/applications", body: [] },
    ]);
    renderApp("/");
    await userEvent.click(
      within(screen.getByRole("navigation")).getByRole("link", { name: "New job" }),
    );
    await waitFor(() =>
      expect(screen.getByRole("heading", { level: 1, name: "New job" })).toHaveFocus(),
    );
  });

  it("sets the document title from the page heading on route change", async () => {
    mockFetch([
      { path: "/profiles", body: [] },
      { path: "/jobs", body: [] },
      { path: "/tailored", body: [] },
      { path: "/applications", body: [] },
    ]);
    renderApp("/");
    expect(document.title).toBe("Dashboard – Resume Tailor");
    await userEvent.click(
      within(screen.getByRole("navigation")).getByRole("link", { name: "New job" }),
    );
    await waitFor(() => expect(document.title).toBe("New job – Resume Tailor"));
  });
});
