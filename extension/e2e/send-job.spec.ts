import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { chromium, expect, test, type BrowserContext, type Page } from "@playwright/test";

const DIST = resolve(import.meta.dirname, "../dist");
const BACKEND = "http://localhost:8010";
// Job pages are served from the backend origin by request interception (never reaching the
// backend): the manifest only grants host access to localhost:8010, so the unmodified extension
// can read pages from that origin and from nowhere else.
const jobUrl = (slug: string): string => `${BACKEND}/__e2e__/${slug}.html`;

interface JobFixture {
  url: string;
  title: string;
  heading: string;
  marker: string;
  sentences: string[];
}

function jobFixture(slug: string, role: string, company: string, sentences: string[]): JobFixture {
  const marker = `${role} at ${company}`;
  return {
    url: jobUrl(slug),
    title: `${role} - ${company}`,
    heading: role,
    marker,
    sentences: [`${marker} (fictional test posting).`, ...sentences],
  };
}

// Three distinct postings are open at once and the popup must read whichever is the active tab.
// The target is neither the first nor the last tab opened.
const DECOY_FIRST = jobFixture("decoy-first", "Frontend Developer", "Birch Synthetic Ltd", [
  "You will build accessible user interfaces with TypeScript, React and modern CSS tooling.",
  "Responsibilities include component design, performance budgets, and close work with product designers.",
  "Requirements: three years of frontend experience, testing discipline, and attention to visual detail.",
  "Nice to have: design systems, internationalisation, and experience shipping browser extensions.",
  "We offer a four-day week option, a home office budget, and an annual team offsite.",
]);
const TARGET = jobFixture("target", "Senior Platform Engineer", "Acme Synthetic Corp", [
  "You will design and operate distributed data pipelines using Python, Kubernetes and PostgreSQL.",
  "Responsibilities include mentoring engineers, improving observability, and owning on-call rotations.",
  "Requirements: five years of backend experience, strong SQL, and clear written communication skills.",
  "Nice to have: Terraform, event streaming, and experience with regulated data environments.",
  "We offer flexible hours, a learning budget, and a collaborative remote-first engineering culture.",
]);
const DECOY_LAST = jobFixture("decoy-last", "Data Analyst", "Cedar Synthetic Inc", [
  "You will turn product and finance data into clear dashboards, forecasts and written insights.",
  "Responsibilities include stakeholder interviews, metric definitions, and maintaining reporting pipelines.",
  "Requirements: two years of analytics experience, fluent SQL, and comfort presenting to leadership.",
  "Nice to have: dbt, experimentation design, and familiarity with subscription business models.",
  "We offer hybrid working, a generous pension, and paid volunteering days every year.",
]);
const JOBS = [DECOY_FIRST, TARGET, DECOY_LAST];

const jobHtml = (job: JobFixture): string => `<!doctype html><html><head><title>${job.title}</title></head>
<body><nav>Home Careers About</nav>
<main class="job-description"><h1>${job.heading}</h1>
${job.sentences.map((s) => `<p>${s}</p>`).join("\n")}</main>
<footer>Copyright ${job.title}</footer></body></html>`;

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
test("toolbar popup sends the active tab job to the app and opens /jobs/new pre-filled", async ({}, testInfo) => {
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

// Reading and driving the real toolbar popup. chrome.action.openPopup() opens popup.html exactly as
// a toolbar click does: as the action bubble anchored to the given window, so the popup's own
// unmodified chrome.tabs.query({ active: true, currentWindow: true }) resolves to that window's
// active tab. Playwright does not expose the bubble as a Page, so it is reached from an extension
// page through chrome.extension.getViews({ type: "popup" }) (same extension origin and process).
interface PopupState {
  open: boolean;
  status: string;
  error: string;
  preview: string;
  sendEnabled: boolean;
}

async function popupState(helper: Page): Promise<PopupState> {
  return helper.evaluate(() => {
    const [view] = chrome.extension.getViews({ type: "popup" });
    if (!view) return { open: false, status: "", error: "", preview: "", sendEnabled: false };
    const doc = view.document;
    const text = (id: string): string => doc.getElementById(id)?.textContent ?? "";
    const send = doc.getElementById("send") as HTMLButtonElement | null;
    return { open: true, status: text("status"), error: text("error"), preview: text("preview"), sendEnabled: !!send && !send.disabled };
  });
}

/** Make `job` the active tab, then open the toolbar popup on its window and wait until it is ready. */
async function openPopupOn(helper: Page, job: Page, fixture: JobFixture): Promise<void> {
  await job.bringToFront();
  const active = await helper.evaluate(async () => {
    const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
    return { url: tab?.url ?? "", windowId: tab?.windowId ?? -1 };
  });
  expect(active.url, "the job page is the active tab before the toolbar action").toBe(fixture.url);
  await helper.evaluate((windowId) => chrome.action.openPopup({ windowId }), active.windowId);
  await expect.poll(() => popupState(helper), { message: "popup ready" }).toMatchObject({
    open: true,
    status: "Ready to send.",
    error: "",
    sendEnabled: true,
  });
}

interface StoredDraft {
  id: string;
  jd_text: string;
  title: string | null;
  url: string | null;
}

async function closePopup(helper: Page): Promise<void> {
  await helper.evaluate(() => chrome.extension.getViews({ type: "popup" }).forEach((v) => v.close()));
  await expect.poll(async () => (await popupState(helper)).open, { message: "popup closed" }).toBe(false);
}

async function sendJobFlow(): Promise<void> {
  await context.route(`${BACKEND}/__e2e__/*.html`, (route) => {
    const job = JOBS.find((j) => j.url === route.request().url());
    return job
      ? route.fulfill({ contentType: "text/html", body: jobHtml(job) })
      : route.fulfill({ status: 404, body: "unknown e2e page" });
  });

  // The popup bubble is not a Playwright page, so its POST /jobs/drafts is not observable here.
  // What the backend stored is observed instead: the app's one-time GET of the draft (via the web
  // dev server's /api proxy) returns the stored jd_text, title and url.
  const storedDrafts: { status: number; path: string; body: Promise<StoredDraft> }[] = [];
  context.on("response", (res) => {
    const path = new URL(res.url()).pathname;
    if (res.request().method() === "GET" && /\/jobs\/drafts\/[^/]+$/.test(path)) {
      storedDrafts.push({ status: res.status(), path, body: res.json() as Promise<StoredDraft> });
    }
  });

  const tabs = new Map<JobFixture, Page>();
  for (const fixture of JOBS) {
    const page = await context.newPage();
    await page.goto(fixture.url);
    await expect(page.locator("h1")).toHaveText(fixture.heading);
    tabs.set(fixture, page);
  }

  const id = await extensionId();
  expect(id).toMatch(/^[a-p]{32}$/);

  // An extension page in its own tab drives chrome.action and inspects the popup. It is opened
  // last (so it starts as the active tab); each openPopupOn() then brings a job tab to the front.
  const helper = await context.newPage();
  await helper.goto(`chrome-extension://${id}/options.html`);

  // Warm-up: the popup follows the active tab. With the first decoy in front it previews that
  // posting; it is closed without sending.
  await openPopupOn(helper, tabs.get(DECOY_FIRST)!, DECOY_FIRST);
  const decoyPreview = (await popupState(helper)).preview;
  expect(decoyPreview).toContain(DECOY_FIRST.marker);
  expect(decoyPreview).not.toContain(TARGET.marker);
  await closePopup(helper);

  // The real run: bring the target (the middle tab) to the front and send from the popup.
  await openPopupOn(helper, tabs.get(TARGET)!, TARGET);
  const preview = (await popupState(helper)).preview;
  expect(preview).toContain(TARGET.marker);
  for (const decoy of [DECOY_FIRST, DECOY_LAST]) expect(preview).not.toContain(decoy.marker);

  const appPage = context.waitForEvent("page", { predicate: (p) => p.url().includes("/jobs/new") });
  await helper.evaluate(() => {
    const [view] = chrome.extension.getViews({ type: "popup" });
    (view?.document.getElementById("send") as HTMLButtonElement | null)?.click();
  });
  const app = await appPage;
  await app.waitForLoadState("domcontentloaded");

  // The popup closed itself after sending...
  await expect.poll(async () => (await popupState(helper)).open, { message: "popup closed after send" }).toBe(false);

  // ...the app opened at the right URL...
  expect(new URL(app.url()).origin).toBe("http://localhost:5174");
  expect(new URL(app.url()).pathname).toBe("/jobs/new");
  const draftId = new URL(app.url()).searchParams.get("draft");
  expect(draftId).toMatch(/^[\w-]{8,}$/);

  // ...the backend stored exactly that draft, captured from the target tab only...
  await expect.poll(() => storedDrafts.length, { message: "app fetched the draft" }).toBe(1);
  const fetched = storedDrafts[0]!;
  expect(fetched.status).toBe(200);
  expect(fetched.path.endsWith(`/jobs/drafts/${draftId}`)).toBe(true);
  const stored = await fetched.body;
  expect(stored.id).toBe(draftId);
  expect(stored.jd_text).toContain(TARGET.marker);
  for (const decoy of [DECOY_FIRST, DECOY_LAST]) expect(stored.jd_text).not.toContain(decoy.marker);
  expect(stored.title).toBe(TARGET.title);
  expect(stored.url).toBe(TARGET.url);

  // ...and the form is pre-filled from the target's draft.
  const jd = app.getByLabel("Job description");
  await expect(jd).toHaveValue(new RegExp(escapeRegExp(TARGET.sentences[1]!)));
  await expect(jd).toHaveValue(new RegExp(escapeRegExp(TARGET.marker)));
  await expect(jd).not.toHaveValue(new RegExp(escapeRegExp(DECOY_FIRST.marker)));
  await expect(jd).not.toHaveValue(new RegExp(escapeRegExp(DECOY_LAST.marker)));
  await expect(app.getByLabel("Job title (optional)")).toHaveValue(TARGET.title);
  await expect(app.getByLabel("Job URL (optional)")).toHaveValue(TARGET.url);
}
