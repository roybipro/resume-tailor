# Resume Tailor — Build Plan

Source of truth for *what* to build: [PRD.md](PRD.md). This file covers *how*: architecture, milestones, branches, and how the AI agents that build it are organized. Progress is logged in [AGENT_LOG.md](AGENT_LOG.md).

## Status

*Updated by the lead after each milestone so a successor can resume from the repo alone.*

- **Current milestone:** none. M0-M14, the v2 round and the v2.1 round are complete. Released: `v0.1.0` (MVP), `v1.1.0` (M7-M9), `v1.2.0` (M10-M13), `v2.0.0-alpha` (M14), `v2.0.0-beta` (v2 round), `v2.0.0-beta.2` (v2.1 round). PR #53 (security, privacy, reliability, CI) and PR #76 (export transactions, in-app success metrics) are merged. Release round (this branch): one-command Docker install (`docker compose up -d --build`) with a CI smoke test, and the safe Dependabot bumps. Next: the owner's release decisions below, then a first live-LLM run and `v2.0.0`.
- **v2 round:** #43 Anthropic provider for API `2026-10-21` and opt-in live acceptance; #45 realistic original resume and tag-aware coverage; #44 extension e2e in Playwright Chromium; #42 CJK/emoji PDF font fallback; #46 [RESEARCH.md](RESEARCH.md).
- **v2.1 round:**
  - #48 (owner-merged): free-text editing of tailored bullets.
  - #50 (owner-merged): extension e2e covers active-tab targeting through the real popup (item I).
  - #49 (owner-merged) then #55: DOCX East Asian font per script (JP for kana, KR for Hangul, Han-only text follows the document's script, else SC; TC by a language hint, which the schemas do not carry yet) with `w:lang`.
  - #52 (lead-merged): three synthetic persona master profiles (`eval/profiles/`), JD-to-persona pairing by a fixed rule, original fitted to one page.
- **Open decision for the owner:** the PRD metric "must-have coverage vs original resume" still misses its targets. With persona profiles and a one-page original: higher on 7/20 JDs (12 ties, 1 lower), 2/10 on the original fixtures. The previous single profile gave 9/20 and 3/10. See [EVAL.md](EVAL.md).
  - Per persona: student 0/3, switcher 5/15 (1 lower), researcher 2/2.
  - 11 ties are at the profile's ceiling: the missing must-haves (years of experience, degrees and communication, Snowflake, CUDA/ONNX, Terraform, WCAG, STRIDE/OWASP, C/C++/RTOS, Unity, linear algebra) are in no profile. Larger master profiles alone did not fix the metric.
  - Two misses come from one-page selection leaving out evidence: analytics_engineer (lower) and ml_platform_engineer_senior. That is a possible selection improvement, not done.
  - The one-page fit of the original was added after the first persona run showed it overflowing; EVAL.md reports the untrimmed result (5/20) too.
  - The grounding policy is unchanged.
- **Owner actions:**
  - Choose the release shape: local self-hosted with no login (the build's default and what the Docker install ships), self-hosted with a password login, or a public hosted service (needs multi-user auth and tenant isolation; the `user_id` columns are already there).
  - Decide whether applications may be logged without a tailored resume, which the callback-rate baseline needs (see the metrics follow-up below).
  - Run the first live acceptance with a key: `cd backend && ANTHROPIC_API_KEY=... RT_ACCEPTANCE_PROVIDER=anthropic uv run --extra anthropic python scripts/acceptance_report.py` writes `docs/ACCEPTANCE_LIVE.md`. Then run `uv run --extra anthropic pytest -m live`.
- **Known follow-ups:**
  - The real NLI model and real-LLM runs are unverified (no model downloads or API key in the build environment). The 8000-token thinking headroom and effort `low` are untuned.
  - Export routes (resume PDF/DOCX, cover-letter PDF) end their read transaction before rendering, like `/tailor`.
  - In-app success metrics: `GET /metrics` and the dashboard show edits per tailored resume (goal under 3) and the self-reported callback rate. Applications carry a `callback` flag (migration 0012); `interviewing` and `offer` set it, and a later rejection keeps it. There is no untailored baseline yet: an application must link a tailored resume, so logging untailored applications needs a product decision.
  - Tailored bullets can be edited as free text on the review screen (append-only `tailored_edits`, re-verified, flagged but never reverted, counted per resume). The Tailored resume page's text view still shows the generated text; its PDF preview and downloads use the edits. The summary is not editable.
  - DOCX picks its East Asian font per script (#55). Traditional Chinese needs a language field that the schemas do not have yet. Emoji still use Word's own glyph fallback, and the DOCX has not been checked by eye in Word.
  - Dependabot: the release round took the patch/minor backend bumps (FastAPI, SQLAlchemy, pypdf, Ruff), Playwright 1.65.2 and the GitHub Actions majors. Left open: the JS majors (TypeScript 7, ESLint 10, `@types/chrome` 0.3, the React bumps; TypeScript 7 and React fail CI) and the `anthropic` SDK bump, which should wait for the first live run because an SDK API-version change broke the provider once (#43).
  - The extension e2e covers active-tab targeting through `chrome.action.openPopup()` (the same popup bubble a toolbar click opens, with no harness override of `chrome.tabs.query`), but not the physical toolbar-button click itself, which Playwright cannot reach.
- **Local test DBs:** parallel worktrees should set `RT_TEST_DATABASE_URL` to their own database (e.g. `resume_tailor_test_m9`) because branches can carry different migration heads. The extension e2e uses `resume_tailor_test_d` by default (`E2E_DATABASE_URL`).
- **Issues:** milestone Mn is GitHub issue #(n+1). GitHub milestones: MVP, v1.1, v1.2, v2.
- **Local ports:** Postgres+pgvector on 5434 (`docker compose up -d db`), backend on 8010, web on 5174 (`/api` proxied to backend).
- **Delegation mechanism:** the lead uses the Agent tool (synchronous) with a `model` parameter; workers edit files and run tests but never commit; the lead reviews, re-runs checks and commits. Parallel milestones run in git worktrees under `~/Developer/rt-worktrees/`.

## Decisions on open questions

| PRD open question | Default for this build | Why |
|---|---|---|
| Single user or many? | Single user, no auth until v2. Every table still has a `user_id` column (fixed local user) so auth can be added later without a migration rewrite. | PRD makes auth a v2 item. |
| Paid API or local LLM? | Both, behind one `LLMProvider` interface: `anthropic` (default, cheap model for cost target), `ollama` (fully local), `fake` (deterministic, used by all tests and CI). | NFR Portability; tests must not need a key. |
| One page always? | One page by default; `max_pages=2` option allowed for the research persona. | Researcher persona in PRD. |
| Personal tool or product? | Built as a clean public open-source project with an eval harness, so either path stays open. | — |

## Architecture

```
resume-tailor/
├── backend/            Python 3.12, FastAPI, SQLAlchemy 2 + Alembic, Pydantic v2
│   └── app/
│       ├── api/        REST routes (profiles, jobs, tailor, export, applications)
│       ├── core/       config, rate/size limits, run telemetry (prompt version, model, latency, tokens, cost); no separate logging module
│       ├── db/         models, session, migrations
│       ├── schemas/    master-profile, JD analysis, tailored-resume (Pydantic = contract)
│       ├── parsing/    PDF/DOCX text extraction → profile (heuristic + LLM, confidence flags)
│       ├── llm/        LLMProvider protocol + anthropic / ollama / fake; structured-output + retry
│       ├── jd/         JD analysis, injection-safe prompting, cache by content hash
│       ├── tailor/     retrieval/ranking, selection, rephrasing with source-ID citations
│       ├── verify/     numeric/skill grounding checks, NLI entailment (optional model), revert/flag
│       ├── match/      match score, coverage per requirement, gaps
│       ├── render/     Typst templates → PDF, DOCX export, ATS re-extraction check
│       └── cover/      grounded cover letter
├── web/                Vite + React + TypeScript; WCAG 2.1 AA; screens 1–7 from the PRD
├── extension/          Manifest V3 browser extension (FR-15)
├── eval/               10+ synthetic JDs, sample profile, metric scripts (coverage, unsupported claims, ATS)
├── docker-compose.yml  Postgres 16 + pgvector
└── docs/
```

Key rules every agent must respect:

- **Grounding is the product.** Every tailored bullet carries `source_bullet_id`; anything with a number or skill not present in its source is rejected (FR-10/11). The LLM may only rephrase/select, never add facts.
- **JD text is untrusted.** It goes into prompts inside clearly delimited data blocks, never as instructions; LLM output is schema-validated (Pydantic) or rejected.
- **Tests never call a real LLM.** Use the `fake` provider. Real-provider runs are opt-in via env vars.
- **Embeddings and NLI are optional extras** (`sentence-transformers`, cross-encoder NLI). A lexical fallback (BM25/keyword) keeps everything working without them.
- **Privacy:** uploaded files encrypted at rest (Fernet key from env), `DELETE /me` wipes all data, no secrets in the repo (`.env.example` only).

## Milestones, branches and PRs

One GitHub issue per milestone, one branch per milestone, one PR per branch that `Closes #<issue>`. PRs merge into `main` after tests pass and a reviewer agent signs off. Releases are git tags.

| # | Branch | Scope | PRD refs | Release |
|---|---|---|---|---|
| M0 | `chore/scaffold` | Monorepo layout, backend/web skeletons, tooling (ruff, mypy, pytest, eslint, vitest), docker-compose, CI | — | — |
| M1 | `feat/profile-schema-parsing` | Master-profile schema, PDF/DOCX upload ≤5 MB, parser, stable bullet IDs, skill tags, metrics | FR-1–3 | MVP |
| M2 | `feat/profile-versioning-api` | Profile CRUD, reorder, immutable versions | FR-4 | MVP |
| M3 | `feat/llm-and-jd-analysis` | LLMProvider + providers, JD analysis, injection defense, JD cache, run telemetry | FR-5, NFR | MVP |
| M4 | `feat/tailoring-engine` | Retrieval/ranking, selection, rephrase with citations, one-page budget | FR-6 | MVP |
| M5 | `feat/pdf-rendering` | Typst template, PDF export, ATS re-extraction test | FR-7 | MVP |
| M6 | `feat/web-mvp` | Screens: upload, profile review, dashboard, new job, export | US-1–5 | MVP → tag `v0.1.0` |
| M7 | `feat/grounding-verifier` | Numeric/skill checks, NLI, revert/flag | FR-10, FR-11 | v1.1 |
| M8 | `feat/match-report` | Match score, coverage, gaps (API + screen) | FR-8 | v1.1 |
| M9 | `feat/diff-review` | Side-by-side diff, accept/reject per bullet (API + screen) | FR-9 | v1.1 → tag `v1.1.0` |
| M10 | `feat/docx-and-templates` | DOCX export, 2 more templates | FR-12 | v1.2 |
| M11 | `feat/cover-letter` | Grounded cover letter | FR-13 | v1.2 |
| M12 | `feat/application-tracker` | Applications linked to resume versions | FR-14 | v1.2 |
| M13 | `chore/eval-harness` | Eval set + metrics report vs PRD targets | Success metrics | v1.2 → tag `v1.2.0` |
| M14 | `feat/browser-extension` | MV3 extension sending page JD text to the app | FR-15 | v2 → tag `v2.0.0-alpha` |
| v2 round | `fix/anthropic-provider-live-acceptance`, `feat/coverage-metric`, `test/extension-e2e`, `fix/pdf-font-fallback`, `docs/research-writeup` | Live-LLM readiness, coverage metric, extension e2e, CJK fonts, research write-up (issues #37-#41) | Success metrics, FR-7, FR-15, v2 | v2 → tag `v2.0.0-beta` |
| v2.1 round | `feat/edit-tailored-bullets`, `test/extension-active-tab`, `fix/docx-east-asia-font`, `fix/docx-cjk-per-script`, `chore/eval-master-profiles` | Bullet editing, active-tab e2e, per-script DOCX fonts, persona master profiles for the coverage eval (PRs #48-#50, #52, #55) | FR-4, FR-15, success metrics | v2 → tag `v2.0.0-beta.2` |

## Agent organization

The user asked for one lead agent with full authority that delegates to smaller agents sized to the job.

```
Main session (Claude Code) ── sets up repo + plan, launches the lead, reports to the user
└── Lead / Orchestrator (Opus) ── owns plan, branches, issues, PRs, merges, AGENT_LOG
    ├── Architect / grounding-critical work (Opus): schemas, tailoring engine, verifier
    ├── Implementers (Sonnet): API, parsing, rendering, web screens, match/diff, DOCX, tracker
    ├── Light workers (Haiku): docs, fixtures, eval JDs, CI config, extension boilerplate
    └── Reviewers (Sonnet): code review, security review (prompt injection), a11y review
```

| Work type | Model | Examples |
|---|---|---|
| Orchestration, architecture, anything that decides whether a claim is true | **Opus** | Lead, schema design, tailoring prompts, verifier |
| Standard feature implementation | **Sonnet** | FastAPI routes, parser, Typst renderer, React screens |
| Mechanical / low-risk | **Haiku** | README/docs, sample data, CI YAML, MV3 boilerplate |
| Review gates before merge | **Sonnet** | code-reviewer, security-reviewer, a11y-architect |

Rules for every agent:

- Work only on its own branch; commit as the repo's git user. **No `Co-Authored-By` trailers and no "Generated with Claude Code" lines** in commits or PRs.
- Never commit secrets; never put real personal data in fixtures (synthetic profiles only).
- Run tests before reporting done; report what was not verified.
- Append one row to `AGENT_LOG.md` per delegated task.
