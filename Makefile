.PHONY: install train eval lint typecheck test audit dev-backend dev-frontend docker-up

PYTHON ?= .venv/bin/python
PYTEST ?= .venv/bin/pytest
RUFF ?= .venv/bin/ruff
MYPY ?= .venv/bin/mypy

install:
	python3 -m venv .venv
	.venv/bin/pip install --upgrade pip
	.venv/bin/pip install -r requirements.txt -e ".[dev]"
	cd frontend && npm ci

train:
	$(PYTHON) -m backend.data.generate_dataset --seed 42
	$(PYTHON) -m backend.classifier.ml_classifier

eval:
	$(PYTHON) -m backend.classifier.evaluate

lint:
	$(RUFF) check backend tests
	cd frontend && npm run lint

typecheck:
	$(MYPY) backend

test:
	ANTHROPIC_API_KEY="" LLM_PROVIDER="fake" $(PYTEST) --cov=backend --cov-fail-under=90
	cd frontend && npm test

audit:
	.venv/bin/pip-audit --skip-editable
	cd frontend && npm audit --audit-level=high

dev-backend:
	.venv/bin/uvicorn backend.main:app --reload

dev-frontend:
	cd frontend && npm run dev

docker-up:
	docker compose up --build
