# Security Policy

## Supported Versions

| Version | Supported |
| :--- | :--- |
| 2.0.x | Yes |

## Reporting a Vulnerability

Please do **not** report security vulnerabilities through public GitHub issues.

Instead, report them privately using [GitHub Security Advisories](https://github.com/sankaranainar-p/aiops-incident-classifier/security/advisories/new) with:

- A description of the vulnerability and its potential impact.
- Steps to reproduce or a proof of concept.
- Any suggested remediation, if known.

You can expect an initial acknowledgement within 5 business days.

## Secret Management

- Never commit `.env` files or credentials (`ANTHROPIC_API_KEY`, `SLACK_BOT_TOKEN`, `PAGERDUTY_ROUTING_KEY`).
- Use `.env.example` as a template for local configuration.
- If a credential is accidentally exposed, revoke and rotate it immediately.
