export const MAX_CHARS = 20_000;
export const MIN_WORDS = 50;

export interface CapturedPage {
  text: string;
  title: string;
  url: string;
  fromSelection: boolean;
}

/**
 * Pull the job description out of a page. Pure: it only reads `doc`.
 *
 * This function is serialised and injected into the page by `chrome.scripting.executeScript`,
 * so it MUST be self-contained: no references to module-level values or imports.
 */
export function extractJobText(doc: Document = document): CapturedPage {
  const cap = 20000;
  const minWords = 50;
  const strip = new Set([
    "NAV", "HEADER", "FOOTER", "ASIDE", "SCRIPT", "STYLE", "NOSCRIPT", "FORM",
    "TEMPLATE", "SVG", "IFRAME", "BUTTON", "SELECT", "OPTION", "TEXTAREA", "INPUT",
  ]);
  const block = new Set([
    "P", "DIV", "LI", "UL", "OL", "BR", "H1", "H2", "H3", "H4", "H5", "H6", "SECTION",
    "ARTICLE", "MAIN", "TR", "TABLE", "BLOCKQUOTE", "PRE", "DT", "DD", "DL",
  ]);

  const finish = (raw: string): string => {
    const lines = raw
      .replace(/\r/g, "")
      .split("\n")
      .map((l) => l.replace(/[^\S\n]+/g, " ").trim());
    const text = lines.join("\n").replace(/\n{3,}/g, "\n\n").trim();
    return text.length > cap ? text.slice(0, cap).trimEnd() : text;
  };
  const words = (t: string): number => (t.trim() ? t.trim().split(/\s+/).length : 0);

  const walk = (node: Node): string => {
    if (node.nodeType === 3) return node.textContent ?? "";
    if (node.nodeType !== 1) return "";
    const el = node as Element;
    const tag = el.tagName.toUpperCase();
    if (strip.has(tag) || el.hasAttribute("hidden") || el.getAttribute("aria-hidden") === "true") {
      return "";
    }
    const inner = Array.from(el.childNodes).map(walk).join("");
    return block.has(tag) ? `\n${inner}\n` : inner;
  };
  const textOf = (el: Element): string => finish(walk(el));

  const title = (doc.title ?? "").trim();
  const url = doc.location?.href ?? "";

  const selected = (doc.getSelection?.()?.toString() ?? "").trim();
  if (selected) {
    return { text: finish(selected), title, url, fromSelection: true };
  }

  const best = (els: Element[]): string => {
    let top = "";
    let topWords = 0;
    for (const el of els) {
      const t = textOf(el);
      const w = words(t);
      if (w > topWords) {
        top = t;
        topWords = w;
      }
    }
    return topWords >= minWords ? top : "";
  };

  const semantic = Array.from(doc.querySelectorAll("main, article, [role='main']"));
  const hinted = Array.from(doc.querySelectorAll("[class], [id]")).filter((el) =>
    /job|description|posting/i.test(`${el.getAttribute("id") ?? ""} ${el.getAttribute("class") ?? ""}`),
  );
  let text = best(semantic) || best(hinted);
  if (!text && doc.body) text = textOf(doc.body);
  return { text, title, url, fromSelection: false };
}
