# Resume Tailor

Generate a job-specific, ATS-friendly resume from a verified master profile and a pasted job description — with **no invented claims**. Every bullet in the output cites the profile bullet it came from, and anything that can't be traced back is reverted or flagged.

> Status: under active development. See [docs/PLAN.md](docs/PLAN.md) for milestones and [docs/AGENT_LOG.md](docs/AGENT_LOG.md) for progress.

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
- [MVP acceptance results](docs/ACCEPTANCE.md) (regenerate with `cd backend && uv run python scripts/acceptance_report.py`)

## License

MIT — see [LICENSE](LICENSE).
