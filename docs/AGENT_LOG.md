# Agent Log

Every delegated task is recorded here: who did it, on which model, on which branch, and how it ended. See [PLAN.md](PLAN.md#agent-organization) for the roster.

| Date | Milestone | Task | Agent role | Model | Branch | PR | Result |
|---|---|---|---|---|---|---|---|
| 2026-12-04 | Setup | Repo init, PRD transcription, build plan, agent roster | Main session | Opus | `main` | — | Done |
| 2026-12-04 | Setup | GitHub milestones, labels, issues #1-#15 | Lead | Opus | `main` | — | Done (gh CLI) |
| 2026-12-04 | M0 | Monorepo scaffold: backend, web, docker-compose, CI, Makefile, README quick start | Implementer | Sonnet (Agent tool) | `chore/scaffold` | #16 | Done first pass; lead bumped CI Node to 22 |
| 2026-12-04 | M0 | Scaffold review | Reviewer (ecc:code-reviewer) | Sonnet (Agent tool) | `chore/scaffold` | #16 | 4 should-fix findings, fixed by lead; merged |
| 2026-12-04 | M1 | Profile/JD/tailored contracts, stable IDs, fact + skill extraction | Architect | Opus (Agent tool) | `feat/profile-schema-parsing` | #18 | Done, 183 tests |
| 2026-12-04 | M1 | PDF/DOCX extraction, heuristic parser, encrypted storage, parse API, fixtures | Implementer | Sonnet (Agent tool) | `feat/profile-schema-parsing` | #18 | Done, 230 tests |
| 2026-12-04 | M1 | Security/grounding review | Reviewer (ecc:security-reviewer) | Sonnet (Agent tool) | `feat/profile-schema-parsing` | #18 | 1 blocker (year/metric token collision) + 6 should-fix |
| 2026-12-04 | M1 | Fix review findings: kind-aware number tokens, sign/unit/word numbers, citation display+skill checks, check_text_grounded, streaming body limit, atomic key file | Architect | Opus (Agent tool) | `feat/profile-schema-parsing` | #18 | Done, 313 tests |
| 2026-12-04 | M2 | DB schema + migration, profile CRUD/ops/versions, DELETE /me | Implementer | Sonnet (Agent tool, worktree) | `feat/profile-versioning-api` | #19 | Done, 336 tests |
| 2026-12-04 | M2 | Code review | Reviewer (ecc:python-reviewer) | Sonnet (Agent tool) | `feat/profile-versioning-api` | #19 | 3 should-fix (orphaned applications, test DB isolation, commit-path tests) |
| 2026-12-04 | M2 | Review fixes | Implementer | Sonnet (Agent tool) | `feat/profile-versioning-api` | #19 | Done; merged |
| 2026-12-04 | M3 | LLM providers, structured calls, JD analysis, injection defense, telemetry | Implementer | Sonnet (Agent tool, worktree, parallel with M2) | `feat/llm-and-jd-analysis` | #20 | Done, 342 tests |
| 2026-12-04 | M3 | Security review | Reviewer (ecc:security-reviewer) | Sonnet (Agent tool) | `feat/llm-and-jd-analysis` | #20 | 2 should-fix (empty analysis cached, unbounded cache/no rate limit) |
| 2026-12-04 | M3 | Review fixes | Implementer | Sonnet (Agent tool) | `feat/llm-and-jd-analysis` | #20 | Done |
| 2026-12-04 | M3 | Rebase on M2 (lead), DB-backed JD cache + llm_runs recorder, jobs endpoints | Implementer | Sonnet (Agent tool) | `feat/llm-and-jd-analysis` | #20 | Done; merged |
| 2026-12-04 | M4 | Tailoring engine (first attempt) | Architect | Opus (Agent tool, worktree) | `feat/tailoring-engine` | #22 | Cut off by account rate limit; partial untested code left |
| 2026-12-04 | M5 | Typst template, render, page counter, ATS check, render API | Implementer | Sonnet (Agent tool, worktree, parallel with M4) | `feat/pdf-rendering` | #21 | Done, 400 tests |
| 2026-12-04 | M4 | Review + finish partial engine, service, API, tests | Architect | Opus (Agent tool) | `feat/tailoring-engine` | #22 | Done, 421 tests |
| 2026-12-04 | M5 | Security review | Reviewer (ecc:security-reviewer) | Sonnet (Agent tool) | `feat/pdf-rendering` | #21 | 5 should-fix (ATS substring false passes, DoS caps, error leaks) |
| 2026-12-04 | M4 | Grounding review with adversarial probes | Reviewer (ecc:code-reviewer) | Sonnet (Agent tool) | `feat/tailoring-engine` | #22 | 2 blockers (summary invents employer/scope; bullet scope inflation) |
| 2026-12-04 | M5 | Review fixes | Implementer | Sonnet (Agent tool) | `feat/pdf-rendering` | #21 | Done, 410 tests; merged |
| 2026-12-04 | M4 | Blocker fixes: closed-vocabulary rephrase checker, extractive summaries | Architect | Opus (Agent tool) | `feat/tailoring-engine` | #22 | Done, 453 tests |
| 2026-12-04 | M4 | Rebase on M5, wire real page counter, PDF export endpoint, e2e PDF+ATS assertions | Lead | Opus | `feat/tailoring-engine` | #22 | Done, 481 tests |
| 2026-12-04 | M6 | Web MVP screens, typed API client, axe tests | Implementer | Sonnet (Agent tool, worktree) | `feat/web-mvp` | #23 | Done, 21 tests |
| 2026-12-04 | M6 | WCAG 2.1 AA review | Reviewer (ecc:a11y-architect) | Sonnet (Agent tool) | `feat/web-mvp` | #23 | 4 should-fix (focus after edits, autocomplete, error association, page titles) |
| 2026-12-04 | M6 | A11y fixes | Implementer | Sonnet (Agent tool) | `feat/web-mvp` | #23 | Done, 25 tests; lead fixed a Node-version-dependent test mock; merged |
| 2026-12-04 | MVP | 7 synthetic JDs | Light worker | Haiku (Agent tool) | `chore/mvp-acceptance` | #24 | Done |
| 2026-12-04 | MVP | Acceptance suite AC1-AC8, golden labels, eval harness, ACCEPTANCE.md | Implementer | Sonnet (Agent tool, worktree, parallel with M6) | `chore/mvp-acceptance` | #24 | All pass |
| 2026-12-04 | MVP | Overflow (41-bullet) acceptance variant | Implementer | Sonnet (Agent tool) | `chore/mvp-acceptance` | #24 | Found gap: unselected content missing from report (strict xfail) |
| 2026-12-04 | MVP | Fix unselected-content reporting, stricter report check | Lead | Opus | `chore/mvp-acceptance` | #24 | Done |
| 2026-12-04 | MVP | Test-quality review | Reviewer (ecc:pr-test-analyzer) | Sonnet (Agent tool) | `chore/mvp-acceptance` | #24 | 3 should-fix (AC8 blind to Kubernetes, AC7 count, fake-provider scope) |
| 2026-12-04 | MVP | Review fixes | Implementer | Sonnet (Agent tool) | `chore/mvp-acceptance` | #24 | Done; all AC pass |
| 2026-12-04 | M7 | Verifier: numbers, skills, rephrase, relations, NLI/lexical entailment; revert/flag; persisted report; safe export | Architect | Opus (Agent tool, worktree) | `feat/grounding-verifier` | #25 | Done, 646 tests |
| 2026-12-04 | M8 | Match coverage, score, gaps; API; match screen | Implementer | Sonnet (Agent tool, worktree, parallel with M7) | `feat/match-report` | #26 | Done |
| 2026-12-04 | M7, M8 | Reviews | Reviewers (ecc:code-reviewer) | Sonnet (Agent tool) | — | #25, #26 | Both cut off by account usage limit; rerun after reset |
| 2026-12-05 | M7 | Adversarial verifier review (~100 probe pairs) | Reviewer (ecc:code-reviewer) | Sonnet (Agent tool) | `feat/grounding-verifier` | #25 | 2 blockers (number-subject swaps, dropped limiting cues) + 2 should-fix |
| 2026-12-05 | M8 | Code review | Reviewer (ecc:code-reviewer) | Sonnet (Agent tool) | `feat/match-report` | #26 | 2 should-fix (implied skills casing, misleading link) |
| 2026-12-05 | M7 | Fixes: number-subject binding, limiting cues, contribution scope, qualifiers | Architect | Opus (Agent tool) | `feat/grounding-verifier` | #25 | Done, 694 tests; merged |
| 2026-12-05 | M8 | Review fixes | Implementer | Sonnet (Agent tool) | `feat/match-report` | #26 | Done; merged (see #27) |
| 2026-12-05 | — | Fix flaky web test timeouts after #26 merged with a failing web job (lead's merge script masked the exit code; script fixed) | Lead | Opus | `fix/web-test-timeouts` | #27 | Done; merged |
| 2026-12-05 | M9 | Decisions table, diff API, export overrides, review screen | Implementer | Sonnet (Agent tool, worktree) | `feat/diff-review` | #28 | Done, 737 + 37 tests |
| 2026-12-05 | M10-M12 | Implementation (parallel worktrees) | Implementers | Sonnet (M10, M12), Opus (M11) (Agent tool) | `feat/docx-and-templates`, `feat/cover-letter`, `feat/application-tracker` | #29, #30, #31 | Done |
| 2026-12-05 | M10-M12 | Reviews | Reviewers (ecc:code-reviewer x2, ecc:security-reviewer) | Sonnet (Agent tool) | — | #29-#31 | 1 blocker in #30 (JD title/company carried first-person claims into the letter), should-fixes in #29, #31 |
| 2026-12-05 | M10-M12 | Review fixes | Architect + Implementer | Opus (M11), Sonnet (M10, M12) (Agent tool) | `fix/v1.2-review-findings` | #34 | PRs #29-#31 were merged during a usage-limit pause before these fixes landed; fixes carried over in #34 |
| 2026-12-05 | M13 | 10 more synthetic eval JDs | Light worker | Haiku (Agent tool) | `chore/eval-harness` | #35 | Done |
| 2026-12-05 | M13 | Eval corpus, labels, metrics harness, EVAL.md | Implementer | Sonnet (Agent tool, worktree) | `chore/eval-harness` | #35 | Done; coverage metric missed targets (honestly reported) |
| 2026-12-05 | M13 | Coverage-aware selection (set-cover reservation) | Architect | Opus (Agent tool) | `chore/eval-harness` | #35 | Ceiling reached on 15/20 JDs; 0 lower than original; remaining 5 need a product decision |
| 2026-12-05 | M14 | MV3 extension, JD drafts API, web prefill, CI job | Implementer | Sonnet (Agent tool, worktree) | `feat/browser-extension` | #36 | Done |
| 2026-12-05 | M14 | Security review | Reviewer (ecc:security-reviewer) | Sonnet (Agent tool) | `feat/browser-extension` | #36 | 1 blocker (global CORS regex let any installed extension read all data) + 3 should-fix |
| 2026-12-05 | M14 | Security fixes | Implementer | Sonnet (Agent tool) | `feat/browser-extension` | #36 | Done, 923 tests |
| 2026-12-05 | v2 | Issues #37-#41, worktrees, delegation, reviews, merges | Lead | Opus | — | #42-#46 | Done |
| 2026-12-05 | v2-B | Claude API provider for API 2026-10-21 (no temperature, effort, claude-haiku-5-5), opt-in live acceptance, live tests; re-implements #33's ideas | Implementer | Sonnet (Agent tool, worktree) | `fix/anthropic-provider-live-acceptance` | #43 | Done, 934 tests |
| 2026-12-05 | v2-B | Code review | Reviewer (ecc:code-reviewer) | Sonnet (Agent tool) | `fix/anthropic-provider-live-acceptance` | #43 | 2 should-fix (env var reached fake-only paths; response bodies in live report) |
| 2026-12-05 | v2-B | Review fixes | Implementer (same agent, resumed) | Sonnet (Agent tool) | `fix/anthropic-provider-live-acceptance` | #43 | Done, 936 tests; merged |
| 2026-12-05 | v2-C | Realistic one-page original resume, tag-aware coverage measurement, EVAL.md | Architect | Opus (Agent tool, worktree) | `feat/coverage-metric` | #45 | Done; targets still FAIL (9/20, fixtures 3/10), reported honestly |
| 2026-12-05 | v2-C | Fairness review | Reviewer (ecc:code-reviewer) | Sonnet (Agent tool) | `feat/coverage-metric` | #45 | 0 blockers; 2 should-fix (hard-coded tie analysis, stale commit in header) |
| 2026-12-05 | v2-C | Review fixes (computed tie breakdown, unresolved source IDs) | Architect (same agent, resumed) | Opus (Agent tool) | `feat/coverage-metric` | #45 | Done, 957 tests; merged |
| 2026-12-05 | v2-D | Playwright Chromium e2e loading the unpacked extension; CI job `extension-e2e` | Implementer | Sonnet (Agent tool, worktree) | `test/extension-e2e` | #44 | Done; 3/3 local runs, CI green |
| 2026-12-05 | v2-D | Code review | Reviewer (ecc:typescript-reviewer) | Sonnet (Agent tool) | `test/extension-e2e` | #44 | 0 blockers; should-fix: reused backend could hit a real DB, no traces, id race |
| 2026-12-05 | v2-D | Review fixes | Implementer (same agent, resumed) | Sonnet (Agent tool) | `test/extension-e2e` | #44 | Done; merged |
| 2026-12-05 | v2-E | CJK/emoji font fallback, RT_FONT_PATHS, CJK ATS + determinism tests, CI Noto fonts | Implementer | Sonnet (Agent tool, worktree) | `fix/pdf-font-fallback` | #42 | Done; lead dropped an untested DOCX eastAsia change |
| 2026-12-05 | v2-E | Code review | Reviewer (ecc:code-reviewer) | Sonnet (Agent tool) | `fix/pdf-font-fallback` | #42 | 0 blockers; 2 should-fix (relative font paths, font probe env) |
| 2026-12-05 | v2-E | Review fixes | Implementer (same agent, resumed) | Sonnet (Agent tool) | `fix/pdf-font-fallback` | #42 | Done; merged |
| 2026-12-05 | v2-F | docs/RESEARCH.md | Writer | Sonnet (Agent tool, worktree) | `docs/research-writeup` | #46 | Done |
| 2026-12-05 | v2-F | Fact-check against code and EVAL.md | Reviewer (ecc:code-reviewer) | Sonnet (Agent tool) | `docs/research-writeup` | #46 | 1 blocker (stale timings) + 2 should-fix; fixed by writer; lead corrected AC3 label wording and the claims-scope note |
| 2026-12-05 | v2-G | PLAN status, agent log, README, release `v2.0.0-beta` | Lead | Opus | `docs/v2-beta-status` | #47 | Done |
| 2026-12-08 | v2.1-H | Persona master-profile spec, written blind to every JD and label | Architect | Opus (Agent tool) | `chore/eval-master-profiles` | #51 | Done; 3 personas, 184 bullets |
| 2026-12-08 | v2.1-H | Transcribe the spec into `eval/profiles/*.json` | Light worker | Haiku (Agent tool) | `chore/eval-master-profiles` | #51 | Done; all validation checks pass |
| 2026-12-08 | v2.1-H | Persona pairing, per-persona report, one-page fit of the original (added after run 1 overflowed) | Architect | Opus (Agent tool, resumed once) | `chore/eval-master-profiles` | #51 | Done; coverage still FAIL (7/20, fixtures 2/10) |
| 2026-12-08 | v2.1-H | Fairness review | Reviewer (ecc:code-reviewer) | Sonnet (Agent tool) | `chore/eval-master-profiles` | #51 | 0 blockers; 2 should-fix (disclose post-hoc fit step and bullet-order bias), 3 nits; fixed by lead |
| 2026-12-08 | Fixes | High-priority gap fixes 1-4: Postgres loopback bind, Host/X-RT-Client request guards, /tailor Typst-failure fallback, RT_ANTHROPIC_API_KEY | Implementer | Sonnet (Agent tool) | `claude/project-thread-g7li1b` | — | Done; backend 992 passed |
| 2026-12-08 | Fixes | Delete-my-data UI: Settings page, profile delete confirm, profile delete also removes its upload row and file | Implementer | Sonnet (Agent tool) | `claude/project-thread-g7li1b` | — | Done; backend 993 passed |
| 2026-12-08 | Fixes | LLM error taxonomy (429/504/502 mapping, Ollama retries) and cost telemetry (usage on failed runs, cache tokens, est_cost_usd, migration 0008) | Implementer | Sonnet (Agent tool) | `local/llm-errors-cost` | — | Done; backend 1021 passed |
| 2026-12-08 | Fixes | Agency-inflation check in rephrase grounding: hedge / relative-clause scan (`agency_problems`) in `rephrase_problems`, summaries and the verifier rephrase check | Implementer | Opus (Agent tool) | `local/llm-errors-cost` | — | Done; backend 1052 passed; fake eval metrics unchanged |
| 2026-12-08 | Fixes | Fernet key handling: MultiFernet rotation (RT_FERNET_OLD_KEYS), dev key moved out of storage_dir, RT_REQUIRE_FERNET_KEY, UploadDecryptError, rotate_fernet_key.py | Implementer | Sonnet (Agent tool) | `local/llm-errors-cost` | — | Done; backend 1062 passed |
| 2026-12-08 | Fixes | CI coverage gates (backend 90%, web 90%, extension 75%), security and live workflows, dependabot, /health DB check, version 2.0.0-beta, README/.env.example/Makefile docs fixes | Implementer | Sonnet (Agent tool) | `local/llm-errors-cost` | — | Done |
| 2026-12-08 | Fixes | Encrypt PII columns at rest: shared key module `app/core/crypto.py`, `EncryptedText`/`EncryptedJSON` column types, migration 0009 (batch encrypt, triggers disabled during rewrite, reversible), rotation script covers DB columns | Implementer | Opus (Agent tool) | `local/llm-errors-cost` | — | Done; backend 1071 passed |
| 2026-12-08 | Web | Web gaps batch: request timeouts/abort, profile version view/restore, ATS check panel, AI provider disclosure + consent (GET /settings/llm), dashboard per-section retry | Implementer | Sonnet (Agent tool) | `claude/project-thread-g7li1b` | — | Done; web 77 tests, 91.9% lines |
| 2026-12-08 | Fixes | Backend robustness batch: short DB transactions around LLM/Typst work, recorder no longer commits (shared `flush_runs`, deps moved to `api/deps.py`), narrowed analyze except, pagination + `X-Total-Count`, migration 0010 indexes, unified error body `{detail, code, errors?}`, fault-injection tests, orphan upload sweep, JD cache hit reuses job | Implementer | Sonnet (Agent tool) | `claude/project-thread-g7li1b` | — | Done |
| 2026-12-09 | v2.1-I | Extension active-tab path | — | — | `test/extension-active-tab` | #50 | Covered by owner-merged #50 (real popup via `chrome.action.openPopup()`, decoy tabs); not redone |
| 2026-12-09 | v2.1-J | Per-script East Asian font and `w:lang` in DOCX (JP/KR/SC, TC by hint), DOCX run/font tests | Implementer | Sonnet (Agent tool) | `fix/docx-cjk-per-script` | #55 | Done |
| 2026-12-09 | v2.1-J | Code review | Reviewer (ecc:python-reviewer) | Sonnet (Agent tool) | `fix/docx-cjk-per-script` | #55 | 0 blockers; 3 should-fix (`w:hint` widened punctuation, Han-only runs ignored the document's script, missing Unicode ranges) + nits |
| 2026-12-09 | v2.1-J | Review fixes (document-level script, ranges, no `w:hint`) | Implementer (same agent, resumed) | Sonnet (Agent tool) | `fix/docx-cjk-per-script` | #55 | Done |
| 2026-12-09 | v2.1-K | PLAN status, README, RESEARCH.md coverage update, agent log, release `v2.0.0-beta.2` | Lead | Opus | `docs/v2-beta2-status` | — | Done |
| 2026-12-21 | Release | One-command Docker install (`Dockerfile`, `app.serve` with CSP, compose `migrate`/`web`/`api`, key and storage volumes), CI `docker` job with `scripts/docker-smoke.sh`, safe Dependabot bumps, PLAN/README status | Lead | Opus | `claude/project-thread-mnsomo` | — | Done; image built and smoke-tested locally (web, API, upload, tailor, PDF, restart keeps data) |
