import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { emptyProfile, mockFetch, renderApp, axe } from "../test-utils";

const stored = {
  id: "p1",
  name: "Ada",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  current_version: {
    id: "v1",
    version_number: 1,
    data: emptyProfile,
    note: "",
    created_at: "2026-01-01T00:00:00Z",
  },
};

const versions = [
  { id: "v1", version_number: 1, note: "initial", created_at: "2026-01-01T00:00:00Z" },
];

describe("ProfileEditor", () => {
  it("shows needs-review bullets with text and confidence, and passes axe", async () => {
    mockFetch([
      { path: "/profiles/p1", body: stored },
      { path: "/profiles/p1/versions", body: versions },
    ]);
    const { container } = renderApp("/profiles/p1");
    expect(await screen.findByLabelText("Bullet 1 text")).toHaveValue("Built the first thing");
    expect(screen.getByText("Needs review", { selector: "strong" })).toBeInTheDocument();
    expect(screen.getByText(/Parser confidence: 55%/)).toBeInTheDocument();
    expect(await screen.findByText("Version 1")).toBeInTheDocument();
    expect(await axe(container)).toHaveNoViolations();
  });

  it("edits a bullet, moves it, and saves with PUT creating a new version", async () => {
    const saved = {
      ...stored,
      current_version: { ...stored.current_version, id: "v2", version_number: 2 },
    };
    const { calls } = mockFetch([
      { path: "/profiles/p1", body: stored },
      { path: "/profiles/p1/versions", body: versions },
      { method: "PUT", path: "/profiles/p1", body: saved },
    ]);
    renderApp("/profiles/p1");
    const first = await screen.findByLabelText("Bullet 1 text");
    await userEvent.clear(first);
    await userEvent.type(first, "Built the new thing");
    await userEvent.click(screen.getByRole("button", { name: "Move bullet 1 down" }));
    expect(screen.getByLabelText("Bullet 2 text")).toHaveValue("Built the new thing");
    expect(screen.getByLabelText("Bullet 1 text")).toHaveValue("Shipped the second thing");
    expect(screen.getByRole("status")).toHaveTextContent(/moved/i);

    await userEvent.type(screen.getByLabelText(/version note/i), "reordered");
    await userEvent.click(screen.getByRole("button", { name: "Save as new version" }));
    expect(await screen.findByText("Saved as version 2.")).toBeInTheDocument();

    const put = calls.find((c) => c.method === "PUT");
    expect(put?.url).toBe("/profiles/p1?note=reordered");
    const body = JSON.parse(String(put?.body)) as typeof emptyProfile;
    const bullets = body.experience[0]?.bullets ?? [];
    expect(bullets.map((b) => b.text)).toEqual(["Shipped the second thing", "Built the new thing"]);
    expect(bullets.map((b) => b.id)).toEqual(["b2", "b1"]);
    expect(body.basics.name).toBe("Ada Lovelace");
  });

  it("marks a bullet as reviewed and deletes it", async () => {
    const { calls } = mockFetch([
      { path: "/profiles/p1", body: stored },
      { path: "/profiles/p1/versions", body: versions },
      { method: "PUT", path: "/profiles/p1", body: stored },
    ]);
    renderApp("/profiles/p1");
    await userEvent.click(await screen.findByLabelText("Mark bullet 2 as reviewed"));
    expect(screen.queryByText("Needs review", { selector: "strong" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Delete bullet 1" }));
    await userEvent.click(screen.getByRole("button", { name: "Save as new version" }));
    await screen.findByText(/Saved as version/);
    const body = JSON.parse(String(calls.find((c) => c.method === "PUT")?.body)) as typeof emptyProfile;
    expect(body.experience[0]?.bullets).toHaveLength(1);
    expect(body.experience[0]?.bullets[0]?.needs_review).toBe(false);
  });

  it("creates a new profile with POST and navigates to it", async () => {
    const { calls } = mockFetch([
      { method: "POST", path: "/profiles", status: 201, body: stored },
      { path: "/profiles/p1", body: stored },
      { path: "/profiles/p1/versions", body: versions },
    ]);
    renderApp("/profiles/new");
    await userEvent.type(screen.getByLabelText("Full name"), "Grace");
    await userEvent.click(screen.getByRole("button", { name: "Add position" }));
    const group = screen.getByRole("group", { name: /Experience 1/ });
    await userEvent.type(within(group).getByLabelText("Company"), "Navy");
    await userEvent.click(screen.getByRole("button", { name: "Save profile" }));
    expect(await screen.findByRole("heading", { level: 1, name: /Review profile/ })).toBeInTheDocument();
    const post = calls.find((c) => c.method === "POST");
    const body = JSON.parse(String(post?.body)) as { profile: typeof emptyProfile; name: string };
    expect(body.profile.basics.name).toBe("Grace");
    expect(body.profile.experience[0]?.company).toBe("Navy");
    expect(body.name).toBe("Grace's profile");
  });

  it("shows validation errors from the API", async () => {
    mockFetch([
      { path: "/profiles/p1", body: stored },
      { path: "/profiles/p1/versions", body: versions },
      {
        method: "PUT",
        path: "/profiles/p1",
        status: 422,
        body: { detail: [{ loc: ["body", "basics", "email"], msg: "invalid email" }] },
      },
    ]);
    renderApp("/profiles/p1");
    await userEvent.click(await screen.findByRole("button", { name: "Save as new version" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("basics › email: invalid email");
  });

  it("keeps focus on the moved item's button, and after delete / mark reviewed", async () => {
    mockFetch([
      { path: "/profiles/p1", body: stored },
      { path: "/profiles/p1/versions", body: versions },
    ]);
    renderApp("/profiles/p1");
    await screen.findByLabelText("Bullet 1 text");
    await userEvent.click(screen.getByRole("button", { name: "Move bullet 1 down" }));
    // Now at the bottom edge: focus falls back to the "up" button of the moved bullet.
    expect(screen.getByRole("button", { name: "Move bullet 2 up" })).toHaveFocus();
    await userEvent.click(screen.getByRole("button", { name: "Move bullet 2 up" }));
    expect(screen.getByRole("button", { name: "Move bullet 1 down" })).toHaveFocus();

    // Bullet 2 needs review: marking it reviewed focuses the previous bullet (no next).
    await userEvent.click(screen.getByLabelText("Mark bullet 2 as reviewed"));
    expect(screen.getByLabelText("Bullet 1 text")).toHaveFocus();

    await userEvent.click(screen.getByRole("button", { name: "Delete bullet 1" }));
    expect(screen.getByLabelText("Bullet 1 text")).toHaveFocus();
    await userEvent.click(screen.getByRole("button", { name: "Delete bullet 1" }));
    expect(screen.getByRole("button", { name: "Add bullet to position 1" })).toHaveFocus();
  });

  it("sets autocomplete on contact fields and does not send client uids", async () => {
    const { calls } = mockFetch([
      { path: "/profiles/p1", body: stored },
      { path: "/profiles/p1/versions", body: versions },
      { method: "PUT", path: "/profiles/p1", body: stored },
    ]);
    renderApp("/profiles/p1");
    expect(await screen.findByLabelText("Full name")).toHaveAttribute("autocomplete", "name");
    expect(screen.getByLabelText("Email")).toHaveAttribute("autocomplete", "email");
    expect(screen.getByLabelText("Phone")).toHaveAttribute("autocomplete", "tel");
    await userEvent.click(screen.getByRole("button", { name: "Save as new version" }));
    await screen.findByText(/Saved as version/);
    expect(String(calls.find((c) => c.method === "PUT")?.body)).not.toContain("_uid");
  });

  it("focuses the new item's first input after Add", async () => {
    mockFetch([
      { path: "/profiles/p1", body: stored },
      { path: "/profiles/p1/versions", body: versions },
    ]);
    renderApp("/profiles/p1");
    await userEvent.click(await screen.findByRole("button", { name: "Add project" }));
    expect(screen.getByLabelText("Project name")).toHaveFocus();
  });

  describe("delete profile", () => {
    const routes = [
      { path: "/profiles/p1", body: stored },
      { path: "/profiles/p1/versions", body: versions },
    ];

    it("asks for confirmation, can be cancelled, and returns focus", async () => {
      const { calls } = mockFetch(routes);
      const user = userEvent.setup();
      const { container } = renderApp("/profiles/p1");
      await user.click(await screen.findByRole("button", { name: "Delete profile" }));
      const cancel = screen.getByRole("button", { name: "Cancel" });
      expect(cancel).toHaveFocus();
      expect(await axe(container)).toHaveNoViolations();
      await user.click(cancel);
      await waitFor(() => expect(screen.getByRole("button", { name: "Delete profile" })).toHaveFocus());
      expect(calls.some((c) => c.method === "DELETE")).toBe(false);
    });

    it("deletes after confirming and goes to the dashboard", async () => {
      const { calls } = mockFetch([
        ...routes,
        { method: "DELETE", path: "/profiles/p1", status: 200, body: null },
        { path: "/profiles", body: [] },
      ]);
      const user = userEvent.setup();
      renderApp("/profiles/p1");
      await user.click(await screen.findByRole("button", { name: "Delete profile" }));
      await user.click(screen.getByRole("button", { name: "Yes, delete profile" }));
      expect(await screen.findByRole("heading", { level: 1, name: /dashboard|profiles|welcome/i })).toBeInTheDocument();
      expect(calls.some((c) => c.method === "DELETE" && c.url === "/profiles/p1")).toBe(true);
    });

    it("shows an alert when deletion fails", async () => {
      mockFetch([
        ...routes,
        { method: "DELETE", path: "/profiles/p1", status: 500, body: { detail: "nope" } },
      ]);
      const user = userEvent.setup();
      renderApp("/profiles/p1");
      await user.click(await screen.findByRole("button", { name: "Delete profile" }));
      await user.click(screen.getByRole("button", { name: "Yes, delete profile" }));
      expect(await screen.findByRole("alert")).toHaveTextContent(/nope/);
    });
  });
});
