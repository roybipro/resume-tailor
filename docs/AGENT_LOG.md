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
