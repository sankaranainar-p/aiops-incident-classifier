"""
LLM-based incident classifier using structured tool-calling across pluggable providers
(anthropic, gemini, ollama, deepinfra, and fake for tests).
"""
from __future__ import annotations

import logging
from typing import Any

from backend.classifier.maps import ROUTING_MAP, RUNBOOK_MAP
from backend.classifier.providers import (
    LLMProvider,
    LLMUnavailableError,
    get_provider,
)
from backend.models.schemas import (
    INCIDENT_CATEGORIES,
    Category,
    ClassificationOutput,
    IncidentInput,
    Severity,
)

logger = logging.getLogger(__name__)

__all__ = [
    "CLASSIFY_TOOL",
    "LLMUnavailableError",
    "SYSTEM_PROMPT",
    "classify",
]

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

CLASSIFY_TOOL: dict[str, Any] = {
    "name": "classify_incident",
    "description": "Classify a fintech infrastructure incident with severity, category, and routing",
    "input_schema": {
        "type": "object",
        "properties": {
            "category": {
                "type": "string",
                "enum": [c.value for c in INCIDENT_CATEGORIES],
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


def classify(
    incident: IncidentInput,
    provider: LLMProvider | str | None = None,
) -> ClassificationOutput:
    """Classify an incident using the configured LLM provider and shared tool schema.

    Raises:
        LLMUnavailableError: when the provider cannot be reached or lacks credentials.
    """
    active_provider = (
        provider
        if provider is not None and not isinstance(provider, str)
        else get_provider(provider)
    )

    user_message = f"Alert: {incident.alert_text}"
    if incident.source:
        user_message += f"\nSource: {incident.source}"
    if incident.timestamp:
        user_message += f"\nTimestamp: {incident.timestamp}"

    tool_input = active_provider.invoke_tool(SYSTEM_PROMPT, user_message, CLASSIFY_TOOL)

    if tool_input is None:
        logger.warning(
            "Provider %s response missing classify_incident tool call; using fallback",
            active_provider.name,
        )
        return _fallback()

    try:
        category = Category(tool_input["category"])
        if category == Category.ABSTAIN:
            return _fallback()
        severity = Severity(tool_input["severity"])
        confidence = float(tool_input.get("confidence", 0.8))
        confidence = min(max(confidence, 0.0), 1.0)
        recommended_action = str(tool_input.get("recommended_action", RUNBOOK_MAP[category][0]))
        auto_remediation = bool(tool_input.get("auto_remediation", False))
        escalation_required = bool(tool_input.get("escalation_required", False))
        reasoning = tool_input.get("reasoning")
    except (KeyError, ValueError, TypeError):
        logger.warning("Invalid tool_use payload from provider %s; using fallback", active_provider.name)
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
