# AIOps Incident Classifier

An ML + LLM ensemble incident classification and routing platform for fintech/payments infrastructure, built with **FastAPI**, **scikit-learn**, **Anthropic Claude**, and a **React + Vite + Tailwind CSS** dashboard.

## Features

- **Hybrid Ensemble Classifier** (`backend/classifier/ensemble.py`): Combines a local TF-IDF + calibrated `LinearSVC` model (40% weight) with Claude structured `tool_use` classification (60% weight), with automatic fallback to ML-only mode if the LLM is unavailable.
- **Deterministic Safety Rules & Severity Overrides**:
  - `ddos_attack` is always escalated to `SEV-1`.
  - `availability_drop` with availability `< 99.9%` and `http_500_spike` with error rate `> 5.0%` are upgraded to `SEV-1` with `severity_override=True`.
- **Alerting Integrations**:
  - **Slack** (`backend/integrations/slack.py`): Sends rich Block Kit alerts for `SEV-1` incidents.
  - **PagerDuty** (`backend/integrations/pagerduty.py`): Triggers Events API v2 alerts for `SEV-1` and `SEV-2` incidents.
- **Interactive Dashboard** (`frontend/`): View aggregate incident stats, browse historical incidents, and classify new alerts in real time.

## Project Structure

```text
├── backend/
│   ├── classifier/         # ML, LLM, and ensemble classifiers + routing/runbook maps
│   ├── data/               # Synthetic dataset generator
│   ├── integrations/       # Slack and PagerDuty alert integrations
│   ├── models/             # Pydantic schemas
│   └── main.py             # FastAPI application entry point
├── frontend/               # React + Vite + Tailwind CSS dashboard
├── tests/                  # Unit and API integration tests
├── .env.example            # Required environment variables template
└── requirements.txt        # Python dependencies
```

## Quick Start

### 1. Backend Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Fill in `.env` with your credentials (`ANTHROPIC_API_KEY`, and optionally `SLACK_BOT_TOKEN`, `SLACK_CHANNEL_ID`, `PAGERDUTY_ROUTING_KEY`).

Generate the synthetic dataset and train the local ML model:

```bash
python -m backend.data.generate_dataset
python -m backend.classifier.ml_classifier
```

Start the FastAPI server:

```bash
uvicorn backend.main:app --reload
```

### 2. Frontend Setup

```bash
cd frontend
npm install
npm run dev
```

The dashboard runs on `http://localhost:5173` and proxies `/api` requests to `http://127.0.0.1:8000`.

## API Endpoints

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/health` | Service health check |
| `POST` | `/classify` | Classify an incident using the ML + LLM ensemble |
| `GET` | `/incidents` | List incidents from the dataset (`limit`, `offset`) |
| `GET` | `/incidents/{incident_id}` | Fetch a single incident by ID |
| `GET` | `/stats` | Aggregate incident counts by category, severity, and source |

## Tests

Unit tests (`tests/test_classifier.py`) and FastAPI integration tests (`tests/test_api.py`) mock the ML model and Anthropic Claude LLM calls, so the suite runs offline without `ANTHROPIC_API_KEY`:

```bash
pytest -v
```

## License

This project is licensed under the Apache License 2.0 — see [LICENSE](LICENSE) for details.

## Citation

If you use this software in your work, please cite it using [CITATION.cff](CITATION.cff):

```bibtex
@software{parmasivan2026aiops_incident_classifier,
  author       = {Parmasivan, Sankaranainar},
  title        = {AIOps Incident Classifier},
  version      = {2.0.0},
  year         = {2026},
  url          = {https://github.com/sankaranainar-p/aiops-incident-classifier}
}
```
