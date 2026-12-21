# Resume Tailor

Generate a job-specific, ATS-friendly resume from a verified master profile and a pasted job description — with **no invented claims**. Every bullet in the output cites the profile bullet it came from, and anything that can't be traced back is reverted or flagged.

> Status: `v2.0.0-beta.2` (prerelease). Everything is tested offline with a deterministic fake LLM provider; a live-model run is opt-in and has not been made yet. See [docs/PLAN.md](docs/PLAN.md) for milestones and status, [docs/EVAL.md](docs/EVAL.md) for results against the PRD metrics, and [docs/AGENT_LOG.md](docs/AGENT_LOG.md) for progress.

> **Status: local-only.** There is no authentication: Resume Tailor is a single-user app for your own computer. Every port binds to localhost; do not expose it on a network (no port forwarding, no `--host 0.0.0.0`, no reverse proxy). Your resume data and the optional LLM key live on your machine.

## Install with Docker

Prerequisite: Docker with Compose v2. From a clone of this repository:

```bash
docker compose up -d --build
```

Then open <http://localhost:5174>. This builds one image (web app, API, Typst and CJK/emoji fonts) and starts four services: `db` (Postgres + pgvector), `migrate` (applies database migrations, then exits), `web` (the app, with the API under `/api`, on `127.0.0.1:5174`) and `api` (the API alone on `127.0.0.1:8010`, used by the browser extension). `docker compose ps` shows their health; `docker compose down` stops them and keeps your data.

To use a real model, put the settings in a `.env` file next to `docker-compose.yml` before starting (Compose reads it):

```bash
RT_LLM_PROVIDER=anthropic
RT_ANTHROPIC_API_KEY=...        # never commit this file
```

For a local Ollama server use `RT_LLM_PROVIDER=ollama`; the containers reach it at `http://host.docker.internal:11434` by default. On first start `migrate` generates the encryption key into the `resume_tailor_keys` volume; set `RT_FERNET_KEY` in `.env` instead if you want to keep the key yourself, and see [Backups](#backups) either way. To update, `git pull` and run `docker compose up -d --build` again; migrations run automatically.

## Development setup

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

The database listens on `127.0.0.1:5434` only (not on your LAN). Its default password is `resume`; to change it, set `RT_DB_PASSWORD` before the first `docker compose up` (an existing volume keeps its old password) and use the same password in `RT_DATABASE_URL`.

The API has no login, so it only answers requests whose `Host` is in `RT_ALLOWED_HOSTS` (default: localhost, 127.0.0.1, [::1]) and rejects POST/PUT/PATCH/DELETE without an `X-RT-Client` header (the web app and extension send it); custom API clients must send it too.

Copy `.env.example` to `.env` to override any `RT_*` setting. For the Anthropic provider put `RT_ANTHROPIC_API_KEY=...` in `.env` (an exported `ANTHROPIC_API_KEY` also works). The default LLM provider is `fake`; no API key is needed to run or test.

Tests and checks: `make test` (backend pytest, web and extension vitest) and `make lint` (ruff check, `ruff format --check`, mypy, plus lint and typecheck for web and extension). Coverage: `cd backend && uv run pytest -q --cov=app` (CI requires 90%), `npm run test:coverage` in `web/` and `extension/`.

Interactive API docs (Swagger UI) are served by FastAPI at <http://localhost:8010/docs>. `GET /health` checks the database and returns `{"status":"ok","db":"ok","version":...}` (HTTP 503 with `"db":"error"` if Postgres is unreachable).

Web app routes: `/` dashboard, `/onboarding` upload, `/profiles/new` and `/profiles/:id` profile editor, `/jobs/new` analyze a JD, `/jobs/:jobId/match` match against a profile, `/tailored/:id` preview and PDF export, `/tailored/:id/review` review and verify, `/applications` and `/applications/:id` application tracker, `/cover-letters/:id` cover letter, `/settings` settings and privacy. The dev server proxies `/api` to the backend.

After changing backend schemas, regenerate the web types:

```bash
cd backend && uv run python scripts/export_openapi.py   # writes web/src/api/openapi.json
cd ../web && npm run gen:api                            # writes web/src/api/schema.d.ts
```

Or use `make db-up`, `make backend-dev`, `make web-dev`, `make test`, `make lint`.

The web app's **Settings** page ("Settings & privacy") explains what is stored locally and has a "Delete all my data" button (`DELETE /me`); a single profile can be removed from the profile editor (`DELETE /profiles/{id}`, which also deletes its uploaded file).

## Configuration

All settings are `RT_*` environment variables (or `.env`); `.env.example` lists them with comments. Defaults in parentheses.

| Variable | Meaning |
| --- | --- |
| `RT_DATABASE_URL` (`postgresql+psycopg://resume:resume@localhost:5434/resume_tailor`) | Postgres connection URL |
| `RT_LLM_PROVIDER` (`fake`) | `fake`, `anthropic` or `ollama` |
| `RT_ANTHROPIC_API_KEY` (unset) | API key for the Anthropic provider; `ANTHROPIC_API_KEY` also works |
| `RT_ANTHROPIC_MODEL` (`claude-haiku-5-5`) | Anthropic model name |
| `RT_OLLAMA_BASE_URL` (`http://localhost:11434`), `RT_OLLAMA_MODEL` (`llama3.1`) | Ollama server and model |
| `RT_FERNET_KEY` (unset) | Key for encrypting uploads and sensitive DB columns at rest; see "Encryption key" |
| `RT_FERNET_OLD_KEYS` (empty) | Previous keys, decrypt-only, for rotation |
| `RT_FERNET_KEY_FILE` (empty = `~/.config/resume-tailor/fernet.key`) | Where the auto-generated dev key is stored |
| `RT_REQUIRE_FERNET_KEY` (`false`) | Fail at startup instead of auto-generating a key |
| `RT_STORAGE_DIR` (`./storage`) | Directory for encrypted uploads |
| `RT_MAX_UPLOAD_MB` (`5`) | Maximum upload size |
| `RT_JD_RATE_LIMIT_PER_MINUTE` (`30`) | Rate limit for job-description analysis requests |
| `RT_RENDER_MAX_CONCURRENCY` (`2`) | Simultaneous PDF renders |
| `RT_FONT_PATHS` (empty) | Extra Typst font directories; see "Fonts" |
| `RT_CORS_ORIGINS` (`["http://localhost:5174"]`) | Allowed web origins (JSON list) |
| `RT_WEB_DIST` (empty) | Built web app (`web/dist`) for `uvicorn app.serve:app`, which serves it with the API under `/api`; the Docker image sets it |
| `RT_ALLOWED_HOSTS` (`["localhost","127.0.0.1","[::1]"]`) | Accepted `Host` headers (JSON list) |
| `RT_NLI_MODEL` (`cross-encoder/nli-deberta-v3-xsmall`) | NLI model for the verifier; used only with the `ml` extra and a locally cached model |
| `RT_NLI_THRESHOLD` (`0.5`) | Entailment score required to treat a claim as supported |
| `RT_VERIFIER_MODE` (`revert`) | `revert` unsupported bullets to source text, or `flag` them for review |

## Backups

Three things hold your data; back them up together and keep the key apart from the data:

- **Database:** the Docker volume `resume_tailor_pgdata` (profiles, jobs, tailored resumes; the sensitive columns are encrypted with the Fernet key). E.g. `docker compose exec db pg_dump -U resume resume_tailor > backup.sql`.
- **Storage directory:** `RT_STORAGE_DIR` (default `backend/storage`; the `resume_tailor_storage` volume in the Docker install), the encrypted uploaded resumes.
- **Fernet key:** `RT_FERNET_KEY` or the key file (`~/.config/resume-tailor/fernet.key`; `/data/keys/fernet.key` in the `resume_tailor_keys` volume in the Docker install, copy it out with `docker compose cp web:/data/keys/fernet.key ./fernet.key`). Without it neither the uploads nor the encrypted database columns can be decrypted: a database backup is useless without the key.

## Encryption key

One Fernet key (`backend/app/core/crypto.py`) encrypts, at rest:

- **Uploaded resume files** in `RT_STORAGE_DIR`.
- **Database columns** (stored as Fernet tokens in `TEXT`, migration `0010_encrypt_columns`): profile versions (`profile_versions.data`, the whole resume with name/email/phone/history, and `note`), `profiles.name` (defaults to your name), `uploads.filename`, job descriptions (`jobs.jd_text`, `jobs.analysis`, `jd_drafts.jd_text`), tailored resumes (`tailored_resumes.data`, `report`), `applications.notes`, bullet edits (`tailored_edits.text`) and cover letters (`cover_letters.data`, `report`).

**Not encrypted** (needed for listing/filtering/joins, or not personal data): IDs, foreign keys, timestamps, version numbers, statuses, upload content type and size, accept/reject decisions (bullet IDs only), SHA-256 `jobs.jd_hash`/`analysis_cache_key`, and `llm_runs` telemetry (token counts, cost, exception class names; never prompt text). Stated plainly, these also stay **plaintext** in the database:

- `jobs.title`, `jobs.company` and `jobs.url`, and the same fields on `jd_drafts`. Someone with database access can see which companies and roles you saved and when.
- `llm_runs.verifier_result`.
- `tailored_edits.verdict` and `tailored_edits.warnings`: they may quote words from your text or the JD.
- **Server and database logs** may include unencrypted bound SQL parameters (and requests/responses if you log them). Keep log verbosity low and protect the logs like the database.

Someone with database access cannot read your resume, the JD text, your notes, your bullet edits or your cover letters. SQL cannot search inside the encrypted columns; the app filters them in Python.

- **Generate:** `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
- **Set:** put it in `RT_FERNET_KEY`. Without it, a dev key is auto-generated into `RT_FERNET_KEY_FILE` (default `~/.config/resume-tailor/fernet.key`, mode 0600, never inside `RT_STORAGE_DIR`) and a warning is logged. An older `{RT_STORAGE_DIR}/.fernet.key` is still used if present (with a warning); move it into `RT_FERNET_KEY` and delete it yourself. For any non-dev deployment set `RT_REQUIRE_FERNET_KEY=true`, which makes startup fail instead of auto-generating a key.
- **Back it up** somewhere separate from the storage directory and the database backups. **If the key is lost, all your data is lost:** the uploads and every encrypted column (profiles, JDs, tailored resumes, notes, cover letters) cannot be read. A key that does not match yields a clear "encryption key ... does not match" error (HTTP 500), not "not found". `DELETE /me` needs no decryption, so it works even with a wrong key; it removes uploads and rows but keeps the key.
- **Rotate:** stop the app first (rotation rewrites rows; it refuses to overwrite a row that changed under it and aborts that table). Generate a new key, set `RT_FERNET_KEY=<new>` and `RT_FERNET_OLD_KEYS=<old>` (comma-separated or a JSON list), back up the storage directory and the database, then run `cd backend && uv run python scripts/rotate_fernet_key.py` (add `--dry-run` to preview; `--skip-files` / `--skip-db` to limit it). It re-encrypts every upload and every encrypted column with the new key (one transaction per table, with the immutability triggers disabled only inside it), is safe to re-run, and exits 1 if some values cannot be decrypted. Upgrading to migration `0010` encrypts existing rows with the key configured at that moment, so set `RT_FERNET_KEY` before `alembic upgrade head`: otherwise the migration itself creates the dev key file. If encrypted data already exists and the key is missing, the app and the migration refuse to generate a new key (it would orphan the data) and fail with a clear error. Downgrading `0010` writes plaintext back into the database. Once it reports no failures, remove `RT_FERNET_OLD_KEYS`.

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
- [MVP acceptance results](docs/ACCEPTANCE.md) (regenerate with `cd backend && uv run python scripts/acceptance_report.py`); opt-in live run against a real model: `RT_ACCEPTANCE_PROVIDER=anthropic uv run --extra anthropic python scripts/acceptance_report.py` (needs `RT_ANTHROPIC_API_KEY` or `ANTHROPIC_API_KEY`, writes `docs/ACCEPTANCE_LIVE.md`), live tests: `uv run --extra anthropic pytest -m live`

## License

MIT — see [LICENSE](LICENSE).
