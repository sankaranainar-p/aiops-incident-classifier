# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Standard project files: `LICENSE`, `CITATION.cff`, `CONTRIBUTING.md`, `SECURITY.md`, `CHANGELOG.md`, and `.mailmap`.
- GitHub Actions CI workflow (`.github/workflows/ci.yml`) running `pytest` with mocked LLM calls.
- Repository `README.md` with setup, API, testing, license, and citation sections.

### Changed
- Tightened `.gitignore` to ignore `.env.*` (while keeping `.env.example`), pytest caches, coverage artifacts, and egg-info directories.
- Cleaned up unused imports in `tests/test_api.py`.

### Removed
- Removed stray duplicate `.env+` file.

## [2.0.0] - 2026-04-05

### Added
- Hybrid ML (`TF-IDF + CalibratedClassifierCV(LinearSVC)`) and Anthropic Claude (`tool_use`) ensemble classifier with automatic ML-only fallback.
- Deterministic severity overrides for `ddos_attack`, `availability_drop`, and `http_500_spike`.
- FastAPI backend exposing `/health`, `/classify`, `/incidents`, `/incidents/{incident_id}`, and `/stats`.
- Slack (SEV-1 Block Kit) and PagerDuty (Events API v2 for SEV-1/SEV-2) alerting integrations.
- React + Vite + Tailwind CSS dashboard (`frontend/`).
- Unit and API integration test suite (`tests/`).
