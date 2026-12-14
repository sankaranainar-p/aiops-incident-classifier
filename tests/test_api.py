"""
Integration tests for all FastAPI endpoints.
External ML/LLM/Slack/PagerDuty calls are mocked; SQLite uses an isolated tmp_path store.
"""
import json
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import backend.main as main_module
from backend.main import app
from backend.models.schemas import (
    Category,
    ClassificationOutput,
    EnsembleOutput,
    Severity,
)
from backend.storage import IncidentStore

client = TestClient(app)


@pytest.fixture(autouse=True)
def isolated_store(tmp_path, monkeypatch):
    """Give every test a clean SQLite database and empty JSON seed path."""
    store = IncidentStore(tmp_path / "test_incidents.db")
    monkeypatch.setattr(main_module, "_store", store)
    monkeypatch.setattr(main_module, "INCIDENTS_PATH", tmp_path / "nonexistent.json")
    return store


def _ensemble_output(
    category: Category = Category.APPLICATION,
    severity: Severity = Severity.SEV2,
    confidence: float = 0.85,
    agreement: bool = True,
    incident_id: str = "test-id-001",
    llm_status: str = "ok",
) -> EnsembleOutput:
    result = ClassificationOutput(
        category=category,
        severity=severity,
        confidence=confidence,
        recommended_action="Check APM traces",
        runbook=["Step 1", "Step 2"],
        route_to="App Engineering On-Call",
        auto_remediation=False,
        escalation_required=severity == Severity.SEV1,
    )
    return EnsembleOutput(
        ml_result=result,
        llm_result=result if llm_status == "ok" else None,
        final_decision=result,
        agreement=agreement,
        llm_status=llm_status,
        incident_id=incident_id,
    )


# --- GET /health ---


def test_health_returns_ok():
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["service"] == "aiops-incident-classifier"
    assert "version" in body


# --- POST /classify ---


def test_classify_returns_ensemble_output_and_persists():
    mock_result = _ensemble_output()
    with (
        patch("backend.main.ensemble.classify", return_value=mock_result),
        patch("backend.main.slack.notify", return_value=False),
        patch("backend.main.pagerduty.trigger", return_value=False),
    ):
        resp = client.post(
            "/classify",
            json={"alert_text": "Payment service error rate spike", "source": "Datadog"},
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["final_decision"]["category"] == Category.APPLICATION.value
    assert body["agreement"] is True

    # Verify persistence in GET /incidents and GET /stats
    listed = client.get("/incidents").json()
    assert len(listed) == 1
    assert listed[0]["id"] == "test-id-001"
    assert listed[0]["confidence"] == pytest.approx(0.85)
    assert listed[0]["llm_status"] == "ok"

    stats = client.get("/stats").json()
    assert stats["total_incidents"] == 1
    assert stats["by_category"]["application"] == 1


def test_classify_sev1_triggers_slack_and_pagerduty():
    mock_result = _ensemble_output(category=Category.DDOS_ATTACK, severity=Severity.SEV1)
    with (
        patch("backend.main.ensemble.classify", return_value=mock_result),
        patch("backend.main.slack.notify", return_value=True) as mock_slack,
        patch("backend.main.pagerduty.trigger", return_value=True) as mock_pd,
    ):
        resp = client.post(
            "/classify",
            json={"alert_text": "DDoS attack detected on payment gateway", "source": "Datadog"},
        )

    assert resp.status_code == 200
    mock_slack.assert_called_once()
    mock_pd.assert_called_once()


def test_classify_non_sev1_does_not_trigger_slack():
    mock_result = _ensemble_output(category=Category.APPLICATION, severity=Severity.SEV2)
    with (
        patch("backend.main.ensemble.classify", return_value=mock_result),
        patch("backend.main.slack.notify", return_value=False) as mock_slack,
        patch("backend.main.pagerduty.trigger", return_value=False),
    ):
        resp = client.post("/classify", json={"alert_text": "App error rate at 5%"})

    assert resp.status_code == 200
    mock_slack.assert_not_called()


def test_classify_with_source_and_timestamp():
    mock_result = _ensemble_output()
    with (
        patch("backend.main.ensemble.classify", return_value=mock_result),
        patch("backend.main.slack.notify", return_value=False),
        patch("backend.main.pagerduty.trigger", return_value=False),
    ):
        resp = client.post(
            "/classify",
            json={
                "alert_text": "Database replication lag detected",
                "source": "Dynatrace",
                "timestamp": "2026-01-15T14:32:00Z",
            },
        )

    assert resp.status_code == 200


def test_classify_rejects_too_short_alert_text():
    resp = client.post("/classify", json={"alert_text": "hi"})
    assert resp.status_code == 422


def test_classify_hides_internal_error_details():
    with patch("backend.main.ensemble.classify", side_effect=RuntimeError("secret internal path")):
        resp = client.post("/classify", json={"alert_text": "Unexpected runtime failure test"})
    assert resp.status_code == 500
    assert resp.json()["detail"] == "Internal classification error"


# --- GET /incidents ---


def test_list_incidents_returns_empty_when_no_dataset():
    resp = client.get("/incidents")
    assert resp.status_code == 200
    assert resp.json() == []


def test_list_incidents_with_seeded_dataset(tmp_path, monkeypatch):
    dataset = [
        {
            "id": f"id-{i}",
            "title": f"Alert {i}",
            "description": "desc",
            "category": "application",
            "severity": "SEV-2",
            "source": "Datadog",
        }
        for i in range(10)
    ]
    incidents_file = tmp_path / "incidents.json"
    incidents_file.write_text(json.dumps(dataset), encoding="utf-8")
    monkeypatch.setattr(main_module, "INCIDENTS_PATH", incidents_file)

    resp = client.get("/incidents?limit=5&offset=0")
    assert resp.status_code == 200
    assert len(resp.json()) == 5

    resp2 = client.get("/incidents?limit=5&offset=5")
    assert resp2.status_code == 200
    assert len(resp2.json()) == 5


def test_get_incident_by_id(tmp_path, monkeypatch):
    dataset = [
        {
            "id": "abc-123",
            "title": "Test alert",
            "description": "desc",
            "category": "network",
            "severity": "SEV-3",
            "source": "Splunk",
        }
    ]
    incidents_file = tmp_path / "incidents.json"
    incidents_file.write_text(json.dumps(dataset), encoding="utf-8")
    monkeypatch.setattr(main_module, "INCIDENTS_PATH", incidents_file)

    resp = client.get("/incidents/abc-123")
    assert resp.status_code == 200
    assert resp.json()["id"] == "abc-123"


def test_get_incident_not_found():
    resp = client.get("/incidents/nonexistent-id")
    assert resp.status_code == 404


# --- GET /stats ---


def test_stats_returns_empty_when_no_dataset():
    resp = client.get("/stats")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total_incidents"] == 0
    assert body["by_category"] == {}
    assert body["by_severity"] == {}


def test_stats_counts_correctly(tmp_path, monkeypatch):
    dataset = [
        {"id": "1", "title": "a", "description": "d", "category": "application", "severity": "SEV-1", "source": "Datadog"},
        {"id": "2", "title": "b", "description": "d", "category": "application", "severity": "SEV-2", "source": "Splunk"},
        {"id": "3", "title": "c", "description": "d", "category": "database", "severity": "SEV-1", "source": "Dynatrace"},
    ]
    incidents_file = tmp_path / "incidents.json"
    incidents_file.write_text(json.dumps(dataset), encoding="utf-8")
    monkeypatch.setattr(main_module, "INCIDENTS_PATH", incidents_file)

    resp = client.get("/stats")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total_incidents"] == 3
    assert body["by_category"]["application"] == 2
    assert body["by_category"]["database"] == 1
    assert body["by_severity"]["SEV-1"] == 2
    assert body["by_source"]["Datadog"] == 1
    assert body["by_source"]["Splunk"] == 1
    assert body["by_source"]["Dynatrace"] == 1
