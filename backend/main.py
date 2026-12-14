"""
AIOps Incident Classifier — FastAPI entry point.
Start: uvicorn backend.main:app --reload
"""
from __future__ import annotations

import logging
import uuid
from typing import Any

from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

load_dotenv()

from backend.classifier import ensemble  # noqa: E402
from backend.classifier.llm_classifier import LLMUnavailableError  # noqa: E402
from backend.config import get_settings  # noqa: E402
from backend.integrations import pagerduty, slack  # noqa: E402
from backend.models.schemas import (  # noqa: E402
    EnsembleOutput,
    IncidentInput,
    IncidentRecord,
    Severity,
)
from backend.storage import IncidentStore  # noqa: E402

logger = logging.getLogger(__name__)
settings = get_settings()

APP_VERSION = "2.1.0"

app = FastAPI(
    title="AIOps Incident Classifier",
    description="ML + LLM ensemble for fintech incident classification and routing",
    version=APP_VERSION,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_methods=["*"],
    allow_headers=["*"],
)

INCIDENTS_PATH = settings.incidents_json_path
_store: IncidentStore | None = None


def get_store() -> IncidentStore:
    """Return the SQLite incident store, seeding from incidents.json if empty."""
    global _store
    if _store is None:
        _store = IncidentStore(settings.database_path)
    _store.seed_from_json(INCIDENTS_PATH)
    return _store


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "aiops-incident-classifier", "version": APP_VERSION}


@app.post("/classify", response_model=EnsembleOutput)
def classify_incident(
    incident: IncidentInput,
    background_tasks: BackgroundTasks,
) -> EnsembleOutput:
    """Classify an incident using the ML + LLM ensemble.

    Always returns 200 on valid input. When the LLM is unavailable, falls back
    to ML-only classification and sets llm_status='unavailable' in the response.
    """
    incident_id = str(uuid.uuid4())
    try:
        result = ensemble.classify(incident, incident_id=incident_id)
    except LLMUnavailableError:
        from backend.classifier import ml_classifier
        from backend.classifier.ensemble import _ml_only_result

        ml_out = ml_classifier.classify(incident)
        result = _ml_only_result(ml_out, incident, incident_id)
    except Exception:
        logger.exception("Incident classification failed for incident_id=%s", incident_id)
        raise HTTPException(status_code=500, detail="Internal classification error") from None

    get_store().save_classification(incident, result)

    # Dispatch external alerts without blocking the HTTP response
    if result.final_decision.severity == Severity.SEV1:
        background_tasks.add_task(slack.notify, incident.alert_text, result)
    background_tasks.add_task(pagerduty.trigger, incident.alert_text, result)

    return result


@app.get("/incidents", response_model=list[IncidentRecord])
def list_incidents(
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> list[dict[str, Any]]:
    """Return persisted and seeded incidents (newest first)."""
    return get_store().list_incidents(limit=limit, offset=offset)


@app.get("/incidents/{incident_id}", response_model=IncidentRecord)
def get_incident(incident_id: str) -> dict[str, Any]:
    match = get_store().get_incident(incident_id)
    if not match:
        raise HTTPException(status_code=404, detail="Incident not found")
    return match


@app.get("/stats")
def get_stats() -> dict[str, Any]:
    """Return aggregate statistics from the incident store."""
    return get_store().get_stats()
