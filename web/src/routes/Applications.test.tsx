import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { axe, mockFetch, renderApp } from "../test-utils";

const row = {
  id: "a1",
  job_id: "j1",
  job_title: "ML Engineer",
  job_company: "Initech",
  tailored_resume_id: "t1",
  profile_version_number: 3,
  status: "applied",
  applied_at: "2026-01-05T12:00:00Z",
  callback: false,
  notes: "Referred by Sam",
  created_at: "2026-01-05T00:00:00Z",
};
const detail = {
  ...row,
  resume: {
    schema_version: 1,
    basics: { name: "Ada Lovelace", links: [] },
    summary: { text: "Backend engineer.", source_ids: ["summary"] },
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

describe("Applications list", () => {
  it("renders an accessible table and filters by status", async () => {
    const { calls } = mockFetch([
      { path: "/applications", body: [row] },
    ]);
    const { container } = renderApp("/applications");
    const table = await screen.findByRole("table", { name: /your applications/i });
    expect(within(table).getAllByRole("columnheader").map((c) => c.textContent)).toEqual([
      "Job",
      "Status",
      "Applied",
      "Resume sent",
    ]);
    expect(within(table).getByRole("link", { name: "ML Engineer at Initech" })).toHaveAttribute(
      "href",
      "/applications/a1",
    );
    expect(within(table).getByRole("link", { name: "Profile version 3" })).toHaveAttribute(
      "href",
      "/tailored/t1",
    );
    expect(await axe(container)).toHaveNoViolations();

    await userEvent.selectOptions(screen.getByLabelText("Filter by status"), "offer");
    await waitFor(() => expect(calls.some((c) => c.url === "/applications?limit=200&status=offer")).toBe(true));
  });

  it("shows an empty state", async () => {
    mockFetch([{ path: "/applications", body: [] }]);
    renderApp("/applications");
    expect(await screen.findByText(/No applications logged yet/)).toBeInTheDocument();
  });
});

describe("Application detail", () => {
  it("shows the resume sent, saves edits and links the PDF", async () => {
    const { calls } = mockFetch([
      { path: "/applications/a1", body: detail },
      {
        method: "PATCH",
        path: "/applications/a1",
        body: { ...detail, status: "offer", callback: true, notes: "Won" },
      },
    ]);
    const { container } = renderApp("/applications/a1");
    expect(await screen.findByText("Built the first thing")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Download PDF" })).toHaveAttribute(
      "href",
      "/api/tailored/t1/pdf",
    );
    expect(await axe(container)).toHaveNoViolations();

    const callback = screen.getByRole("checkbox", { name: /Got a callback/ });
    expect(callback).not.toBeChecked();
    await userEvent.selectOptions(screen.getByLabelText("Status"), "offer");
    // An offer implies a callback, so the box is checked and locked.
    expect(callback).toBeChecked();
    expect(callback).toBeDisabled();
    const notes = screen.getByLabelText("Notes");
    await userEvent.clear(notes);
    await userEvent.type(notes, "Won");
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText("Application saved.")).toBeInTheDocument();
    const patch = calls.find((c) => c.method === "PATCH");
    expect(JSON.parse(String(patch?.body))).toMatchObject({
      status: "offer",
      callback: true,
      notes: "Won",
    });
    expect(screen.getByText(/got a callback/)).toBeInTheDocument();
    expect(JSON.parse(String(patch?.body))).not.toHaveProperty("tailored_resume_id");
  });

  it("records a callback that a later rejection keeps", async () => {
    const { calls } = mockFetch([
      { path: "/applications/a1", body: detail },
      {
        method: "PATCH",
        path: "/applications/a1",
        body: { ...detail, status: "rejected", callback: true },
      },
    ]);
    renderApp("/applications/a1");
    const callback = await screen.findByRole("checkbox", { name: /Got a callback/ });
    await userEvent.click(callback);
    await userEvent.selectOptions(screen.getByLabelText("Status"), "rejected");
    expect(callback).toBeEnabled();
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText("Application saved.")).toBeInTheDocument();
    const patch = calls.find((c) => c.method === "PATCH");
    expect(JSON.parse(String(patch?.body))).toMatchObject({ status: "rejected", callback: true });
  });

  it("shows an error when the application is missing", async () => {
    mockFetch([{ path: "/applications/zz", status: 404, body: { detail: "Application not found." } }]);
    renderApp("/applications/zz");
    expect(await screen.findByRole("alert")).toHaveTextContent("Application not found.");
  });
});

describe("Log as application", () => {
  it("creates an application from the tailored resume screen", async () => {
    const tailored = {
      id: "t1",
      job_id: "j1",
      profile_version_id: "v1",
      created_at: "2026-01-01T00:00:00Z",
      resume: detail.resume,
    };
    const { calls } = mockFetch([
      { path: "/tailored/t1", body: tailored },
      { path: "/tailored/t1/pdf", status: 503, body: { detail: "no typst" } },
      { path: "/tailored/t1/match", status: 404, body: { detail: "n/a" } },
      { method: "POST", path: "/applications", status: 201, body: detail },
    ]);
    const { container } = renderApp("/tailored/t1");
    const form = (await screen.findByRole("heading", { name: "Log as application" })).closest(
      "section",
    ) as HTMLElement;
    expect(await axe(container)).toHaveNoViolations();
    await userEvent.selectOptions(within(form).getByLabelText("Status"), "draft");
    await userEvent.type(within(form).getByLabelText("Notes"), "Via referral");
    await userEvent.click(within(form).getByRole("button", { name: "Log application" }));
    expect(await within(form).findByRole("link", { name: "View the application" })).toHaveAttribute(
      "href",
      "/applications/a1",
    );
    const post = calls.find((c) => c.method === "POST");
    expect(JSON.parse(String(post?.body))).toEqual({
      tailored_resume_id: "t1",
      status: "draft",
      applied_at: null,
      notes: "Via referral",
    });
  });
});
