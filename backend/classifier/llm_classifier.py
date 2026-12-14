"""
LLM-based incident classifier using Claude with tool_use for structured output.
Tool_use forces Claude to return a typed JSON schema — more reliable than parsing
free-form text or streaming JSON.
"""
from __future__ import annotations

import logging
import os
from functools import lru_cache
from typing import Any

import anthropic
from anthropic.types import MessageParam, ToolChoiceToolParam, ToolParam

from backend.classifier.maps import ROUTING_MAP, RUNBOOK_MAP
from backend.models.schemas import Category, ClassificationOutput, IncidentInput, Severity

logger = logging.getLogger(__name__)


class LLMUnavailableError(Exception):
    """Raised when the LLM cannot be reached due to auth, permission, or billing issues."""


SYSTEM_PROMPT = """\
You are an expert AIOps incident classification engine for a fintech/payments infrastructure.
Analyze the incident alert and call the classify_incident tool with accurate values.

Severity guide:
- SEV-1: Production outage, revenue impact, data breach, DDoS under attack
- SEV-2: Degraded service, significant user impact, partial availability loss
- SEV-3: Minor degradation, workaround available, low user impact
- SEV-4: Informational, no immediate user impact

Auto-remediation: true only for availability_drop, http_500_spike, or performance_degradation
Escalation required: true for SEV-1 or SEV-2, or any security/ddos_attack/availability incident
"""

CLASSIFY_TOOL: ToolParam = {
    "name": "classify_incident",
    "description": "Classify a fintech infrastructure incident with severity, category, and routing",
    "input_schema": {
        "type": "object",
        "properties": {
            "category": {
                "type": "string",
                "enum": [c.value for c in Category],
                "description": "Incident category",
            },
            "severity": {
                "type": "string",
                "enum": [s.value for s in Severity],
                "description": "Incident severity level",
            },
            "confidence": {
                "type": "number",
                "description": "Confidence score between 0.0 and 1.0",
            },
            "recommended_action": {
                "type": "string",
                "description": "Single most important immediate action to take",
            },
            "auto_remediation": {
                "type": "boolean",
                "description": "Whether an automated remediation script can handle this",
            },
            "escalation_required": {
                "type": "boolean",
                "description": "Whether this requires immediate human escalation",
            },
            "reasoning": {
                "type": "string",
                "description": "One-sentence explanation of the classification",
            },
        },
        "required": [
            "category",
            "severity",
            "confidence",
            "recommended_action",
            "auto_remediation",
            "escalation_required",
        ],
    },
}


@lru_cache(maxsize=4)
def _get_client(api_key: str) -> anthropic.Anthropic:
    return anthropic.Anthropic(api_key=api_key)


def classify(incident: IncidentInput) -> ClassificationOutput:
    """Classify an incident using Claude tool_use for structured output.

    Raises:
        LLMUnavailableError: when auth/permission/billing prevents the API call.
    """
    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        raise LLMUnavailableError("ANTHROPIC_API_KEY is not configured")

    model = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-6")
    client = _get_client(api_key)

    user_message = f"Alert: {incident.alert_text}"
    if incident.source:
        user_message += f"\nSource: {incident.source}"
    if incident.timestamp:
        user_message += f"\nTimestamp: {incident.timestamp}"

    tool_choice: ToolChoiceToolParam = {"type": "tool", "name": "classify_incident"}
    messages: list[MessageParam] = [{"role": "user", "content": user_message}]

    try:
        response = client.messages.create(
            model=model,
            max_tokens=1024,
            system=SYSTEM_PROMPT,
            tools=[CLASSIFY_TOOL],
            tool_choice=tool_choice,
            messages=messages,
        )
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
        logger.warning("Anthropic auth/permission error; falling back to ML: %s", exc)
        raise LLMUnavailableError(str(exc)) from exc
    except Exception as exc:
        if "credit" in str(exc).lower():
            logger.warning("Anthropic billing/credit error; falling back to ML: %s", exc)
            raise LLMUnavailableError(str(exc)) from exc
        raise

    tool_input: dict[str, Any] | None = None
    for block in response.content:
        if getattr(block, "type", None) == "tool_use" and getattr(block, "name", None) == "classify_incident":
            raw_input = getattr(block, "input", None)
            if isinstance(raw_input, dict):
                tool_input = raw_input
            break

    if tool_input is None:
        logger.warning("LLM response missing classify_incident tool_use block; using fallback")
        return _fallback()

    try:
        category = Category(tool_input["category"])
        severity = Severity(tool_input["severity"])
        confidence = float(tool_input.get("confidence", 0.8))
        confidence = min(max(confidence, 0.0), 1.0)
        recommended_action = str(tool_input.get("recommended_action", RUNBOOK_MAP[category][0]))
        auto_remediation = bool(tool_input.get("auto_remediation", False))
        escalation_required = bool(tool_input.get("escalation_required", False))
        reasoning = tool_input.get("reasoning")
    except (KeyError, ValueError, TypeError):
        logger.warning("Invalid tool_use payload from LLM; using fallback")
        return _fallback()

    if category == Category.DDOS_ATTACK:
        severity = Severity.SEV1
        escalation_required = True

    if category == Category.HTTP_500_SPIKE and confidence > 0.8:
        escalation_required = True

    return ClassificationOutput(
        category=category,
        severity=severity,
        confidence=confidence,
        recommended_action=recommended_action,
        runbook=RUNBOOK_MAP[category],
        route_to=ROUTING_MAP[category],
        auto_remediation=auto_remediation,
        escalation_required=escalation_required,
        reasoning=reasoning,
    )


def _fallback() -> ClassificationOutput:
    """Safe fallback classification when the model response is unusable."""
    cat = Category.APPLICATION
    return ClassificationOutput(
        category=cat,
        severity=Severity.SEV3,
        confidence=0.4,
        recommended_action=RUNBOOK_MAP[cat][0],
        runbook=RUNBOOK_MAP[cat],
        route_to=ROUTING_MAP[cat],
        auto_remediation=False,
        escalation_required=False,
        reasoning="LLM returned unexpected response; defaulting to application/SEV-3",
    )
