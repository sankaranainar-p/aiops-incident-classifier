"""
Public vs. Synthetic evaluation harness for AIOps Incident Classifier.

Builds a labelled evaluation set from real public Atlassian Statuspage incident
feeds (GitHub, Cloudflare, Discord, DigitalOcean, Reddit, Vercel, Dropbox),
learns ensemble weights and a calibrated abstain threshold on a validation
split, and reports Accuracy, Macro-F1, ECE, and Abstain Rate separately for
the synthetic holdout set and the public incident set.

Usage:
    python -m backend.eval.public_eval                # run on committed snapshot
    python -m backend.eval.public_eval --refresh      # fetch fresh public incidents
    python -m backend.eval.public_eval --save-weights # persist learned weights JSON
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import httpx
import numpy as np
from sklearn.metrics import accuracy_score, f1_score
from sklearn.model_selection import train_test_split
from sklearn.preprocessing import LabelEncoder

from backend.classifier.calibration import (
    EnsembleWeights,
    combine_predictions,
    expected_calibration_error,
    learn_ensemble_weights,
    save_weights,
)
from backend.classifier.llm_classifier import classify as llm_classify
from backend.classifier.ml_classifier import build_pipeline
from backend.classifier.providers import FakeLLMProvider, LLMProvider
from backend.data.generate_dataset import generate
from backend.models.schemas import Category, IncidentInput

PUBLIC_SNAPSHOT_PATH = Path(__file__).parent / "public_incidents.json"

PUBLIC_FEEDS: dict[str, str] = {
    "github": "https://www.githubstatus.com/api/v2/incidents.json",
    "cloudflare": "https://www.cloudflarestatus.com/api/v2/incidents.json",
    "discord": "https://discordstatus.com/api/v2/incidents.json",
    "digitalocean": "https://status.digitalocean.com/api/v2/incidents.json",
    "reddit": "https://www.redditstatus.com/api/v2/incidents.json",
    "vercel": "https://www.vercel-status.com/api/v2/incidents.json",
    "dropbox": "https://status.dropbox.com/api/v2/incidents.json",
}

# Ordered deterministic mapping rules from public Statuspage text -> 11 categories.
# Documented verbatim in docs/evaluation.md.
PUBLIC_CATEGORY_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("ddos_attack", ("ddos", "denial of service", "botnet", "volumetric attack", "waf block")),
    ("security", ("ssl", "tls", "certificate", "auth", "login", "sign-in", "sign in", "sso", "oauth", "security", "token")),
    ("http_500_spike", ("500", "502", "503", "504", "5xx", "error rate", "elevated errors", "increased errors", "http errors")),
    ("database", ("database", "postgres", "mysql", "redis", "managed db", "sql", "storage cluster")),
    ("network", ("network", "connectivity", "bgp", "dns", "routing", "packet loss", "interconnect", "region connectivity", "isp")),
    ("data_pipeline", ("webhook", "queue", "pipeline", "sync", "analytics", "ingestion", "metrics delay", "billing export", "actions")),
    ("performance_degradation", ("latency", "slow", "response time", "degraded performance", "delay", "delays", "elevated response")),
    ("availability_drop", ("availability", "intermittent", "partial outage", "elevated failure", "degraded availability")),
    ("availability", ("outage", "unavailable", "down", "service disruption", "unreachable", "offline")),
    ("infrastructure", ("droplet", "kubernetes", "container", "compute", "build", "deployment", "worker", "vm", "node", "datacenter", "region")),
    ("application", ("api", "dashboard", "app", "ui", "mobile", "ios", "android", "web", "integration", "pages", "git", "issues", "pull request")),
]

_EXCLUDED_PHRASES = ("scheduled maintenance", "planned maintenance")


def map_public_incident(title: str, body: str) -> str | None:
    """Deterministically map a public Statuspage incident to one of the 11 categories."""
    combined = f"{title} {body}".lower()
    if any(p in combined for p in _EXCLUDED_PHRASES):
        return None
    for category, keywords in PUBLIC_CATEGORY_RULES:
        if any(kw in combined for kw in keywords):
            return category
    return None


def fetch_public_incidents(
    feeds: dict[str, str] | None = None,
    timeout: float = 15.0,
) -> list[dict[str, Any]]:
    """Fetch public incidents from Atlassian Statuspage JSON APIs and label them."""
    active_feeds = feeds or PUBLIC_FEEDS
    labelled: list[dict[str, Any]] = []

    for source, url in active_feeds.items():
        try:
            resp = httpx.get(url, timeout=timeout, follow_redirects=True)
            resp.raise_for_status()
            incidents = resp.json().get("incidents", [])
        except (httpx.HTTPError, ValueError):
            continue

        for inc in incidents:
            title = str(inc.get("name", "")).strip()
            updates = inc.get("incident_updates") or []
            body = str(updates[0].get("body", "")).strip() if updates else ""
            if not title or len(f"{title} {body}".strip()) < 10:
                continue

            category = map_public_incident(title, body)
            if category is None:
                continue

            alert_text = f"{title}. {body}" if body else title
            labelled.append(
                {
                    "id": f"{source}:{inc.get('id', '')}",
                    "source": source,
                    "url": inc.get("shortlink") or url,
                    "created_at": inc.get("created_at"),
                    "impact": inc.get("impact"),
                    "title": title,
                    "description": body,
                    "alert_text": alert_text[:1000],
                    "category": category,
                }
            )
    return labelled


def load_public_incidents(path: Path | None = None) -> list[dict[str, Any]]:
    src = path or PUBLIC_SNAPSHOT_PATH
    if not src.exists():
        raise FileNotFoundError(
            f"{src} not found. Run: python -m backend.eval.public_eval --refresh"
        )
    return list(json.loads(src.read_text(encoding="utf-8")))


def _predict_ml(
    pipeline: Any,
    label_encoder: LabelEncoder,
    texts: list[str],
) -> tuple[list[str], list[float]]:
    probas = pipeline.predict_proba(texts)
    preds: list[str] = []
    confs: list[float] = []
    for row in probas:
        idx = int(np.argmax(row))
        preds.append(str(label_encoder.inverse_transform([idx])[0]))
        confs.append(float(row[idx]))
    return preds, confs


def _predict_llm(
    provider: LLMProvider,
    texts: list[str],
) -> tuple[list[str], list[float]]:
    preds: list[str] = []
    confs: list[float] = []
    for text in texts:
        out = llm_classify(IncidentInput(alert_text=text), provider=provider)
        preds.append(out.category.value)
        confs.append(float(out.confidence))
    return preds, confs


def _score_split(
    y_true: list[str],
    ml_preds: list[str],
    ml_confs: list[float],
    llm_preds: list[str],
    llm_confs: list[float],
    weights: EnsembleWeights,
) -> dict[str, Any]:
    """Compute ML-only and learned-ensemble metrics (Accuracy, Macro-F1, ECE, Abstain)."""
    ens_raw_preds: list[str] = []
    ens_confs: list[float] = []
    ens_final_preds: list[str] = []

    for mp, mc, lp, lc in zip(ml_preds, ml_confs, llm_preds, llm_confs, strict=True):
        p, c = combine_predictions(mp, mc, lp, lc, weights.ml_weight, weights.llm_weight)
        ens_raw_preds.append(p)
        ens_confs.append(c)
        ens_final_preds.append(Category.ABSTAIN.value if c < weights.abstain_threshold else p)

    retained = [
        (yt, yp)
        for yt, yp in zip(y_true, ens_final_preds, strict=True)
        if yp != Category.ABSTAIN.value
    ]
    abstain_rate = 1.0 - (len(retained) / len(y_true)) if y_true else 0.0
    selective_acc = (
        sum(1 for yt, yp in retained if yt == yp) / len(retained) if retained else 0.0
    )

    return {
        "samples": len(y_true),
        "ml_only": {
            "accuracy": round(float(accuracy_score(y_true, ml_preds)), 4),
            "macro_f1": round(float(f1_score(y_true, ml_preds, average="macro", zero_division=0)), 4),
            "ece": expected_calibration_error(y_true, ml_preds, ml_confs),
        },
        "ensemble": {
            "accuracy": round(float(accuracy_score(y_true, ens_raw_preds)), 4),
            "macro_f1": round(
                float(f1_score(y_true, ens_raw_preds, average="macro", zero_division=0)), 4
            ),
            "ece": expected_calibration_error(y_true, ens_raw_preds, ens_confs),
            "abstain_rate": round(abstain_rate, 4),
            "selective_accuracy": round(selective_acc, 4),
        },
    }


def run_evaluation(
    public_records: list[dict[str, Any]] | None = None,
    provider: LLMProvider | None = None,
    seed: int = 42,
    save_learned_weights: bool = False,
) -> dict[str, Any]:
    """Run synthetic vs. public evaluation with validation-learned ensemble weights."""
    active_provider = provider or FakeLLMProvider()
    synth_data = generate(seed=seed)
    pub_data = public_records if public_records is not None else load_public_incidents()

    synth_texts = [r["alert_text"] for r in synth_data]
    synth_labels = [r["category"] for r in synth_data]

    # 60% train / 20% val / 20% test stratified split on synthetic data
    x_trainval, x_test, y_trainval, y_test = train_test_split(
        synth_texts, synth_labels, test_size=0.2, random_state=seed, stratify=synth_labels
    )
    x_train, x_val, y_train, y_val = train_test_split(
        x_trainval, y_trainval, test_size=0.25, random_state=seed, stratify=y_trainval
    )

    le = LabelEncoder()
    y_train_enc = le.fit_transform(y_train)
    pipeline = build_pipeline()
    pipeline.fit(x_train, y_train_enc)

    # Learn ensemble weights + calibrated abstain threshold on validation split
    val_ml_preds, val_ml_confs = _predict_ml(pipeline, le, x_val)
    val_llm_preds, val_llm_confs = _predict_llm(active_provider, x_val)
    weights = learn_ensemble_weights(
        ml_preds=val_ml_preds,
        ml_confs=val_ml_confs,
        llm_preds=val_llm_preds,
        llm_confs=val_llm_confs,
        y_true=y_val,
    )

    if save_learned_weights:
        save_weights(weights)

    # Evaluate on synthetic held-out test set
    test_ml_preds, test_ml_confs = _predict_ml(pipeline, le, x_test)
    test_llm_preds, test_llm_confs = _predict_llm(active_provider, x_test)
    synthetic_metrics = _score_split(
        y_test, test_ml_preds, test_ml_confs, test_llm_preds, test_llm_confs, weights
    )

    # Evaluate on public Statuspage labelled set
    pub_texts = [r["alert_text"] for r in pub_data]
    pub_labels = [r["category"] for r in pub_data]
    pub_ml_preds, pub_ml_confs = _predict_ml(pipeline, le, pub_texts)
    pub_llm_preds, pub_llm_confs = _predict_llm(active_provider, pub_texts)
    public_metrics = _score_split(
        pub_labels, pub_ml_preds, pub_ml_confs, pub_llm_preds, pub_llm_confs, weights
    )

    return {
        "seed": seed,
        "provider": active_provider.name,
        "learned_weights": {
            "ml_weight": weights.ml_weight,
            "llm_weight": weights.llm_weight,
            "abstain_threshold": weights.abstain_threshold,
            "val_macro_f1": weights.val_macro_f1,
            "val_ece": weights.val_ece,
        },
        "synthetic": synthetic_metrics,
        "public": public_metrics,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate synthetic and public incident sets")
    parser.add_argument("--refresh", action="store_true", help="Fetch fresh public incidents")
    parser.add_argument("--save-weights", action="store_true", help="Save learned ensemble weights")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    if args.refresh:
        records = fetch_public_incidents()
        PUBLIC_SNAPSHOT_PATH.write_text(json.dumps(records, indent=2), encoding="utf-8")
        print(f"Saved {len(records)} labelled public incidents to {PUBLIC_SNAPSHOT_PATH}")

    report = run_evaluation(seed=args.seed, save_learned_weights=args.save_weights)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
