# Resume Tailor

Generate a job-specific, ATS-friendly resume from a verified master profile and a pasted job description — with **no invented claims**. Every bullet in the output cites the profile bullet it came from, and anything that can't be traced back is reverted or flagged.

> Status: `v2.0.0-beta.2` (prerelease). Everything is tested offline with a deterministic fake LLM provider; a live-model run is opt-in and has not been made yet. See [docs/PLAN.md](docs/PLAN.md) for milestones and status, [docs/EVAL.md](docs/EVAL.md) for results against the PRD metrics, and [docs/AGENT_LOG.md](docs/AGENT_LOG.md) for progress.

## Quick start

Prerequisites: [uv](https://docs.astral.sh/uv/), Node 20.19+, Docker, [Typst](https://typst.app/) (needed for PDF export from M5).

```bash
# 1. Database (Postgres 16 + pgvector on localhost:5434)
docker compose up -d db

# 2. Backend (http://localhost:8010)
cd backend
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:app --port 8010 --reload

# 3. Web (http://localhost:5174)
cd ../web
npm install
npm run dev
```

Copy `.env.example` to `.env` to override any `RT_*` setting. The default LLM provider is `fake`; no API key is needed to run or test.

Tests and checks:

```bash
cd backend && uv run pytest -q && uv run ruff check . && uv run mypy app
cd web && npm run lint && npm run typecheck && npm test
```

Web app routes: `/` dashboard, `/onboarding` upload, `/profiles/:id` profile editor, `/jobs/new` analyze a JD and tailor, `/tailored/:id` preview and PDF export. The dev server proxies `/api` to the backend.

After changing backend schemas, regenerate the web types:

```bash
cd backend && uv run python scripts/export_openapi.py   # writes web/src/api/openapi.json
cd ../web && npm run gen:api                            # writes web/src/api/schema.d.ts
```

Or use `make db-up`, `make backend-dev`, `make web-dev`, `make test`, `make lint`.

## Fonts (PDF export)

PDFs are rendered by Typst using the machine's system fonts. Latin text uses the template font
(New Computer Modern, bundled with Typst, or a sans family for `modern`); Chinese, Japanese,
Korean and emoji glyphs fall back, per glyph, to the first installed font from the list in
`backend/app/render/templates/fonts.typ`. Without a CJK or emoji font those characters are
dropped or shown as boxes.

- Debian/Ubuntu: `sudo apt-get install fonts-noto-cjk fonts-noto-color-emoji`
- macOS: PingFang, Hiragino, Apple SD Gothic Neo and Apple Color Emoji are built in.
- Windows: Microsoft YaHei, Yu Gothic, Malgun Gothic and Segoe UI Emoji are built in.
- Anything else: put `.ttf`/`.otf` files in a directory and set `RT_FONT_PATHS` (os.pathsep
  separated, `:` on Linux/macOS); these are passed to Typst as `--font-path` in addition to the
  system fonts.

Renders are byte-identical for the same input on the same machine (fixed creation timestamp).
Across machines the embedded fonts differ with what is installed, so the bytes can differ.
Check what Typst sees with `typst fonts`. Tests for CJK/emoji skip when no such font exists; set
`RT_REQUIRE_CJK_FONTS=1` (as CI does) to make them fail instead.

## Browser extension

`extension/` is a Manifest V3 Chrome extension that sends the job description on the current page to your local app (FR-15). Permissions are minimal: `activeTab`, `scripting`, `storage`, and host access to `localhost`/`127.0.0.1` only. The page text is read only when you click the toolbar button; the backend never fetches the page URL.

```bash
cd extension && npm ci && npm run build      # outputs extension/dist/
```

1. Open `chrome://extensions`, enable Developer mode, choose Load unpacked, and select `extension/dist`.
2. Start the backend and web app, open a job posting, select the job description (optional; otherwise the main text of the page is used), click the extension icon, check the preview, and press "Send this job to Resume Tailor". The app opens at `/jobs/new` with the form pre-filled; imported drafts expire after 24 hours.
3. Settings (right-click the icon, Options): backend URL (default `http://localhost:8010`) and app URL (default `http://localhost:5174`). 

The backend's CORS policy only allows the web app origins (`RT_CORS_ORIGINS`); no extension origin is granted. In Chrome (Manifest V3), extension pages such as the popup and options page can fetch any origin listed in `host_permissions` without CORS, so the manifest's `host_permissions` (`http://localhost:8010/*`, `http://127.0.0.1:8010/*`) are what grant access. Firefox and other browsers may treat extension fetches differently and could need a CORS allowance; that is intentionally not provided here. The backend URL must be `http://localhost:8010` or `http://127.0.0.1:8010`; to use another port or host, edit `host_permissions` and `connect-src` in `extension/public/manifest.json` and rebuild. Imported drafts are single-use: the first successful read deletes them (max 50 stored).

### Extension end-to-end test

`extension/e2e/send-job.spec.ts` loads the built extension in Playwright Chromium (new headless mode, `channel: "chromium"`; pinned `@playwright/test` 1.65.0 matches Chromium build 1254), serves a synthetic job posting, clicks "Send this job to Resume Tailor" in the popup, and asserts that the real backend stored the draft and the real web app opens `/jobs/new?draft=...` pre-filled.

```bash
cd backend && uv sync --frozen && cd ../web && npm ci && cd ../extension && npm ci
npx playwright install chromium     # once, if the browser is not installed yet
npm run build && npm run test:e2e
```

Playwright starts the backend (running `alembic upgrade head` first) on port 8010 and `npm run dev` for the web app on 5174 (a running web dev server is reused; a running backend is never reused, so stop `make backend-dev` first or the run fails because port 8010 is taken; this keeps the test off your real database). Postgres must be up (`make db-up`) and the test database must exist: it defaults to `resume_tailor_test_d` on localhost:5434, so create it once with `docker compose exec db createdb -U resume resume_tailor_test_d` (or `psql ... -c 'create database resume_tailor_test_d'`), or point `E2E_DATABASE_URL` at another empty database. On failure, a trace (`npx playwright show-trace`) and screenshots are written to `extension/test-results/`. Harness notes: three job pages are open and one (neither the first nor the last) is brought to the front; the popup is then opened with `chrome.action.openPopup()` on that window, which shows the same popup bubble a toolbar click does, so the extension's own unmodified `chrome.tabs.query({active, currentWindow})` picks the tab. The test checks the popup first follows a decoy tab, then that the draft the backend stores comes from the front tab only. Playwright cannot click the browser toolbar itself and does not expose the bubble as a page, so the popup is read and its Send button clicked through `chrome.extension.getViews` from an extension page. Job pages are served by request interception under `http://localhost:8010/__e2e__/` because the manifest only grants host access to that origin. CI runs this as the `extension-e2e` job.

## Evaluation

The pipeline is scored against the PRD success metrics (time to PDF, unsupported claims, must-have coverage vs the original resume, ATS re-extraction, JD analysis precision/recall) on a 20-JD synthetic corpus (`eval/corpus.json`):

```bash
cd backend && uv run python scripts/eval_report.py [--provider fake] [--out ../docs/EVAL.md]
```

Results: [docs/EVAL.md](docs/EVAL.md). The script exits non-zero only if an MVP-target metric fails; `--provider anthropic|ollama` call a real LLM and must be chosen explicitly.

## Docs

- [Product requirements](docs/PRD.md)
- [Build plan & architecture](docs/PLAN.md)
- [Agent log](docs/AGENT_LOG.md)
- [Evaluation results](docs/EVAL.md)
- [Research write-up](docs/RESEARCH.md)
- [MVP acceptance results](docs/ACCEPTANCE.md) (regenerate with `cd backend && uv run python scripts/acceptance_report.py`); opt-in live run against a real model: `RT_ACCEPTANCE_PROVIDER=anthropic uv run --extra anthropic python scripts/acceptance_report.py` (needs `ANTHROPIC_API_KEY`, writes `docs/ACCEPTANCE_LIVE.md`), live tests: `uv run --extra anthropic pytest -m live`

## License

MIT — see [LICENSE](LICENSE).
