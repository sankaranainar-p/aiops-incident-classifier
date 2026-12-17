"""
Calibration and validation-split weight learning for the ML + LLM ensemble.

- Learns (ml_weight, llm_weight) on a held-out validation split via grid search
  maximizing macro-F1 (tie-breaking on lowest Expected Calibration Error).
- Calibrates an abstain confidence threshold on the same validation split so
  low-confidence predictions emit the `abstain` label instead of guessing.
"""
from __future__ import annotations

import json
import os
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
from sklearn.metrics import f1_score

DEFAULT_WEIGHTS_PATH = Path(
    os.getenv("ENSEMBLE_WEIGHTS_PATH", "backend/models/ensemble_weights.json")
)


@dataclass(frozen=True)
class EnsembleWeights:
    ml_weight: float = 0.4
    llm_weight: float = 0.6
    abstain_threshold: float = 0.50
    val_macro_f1: float | None = None
    val_ece: float | None = None


def expected_calibration_error(
    y_true: Sequence[str],
    y_pred: Sequence[str],
    confidences: Sequence[float],
    n_bins: int = 10,
) -> float:
    """Compute standard top-label Expected Calibration Error (ECE) over equal-width bins."""
    n = len(y_true)
    if n == 0:
        return 0.0

    correct = np.array([1.0 if yt == yp else 0.0 for yt, yp in zip(y_true, y_pred, strict=True)])
    confs = np.clip(np.asarray(confidences, dtype=float), 0.0, 1.0)
    bin_edges = np.linspace(0.0, 1.0, n_bins + 1)

    ece = 0.0
    for idx in range(n_bins):
        low, high = bin_edges[idx], bin_edges[idx + 1]
        if idx == n_bins - 1:
            mask = (confs >= low) & (confs <= high)
        else:
            mask = (confs >= low) & (confs < high)
        count = int(np.sum(mask))
        if count == 0:
            continue
        bin_acc = float(np.mean(correct[mask]))
        bin_conf = float(np.mean(confs[mask]))
        ece += (count / n) * abs(bin_acc - bin_conf)
    return round(float(ece), 4)


def combine_predictions(
    ml_pred: str,
    ml_conf: float,
    llm_pred: str,
    llm_conf: float,
    ml_weight: float,
    llm_weight: float,
) -> tuple[str, float]:
    """Combine a single ML and LLM prediction pair under the given weights."""
    if ml_pred == llm_pred:
        blended = ml_conf * ml_weight + llm_conf * llm_weight
        return llm_pred, min(blended + 0.05, 1.0)

    ml_score = ml_conf * ml_weight
    llm_score = llm_conf * llm_weight
    if llm_score >= ml_score:
        return llm_pred, min(max(llm_conf * 0.9, 0.0), 1.0)
    return ml_pred, min(max(ml_conf * 0.9, 0.0), 1.0)


def learn_ensemble_weights(
    ml_preds: Sequence[str],
    ml_confs: Sequence[float],
    llm_preds: Sequence[str],
    llm_confs: Sequence[float],
    y_true: Sequence[str],
    target_selective_accuracy: float = 0.90,
    min_coverage: float = 0.50,
    step: float = 0.05,
) -> EnsembleWeights:
    """Learn (ml_weight, llm_weight) and calibrated abstain_threshold on a validation split."""
    if not y_true:
        return EnsembleWeights()

    best_w_ml = 0.4
    best_f1 = -1.0
    best_ece = float("inf")
    best_preds: list[str] = []
    best_confs: list[float] = []

    grid = np.round(np.arange(0.0, 1.0 + 1e-9, step), 4)
    for w_ml in grid:
        w_llm = round(float(1.0 - w_ml), 4)
        preds: list[str] = []
        confs: list[float] = []
        for mp, mc, lp, lc in zip(ml_preds, ml_confs, llm_preds, llm_confs, strict=True):
            p, c = combine_predictions(mp, mc, lp, lc, float(w_ml), w_llm)
            preds.append(p)
            confs.append(c)

        macro_f1 = float(f1_score(y_true, preds, average="macro", zero_division=0))
        ece = expected_calibration_error(y_true, preds, confs)

        if (macro_f1 > best_f1 + 1e-6) or (
            abs(macro_f1 - best_f1) <= 1e-6 and ece < best_ece
        ):
            best_f1 = macro_f1
            best_ece = ece
            best_w_ml = float(w_ml)
            best_preds = preds
            best_confs = confs

    abstain_threshold = _calibrate_abstain_threshold(
        y_true=y_true,
        y_pred=best_preds,
        confidences=best_confs,
        target_selective_accuracy=target_selective_accuracy,
        min_coverage=min_coverage,
    )

    return EnsembleWeights(
        ml_weight=round(best_w_ml, 4),
        llm_weight=round(1.0 - best_w_ml, 4),
        abstain_threshold=round(abstain_threshold, 4),
        val_macro_f1=round(best_f1, 4),
        val_ece=round(best_ece, 4),
    )


def _calibrate_abstain_threshold(
    y_true: Sequence[str],
    y_pred: Sequence[str],
    confidences: Sequence[float],
    target_selective_accuracy: float = 0.90,
    min_coverage: float = 0.50,
) -> float:
    """Choose the lowest confidence threshold achieving target selective accuracy."""
    n = len(y_true)
    if n == 0:
        return 0.50

    candidate_thresholds = [round(t, 2) for t in np.arange(0.35, 0.86, 0.05)]
    best_fallback_t = 0.50
    best_fallback_score = -1.0

    for t in candidate_thresholds:
        retained = [
            (yt, yp)
            for yt, yp, c in zip(y_true, y_pred, confidences, strict=True)
            if c >= t
        ]
        coverage = len(retained) / n
        if coverage < min_coverage or not retained:
            continue
        sel_acc = sum(1 for yt, yp in retained if yt == yp) / len(retained)
        if sel_acc >= target_selective_accuracy:
            return float(t)
        # Fallback: harmonic mean of selective accuracy and coverage
        score = (2 * sel_acc * coverage) / (sel_acc + coverage) if (sel_acc + coverage) else 0.0
        if score > best_fallback_score:
            best_fallback_score = score
            best_fallback_t = float(t)

    return best_fallback_t


def save_weights(weights: EnsembleWeights, path: Path | None = None) -> Path:
    dst = path or DEFAULT_WEIGHTS_PATH
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(json.dumps(asdict(weights), indent=2), encoding="utf-8")
    return dst


def load_weights(path: Path | None = None) -> EnsembleWeights:
    src = path or DEFAULT_WEIGHTS_PATH
    if not src.exists():
        return EnsembleWeights()
    data = json.loads(src.read_text(encoding="utf-8"))
    return EnsembleWeights(
        ml_weight=float(data.get("ml_weight", 0.4)),
        llm_weight=float(data.get("llm_weight", 0.6)),
        abstain_threshold=float(data.get("abstain_threshold", 0.50)),
        val_macro_f1=data.get("val_macro_f1"),
        val_ece=data.get("val_ece"),
    )
