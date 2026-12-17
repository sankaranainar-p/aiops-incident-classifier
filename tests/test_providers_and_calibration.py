"""Tests for multi-provider LLM adapters, calibration, learned weights, abstain gate, and public_eval."""
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx
import pytest

from backend.classifier import ensemble, llm_classifier
from backend.classifier.calibration import (
    EnsembleWeights,
    combine_predictions,
    expected_calibration_error,
    learn_ensemble_weights,
    load_weights,
    save_weights,
)
from backend.classifier.providers import (
    AnthropicProvider,
    DeepInfraProvider,
    FakeLLMProvider,
    GeminiProvider,
    LLMUnavailableError,
    OllamaProvider,
    get_provider,
)
from backend.eval import public_eval
from backend.models.schemas import Category, ClassificationOutput, IncidentInput, Severity

# --- Provider registry & FakeLLMProvider ---


def test_get_provider_supports_all_configured_names(monkeypatch):
    for name in ("anthropic", "gemini", "ollama", "deepinfra", "fake"):
        monkeypatch.setenv("LLM_PROVIDER", name)
        prov = get_provider()
        assert prov.name == name


def test_get_provider_rejects_unknown_name():
    with pytest.raises(ValueError, match="Unsupported LLM_PROVIDER"):
        get_provider("unknown_provider")


def test_fake_provider_end_to_end_via_llm_classifier(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    out = llm_classifier.classify(
        IncidentInput(alert_text="Volumetric DDoS attack on payment gateway WAF")
    )
    assert out.category == Category.DDOS_ATTACK
    assert out.severity == Severity.SEV1
    assert out.escalation_required is True

    default_out = llm_classifier.classify(
        IncidentInput(alert_text="Completely generic unclassified notice xyz")
    )
    assert default_out.category == Category.APPLICATION
    assert default_out.confidence < 0.5


def test_fake_provider_injected_error_raises():
    prov = FakeLLMProvider(error=LLMUnavailableError("forced offline"))
    with pytest.raises(LLMUnavailableError):
        llm_classifier.classify(
            IncidentInput(alert_text="Database connection pool exhausted"),
            provider=prov,
        )


# --- Gemini provider ---


def test_gemini_provider_missing_key_raises():
    prov = GeminiProvider(api_key="")
    with pytest.raises(LLMUnavailableError):
        prov.invoke_tool("sys", "msg", llm_classifier.CLASSIFY_TOOL)


def test_gemini_provider_parses_function_call():
    prov = GeminiProvider(api_key="test-gemini-key", model="gemini-2.5-flash")
    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "functionCall": {
                                "name": "classify_incident",
                                "args": {
                                    "category": "network",
                                    "severity": "SEV-2",
                                    "confidence": 0.88,
                                    "recommended_action": "Check BGP routes",
                                    "auto_remediation": False,
                                    "escalation_required": False,
                                },
                            }
                        }
                    ]
                }
            }
        ]
    }
    with patch("backend.classifier.providers.httpx.post", return_value=mock_resp):
        out = llm_classifier.classify(
            IncidentInput(alert_text="BGP flap across edge routers"), provider=prov
        )
    assert out.category == Category.NETWORK
    assert out.severity == Severity.SEV2


def test_gemini_provider_handles_auth_and_network_errors():
    prov = GeminiProvider(api_key="test-key")
    with (
        patch("backend.classifier.providers.httpx.post", return_value=MagicMock(status_code=403)),
        pytest.raises(LLMUnavailableError),
    ):
        prov.invoke_tool("sys", "msg", llm_classifier.CLASSIFY_TOOL)

    with (
        patch(
            "backend.classifier.providers.httpx.post",
            side_effect=httpx.ConnectError("down"),
        ),
        pytest.raises(LLMUnavailableError),
    ):
        prov.invoke_tool("sys", "msg", llm_classifier.CLASSIFY_TOOL)


# --- Ollama provider (local model auto-discovery) ---


def test_ollama_provider_auto_discovers_local_model_and_parses_tool_call():
    prov = OllamaProvider(base_url="http://localhost:11434", model="")
    tags_resp = MagicMock(status_code=200)
    tags_resp.json.return_value = {"models": [{"name": "llama3.2:latest"}]}

    chat_resp = MagicMock(status_code=200)
    chat_resp.json.return_value = {
        "message": {
            "tool_calls": [
                {
                    "function": {
                        "name": "classify_incident",
                        "arguments": {
                            "category": "database",
                            "severity": "SEV-1",
                            "confidence": 0.91,
                            "recommended_action": "Check replication lag",
                            "auto_remediation": False,
                            "escalation_required": True,
                        },
                    }
                }
            ]
        }
    }

    with (
        patch("backend.classifier.providers.httpx.get", return_value=tags_resp),
        patch("backend.classifier.providers.httpx.post", return_value=chat_resp) as mock_post,
    ):
        out = llm_classifier.classify(
            IncidentInput(alert_text="Primary Postgres replication lag spiking"),
            provider=prov,
        )

    assert out.category == Category.DATABASE
    assert mock_post.call_args.kwargs["json"]["model"] == "llama3.2:latest"


def test_ollama_provider_raises_when_unreachable_or_no_models():
    prov = OllamaProvider(base_url="http://localhost:11434", model="")
    with (
        patch("backend.classifier.providers.httpx.get", side_effect=httpx.ConnectError("refused")),
        pytest.raises(LLMUnavailableError),
    ):
        prov.invoke_tool("sys", "msg", llm_classifier.CLASSIFY_TOOL)

    empty_tags = MagicMock(status_code=200)
    empty_tags.json.return_value = {"models": []}
    with (
        patch("backend.classifier.providers.httpx.get", return_value=empty_tags),
        pytest.raises(LLMUnavailableError, match="No local Ollama models"),
    ):
        prov.invoke_tool("sys", "msg", llm_classifier.CLASSIFY_TOOL)


# --- DeepInfra provider ---


def test_deepinfra_provider_parses_json_string_arguments():
    prov = DeepInfraProvider(api_key="test-di-key")
    args_json = json.dumps(
        {
            "category": "http_500_spike",
            "severity": "SEV-2",
            "confidence": 0.87,
            "recommended_action": "Check app logs",
            "auto_remediation": True,
            "escalation_required": False,
        }
    )
    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = {
        "choices": [
            {
                "message": {
                    "tool_calls": [
                        {"function": {"name": "classify_incident", "arguments": args_json}}
                    ]
                }
            }
        ]
    }
    with patch("backend.classifier.providers.httpx.post", return_value=mock_resp):
        out = llm_classifier.classify(
            IncidentInput(alert_text="HTTP 500 error spike on checkout"), provider=prov
        )
    assert out.category == Category.HTTP_500_SPIKE
    assert out.escalation_required is True


def test_deepinfra_provider_missing_key_and_error():
    assert pytest.raises(
        LLMUnavailableError,
        DeepInfraProvider(api_key="").invoke_tool,
        "sys",
        "msg",
        llm_classifier.CLASSIFY_TOOL,
    )
    prov = DeepInfraProvider(api_key="test-di-key")
    with (
        patch("backend.classifier.providers.httpx.post", return_value=MagicMock(status_code=401)),
        pytest.raises(LLMUnavailableError),
    ):
        prov.invoke_tool("sys", "msg", llm_classifier.CLASSIFY_TOOL)


def test_anthropic_provider_parses_tool_use():
    prov = AnthropicProvider(api_key="sk-ant-test")
    block = SimpleNamespace(
        type="tool_use",
        name="classify_incident",
        input={
            "category": "security",
            "severity": "SEV-1",
            "confidence": 0.95,
            "recommended_action": "Rotate credentials",
            "auto_remediation": False,
            "escalation_required": True,
        },
    )
    mock_client = MagicMock()
    mock_client.messages.create.return_value = SimpleNamespace(content=[block])
    with patch("backend.classifier.providers._get_anthropic_client", return_value=mock_client):
        out = llm_classifier.classify(
            IncidentInput(alert_text="Unauthorized credential access"), provider=prov
        )
    assert out.category == Category.SECURITY
    assert out.severity == Severity.SEV1


# --- Calibration, learned weights, and abstain gate ---


def test_expected_calibration_error_bounds():
    assert expected_calibration_error([], [], []) == 0.0
    perfect = expected_calibration_error(["a", "b"], ["a", "b"], [1.0, 1.0])
    assert perfect == 0.0
    overconfident = expected_calibration_error(["a", "b"], ["b", "a"], [0.95, 0.95])
    assert overconfident == pytest.approx(0.95)


def test_learn_ensemble_weights_prefers_accurate_model_and_persists(tmp_path):
    y_true = ["database", "network", "security", "application", "database", "network"]
    # ML is right 100% of the time; LLM is wrong 50% of the time
    ml_preds = list(y_true)
    ml_confs = [0.9, 0.88, 0.92, 0.85, 0.91, 0.89]
    llm_preds = ["application", "network", "application", "application", "network", "network"]
    llm_confs = [0.8, 0.7, 0.8, 0.7, 0.8, 0.7]

    learned = learn_ensemble_weights(ml_preds, ml_confs, llm_preds, llm_confs, y_true)
    assert learned.ml_weight > learned.llm_weight
    assert 0.35 <= learned.abstain_threshold <= 0.85
    assert learned.val_macro_f1 == 1.0

    p, c = combine_predictions("database", 0.9, "network", 0.8, learned.ml_weight, learned.llm_weight)
    assert p == "database"
    assert 0.0 <= c <= 1.0

    weights_file = tmp_path / "weights.json"
    save_weights(learned, weights_file)
    reloaded = load_weights(weights_file)
    assert reloaded == learned
    assert load_weights(tmp_path / "missing.json") == EnsembleWeights()


def test_ensemble_abstains_below_calibrated_threshold():
    low_ml = ClassificationOutput(
        category=Category.APPLICATION,
        severity=Severity.SEV3,
        confidence=0.40,
        recommended_action="Check logs",
        runbook=["Step 1"],
        route_to="App Engineering On-Call",
        auto_remediation=False,
        escalation_required=False,
    )
    low_llm = ClassificationOutput(
        category=Category.NETWORK,
        severity=Severity.SEV3,
        confidence=0.42,
        recommended_action="Check routes",
        runbook=["Step 1"],
        route_to="Network Ops",
        auto_remediation=False,
        escalation_required=False,
    )
    weights = EnsembleWeights(ml_weight=0.5, llm_weight=0.5, abstain_threshold=0.60)
    with (
        patch("backend.classifier.ensemble.ml_classifier.classify", return_value=low_ml),
        patch("backend.classifier.ensemble.llm_classifier.classify", return_value=low_llm),
    ):
        res = ensemble.classify(
            IncidentInput(alert_text="Ambiguous warning message from edge"),
            weights=weights,
        )

    assert res.final_decision.category == Category.ABSTAIN
    assert res.final_decision.abstained is True
    assert res.final_decision.route_to == "Human Triage Queue"


# --- Public evaluation harness ---


def test_map_public_incident_rules_and_exclusions():
    assert public_eval.map_public_incident("Scheduled maintenance in US-East", "") is None
    assert public_eval.map_public_incident("Elevated 502 and 503 errors on API", "") == "http_500_spike"
    assert public_eval.map_public_incident("AMS3 Network Connectivity", "Packet loss observed") == "network"
    assert public_eval.map_public_incident("Increased latency on dashboard", "") == "performance_degradation"
    assert public_eval.map_public_incident("Unrelated status note", "All good") is None


def test_fetch_public_incidents_parses_statuspage_feed():
    fake_feed = {
        "incidents": [
            {
                "id": "inc-1",
                "name": "Elevated HTTP 503 errors",
                "shortlink": "https://stspg.io/abc",
                "created_at": "2026-12-01T00:00:00Z",
                "impact": "major",
                "incident_updates": [{"body": "Investigating elevated 5xx error rate"}],
            },
            {
                "id": "inc-2",
                "name": "Scheduled maintenance",
                "incident_updates": [{"body": "Planned window"}],
            },
        ]
    }
    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = fake_feed
    with patch("backend.eval.public_eval.httpx.get", return_value=mock_resp):
        items = public_eval.fetch_public_incidents(feeds={"github": "https://example.test/api"})
    assert len(items) == 1
    assert items[0]["category"] == "http_500_spike"
    assert items[0]["source"] == "github"


def test_run_evaluation_reports_synthetic_and_public_separately():
    report = public_eval.run_evaluation(provider=FakeLLMProvider(), seed=42)
    assert report["provider"] == "fake"
    assert "learned_weights" in report
    for split in ("synthetic", "public"):
        assert report[split]["samples"] > 0
        for model_key in ("ml_only", "ensemble"):
            assert 0.0 <= report[split][model_key]["accuracy"] <= 1.0
            assert 0.0 <= report[split][model_key]["macro_f1"] <= 1.0
            assert 0.0 <= report[split][model_key]["ece"] <= 1.0
        assert 0.0 <= report[split]["ensemble"]["abstain_rate"] <= 1.0
