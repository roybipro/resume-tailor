# Resume Tailor

Generate a job-specific, ATS-friendly resume from a verified master profile and a pasted job description — with **no invented claims**. Every bullet in the output cites the profile bullet it came from, and anything that can't be traced back is reverted or flagged.

> Status: under active development. See [docs/PLAN.md](docs/PLAN.md) for milestones and [docs/AGENT_LOG.md](docs/AGENT_LOG.md) for progress.

## Docs

- [Product requirements](docs/PRD.md)
- [Build plan & architecture](docs/PLAN.md)
- [Agent log](docs/AGENT_LOG.md)

## Setup

Prerequisites: Python 3.12, [uv](https://docs.astral.sh/uv/), Node.js 24 with npm, and Docker Compose.

1. Copy `.env.example` to `.env`.
2. Start PostgreSQL 16 with pgvector: `docker compose up -d db`.
3. In `backend/`, run `uv sync --locked --group dev`, then start the API with `uv run uvicorn app.main:app --reload`. The health check is at <http://localhost:8000/health>.
4. In `web/`, run `npm ci` and `npm run dev`.

Run backend checks from `backend/` with `uv run ruff check .`, `uv run mypy`, and `uv run pytest`. Run web checks from `web/` with `npm run lint`, `npm run typecheck`, `npm test`, and `npm run build`.

## License

MIT — see [LICENSE](LICENSE).
