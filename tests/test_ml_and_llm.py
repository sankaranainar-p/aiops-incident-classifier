"""Unit tests for dataset generation, ML classifier (skops), evaluation, and LLM classifier."""
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.classifier import evaluate as evaluator
from backend.classifier import llm_classifier, ml_classifier
from backend.data.generate_dataset import generate
from backend.models.schemas import Category, IncidentInput, Severity


def test_generate_dataset_is_deterministic_and_aligned():
    d1 = generate(n_per_category=10, seed=123)
    d2 = generate(n_per_category=10, seed=123)
    assert d1 == d2
    assert len(d1) == 110
    for rec in d1:
        if rec["category"] == "ddos_attack":
            assert rec["severity"] == "SEV-1"


def test_ml_classifier_train_save_skops_and_classify(tmp_path, monkeypatch):
    records = generate(n_per_category=15, seed=42)
    data_path = tmp_path / "incidents.json"
    model_path = tmp_path / "ml_model.skops"
    data_path.write_text(json.dumps(records), encoding="utf-8")

    monkeypatch.setattr(ml_classifier, "DATA_PATH", data_path)
    monkeypatch.setattr(ml_classifier, "MODEL_PATH", model_path)
    ml_classifier.reset_cache()

    saved = ml_classifier.train(data_path=data_path, model_path=model_path)
    assert saved == model_path
    assert model_path.exists()

    out = ml_classifier.classify(
        IncidentInput(
            alert_text="Volumetric DDoS attack detected: 800k req/s hitting payment-gateway WAF"
        )
    )
    assert out.category == Category.DDOS_ATTACK
    assert out.severity == Severity.SEV1
    assert out.escalation_required is True
    assert 0.0 <= out.confidence <= 1.0


def test_ml_classifier_missing_dataset_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        ml_classifier.train(
            data_path=tmp_path / "missing.json",
            model_path=tmp_path / "model.skops",
        )


def test_evaluate_harness_returns_metrics():
    records = generate(n_per_category=15, seed=7)
    metrics = evaluator.evaluate(records=records, seed=7, cv_folds=3)
    assert metrics["samples"] == 165
    assert metrics["classes"] == 11
    assert 0.5 <= metrics["holdout_accuracy"] <= 1.0
    assert 0.5 <= metrics["cv_macro_f1_mean"] <= 1.0
    assert metrics["latency_p50_ms"] >= 0.0
    assert len(metrics["per_class_f1"]) == 11


# --- LLM classifier tests ---


def test_llm_classifier_missing_api_key_raises_unavailable(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(llm_classifier.LLMUnavailableError):
        llm_classifier.classify(IncidentInput(alert_text="Database connection pool exhausted"))


def test_llm_classifier_parses_tool_use_response(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-123")
    tool_block = SimpleNamespace(
        type="tool_use",
        name="classify_incident",
        input={
            "category": "ddos_attack",
            "severity": "SEV-3",  # should be forced to SEV-1
            "confidence": 0.94,
            "recommended_action": "Enable WAF rate limiting",
            "auto_remediation": False,
            "escalation_required": False,
            "reasoning": "High-volume traffic spike from rotating IPs.",
        },
    )
    mock_client = MagicMock()
    mock_client.messages.create.return_value = SimpleNamespace(content=[tool_block])

    with patch("backend.classifier.providers._get_anthropic_client", return_value=mock_client):
        result = llm_classifier.classify(
            IncidentInput(
                alert_text="Volumetric traffic surge on payment gateway",
                source="Datadog",
                timestamp="2026-01-01T00:00:00Z",
            )
        )

    assert result.category == Category.DDOS_ATTACK
    assert result.severity == Severity.SEV1
    assert result.escalation_required is True
    assert result.confidence == pytest.approx(0.94)


def test_llm_classifier_credit_error_raises_unavailable(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-123")
    mock_client = MagicMock()
    mock_client.messages.create.side_effect = RuntimeError("Insufficient credit balance")

    with (
        patch("backend.classifier.providers._get_anthropic_client", return_value=mock_client),
        pytest.raises(llm_classifier.LLMUnavailableError),
    ):
        llm_classifier.classify(IncidentInput(alert_text="Checkout service returning 500s"))


def test_llm_classifier_missing_tool_block_returns_fallback(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-123")
    mock_client = MagicMock()
    mock_client.messages.create.return_value = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="Not a tool call")]
    )

    with patch("backend.classifier.providers._get_anthropic_client", return_value=mock_client):
        result = llm_classifier.classify(IncidentInput(alert_text="Unknown alert text sample"))

    assert result.category == Category.APPLICATION
    assert result.severity == Severity.SEV3
    assert result.confidence == pytest.approx(0.4)


def test_llm_classifier_invalid_category_returns_fallback(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-123")
    bad_block = SimpleNamespace(
        type="tool_use",
        name="classify_incident",
        input={"category": "not_a_real_category", "severity": "SEV-1"},
    )
    mock_client = MagicMock()
    mock_client.messages.create.return_value = SimpleNamespace(content=[bad_block])

    with patch("backend.classifier.providers._get_anthropic_client", return_value=mock_client):
        result = llm_classifier.classify(IncidentInput(alert_text="Malformed LLM category test"))

    assert result.category == Category.APPLICATION
    assert result.severity == Severity.SEV3
