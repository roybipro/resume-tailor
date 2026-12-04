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
    ]);
    const { container } = renderApp("/");
    expect(await screen.findByRole("link", { name: "Ada" })).toHaveAttribute("href", "/profiles/p1");
    expect(screen.getByRole("link", { name: "ML Engineer at Initech" })).toHaveAttribute(
      "href",
      "/tailored/t1",
    );
    expect(await axe(container)).toHaveNoViolations();
  });

  it("moves focus to the page heading on route change", async () => {
    mockFetch([
      { path: "/profiles", body: [] },
      { path: "/jobs", body: [] },
      { path: "/tailored", body: [] },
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
    ]);
    renderApp("/");
    expect(document.title).toBe("Dashboard – Resume Tailor");
    await userEvent.click(
      within(screen.getByRole("navigation")).getByRole("link", { name: "New job" }),
    );
    await waitFor(() => expect(document.title).toBe("New job – Resume Tailor"));
  });
});
