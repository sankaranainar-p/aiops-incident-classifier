"""
Reproducible evaluation harness for the ML incident classifier.
Runs a stratified 80/20 holdout split + 5-fold cross-validation and measures
single-sample inference latency (p50 / p95).

Run: python -m backend.classifier.evaluate
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import numpy as np
from sklearn.metrics import accuracy_score, classification_report, f1_score
from sklearn.model_selection import StratifiedKFold, cross_val_score, train_test_split
from sklearn.preprocessing import LabelEncoder

from backend.classifier.ml_classifier import build_pipeline
from backend.data.generate_dataset import generate


def evaluate(
    records: list[dict[str, Any]] | None = None,
    seed: int = 42,
    test_size: float = 0.2,
    cv_folds: int = 5,
) -> dict[str, Any]:
    """Evaluate the TF-IDF + Calibrated LinearSVC pipeline and return metrics."""
    data = records if records is not None else generate(seed=seed)
    texts = [
        r.get("alert_text") or f"{r.get('title', '')} {r.get('description', '')}"
        for r in data
    ]
    labels = [r["category"] for r in data]

    le = LabelEncoder()
    y = le.fit_transform(labels)

    x_train, x_test, y_train, y_test = train_test_split(
        texts, y, test_size=test_size, random_state=seed, stratify=y
    )

    pipeline = build_pipeline()
    pipeline.fit(x_train, y_train)
    y_pred = pipeline.predict(x_test)

    holdout_accuracy = float(accuracy_score(y_test, y_pred))
    holdout_macro_f1 = float(f1_score(y_test, y_pred, average="macro"))
    holdout_weighted_f1 = float(f1_score(y_test, y_pred, average="weighted"))

    cv = StratifiedKFold(n_splits=cv_folds, shuffle=True, random_state=seed)
    cv_scores = cross_val_score(build_pipeline(), texts, y, cv=cv, scoring="f1_macro")

    # Measure single-alert inference latency on the holdout set
    latencies_ms: list[float] = []
    for text in x_test:
        start = time.perf_counter()
        pipeline.predict_proba([text])
        latencies_ms.append((time.perf_counter() - start) * 1000.0)

    report = classification_report(
        y_test, y_pred, target_names=list(le.classes_), output_dict=True, zero_division=0
    )

    return {
        "samples": len(data),
        "classes": len(le.classes_),
        "seed": seed,
        "holdout_accuracy": round(holdout_accuracy, 4),
        "holdout_macro_f1": round(holdout_macro_f1, 4),
        "holdout_weighted_f1": round(holdout_weighted_f1, 4),
        "cv_folds": cv_folds,
        "cv_macro_f1_mean": round(float(np.mean(cv_scores)), 4),
        "cv_macro_f1_std": round(float(np.std(cv_scores)), 4),
        "latency_p50_ms": round(float(np.percentile(latencies_ms, 50)), 3),
        "latency_p95_ms": round(float(np.percentile(latencies_ms, 95)), 3),
        "per_class_f1": {
            cls: round(float(report[cls]["f1-score"]), 4) for cls in le.classes_
        },
    }


if __name__ == "__main__":
    data_file = Path("backend/data/incidents.json")
    loaded = json.loads(data_file.read_text(encoding="utf-8")) if data_file.exists() else None
    results = evaluate(records=loaded)
    print(json.dumps(results, indent=2))
