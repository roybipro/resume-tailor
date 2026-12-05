import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { extractJobText } from "../src/extract";

function load(name: string): Document {
  const html = readFileSync(join(__dirname, "fixtures", name), "utf-8");
  return new DOMParser().parseFromString(html, "text/html");
}

describe("extractJobText", () => {
  it("extracts the posting from a job board page and drops nav, sidebar, forms and scripts", () => {
    const page = extractJobText(load("jobboard.html"));
    expect(page.fromSelection).toBe(false);
    expect(page.title).toBe("Senior Backend Engineer - Acme Jobs");
    expect(page.text).toContain("Senior Backend Engineer to design");
    expect(page.text).toContain("5+ years of experience with Python or Go");
    expect(page.text).toContain("\n");
    for (const noise of ["HEADER_NOISE", "NAV_NOISE", "SIDEBAR_NOISE", "FOOTER_NOISE", "FORM_NOISE", "SHOULD_NOT_APPEAR", "color:red"]) {
      expect(page.text).not.toContain(noise);
    }
    expect(page.text).not.toMatch(/ {2,}/);
  });

  it("prefers <main>/<article> over surrounding page chrome", () => {
    const page = extractJobText(load("article.html"));
    expect(page.text).toContain("Requirements");
    expect(page.text).not.toContain("MENU_NOISE");
    expect(page.text).not.toContain("COOKIE_NOISE");
  });

  it("prefers the user's selection when there is one", () => {
    document.body.innerHTML = readFileSync(join(__dirname, "fixtures", "selection.html"), "utf-8")
      .replace(/^[\s\S]*<body>/, "")
      .replace(/<\/body>[\s\S]*$/, "");
    document.title = "Selection page";
    const range = document.createRange();
    range.selectNodeContents(document.getElementById("chosen") as Element);
    const sel = window.getSelection();
    sel?.removeAllRanges();
    sel?.addRange(range);
    const page = extractJobText(document);
    expect(page.fromSelection).toBe(true);
    expect(page.text).toBe("Only this selected paragraph matters.");
    sel?.removeAllRanges();
    const withoutSelection = extractJobText(document);
    expect(withoutSelection.fromSelection).toBe(false);
    expect(withoutSelection.text).toContain("Main content should lose");
  });

  it("caps very long pages at 20,000 characters", () => {
    const page = extractJobText(load("long.html"));
    expect(page.text.length).toBeLessThanOrEqual(20_000);
    expect(page.text.length).toBeGreaterThan(19_000);
  });

  it("is self-contained so it can be injected into a page", () => {
    // Serialised source must not reference module-level bindings.
    const rebuilt = new Function(`return (${extractJobText.toString()})`)() as typeof extractJobText;
    expect(rebuilt(load("article.html")).text).toContain("Requirements");
  });
});
