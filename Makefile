.PHONY: up test lint migrate

up:
	docker compose up --build

test:
	pytest

lint:
	ruff check . && mypy app

migrate:
	alembic upgrade head
