.PHONY: db-up backend-dev web-dev test lint

db-up:
	docker compose up -d db

backend-dev:
	cd backend && uv run uvicorn app.main:app --port 8010 --reload

web-dev:
	cd web && npm run dev

test:
	cd backend && uv run pytest -q
	cd web && npm test
	cd extension && npm test

lint:
	cd backend && uv run ruff check . && uv run ruff format --check . && uv run mypy app
	cd web && npm run lint && npm run typecheck
	cd extension && npm run lint && npm run typecheck
