# AIOps Incident Classifier

[![CI](https://github.com/sankaranainar-p/aiops-incident-classifier/actions/workflows/ci.yml/badge.svg)](https://github.com/sankaranainar-p/aiops-incident-classifier/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)

An ML + LLM ensemble incident classification and routing platform for fintech/payments infrastructure, built with **FastAPI**, **scikit-learn**, **skops**, pluggable **LLM providers** (`anthropic`, `gemini`, `ollama`, `deepinfra`), **SQLite**, and a **React + Vite + Tailwind CSS** dashboard.

> **Scope:** `aiops-incident-classifier` focuses strictly on **alert-text classification, calibrated abstention, severity override rules, and on-call routing/alerting** (Slack & PagerDuty); payment-domain reliability telemetry, SLO burn-rate orchestration, and transaction-level fault remediation live in `ai-payment-reliability-engine`.

## Architecture

```mermaid
flowchart LR
    Alert[Incoming Alert] --> API[FastAPI /classify]
    API --> ML["ML Classifier (40%)<br/>TF-IDF + Calibrated LinearSVC (skops)"]
    API --> LLM["LLM Classifier (60%)<br/>Anthropic Claude tool_use"]
    ML --> Ens[Ensemble & Severity Overrides]
    LLM -->|Available| Ens
    LLM -.->|LLMUnavailableError| MLFallback[ML-Only Fallback]
    MLFallback --> Ens
    Ens --> DB[(SQLite IncidentStore)]
    Ens -->|BackgroundTask: SEV-1| Slack[Slack Block Kit]
    Ens -->|BackgroundTask: SEV-1 / SEV-2| PD[PagerDuty Events v2]
    DB --> UI[React + Vite Dashboard]
```

## Features

- **Pluggable Multi-Provider LLM + Hybrid Ensemble** (`backend/classifier/providers.py`, `backend/classifier/ensemble.py`): Combines a local TF-IDF + calibrated `LinearSVC` model (persisted safely via `skops` without `pickle`) with structured tool-calling across **Anthropic**, **Google Gemini**, **local Ollama** (auto-discovers available local models via `/api/tags`), and **DeepInfra** (configured via `LLM_PROVIDER`, plus `fake` for offline tests), with automatic ML-only fallback.
- **Validation-Learned Weights & Calibrated Abstention** (`backend/classifier/calibration.py`): Learns `(ml_weight, llm_weight)` on a held-out validation split instead of fixed 40/60 weights and emits an `abstain` label (`Human Triage Queue`) below a calibrated confidence threshold.
- **Deterministic Safety Rules & Severity Overrides**:
  - `ddos_attack` is always escalated to `SEV-1`.
  - `availability_drop` with availability `< 99.9%` and `http_500_spike` with error rate `> 5.0%` are upgraded to `SEV-1` with `severity_override=True`.
- **SQLite Persistence** (`backend/storage.py`): Persists every `POST /classify` decision (including `confidence`, `llm_status`, `agreement`, and `severity_override`) and automatically seeds from `incidents.json` on first boot.
- **Non-Blocking Alerting Integrations**:
  - **Slack** (`backend/integrations/slack.py`): Dispatches rich Block Kit alerts for `SEV-1` incidents via FastAPI `BackgroundTasks`.
  - **PagerDuty** (`backend/integrations/pagerduty.py`): Triggers Events API v2 alerts for `SEV-1` and `SEV-2` incidents via `BackgroundTasks`.
- **Reproducible Evaluation Harness** (`backend/classifier/evaluate.py`): Stratified 80/20 holdout + 5-fold cross-validation with latency percentiles.
- **Interactive Dashboard** (`frontend/`): View aggregate incident stats, browse/filter persisted incident history, and classify new alerts in real time.

## Project Structure

```text
├── backend/
│   ├── classifier/         # ML (skops), LLM, ensemble classifiers, routing maps, evaluate.py
│   ├── data/               # Deterministic synthetic dataset generator
│   ├── integrations/       # Slack and PagerDuty alert integrations
│   ├── models/             # Pydantic schemas
│   ├── config.py           # Centralized pydantic-settings configuration
│   ├── storage.py          # SQLite persistence layer
│   └── main.py             # FastAPI application entry point
├── frontend/               # React + Vite + Tailwind CSS dashboard + Nginx Dockerfile
├── tests/                  # Unit and API integration tests (93%+ coverage)
├── .github/                # CI workflow, Dependabot, PR & issue templates
├── Dockerfile              # Multi-step backend container image
├── docker-compose.yml      # Full-stack local orchestration
├── Makefile                # Common dev, test, lint, eval, and audit tasks
├── pyproject.toml          # Packaging, ruff, mypy, and pytest-cov configuration
├── .env.example            # Required and optional environment variables template
└── requirements.txt        # Python runtime dependencies
```

## Quick Start

### Option A: Docker Compose (Recommended)

```bash
cp .env.example .env   # Optional: add ANTHROPIC_API_KEY / Slack / PagerDuty keys
docker compose up --build
```

- Dashboard: `http://localhost:3000`
- API + OpenAPI docs: `http://localhost:8000/docs`

### Option B: Local Development

#### 1. Backend Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt -e ".[dev]"
cp .env.example .env
```

Fill in `.env` with your credentials (`ANTHROPIC_API_KEY`, and optionally `ANTHROPIC_MODEL`, `SLACK_BOT_TOKEN`, `SLACK_CHANNEL_ID`, `PAGERDUTY_ROUTING_KEY`, `CORS_ORIGINS`).

Generate the deterministic synthetic dataset and train the local `skops` ML model:

```bash
python -m backend.data.generate_dataset --seed 42
python -m backend.classifier.ml_classifier
```

Start the FastAPI server:

```bash
uvicorn backend.main:app --reload
```

#### 2. Frontend Setup

```bash
cd frontend
npm ci
npm run dev
```

The dashboard runs on `http://localhost:5173` and proxies `/api` requests to `http://127.0.0.1:8000` (or set `VITE_API_BASE_URL` for external backends).

## API Endpoints

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/health` | Service health check |
| `POST` | `/classify` | Classify an incident using the ML + LLM ensemble and persist the result |
| `GET` | `/incidents` | List persisted and seeded incidents (`limit`, `offset`) |
| `GET` | `/incidents/{incident_id}` | Fetch a single incident by ID |
| `GET` | `/stats` | Aggregate incident counts by category, severity, and source |

## Evaluation

Run the dual-benchmark evaluation harness (`backend/eval/public_eval.py`), which trains the ML model on a 60% synthetic split, learns ensemble weights and the calibrated abstain threshold on a 20% validation split, and reports **Accuracy**, **Macro-F1**, and **10-bin ECE** separately for the held-out synthetic set and a 288-incident public Statuspage set (see [docs/evaluation.md](docs/evaluation.md) for data sources, mapping rules, and limitations):

```bash
python -m backend.eval.public_eval               # evaluate committed public snapshot
python -m backend.eval.public_eval --refresh     # fetch fresh public Statuspage feeds
```

Learned validation parameters (`seed=42`, offline `FakeLLMProvider` reference): **`ml_weight = 0.55`**, **`llm_weight = 0.45`**, **`abstain_threshold = 0.35`**.

### Synthetic Holdout Set (`n = 102`, 11 classes)

| Model | Accuracy | Macro-F1 | ECE (10-bin) | Abstain Rate | Selective Accuracy |
| :--- | :---: | :---: | :---: | :---: | :---: |
| ML-only (`TF-IDF + Calibrated LinearSVC`) | 1.0000 | 1.0000 | 0.1946 | — | — |
| Learned-Weight Ensemble (`0.55 ML / 0.45 LLM`) | 1.0000 | 1.0000 | 0.1956 | 0.0000 | 1.0000 |

### Public Statuspage Incident Set (`n = 288`, 7 live Statuspage feeds)

| Model | Accuracy | Macro-F1 | ECE (10-bin) | Abstain Rate | Selective Accuracy |
| :--- | :---: | :---: | :---: | :---: | :---: |
| ML-only (`TF-IDF + Calibrated LinearSVC`) | 0.1458 | 0.1378 | 0.0501 | — | — |
| Learned-Weight Ensemble (`0.55 ML / 0.45 LLM`) | 0.5139 | 0.4666 | 0.0929 | 0.0243 | 0.5196 |

> The gap between synthetic (`1.0000`) and public (`0.1458` ML-only → `0.5139` offline ensemble) highlights domain shift between synthetic fintech templates and real cloud Statuspage text, and why both sets are reported separately. For single-alert ML latency (`~1.78 ms` p50 / `~1.89 ms` p95), run `python -m backend.classifier.evaluate`.

## Tests & Quality Checks

Unit tests (`tests/test_classifier.py`, `tests/test_ml_and_llm.py`, `tests/test_integrations.py`) and FastAPI integration tests (`tests/test_api.py`) mock the Anthropic Claude LLM calls and external integrations, so the suite runs offline without `ANTHROPIC_API_KEY`:

```bash
make test       # pytest --cov=backend --cov-fail-under=85
make lint       # ruff check backend tests
make typecheck  # mypy backend
make audit      # pip-audit + npm audit
```

## License

This project is licensed under the Apache License 2.0 — see [LICENSE](LICENSE) for details.

## Citation

If you use this software in your work, please cite it using [CITATION.cff](CITATION.cff):

```bibtex
@software{parmasivan2026aiops_incident_classifier,
  author       = {Parmasivan, Sankaranainar},
  title        = {AIOps Incident Classifier},
  version      = {2.1.0},
  year         = {2026},
  url          = {https://github.com/sankaranainar-p/aiops-incident-classifier}
}
```
