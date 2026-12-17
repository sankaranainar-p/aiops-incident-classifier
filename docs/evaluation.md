# Evaluation Methodology & Public Incident Dataset

This document describes how `backend/eval/public_eval.py` constructs the public incident benchmark, maps raw public incident text to classifier categories, learns ensemble weights and the abstain threshold on a validation split, and computes Accuracy, Macro-F1, and Expected Calibration Error (ECE).

## 1. Data Sources

### Synthetic Set (`backend/data/generate_dataset.py`)
- **Size**: 506 deterministic incidents (46 per category × 11 categories, `seed=42`).
- **Split**: Stratified **60% train (303) / 20% validation (101) / 20% test (102)**.
- **Purpose**: In-domain sanity check and validation-split weight/threshold fitting.

### Public Incident Set (`backend/eval/public_incidents.json`)
Built directly from public, unauthenticated Atlassian Statuspage `/api/v2/incidents.json` feeds (`python -m backend.eval.public_eval --refresh`):

| Source | Public Feed URL | Labelled Incidents (Snapshot) |
| :--- | :--- | ---: |
| GitHub Status | `https://www.githubstatus.com/api/v2/incidents.json` | 49 |
| Cloudflare Status | `https://www.cloudflarestatus.com/api/v2/incidents.json` | 45 |
| Vercel Status | `https://www.vercel-status.com/api/v2/incidents.json` | 46 |
| DigitalOcean Status | `https://status.digitalocean.com/api/v2/incidents.json` | 45 |
| Reddit Status | `https://www.redditstatus.com/api/v2/incidents.json` | 41 |
| Discord Status | `https://discordstatus.com/api/v2/incidents.json` | 37 |
| Dropbox Status | `https://status.dropbox.com/api/v2/incidents.json` | 25 |
| **Total** | **7 public feeds** | **288** |

Each record retains `id`, `source`, `url` (Statuspage shortlink), `created_at`, `impact`, `title`, `description` (first incident update body), `alert_text`, and mapped `category`.

## 2. Deterministic Category Mapping

Scheduled/planned maintenance notices (`scheduled maintenance`, `planned maintenance`) and entries shorter than 10 characters are excluded. Remaining incidents are mapped in strict priority order by `map_public_incident(title, body)` in `backend/eval/public_eval.py`:

| Priority | Category | Keyword Matchers (case-insensitive) | Snapshot Count |
| :---: | :--- | :--- | ---: |
| 1 | `ddos_attack` | `ddos`, `denial of service`, `botnet`, `volumetric attack`, `waf block` | 0 |
| 2 | `security` | `ssl`, `tls`, `certificate`, `auth`, `login`, `sign-in`, `sign in`, `sso`, `oauth`, `security`, `token` | 25 |
| 3 | `http_500_spike` | `500`, `502`, `503`, `504`, `5xx`, `error rate`, `elevated errors`, `increased errors`, `http errors` | 59 |
| 4 | `database` | `database`, `postgres`, `mysql`, `redis`, `managed db`, `sql`, `storage cluster` | 24 |
| 5 | `network` | `network`, `connectivity`, `bgp`, `dns`, `routing`, `packet loss`, `interconnect`, `region connectivity`, `isp` | 26 |
| 6 | `data_pipeline` | `webhook`, `queue`, `pipeline`, `sync`, `analytics`, `ingestion`, `metrics delay`, `billing export`, `actions` | 11 |
| 7 | `performance_degradation` | `latency`, `slow`, `response time`, `degraded performance`, `delay`, `delays`, `elevated response` | 37 |
| 8 | `availability_drop` | `availability`, `intermittent`, `partial outage`, `elevated failure`, `degraded availability` | 11 |
| 9 | `availability` | `outage`, `unavailable`, `down`, `service disruption`, `unreachable`, `offline` | 26 |
| 10 | `infrastructure` | `droplet`, `kubernetes`, `container`, `compute`, `build`, `deployment`, `worker`, `vm`, `node`, `datacenter`, `region` | 24 |
| 11 | `application` | `api`, `dashboard`, `app`, `ui`, `mobile`, `ios`, `android`, `web`, `integration`, `pages`, `git`, `issues`, `pull request` | 45 |

Incidents matching no rule are omitted rather than force-labelled.

## 3. Learned Ensemble Weights & Abstain Calibration

Instead of fixed 40/60 weights, `backend/classifier/calibration.py` fits `EnsembleWeights(ml_weight, llm_weight, abstain_threshold)` on the 20% validation split:

1. **Weight Search**: Grid search over $w_{\text{ml}} \in \{0.00, 0.05, \dots, 1.00\}$ with $w_{\text{llm}} = 1 - w_{\text{ml}}$, maximizing validation Macro-F1 and tie-breaking by lowest ECE.
2. **Abstain Threshold**: Sweeps candidate confidence thresholds $\tau \in [0.35, 0.85]$ (step 0.05) to select the lowest $\tau$ achieving target selective accuracy ($\ge 0.90$) while preserving at least $50\%$ coverage.
3. **Runtime Gate**: In `backend/classifier/ensemble.py`, predictions with calibrated confidence $< \tau$ emit `category = "abstain"` (`abstained = True`, routed to `Human Triage Queue`), except when deterministic safety rules (`ddos_attack` or text-based `severity_override`) fire.

## 4. Metrics

- **Accuracy**: Fraction of exact category matches.
- **Macro-F1**: Unweighted mean F1 across all classes present in the split.
- **ECE (10-bin Expected Calibration Error)**:
  $$\text{ECE} = \sum_{b=1}^{10} \frac{|B_b|}{N} \left|\text{acc}(B_b) - \text{conf}(B_b)\right|$$
- **Abstain Rate & Selective Accuracy**: Fraction of predictions routed to `abstain` and accuracy on the remaining non-abstained predictions.

## 5. Limitations

- **Domain Shift**: The ML model is trained on synthetic fintech/payments alerts (`backend/data/generate_dataset.py`), whereas the public set comes from general SaaS/cloud Statuspage posts. The sharp drop from synthetic (`1.0000`) to public (`0.1458` ML-only vs `0.5139` offline ensemble) explicitly surfaces this domain gap.
- **Weak Supervision**: Public labels are assigned via deterministic keyword rules rather than human-annotated postmortems, and `ddos_attack` had 0 occurrences in the rolling 50-incident public feed window.
- **Offline Reference Provider**: Committed CI metrics use `FakeLLMProvider` for zero-cost reproducibility; live providers (`anthropic`, `gemini`, `ollama`, `deepinfra`) can be evaluated by passing a live `LLMProvider` instance.
