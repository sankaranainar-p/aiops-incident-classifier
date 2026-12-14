"""Unit tests for Slack and PagerDuty alerting integrations."""
from unittest.mock import MagicMock, patch

import httpx
from slack_sdk.errors import SlackApiError

from backend.integrations import pagerduty, slack
from backend.models.schemas import (
    Category,
    ClassificationOutput,
    EnsembleOutput,
    Severity,
)


def _sample_result(severity: Severity = Severity.SEV1) -> EnsembleOutput:
    out = ClassificationOutput(
        category=Category.DDOS_ATTACK if severity == Severity.SEV1 else Category.APPLICATION,
        severity=severity,
        confidence=0.91,
        recommended_action="Enable rate limiting",
        runbook=["Step 1", "Step 2"],
        route_to="Security Response",
        auto_remediation=False,
        escalation_required=severity == Severity.SEV1,
        reasoning="Test reasoning",
    )
    return EnsembleOutput(
        ml_result=out,
        llm_result=out,
        final_decision=out,
        agreement=True,
        incident_id="inc-001",
    )


# --- Slack ---


def test_slack_returns_false_without_env(monkeypatch):
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    monkeypatch.delenv("SLACK_CHANNEL_ID", raising=False)
    assert slack.notify("DDoS detected", _sample_result(Severity.SEV1)) is False


def test_slack_skips_non_sev1(monkeypatch):
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-fake")
    monkeypatch.setenv("SLACK_CHANNEL_ID", "C12345")
    assert slack.notify("Minor error", _sample_result(Severity.SEV2)) is False


def test_slack_posts_sev1_successfully(monkeypatch):
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-fake")
    monkeypatch.setenv("SLACK_CHANNEL_ID", "C12345")
    mock_client = MagicMock()
    with patch("backend.integrations.slack.WebClient", return_value=mock_client):
        ok = slack.notify("DDoS attack on gateway", _sample_result(Severity.SEV1))
    assert ok is True
    mock_client.chat_postMessage.assert_called_once()


def test_slack_handles_api_error(monkeypatch):
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-fake")
    monkeypatch.setenv("SLACK_CHANNEL_ID", "C12345")
    mock_client = MagicMock()
    mock_client.chat_postMessage.side_effect = SlackApiError("err", response={"ok": False})
    with patch("backend.integrations.slack.WebClient", return_value=mock_client):
        ok = slack.notify("DDoS attack on gateway", _sample_result(Severity.SEV1))
    assert ok is False


# --- PagerDuty ---


def test_pagerduty_returns_false_without_key(monkeypatch):
    monkeypatch.delenv("PAGERDUTY_ROUTING_KEY", raising=False)
    assert pagerduty.trigger("Outage", _sample_result(Severity.SEV1)) is False


def test_pagerduty_skips_sev3_and_sev4(monkeypatch):
    monkeypatch.setenv("PAGERDUTY_ROUTING_KEY", "pd-fake-key")
    assert pagerduty.trigger("Low impact", _sample_result(Severity.SEV3)) is False
    assert pagerduty.trigger("Info", _sample_result(Severity.SEV4)) is False


def test_pagerduty_triggers_on_sev1_and_sev2(monkeypatch):
    monkeypatch.setenv("PAGERDUTY_ROUTING_KEY", "pd-fake-key")
    mock_resp = MagicMock(status_code=202)
    with patch("backend.integrations.pagerduty.httpx.post", return_value=mock_resp) as mock_post:
        assert pagerduty.trigger("Gateway down", _sample_result(Severity.SEV1)) is True
        assert pagerduty.trigger("Degraded API", _sample_result(Severity.SEV2)) is True
    assert mock_post.call_count == 2


def test_pagerduty_handles_request_error(monkeypatch):
    monkeypatch.setenv("PAGERDUTY_ROUTING_KEY", "pd-fake-key")
    with patch(
        "backend.integrations.pagerduty.httpx.post",
        side_effect=httpx.ConnectError("network down"),
    ):
        assert pagerduty.trigger("Gateway down", _sample_result(Severity.SEV1)) is False
