ifeq ($(OS),Windows_NT)
VENV := .venv/Scripts
else
VENV := .venv/bin
endif

.PHONY: setup run lint fmt test up down migrate seed

setup:
	python -m venv .venv
	$(VENV)/python -m pip install --upgrade pip
	$(VENV)/python -m pip install -r requirements.txt -r requirements-dev.txt

run:
	$(VENV)/uvicorn app.main:app --reload

lint:
	$(VENV)/ruff check app/ tests/

fmt:
	$(VENV)/ruff format app/ tests/

test:
	$(VENV)/pytest tests/ -v

up:
	docker compose up -d --build

down:
	docker compose down

migrate:
	docker compose exec app alembic upgrade head

seed:
	docker compose exec app python -m app.services.backfill
