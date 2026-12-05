import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { chromium, expect, test, type BrowserContext } from "@playwright/test";

const DIST = resolve(import.meta.dirname, "../dist");
const BACKEND = "http://localhost:8010";
// The job page is served from the backend origin by request interception (never reaching the
// backend): the manifest only grants host access to localhost:8010, so the unmodified extension
// can read pages from that origin and from nowhere else.
const JOB_URL = `${BACKEND}/__e2e__/job.html`;

const JD_SENTENCES = [
  "Senior Platform Engineer at Acme Synthetic Corp (fictional test posting).",
  "You will design and operate distributed data pipelines using Python, Kubernetes and PostgreSQL.",
  "Responsibilities include mentoring engineers, improving observability, and owning on-call rotations.",
  "Requirements: five years of backend experience, strong SQL, and clear written communication skills.",
  "Nice to have: Terraform, event streaming, and experience with regulated data environments.",
  "We offer flexible hours, a learning budget, and a collaborative remote-first engineering culture.",
];
const JD_MARKER = "Senior Platform Engineer at Acme Synthetic Corp";
const JOB_HTML = `<!doctype html><html><head><title>Senior Platform Engineer - Acme Synthetic</title></head>
<body><nav>Home Careers About</nav>
<main class="job-description"><h1>Senior Platform Engineer</h1>
${JD_SENTENCES.map((s) => `<p>${s}</p>`).join("\n")}</main>
<footer>Copyright Acme Synthetic</footer></body></html>`;

let context: BrowserContext;
let userDataDir: string;

test.beforeAll(async () => {
  expect(existsSync(join(DIST, "manifest.json")), "run `npm run build` first").toBe(true);
  userDataDir = mkdtempSync(join(tmpdir(), "rt-ext-e2e-"));
  // Extensions need Chromium's "new" headless mode, which is what `channel: "chromium"` selects
  // (the default headless shell cannot load extensions).
  context = await chromium.launchPersistentContext(userDataDir, {
    channel: "chromium",
    headless: true,
    args: [`--disable-extensions-except=${DIST}`, `--load-extension=${DIST}`],
  });
});

test.afterAll(async () => {
  await context?.close();
  if (userDataDir) rmSync(userDataDir, { recursive: true, force: true });
});

async function extensionId(): Promise<string> {
  // The extension has no background worker, so its id is read from chrome://extensions state.
  // Service workers are checked first in case one is added later.
  const [worker] = context.serviceWorkers();
  if (worker) return new URL(worker.url()).host;
  const page = await context.newPage();
  try {
    await page.goto("chrome://extensions/");
    let id = "";
    await expect
      .poll(async () => {
        id = await page.evaluate(async () => {
          const info = await (
            globalThis as unknown as {
              chrome: { developerPrivate: { getExtensionsInfo: () => Promise<{ id: string; name: string }[]> } };
            }
          ).chrome.developerPrivate.getExtensionsInfo();
          return info.find((e) => e.name.startsWith("Resume Tailor"))?.id ?? "";
        });
        return id;
      }, { message: "extension id" })
      .not.toBe("");
    return id;
  } finally {
    await page.close();
  }
}

const escapeRegExp = (v: string): string => v.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

// eslint-disable-next-line no-empty-pattern -- Playwright requires a destructured first argument
test("sends the job page text to the app and opens /jobs/new pre-filled", async ({}, testInfo) => {
  // Trace + screenshots are kept in test-results only when the test fails.
  await context.tracing.start({ screenshots: true, snapshots: true });
  try {
    await sendJobFlow();
    await context.tracing.stop();
  } catch (err) {
    for (const [i, page] of context.pages().entries()) {
      await page.screenshot({ path: testInfo.outputPath(`failure-${i}.png`) }).catch(() => undefined);
    }
    await context.tracing.stop({ path: testInfo.outputPath("trace.zip") }).catch(() => undefined);
    throw err;
  }
});

async function sendJobFlow(): Promise<void> {
  await context.route(JOB_URL, (route) => route.fulfill({ contentType: "text/html", body: JOB_HTML }));

  // The popup closes itself after sending, so the response body is no longer readable by then:
  // record the request payload and status only (the draft id is checked via the opened URL).
  const drafts: { status: number; request: { jd_text: string; title?: string; url?: string } }[] = [];
  context.on("response", (res) => {
    const req = res.request();
    if (res.url() === `${BACKEND}/jobs/drafts` && req.method() === "POST") {
      drafts.push({ status: res.status(), request: req.postDataJSON() });
    }
  });

  const job = await context.newPage();
  await job.goto(JOB_URL);
  await expect(job.locator("h1")).toHaveText("Senior Platform Engineer");

  const id = await extensionId();
  expect(id).toMatch(/^[a-p]{32}$/);

  // Targeting the job tab. A real toolbar click opens popup.html as a bubble attached to the
  // active tab; Playwright cannot click the toolbar, so popup.html is opened as a normal tab
  // instead. There chrome.tabs.query({active, currentWindow}) would return the popup tab itself,
  // so the harness (not the extension) finds the job tab's id from an extension page and
  // overrides that single query in the popup page before its scripts run.
  // NOT covered: that the real toolbar click targets the active tab (the harness redirects that
  // query), so this must be checked manually in a headed browser.
  const helper = await context.newPage();
  let jobTabId: number | null;
  try {
    await helper.goto(`chrome-extension://${id}/options.html`);
    jobTabId = await helper.evaluate(async (url) => {
      const tabs = await chrome.tabs.query({ url });
      return tabs[0]?.id ?? null;
    }, JOB_URL);
  } finally {
    await helper.close();
  }
  expect(jobTabId, "job tab visible to the extension (host permission)").not.toBeNull();

  const popup = await context.newPage();
  await popup.addInitScript((tabId) => {
    const tabs = chrome.tabs;
    const original = tabs.query.bind(tabs) as (q: chrome.tabs.QueryInfo) => Promise<chrome.tabs.Tab[]>;
    (tabs as { query: unknown }).query = async (q: chrome.tabs.QueryInfo) =>
      q.active && q.currentWindow
        ? original({}).then((all) => all.filter((t) => t.id === tabId))
        : original(q);
  }, jobTabId);
  await popup.goto(`chrome-extension://${id}/popup.html`);

  const send = popup.getByRole("button", { name: "Send this job to Resume Tailor" });
  await expect(popup.locator("#status")).toHaveText("Ready to send.");
  await expect(popup.locator("#preview")).toContainText(JD_MARKER);
  await expect(send).toBeEnabled();

  const appPage = context.waitForEvent("page", { predicate: (p) => p.url().includes("/jobs/new") });
  await send.click();
  const app = await appPage;
  await app.waitForLoadState("domcontentloaded");

  // The backend received and stored the draft...
  await expect.poll(() => drafts.length).toBe(1);
  const draft = drafts[0];
  expect(draft?.status).toBe(200);
  expect(draft?.request.jd_text).toContain(JD_MARKER);
  expect(draft?.request.title).toBe("Senior Platform Engineer - Acme Synthetic");
  expect(draft?.request.url).toBe(JOB_URL);

  // ...the app opened at the right URL...
  expect(new URL(app.url()).origin).toBe("http://localhost:5174");
  expect(new URL(app.url()).pathname).toBe("/jobs/new");
  expect(new URL(app.url()).searchParams.get("draft")).toMatch(/^[\w-]{8,}$/);

  // ...and the form is pre-filled from the draft.
  await expect(app.getByLabel("Job description")).toHaveValue(new RegExp(escapeRegExp(JD_SENTENCES[1]!)));
  await expect(app.getByLabel("Job description")).toHaveValue(new RegExp(escapeRegExp(JD_MARKER)));
  await expect(app.getByLabel("Job title (optional)")).toHaveValue("Senior Platform Engineer - Acme Synthetic");
  await expect(app.getByLabel("Job URL (optional)")).toHaveValue(JOB_URL);
}
