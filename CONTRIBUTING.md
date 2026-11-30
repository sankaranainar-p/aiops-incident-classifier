# Contributing to AIOps Incident Classifier

Thank you for your interest in contributing!

## Development Setup

1. Fork and clone the repository:
   ```bash
   git clone https://github.com/sankaranainar-p/aiops-incident-classifier.git
   cd aiops-incident-classifier
   ```
2. Create a virtual environment and install backend dependencies:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   cp .env.example .env
   ```
3. (Optional) Install frontend dependencies:
   ```bash
   cd frontend
   npm install
   ```

## Running Tests

All unit and API integration tests mock external ML and Anthropic LLM calls and run without an `ANTHROPIC_API_KEY`:

```bash
pytest -v
```

## Pull Request Guidelines

- Create a feature or fix branch from `main`.
- Keep changes focused and add or update tests in `tests/` for any new behavior or bug fix.
- Never commit `.env` files, API keys, or tokens.
- Verify that `pytest` passes before opening a pull request.
