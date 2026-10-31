PYTHON := .venv/bin/python
PIP := .venv/bin/pip

.PHONY: install install-api install-web dev-api dev-web test test-api test-web lint build

install: install-api install-web

install-api:
	python3 -m venv .venv
	$(PIP) install -e "./services/api[dev]"

install-web:
	pnpm --dir apps/web install

dev-api:
	$(PYTHON) -m uvicorn app.main:app --app-dir services/api --reload --port 8000

dev-web:
	pnpm --dir apps/web dev

test: test-api test-web

test-api:
	$(PYTHON) -m pytest services/api/tests --basetemp=.pytest-tmp

test-web:
	pnpm --dir apps/web type-check

lint:
	.venv/bin/ruff check services/api

build:
	pnpm --dir apps/web build
