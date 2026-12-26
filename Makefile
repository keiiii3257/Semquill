.PHONY: help up down restart status logs test lint build-web check

help:
	@echo "Semquill development commands"
	@echo "  make up         Start the development stack"
	@echo "  make down       Stop the development stack"
	@echo "  make restart    Restart application containers"
	@echo "  make status     Check container status"
	@echo "  make logs       Follow application logs"
	@echo "  make test       Run backend tests"
	@echo "  make lint       Run frontend linting"
	@echo "  make build-web  Build the frontend"
	@echo "  make check      Run tests, lint, and frontend build"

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
	docker compose exec -T api python -m pytest

lint:
	docker compose exec -T web npm run lint

build-web:
	docker compose exec -T web npm run build

check: test lint build-web
