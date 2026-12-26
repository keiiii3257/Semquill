.PHONY: help up down restart status logs test lint \
	lint-backend lint-web format typecheck architecture build-web check openapi generate-api test-web test-e2e

help:
	@echo "Semquill development commands"
	@echo "  make up            Start the development stack"
	@echo "  make down          Stop the development stack"
	@echo "  make restart       Restart application containers"
	@echo "  make status        Check container status"
	@echo "  make logs          Follow application logs"
	@echo "  make test          Run backend tests with coverage"
	@echo "  make lint          Run backend and frontend linting"
	@echo "  make format        Format backend Python code"
	@echo "  make typecheck     Run Python type checking"
	@echo "  make architecture  Verify architectural boundaries"
	@echo "  make build-web     Build the frontend"
	@echo "  make check         Run all quality checks"

up:
	supabase start
	docker compose up --build -d

down:
	docker compose down
	supabase stop

restart:
	docker compose restart

status:
	docker compose ps

logs:
	docker compose logs -f

test:
	docker compose exec -T api python -m pytest --cov=semquill --cov-report=term-missing

lint-backend:
	docker compose exec -T api ruff check src tests
	docker compose exec -T api ruff format --check src tests

lint-web:
	docker compose exec -T web npm run lint

lint: lint-backend lint-web

format:
	docker compose exec -T api ruff format src tests

typecheck:
	docker compose exec -T api mypy

architecture:
	docker compose exec -T api lint-imports

build-web:
	docker compose exec -T web npm run build

check: lint typecheck architecture test test-web build-web

openapi:
	docker compose exec -T api python -m semquill.api.export_openapi > docs/openapi.json.tmp
	mv docs/openapi.json.tmp docs/openapi.json

generate-api: openapi
	docker compose exec -T web npm run generate:api

test-web:
	docker compose exec -T web npm test

test-e2e:
	cd e2e && npm test