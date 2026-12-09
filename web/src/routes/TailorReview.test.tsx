import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { DiffOut } from "../api/types";
import { axe, mockFetch, renderApp } from "../test-utils";

type Item = DiffOut["sections"][number]["entries"][number]["bullets"][number];

const safe: Item = {
  bullet_id: "b1",
  source_bullet_id: "b1",
  original_text: "Built the API with Flask",
  tailored_text: "Designed the API with Flask",
  ops: [
    { op: "delete", text: "Built" },
    { op: "insert", text: "Designed" },
    { op: "equal", text: " the API with Flask" },
  ],
  status: "rephrased",
  flags: [],
  decision: null,
  effective_text: "Designed the API with Flask",
  edited: false,
};
const flagged: Item = {
  bullet_id: "b2",
  source_bullet_id: "b2",
  original_text: "Shipped the second thing",
  tailored_text: "Shipped the second thing with Docker",
  ops: [
    { op: "equal", text: "Shipped the second thing" },
    { op: "insert", text: " with Docker" },
  ],
  status: "flagged",
  flags: ["skills: Docker not in source"],
  decision: null,
  effective_text: "Shipped the second thing",
  edited: false,
};
const same: Item = {
  bullet_id: "b3",
  source_bullet_id: "b3",
  original_text: "Kept the third thing",
  tailored_text: "Kept the third thing",
  ops: [{ op: "equal", text: "Kept the third thing" }],
  status: "unchanged",
  flags: [],
  decision: null,
  effective_text: "Kept the third thing",
  edited: false,
};

function diff(items: Item[]): DiffOut {
  const count = (s: string) => items.filter((i) => i.status === s).length;
  const changed = items.filter(
    (i) => !i.edited && (i.status === "rephrased" || i.status === "flagged"),
  );
  const edited = items.filter((i) => i.edited);
  return {
    tailored_id: "t1",
    summary: null,
    sections: [
      {
        kind: "experience",
        title: "Experience",
        entries: [{ source_entry_id: "e1", title: "Acme", subtitle: "Engineer", bullets: items }],
      },
    ],
    counts: {
      bullets: items.length,
      unchanged: count("unchanged"),
      rephrased: count("rephrased"),
      flagged: count("flagged"),
      reverted: count("reverted"),
      accepted: changed.filter((i) => i.decision === "accept").length,
      rejected: changed.filter((i) => i.decision === "reject").length,
      undecided: changed.filter((i) => i.decision === null).length,
      edited: edited.length,
      edit_warnings: edited.filter((i) => (i.edit_warnings ?? []).length > 0).length,
    },
    edit_count: edited.length,
  };
}

const initial = diff([safe, flagged, same]);

function decisionBody(call: { body: BodyInit | null | undefined } | undefined) {
  return JSON.parse(String(call?.body)) as { decisions: { target_id: string; decision: string }[] };
}

describe("TailorReview", () => {
  it("renders removed and added words with labels, source ids, badges and flagged messaging", async () => {
    mockFetch([{ path: "/tailored/t1/diff", body: initial }]);
    const { container } = renderApp("/tailored/t1/review");
    expect(await screen.findByRole("heading", { level: 1, name: "Review tailored changes" })).toBeInTheDocument();
    await screen.findByText("Source: b1");

    const first = screen.getByText("Source: b1").closest("li")!;
    const del = first.querySelector("del")!;
    const ins = first.querySelector("ins")!;
    expect(del).toHaveTextContent("removed: Built");
    expect(ins).toHaveTextContent("added: Designed");
    expect(within(first).getByText("Rephrased")).toBeInTheDocument();
    expect(within(first).getByText("The export will use the tailored text.")).toBeInTheDocument();

    const second = screen.getByText("Source: b2").closest("li")!;
    expect(second).toHaveTextContent("Flagged: skills: Docker not in source");
    expect(within(second).getByText("Flagged for review")).toBeInTheDocument();
    expect(within(second).getByText("The export will use your original text.")).toBeInTheDocument();

    const third = screen.getByText("Source: b3").closest("li")!;
    // Unchanged bullets have no accept/reject, only free-text editing.
    expect(within(third).getAllByRole("button").map((b) => b.textContent)).toEqual(["Edit text"]);
    expect(await axe(container)).toHaveNoViolations();
  });

  it("toggle buttons post a decision, expose aria-pressed and keep focus", async () => {
    const after = diff([{ ...safe, decision: "reject", effective_text: safe.original_text }, flagged, same]);
    const { calls } = mockFetch([
      { path: "/tailored/t1/diff", body: initial },
      { method: "POST", path: "/tailored/t1/decisions", body: after },
    ]);
    renderApp("/tailored/t1/review");
    const reject = await screen.findByRole("button", { name: "Reject change: Built the API with Flask" });
    const accept = screen.getByRole("button", { name: "Accept change: Built the API with Flask" });
    expect(reject).toHaveAttribute("aria-pressed", "false");
    expect(accept).toHaveAttribute("aria-pressed", "false");

    reject.focus();
    await userEvent.keyboard("{Enter}");
    await waitFor(() => expect(reject).toHaveAttribute("aria-pressed", "true"));
    expect(accept).toHaveAttribute("aria-pressed", "false");
    expect(reject).toHaveFocus();
    expect(decisionBody(calls.find((c) => c.method === "POST"))).toEqual({
      decisions: [{ target_id: "b1", decision: "reject" }],
    });
    expect(screen.getByRole("status")).toHaveTextContent("Saved: rejected b1.");
    const li = screen.getByText("Source: b1").closest("li")!;
    expect(within(li).getByText("The export will use your original text.")).toBeInTheDocument();
  });

  it("accepting a flagged bullet uses a distinct label and posts accept", async () => {
    const after = diff([safe, { ...flagged, decision: "accept", effective_text: flagged.tailored_text }, same]);
    const { calls } = mockFetch([
      { path: "/tailored/t1/diff", body: initial },
      { method: "POST", path: "/tailored/t1/decisions", body: after },
    ]);
    renderApp("/tailored/t1/review");
    await userEvent.click(await screen.findByRole("button", { name: "Accept flagged text: Shipped the second thing" }));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Accept flagged text: Shipped the second thing" })).toHaveAttribute(
        "aria-pressed",
        "true",
      ),
    );
    expect(decisionBody(calls.find((c) => c.method === "POST")).decisions).toEqual([
      { target_id: "b2", decision: "accept" },
    ]);
    const li = screen.getByText("Source: b2").closest("li")!;
    expect(within(li).getByText("The export will use the tailored text.")).toBeInTheDocument();
  });

  it("Accept all safe changes skips flagged bullets", async () => {
    const accepted = diff([{ ...safe, decision: "accept" }, flagged, same]);
    const { calls } = mockFetch([
      { path: "/tailored/t1/diff", body: initial },
      { method: "POST", path: "/tailored/t1/decisions", body: accepted },
    ]);
    renderApp("/tailored/t1/review");
    await userEvent.click(await screen.findByRole("button", { name: "Accept all safe changes" }));
    await waitFor(() => expect(calls.filter((c) => c.method === "POST")).toHaveLength(1));
    expect(decisionBody(calls.find((c) => c.method === "POST")).decisions).toEqual([
      { target_id: "b1", decision: "accept" },
    ]);
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Saved: accepted b1."));
  });

  it("Reject all posts reject for every changed bullet", async () => {
    const { calls } = mockFetch([
      { path: "/tailored/t1/diff", body: initial },
      { method: "POST", path: "/tailored/t1/decisions", body: initial },
    ]);
    renderApp("/tailored/t1/review");
    await userEvent.click(await screen.findByRole("button", { name: "Reject all" }));
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Saved 2 decisions."));
    expect(decisionBody(calls.find((c) => c.method === "POST")).decisions).toEqual([
      { target_id: "b1", decision: "reject" },
      { target_id: "b2", decision: "reject" },
    ]);
  });

  it("shows an alert when saving fails and continues to export", async () => {
    mockFetch([
      { path: "/tailored/t1/diff", body: initial },
      { method: "POST", path: "/tailored/t1/decisions", status: 422, body: { detail: "Unknown decision target(s): b1." } },
      { path: "/tailored/t1", body: { id: "t1", job_id: "j1", profile_version_id: "v", created_at: "2026-01-01T00:00:00Z", resume: { schema_version: 1, basics: { name: "Ada", links: [] }, sections: [] } } },
      { path: "/tailored/t1/pdf", status: 503, body: { detail: "no typst" } },
    ]);
    renderApp("/tailored/t1/review");
    await userEvent.click(await screen.findByRole("button", { name: "Accept change: Built the API with Flask" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/Could not save: Unknown decision/);
    await userEvent.click(screen.getByRole("button", { name: "Continue to export" }));
    expect(await screen.findByRole("heading", { level: 1, name: "Tailored resume" })).toBeInTheDocument();
  });

  it("serializes rapid toggles: one request in flight, buttons aria-disabled, UI matches applied response", async () => {
    const after = diff([{ ...safe, decision: "reject", effective_text: safe.original_text }, flagged, same]);
    const { calls } = mockFetch([
      { path: "/tailored/t1/diff", body: initial },
      { method: "POST", path: "/tailored/t1/decisions", body: after, delay: 80 },
    ]);
    renderApp("/tailored/t1/review");
    const reject = await screen.findByRole("button", { name: "Reject change: Built the API with Flask" });
    const accept = screen.getByRole("button", { name: "Accept change: Built the API with Flask" });
    reject.focus();
    await userEvent.click(reject);
    await userEvent.click(accept);
    expect(reject).toHaveAttribute("aria-disabled", "true");
    expect(reject).not.toBeDisabled();
    expect(screen.getByRole("button", { name: "Reject all" })).toHaveAttribute("aria-disabled", "true");
    await waitFor(() => expect(reject).toHaveAttribute("aria-pressed", "true"));
    await waitFor(() => expect(reject).toHaveAttribute("aria-disabled", "false"));
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(1);
    expect(accept).toHaveAttribute("aria-pressed", "false");
  });

  it("keeps accessible names unique when snippets collide", async () => {
    const twin = { ...safe, bullet_id: "b4", source_bullet_id: "b4" };
    mockFetch([{ path: "/tailored/t1/diff", body: diff([safe, twin]) }]);
    renderApp("/tailored/t1/review");
    expect(
      await screen.findByRole("button", { name: "Accept change: Built the API with Flask (item 1)" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Accept change: Built the API with Flask (item 2)" }),
    ).toBeInTheDocument();
  });
});

const MY_TEXT = "Built the API with Flask and Terraform for 900 users";
const editedWithWarnings: Item = {
  ...safe,
  edited: true,
  edited_text: MY_TEXT,
  edit_warnings: [
    "numbers: number '900' is not in the source",
    "skills: skill 'Terraform' is not in the source",
  ],
  effective_text: MY_TEXT,
  ops: [
    { op: "equal", text: "Built the API with Flask" },
    { op: "insert", text: " and Terraform for 900 users" },
  ],
};

function editBody(call: { body: BodyInit | null | undefined } | undefined) {
  return JSON.parse(String(call?.body)) as { text: string };
}

describe("TailorReview bullet editing", () => {
  it("edits a bullet with the keyboard, saves, shows grounding warnings and restores focus", async () => {
    const after = diff([editedWithWarnings, flagged, same]);
    const { calls } = mockFetch([
      { path: "/tailored/t1/diff", body: initial },
      { method: "PUT", path: "/tailored/t1/bullets/b1/edit", body: after },
    ]);
    const { container } = renderApp("/tailored/t1/review");
    const edit = await screen.findByRole("button", { name: "Edit text: Built the API with Flask" });
    edit.focus();
    await userEvent.keyboard("{Enter}");

    const field = screen.getByRole("textbox", { name: "Your text for: Built the API with Flask" });
    expect(field).toHaveFocus();
    expect(field).toHaveValue(safe.effective_text);
    expect(field).toHaveAccessibleDescription(/checked against your original bullet/);
    expect(await axe(container)).toHaveNoViolations();

    await userEvent.clear(field);
    await userEvent.type(field, `  ${MY_TEXT}  `);
    await userEvent.click(screen.getByRole("button", { name: "Save your text: Built the API with Flask" }));

    await waitFor(() => expect(screen.queryByRole("textbox")).toBeNull());
    const put = calls.find((c) => c.method === "PUT");
    expect(put?.url).toBe("/tailored/t1/bullets/b1/edit");
    expect(editBody(put)).toEqual({ text: MY_TEXT });

    const li = screen.getByText("Source: b1").closest("li")!;
    expect(li).toHaveClass("is-flagged");
    expect(within(li).getByText("Edited by you")).toBeInTheDocument();
    expect(li).toHaveTextContent(
      "Not backed by your original bullet: numbers: number '900' is not in the source; skills: skill 'Terraform' is not in the source",
    );
    expect(within(li).getByText(/Your text is exported as written/)).toBeInTheDocument();
    expect(li.querySelector("ins")).toHaveTextContent("added: and Terraform for 900 users");
    // Accept/reject is replaced by edit + revert for an edited bullet.
    expect(within(li).queryByRole("button", { name: /Accept change/ })).toBeNull();
    expect(
      within(li).getByRole("button", { name: "Revert to generated text: Built the API with Flask" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(
      "Saved your text for b1. Warning: numbers: number '900' is not in the source",
    );
    expect(screen.getByText(/Edited by you: 1 \(with warnings: 1\) · Edits saved: 1/)).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Edit text: Built the API with Flask" })).toHaveFocus(),
    );
    expect(await axe(container)).toHaveNoViolations();
  });

  it("Escape and Cancel close the editor without saving and return focus", async () => {
    const { calls } = mockFetch([{ path: "/tailored/t1/diff", body: initial }]);
    renderApp("/tailored/t1/review");
    await userEvent.click(await screen.findByRole("button", { name: "Edit text: Kept the third thing" }));
    const field = screen.getByRole("textbox", { name: "Your text for: Kept the third thing" });
    await userEvent.type(field, " changed");
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("textbox")).toBeNull();
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Edit text: Kept the third thing" })).toHaveFocus(),
    );
    expect(screen.getByRole("status")).toHaveTextContent("Edit cancelled.");

    await userEvent.keyboard("{Enter}");
    expect(screen.getByRole("textbox")).toHaveValue("Kept the third thing");
    await userEvent.click(screen.getByRole("button", { name: "Cancel editing: Kept the third thing" }));
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(calls.filter((c) => c.method !== "GET")).toHaveLength(0);
  });

  it("rejects empty text with an inline, described error and sends nothing", async () => {
    const { calls } = mockFetch([{ path: "/tailored/t1/diff", body: initial }]);
    renderApp("/tailored/t1/review");
    await userEvent.click(await screen.findByRole("button", { name: "Edit text: Built the API with Flask" }));
    const field = screen.getByRole("textbox");
    await userEvent.clear(field);
    await userEvent.type(field, "   ");
    await userEvent.keyboard("{Enter}"); // newline in the textarea, not a submit
    await userEvent.click(screen.getByRole("button", { name: /^Save/ }));
    expect(field).toHaveAttribute("aria-invalid", "true");
    expect(field).toHaveAccessibleDescription(/Enter the text for this bullet, or cancel\./);
    expect(field).toHaveFocus();
    expect(calls.filter((c) => c.method !== "GET")).toHaveLength(0);
  });

  it("keeps the editor open and shows an alert when saving fails", async () => {
    mockFetch([
      { path: "/tailored/t1/diff", body: initial },
      { method: "PUT", path: "/tailored/t1/bullets/b1/edit", status: 404, body: { detail: "Bullet not found in this resume." } },
    ]);
    renderApp("/tailored/t1/review");
    await userEvent.click(await screen.findByRole("button", { name: "Edit text: Built the API with Flask" }));
    await userEvent.type(screen.getByRole("textbox"), " today");
    await userEvent.click(screen.getByRole("button", { name: /^Save/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not save: Bullet not found in this resume.");
    expect(screen.getByRole("textbox")).toHaveValue(`${safe.effective_text} today`);
  });

  it("reverts an edited bullet to the generated text", async () => {
    const { calls } = mockFetch([
      { path: "/tailored/t1/diff", body: diff([editedWithWarnings, flagged, same]) },
      { method: "DELETE", path: "/tailored/t1/bullets/b1/edit", body: { ...initial, edit_count: 1 } },
    ]);
    renderApp("/tailored/t1/review");
    await userEvent.click(
      await screen.findByRole("button", { name: "Revert to generated text: Built the API with Flask" }),
    );
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Reverted b1 to the generated text."));
    expect(calls.find((c) => c.method === "DELETE")?.url).toBe("/tailored/t1/bullets/b1/edit");
    const li = screen.getByText("Source: b1").closest("li")!;
    expect(within(li).queryByText("Edited by you")).toBeNull();
    expect(within(li).getByText("Rephrased")).toBeInTheDocument();
    expect(within(li).getByRole("button", { name: "Edit text: Built the API with Flask" })).toHaveFocus();
  });

  it("the summary has no edit button", async () => {
    const summary: Item = { ...same, bullet_id: "summary", source_bullet_id: "summary", original_text: "Engineer." };
    mockFetch([{ path: "/tailored/t1/diff", body: { ...initial, summary } }]);
    renderApp("/tailored/t1/review");
    const li = (await screen.findByText("Summary", { selector: "strong" })).closest("li")!;
    expect(within(li).queryByRole("button")).toBeNull();
  });
});
