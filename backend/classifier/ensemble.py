"""
Ensemble classifier: combines ML and LLM predictions using validation-learned
weights and emits an `abstain` label when calibrated confidence falls below
the calibrated abstain threshold.

Special rules (applied before severity override post-processing):
- ddos_attack: always forced to SEV-1 + escalation_required regardless of model output
- http_500_spike: escalation_required=True when final confidence > 0.8
- Agreement bonus: +0.05 confidence when both models agree on category
- Disagreement penalty: 0.9x confidence multiplier when models disagree

Post-processing severity overrides (run after both classifiers, both modes):
- availability_drop + alert contains availability % < 99.9  -> SEV-1 + escalation
- http_500_spike   + alert contains error rate   % > 5.0    -> SEV-1 + escalation
Sets ClassificationOutput.severity_override=True when triggered.
"""
from __future__ import annotations

import re

from backend.classifier import llm_classifier, ml_classifier
from backend.classifier.calibration import EnsembleWeights, load_weights
from backend.classifier.llm_classifier import LLMUnavailableError
from backend.classifier.maps import ROUTING_MAP, RUNBOOK_MAP
from backend.classifier.providers import LLMProvider
from backend.models.schemas import (
    Category,
    ClassificationOutput,
    EnsembleOutput,
    IncidentInput,
    Severity,
)

HTTP_500_ESCALATION_THRESHOLD = 0.8

# Regex to extract all bare percentage values from alert text (e.g. "96.8%", "7%")
_PCT_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*%")

AVAILABILITY_DROP_THRESHOLD = 99.9   # availability below this -> SEV-1
HTTP_500_ERROR_RATE_THRESHOLD = 5.0  # error rate above this  -> SEV-1


def classify(
    incident: IncidentInput,
    incident_id: str | None = None,
    weights: EnsembleWeights | None = None,
    provider: LLMProvider | str | None = None,
) -> EnsembleOutput:
    active_weights = weights or load_weights()
    ml_result = ml_classifier.classify(incident)

    try:
        llm_result = (
            llm_classifier.classify(incident, provider=provider)
            if provider is not None
            else llm_classifier.classify(incident)
        )
        llm_status = "ok"
    except LLMUnavailableError:
        return _ml_only_result(ml_result, incident, incident_id, weights=active_weights)

    agreement = ml_result.category == llm_result.category

    if agreement:
        blended_confidence = (
            ml_result.confidence * active_weights.ml_weight
            + llm_result.confidence * active_weights.llm_weight
        )
        final_confidence = min(blended_confidence + 0.05, 1.0)
        base = llm_result
    else:
        ml_weighted = ml_result.confidence * active_weights.ml_weight
        llm_weighted = llm_result.confidence * active_weights.llm_weight
        base = llm_result if llm_weighted >= ml_weighted else ml_result
        final_confidence = base.confidence * 0.9

    final_category = base.category
    final_severity = base.severity
    final_escalation = base.escalation_required

    if final_category == Category.DDOS_ATTACK:
        final_severity = Severity.SEV1
        final_escalation = True

    if final_category == Category.HTTP_500_SPIKE and final_confidence > HTTP_500_ESCALATION_THRESHOLD:
        final_escalation = True

    if final_severity == Severity.SEV1:
        final_escalation = True

    final_decision = ClassificationOutput(
        category=final_category,
        severity=final_severity,
        confidence=min(max(final_confidence, 0.0), 1.0),
        recommended_action=base.recommended_action,
        runbook=base.runbook,
        route_to=base.route_to,
        auto_remediation=base.auto_remediation,
        escalation_required=final_escalation,
        reasoning=base.reasoning,
    )

    final_decision = _apply_severity_overrides(final_decision, incident.alert_text)
    final_decision = _apply_abstain_gate(final_decision, active_weights.abstain_threshold)

    return EnsembleOutput(
        ml_result=ml_result,
        llm_result=llm_result,
        final_decision=final_decision,
        agreement=agreement,
        llm_status=llm_status,
        incident_id=incident_id,
    )


def _ml_only_result(
    ml_result: ClassificationOutput,
    incident: IncidentInput,
    incident_id: str | None,
    weights: EnsembleWeights | None = None,
) -> EnsembleOutput:
    """Build an EnsembleOutput using only the ML classifier when LLM is unavailable."""
    active_weights = weights or load_weights()
    final_category = ml_result.category
    final_severity = ml_result.severity
    final_escalation = ml_result.escalation_required

    if final_category == Category.DDOS_ATTACK:
        final_severity = Severity.SEV1
        final_escalation = True

    if final_severity == Severity.SEV1:
        final_escalation = True

    final_decision = ClassificationOutput(
        category=final_category,
        severity=final_severity,
        confidence=ml_result.confidence,
        recommended_action=ml_result.recommended_action,
        runbook=ml_result.runbook,
        route_to=ml_result.route_to,
        auto_remediation=ml_result.auto_remediation,
        escalation_required=final_escalation,
        reasoning="ML-only classification — LLM unavailable",
    )

    final_decision = _apply_severity_overrides(final_decision, incident.alert_text)
    final_decision = _apply_abstain_gate(final_decision, active_weights.abstain_threshold)

    return EnsembleOutput(
        ml_result=ml_result,
        llm_result=None,
        final_decision=final_decision,
        agreement=False,
        llm_status="unavailable",
        incident_id=incident_id,
    )


def _apply_severity_overrides(
    decision: ClassificationOutput,
    alert_text: str,
) -> ClassificationOutput:
    """Apply text-based severity override rules to a final_decision."""
    category = decision.category

    if category not in (Category.AVAILABILITY_DROP, Category.HTTP_500_SPIKE):
        return decision

    percentages = [float(m) for m in _PCT_RE.findall(alert_text)]

    triggered = False
    if category == Category.AVAILABILITY_DROP:
        triggered = any(p < AVAILABILITY_DROP_THRESHOLD for p in percentages)
    elif category == Category.HTTP_500_SPIKE:
        triggered = any(p > HTTP_500_ERROR_RATE_THRESHOLD for p in percentages)

    if not triggered:
        return decision

    return ClassificationOutput(
        category=decision.category,
        severity=Severity.SEV1,
        confidence=decision.confidence,
        recommended_action=decision.recommended_action,
        runbook=decision.runbook,
        route_to=decision.route_to,
        auto_remediation=decision.auto_remediation,
        escalation_required=True,
        severity_override=True,
        reasoning=decision.reasoning,
    )


def _apply_abstain_gate(
    decision: ClassificationOutput,
    abstain_threshold: float,
) -> ClassificationOutput:
    """Emit Category.ABSTAIN when calibrated confidence is below threshold.

    Deterministic safety rules (DDoS and text-based severity overrides) bypass abstention.
    """
    if decision.category == Category.DDOS_ATTACK or decision.severity_override:
        return decision

    if decision.confidence >= abstain_threshold:
        return decision

    return ClassificationOutput(
        category=Category.ABSTAIN,
        severity=decision.severity,
        confidence=decision.confidence,
        recommended_action=RUNBOOK_MAP[Category.ABSTAIN][0],
        runbook=RUNBOOK_MAP[Category.ABSTAIN],
        route_to=ROUTING_MAP[Category.ABSTAIN],
        auto_remediation=False,
        escalation_required=False,
        severity_override=False,
        abstained=True,
        reasoning=(
            f"Abstained: calibrated confidence {decision.confidence:.2f} "
            f"< threshold {abstain_threshold:.2f} (top guess: {decision.category.value})"
        ),
    )
