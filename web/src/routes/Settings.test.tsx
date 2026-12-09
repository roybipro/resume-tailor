import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { axe, mockFetch, renderApp } from "../test-utils";

describe("Settings", () => {
  it("is linked from the nav, explains privacy and passes axe", async () => {
    mockFetch([]);
    const { container } = renderApp("/settings");
    expect(await screen.findByRole("heading", { level: 1, name: /settings & privacy/i })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Settings" })).toHaveAttribute("href", "/settings");
    expect(await axe(container)).toHaveNoViolations();
  });

  it("keeps the button disabled until DELETE is typed exactly", async () => {
    mockFetch([]);
    const user = userEvent.setup();
    renderApp("/settings");
    const button = await screen.findByRole("button", { name: "Delete all my data" });
    const input = screen.getByLabelText(/type delete to confirm/i);
    expect(button).toBeDisabled();
    await user.type(input, "delete");
    expect(button).toBeDisabled();
    await user.clear(input);
    await user.type(input, "DELETE");
    expect(button).toBeEnabled();
  });

  it("deletes everything, then goes to onboarding", async () => {
    const { calls } = mockFetch([{ method: "DELETE", path: "/me", status: 200, body: null }]);
    const user = userEvent.setup();
    renderApp("/settings");
    await user.type(await screen.findByLabelText(/type delete to confirm/i), "DELETE");
    await user.click(screen.getByRole("button", { name: "Delete all my data" }));
    expect(await screen.findByRole("heading", { level: 1, name: /upload|resume/i })).toBeInTheDocument();
    expect(calls.filter((c) => c.method === "DELETE").map((c) => c.url)).toEqual(["/me"]);
  });

  it("shows an alert and stays on the page when deletion fails", async () => {
    mockFetch([{ method: "DELETE", path: "/me", status: 500, body: { detail: "disk on fire" } }]);
    const user = userEvent.setup();
    const { container } = renderApp("/settings");
    await user.type(await screen.findByLabelText(/type delete to confirm/i), "DELETE");
    await user.click(screen.getByRole("button", { name: "Delete all my data" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/disk on fire/);
    expect(screen.getByRole("heading", { level: 1, name: /settings & privacy/i })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: "Delete all my data" })).toBeEnabled());
    expect(await axe(container)).toHaveNoViolations();
  });
});
