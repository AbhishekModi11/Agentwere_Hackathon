.PHONY: test lint sandbox-up

sandbox-up:
	docker compose -p firstresponder-sandbox -f docker-compose.yml up -d

test:
	uv run pytest -q

lint:
	uv run ruff check .
	uv run ruff format --check .
