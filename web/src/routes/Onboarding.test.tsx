import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { emptyProfile, mockFetch, renderApp, axe } from "../test-utils";

function file(name: string, size: number, type = "application/pdf") {
  const f = new File(["x"], name, { type });
  Object.defineProperty(f, "size", { value: size });
  return f;
}

describe("Onboarding", () => {
  it("rejects a file over 5 MB client-side without calling the API", async () => {
    const { fn } = mockFetch([]);
    const { container } = renderApp("/onboarding");
    await userEvent.upload(screen.getByLabelText(/choose a file/i), file("big.pdf", 6 * 1024 * 1024));
    expect(await screen.findByRole("alert")).toHaveTextContent(/limit is 5 MB/i);
    expect(fn).not.toHaveBeenCalled();
    expect(screen.getByRole("link", { name: /enter your profile manually/i })).toBeInTheDocument();
    expect(await axe(container)).toHaveNoViolations();
  });

  it("rejects an unsupported file type", async () => {
    const { fn } = mockFetch([]);
    renderApp("/onboarding");
    const user = userEvent.setup({ applyAccept: false });
    await user.upload(screen.getByLabelText(/choose a file/i), file("notes.txt", 100, "text/plain"));
    expect(await screen.findByRole("alert")).toHaveTextContent(/unsupported file type/i);
    expect(fn).not.toHaveBeenCalled();
  });

  it("parses a file and opens the review screen", async () => {
    const { calls } = mockFetch([
      {
        method: "POST",
        path: "/profiles/parse",
        body: { upload_id: "a".repeat(32), profile: emptyProfile, warnings: ["Check dates"] },
      },
    ]);
    renderApp("/onboarding");
    await userEvent.upload(screen.getByLabelText(/choose a file/i), file("cv.pdf", 1000));
    expect(
      await screen.findByRole("heading", { level: 1, name: /review your new profile/i }),
    ).toBeInTheDocument();
    expect(calls[0]?.url).toBe("/profiles/parse");
    expect(calls[0]?.body).toBeInstanceOf(FormData);
    expect(screen.getByText("Check dates")).toBeInTheDocument();
    expect(screen.getByLabelText("Full name")).toHaveValue("Ada Lovelace");
  });

  it.each([
    [413, /too large/i],
    [415, /not supported/i],
    [422, /could not read text/i],
  ])("shows a friendly message for %i and offers manual entry", async (status, message) => {
    mockFetch([{ method: "POST", path: "/profiles/parse", status, body: { detail: "nope" } }]);
    renderApp("/onboarding");
    await userEvent.upload(screen.getByLabelText(/choose a file/i), file("cv.pdf", 1000));
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    await userEvent.click(screen.getByRole("link", { name: /enter your profile manually/i }));
    await waitFor(() =>
      expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(/review your new profile/i),
    );
  });

  it("can start from a blank profile", async () => {
    mockFetch([]);
    renderApp("/onboarding");
    await userEvent.click(screen.getByRole("link", { name: /start from a blank profile/i }));
    expect(await screen.findByLabelText("Full name")).toHaveValue("");
  });
});
