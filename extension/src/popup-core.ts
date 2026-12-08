import { MIN_WORDS, extractJobText, type CapturedPage } from "./extract";
import type { Settings } from "./settings";

export { MIN_WORDS };

export class CaptureError extends Error {}

export function wordCount(text: string): number {
  return text.trim() ? text.trim().split(/\s+/).length : 0;
}

/** Run the extractor in the active tab (selection first, else the main JD text). */
export async function capturePage(): Promise<CapturedPage> {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab?.id) throw new CaptureError("No active tab to read.");
  let results: chrome.scripting.InjectionResult<CapturedPage>[];
  try {
    results = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: extractJobText,
    });
  } catch {
    throw new CaptureError(
      "This page cannot be read (browser pages and the web store are off limits). Open a job posting and try again.",
    );
  }
  const page = results[0]?.result;
  if (!page) throw new CaptureError("Could not read this page.");
  return page;
}

export interface DraftPayload {
  jd_text: string;
  title?: string;
  url?: string;
}

/** No whitespace or control characters anywhere in the URL. */
function isCleanUrl(url: string): boolean {
  for (const ch of url) {
    const c = ch.codePointAt(0) ?? 0;
    if (c <= 0x20 || (c >= 0x7f && c <= 0x9f) || /\s/.test(ch)) return false;
  }
  return true;
}

export function buildPayload(page: CapturedPage): DraftPayload {
  const payload: DraftPayload = { jd_text: page.text };
  const title = page.title.slice(0, 200).trim();
  if (title) payload.title = title;
  if (/^https?:\/\//i.test(page.url) && page.url.length <= 500 && isCleanUrl(page.url)) {
    payload.url = page.url;
  }
  return payload;
}

export async function postDraft(backendUrl: string, payload: DraftPayload): Promise<string> {
  let res: Response;
  try {
    res = await fetch(`${backendUrl}/jobs/drafts`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-RT-Client": "extension" },
      body: JSON.stringify(payload),
    });
  } catch {
    throw new CaptureError(
      `Cannot reach the Resume Tailor backend at ${backendUrl}. Is it running? You can change the address in Settings.`,
    );
  }
  if (!res.ok) {
    let detail = "";
    try {
      const body = (await res.json()) as { detail?: unknown };
      if (typeof body.detail === "string") detail = body.detail;
    } catch {
      /* non-JSON error body */
    }
    throw new CaptureError(detail || `The backend rejected the job (HTTP ${res.status}).`);
  }
  const data = (await res.json()) as { draft_id?: unknown };
  if (typeof data.draft_id !== "string") throw new CaptureError("Unexpected response from the backend.");
  return data.draft_id;
}

export function draftUrl(settings: Settings, draftId: string): string {
  return `${settings.appUrl}/jobs/new?draft=${encodeURIComponent(draftId)}`;
}

/** Wire the popup DOM: capture on open, send on click. */
export async function initPopup(
  doc: Document,
  load: () => Promise<Settings>,
  close: () => void = () => window.close(),
): Promise<void> {
  const $ = <T extends HTMLElement>(id: string): T => doc.getElementById(id) as T;
  const status = $("status");
  const errorBox = $("error");
  const result = $("result");
  const send = $<HTMLButtonElement>("send");

  const fail = (message: string) => {
    status.textContent = "";
    errorBox.textContent = message;
    errorBox.hidden = false;
    send.disabled = true;
  };

  let page: CapturedPage;
  try {
    page = await capturePage();
  } catch (err) {
    fail(err instanceof Error ? err.message : "Could not read this page.");
    return;
  }

  const words = wordCount(page.text);
  $("source").textContent = page.fromSelection ? "Using your selected text." : "Using the main text of this page.";
  $("count").textContent = `${words} ${words === 1 ? "word" : "words"}`;
  $("preview").textContent = page.text.slice(0, 600) + (page.text.length > 600 ? "…" : "");
  result.hidden = false;

  if (words < MIN_WORDS) {
    fail(
      `Only ${words} ${words === 1 ? "word" : "words"} found; at least ${MIN_WORDS} are needed. Select the job description on the page and try again.`,
    );
    return;
  }
  status.textContent = "Ready to send.";
  send.disabled = false;
  send.focus();

  send.addEventListener("click", () => {
    void (async () => {
      send.disabled = true;
      errorBox.hidden = true;
      status.textContent = "Sending…";
      try {
        const settings = await load();
        const id = await postDraft(settings.backendUrl, buildPayload(page));
        await chrome.tabs.create({ url: draftUrl(settings, id) });
        status.textContent = "Sent. Opening Resume Tailor…";
        close();
      } catch (err) {
        fail(err instanceof Error ? err.message : "Something went wrong.");
        send.disabled = false;
      }
    })();
  });
}
