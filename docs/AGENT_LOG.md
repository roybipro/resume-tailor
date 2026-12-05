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
| 2026-12-05 | M13 | 10 new synthetic JDs + golden must-have labels (`eval/jds`) | Light worker | Sonnet (Agent tool) | `claude/project-thread-akgjx7` | — | Done; heuristic P/R 0.975/1.00 |
| 2026-12-05 | M13 | Adversarial claim set for the verifier (`eval/claims/cases.jsonl`, 57 pairs) | Implementer | Sonnet (Agent tool) | `claude/project-thread-akgjx7` | — | Done; recall 36/36, 2/21 false positives |
| 2026-12-05 | M13 | Metrics module + `eval_report.py` | Lead | Opus | `claude/project-thread-akgjx7` | — | Done; coverage target fails (10/20) |
| 2026-12-05 | M13 | Eval harness tests + lint | Implementer | Sonnet (Agent tool) | `claude/project-thread-akgjx7` | — | Done, 24 tests; full suite 761 passed |
