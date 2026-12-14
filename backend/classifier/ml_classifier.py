"""
ML-based incident classifier using TF-IDF + LinearSVC (scikit-learn).
CalibratedClassifierCV wraps LinearSVC to produce probability estimates.
Persists artifacts with skops (no pickle deserialization).
Train with: python -m backend.classifier.ml_classifier
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

import numpy as np
import skops.io as sio
from sklearn.calibration import CalibratedClassifierCV
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import LabelEncoder
from sklearn.svm import LinearSVC

from backend.classifier.maps import ROUTING_MAP, RUNBOOK_MAP
from backend.models.schemas import Category, ClassificationOutput, IncidentInput, Severity

logger = logging.getLogger(__name__)

MODEL_PATH = Path(os.getenv("ML_MODEL_PATH", "backend/models/ml_model.skops"))
DATA_PATH = Path("backend/data/incidents.json")

SEVERITY_MAP: dict[str, Severity] = {
    "infrastructure": Severity.SEV2,
    "application": Severity.SEV2,
    "database": Severity.SEV1,
    "network": Severity.SEV2,
    "security": Severity.SEV1,
    "data_pipeline": Severity.SEV3,
    "performance_degradation": Severity.SEV3,
    "availability": Severity.SEV1,
    "ddos_attack": Severity.SEV1,
    "availability_drop": Severity.SEV2,
    "http_500_spike": Severity.SEV2,
}

# Categories that require immediate escalation
ESCALATION_CATEGORIES = {
    Category.DDOS_ATTACK,
    Category.SECURITY,
    Category.AVAILABILITY,
    Category.DATABASE,
}

# Categories eligible for auto-remediation
AUTO_REMEDIATION_CATEGORIES = {
    Category.HTTP_500_SPIKE,
    Category.AVAILABILITY_DROP,
    Category.PERFORMANCE_DEGRADATION,
}

# Explicit allowlist of safe scikit-learn / numpy / scipy types for skops loading
_TRUSTED_PREFIXES = ("sklearn.", "numpy.", "scipy.", "builtins.")

_pipeline: Pipeline | None = None
_label_encoder: LabelEncoder | None = None


def build_pipeline() -> Pipeline:
    """Create a fresh TF-IDF + calibrated LinearSVC pipeline."""
    svc = CalibratedClassifierCV(LinearSVC(C=1.0, max_iter=2000, random_state=42))
    return Pipeline(
        [
            ("tfidf", TfidfVectorizer(ngram_range=(1, 2), max_features=8000, sublinear_tf=True)),
            ("clf", svc),
        ]
    )


def reset_cache() -> None:
    """Clear the in-memory cached model (useful for tests or hot-reloading)."""
    global _pipeline, _label_encoder
    _pipeline = None
    _label_encoder = None


def _load_skops_artifact(path: Path) -> tuple[Pipeline, LabelEncoder]:
    unknown_types = sio.get_untrusted_types(file=path)
    disallowed = [t for t in unknown_types if not t.startswith(_TRUSTED_PREFIXES)]
    if disallowed:
        raise ValueError(f"Refusing to load untrusted types from model artifact: {disallowed}")
    artifact = sio.load(path, trusted=unknown_types)
    return artifact["pipeline"], artifact["label_encoder"]


def _load_model() -> tuple[Pipeline, LabelEncoder]:
    global _pipeline, _label_encoder
    if _pipeline is None or _label_encoder is None:
        if not MODEL_PATH.exists():
            train()
        _pipeline, _label_encoder = _load_skops_artifact(MODEL_PATH)
    return _pipeline, _label_encoder


def train(
    data_path: Path | None = None,
    model_path: Path | None = None,
) -> Path:
    """Train the classifier from incidents.json and save the skops artifact."""
    src = data_path or DATA_PATH
    dst = model_path or MODEL_PATH

    if not src.exists():
        raise FileNotFoundError(
            f"{src} not found. Run: python -m backend.data.generate_dataset"
        )

    with open(src, encoding="utf-8") as f:
        records = json.load(f)

    texts = [
        r.get("alert_text") or f"{r.get('title', '')} {r.get('description', '')}"
        for r in records
    ]
    labels = [r["category"] for r in records]

    le = LabelEncoder()
    y = le.fit_transform(labels)

    pipeline = build_pipeline()
    pipeline.fit(texts, y)

    dst.parent.mkdir(parents=True, exist_ok=True)
    sio.dump({"pipeline": pipeline, "label_encoder": le}, dst)
    logger.info("Model saved to %s (%d training records)", dst, len(records))
    return dst


def classify(incident: IncidentInput) -> ClassificationOutput:
    """Classify an incident using the trained ML pipeline."""
    pipeline, le = _load_model()

    proba = pipeline.predict_proba([incident.alert_text])[0]
    pred_idx = int(np.argmax(proba))
    confidence = float(proba[pred_idx])
    category_str = str(le.inverse_transform([pred_idx])[0])
    category = Category(category_str)
    severity = SEVERITY_MAP.get(category_str, Severity.SEV3)

    if category == Category.DDOS_ATTACK:
        severity = Severity.SEV1

    escalation = category in ESCALATION_CATEGORIES or severity == Severity.SEV1
    auto_rem = category in AUTO_REMEDIATION_CATEGORIES and severity != Severity.SEV1

    return ClassificationOutput(
        category=category,
        severity=severity,
        confidence=confidence,
        recommended_action=RUNBOOK_MAP[category][0],
        runbook=RUNBOOK_MAP[category],
        route_to=ROUTING_MAP[category],
        auto_remediation=auto_rem,
        escalation_required=escalation,
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    path = train()
    print(f"Model saved to {path}")
