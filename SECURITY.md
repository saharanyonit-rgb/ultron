# Security Policy
## Supported Versions
| Version | Supported |
|---------|-----------|
| 0.1.x   | ✅        |
## Reporting a Vulnerability
**Do not file a public GitHub issue for security vulnerabilities.**
Open a private security advisory on GitHub via **Security → Report a vulnerability**.
Include: description, steps to reproduce, potential impact, suggested fix.
You will receive an acknowledgement within 48 hours and a full response within 7 days.
## Security Design
- **Permission gates** - every tool call passes through a gate (`actions/permissions.py`). The web/desktop app prompts in the UI before mutating tools rated high or critical (`ULTRON_CONFIRM_MIN_RISK`, `ULTRON_WEB_CONFIRMATIONS`) and denies them if no UI is connected; "allow for this session" is held in memory only and never offered for critical tools; `POST /api/execute` always needs approval; with the dashboard disabled, `ULTRON_REQUIRE_PERMISSION=true` prompts on stdin for all mutating tools; otherwise calls are allowed
- **API authentication** - every `/api` request needs a per-run bearer token; Host and Origin headers are validated and no CORS is granted (`web_security.py`)
- **Risk classification** - tools rated LOW / MEDIUM / HIGH / CRITICAL
- **Audit logging** - all tool executions logged with timestamps
- **Secret redaction** - API keys stripped from all log output
- **Network sandboxing** - network tool access is scoped and auditable
- **Local-only by default** - server binds `127.0.0.1` unless `--lan` passed
## What to Report
- Prompt injection bypassing permission gates
- Tool execution escaping its sandbox
- Log output leaking API keys or secrets
- Auth bypass in the web API (`web.py`)
- Path traversal in the static file server
