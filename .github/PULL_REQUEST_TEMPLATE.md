## Summary
<!-- Briefly describe what this PR changes and why. -->

## Type of Change
- [ ] Bug fix
- [ ] New feature
- [ ] Documentation / chore
- [ ] Security / dependency update

## Checklist
- [ ] `ruff check backend tests` passes
- [ ] `mypy backend` passes
- [ ] `pytest --cov=backend --cov-fail-under=85` passes without `ANTHROPIC_API_KEY`
- [ ] `cd frontend && npm run build` passes (if frontend changed)
- [ ] No `.env` files, API keys, or secrets are included
