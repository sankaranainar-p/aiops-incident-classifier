# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [2.1.0] - 2026-12-14

### Added
- Centralized `pydantic-settings` configuration (`backend/config.py`) for CORS, model, database, and integration settings.
- SQLite persistence layer (`backend/storage.py`) saving every `/classify` result with `confidence`, `llm_status`, `agreement`, and `severity_override`.
- Reproducible ML evaluation harness (`backend/classifier/evaluate.py`) with 80/20 stratified holdout, 5-fold CV, and latency percentiles.
- Deterministic `--seed` and category-aligned severities in `backend/data/generate_dataset.py`.
- `pyproject.toml` with `ruff`, `mypy`, and `pytest-cov` (85% coverage gate) configuration.
- Comprehensive unit tests for ML training/inference, LLM `tool_use`/fallback, severity overrides, and Slack/PagerDuty integrations (55 tests, ~94% coverage).
- Multi-stage backend & frontend Dockerfiles, `docker-compose.yml`, `Makefile`, `.github/dependabot.yml`, and PR/Issue templates.
- Upgraded CI workflow running Python 3.11/3.12 matrix (`ruff`, `mypy`, `pytest --cov`, `pip-audit`) and Node 22 frontend build + `npm audit`.
- Architecture diagram and evaluation benchmarks in `README.md`.

### Changed
- Replaced `pickle` with `skops` (allowlisted type loading) in `backend/classifier/ml_classifier.py`.
- Dispatched Slack and PagerDuty alerts asynchronously via FastAPI `BackgroundTasks`.
- Upgraded Python and frontend dependencies (Vite 8, React Router 7, FastAPI, Pydantic, pytest 9) resolving all Dependabot security advisories.
- Hardened `IncidentInput` validation (`min_length=5`, `max_length=10000`) and sanitized HTTP 500 error responses.
- Configurable `VITE_API_BASE_URL` in `frontend/src/api.js` and removed hardcoded `localhost:8000` label in `Sidebar.jsx`.

### Removed
- Removed unused `pandas` dependency from `requirements.txt` and stray `.env+` file.

## [2.0.0] - 2026-04-05

### Added
- Hybrid ML (`TF-IDF + CalibratedClassifierCV(LinearSVC)`) and Anthropic Claude (`tool_use`) ensemble classifier with automatic ML-only fallback.
- Deterministic severity overrides for `ddos_attack`, `availability_drop`, and `http_500_spike`.
- FastAPI backend exposing `/health`, `/classify`, `/incidents`, `/incidents/{incident_id}`, and `/stats`.
- Slack (SEV-1 Block Kit) and PagerDuty (Events API v2 for SEV-1/SEV-2) alerting integrations.
- React + Vite + Tailwind CSS dashboard (`frontend/`).
- Unit and API integration test suite (`tests/`).
