PYTHON := .venv/bin/python
PIP := .venv/bin/pip

.PHONY: install install-api install-web dev-api dev-web test test-api test-web lint lint-all build eval eval-report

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

lint-all:
	.venv/bin/ruff check services/api scripts

# 抽取质量评估：跑标注语料，看切分与类型判断的准确率。详见 evals/README.md。
eval:
	$(PYTHON) scripts/eval_extraction.py --details

eval-report:
	$(PYTHON) scripts/eval_extraction.py --report evals/report-rules.md

build:
	pnpm --dir apps/web build
