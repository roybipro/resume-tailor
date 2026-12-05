import { defineConfig } from "@playwright/test";

// Real-browser test of the built extension (extension/dist) against the real backend and web app.
// The backend runs on 8010 and the web dev server on 5174: both are pinned by the extension's
// manifest (host_permissions) and default settings, so they cannot be moved.
const databaseUrl =
  process.env.E2E_DATABASE_URL ?? "postgresql+psycopg://resume:resume@localhost:5434/resume_tailor_test_d";

export default defineConfig({
  testDir: "./e2e",
  timeout: 60_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [["list"], ["github"]] : "list",
  webServer: [
    {
      command: "uv run alembic upgrade head && uv run uvicorn app.main:app --port 8010",
      cwd: "../backend",
      url: "http://localhost:8010/health",
      env: { RT_DATABASE_URL: databaseUrl },
      // Never reuse: an already-running backend would ignore E2E_DATABASE_URL and the test could
      // write drafts to a developer's real database. If 8010 is bound, Playwright fails clearly.
      reuseExistingServer: false,
      stdout: "pipe",
      stderr: "pipe",
      timeout: 120_000,
    },
    {
      command: "npm run dev -- --strictPort",
      cwd: "../web",
      url: "http://localhost:5174",
      // Reusing a running web dev server is harmless: it only proxies /api to the backend above.
      reuseExistingServer: !process.env.CI,
      stdout: "pipe",
      stderr: "pipe",
      timeout: 120_000,
    },
  ],
});
