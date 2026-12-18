# Repair Roadmap (proposal only: nothing has been changed)

Per your process, Stage 2 starts only after you approve. Each item gets a regression test.

## P0: security (do first)
1. Add a per-install bearer token for all `/api/*` routes (generated at first run, stored outside the repo, injected into the served UI). Tests: 401 without token, 200 with.
2. Replace `Access-Control-Allow-Origin: *` with same-origin or an allow-list; validate `Host` against the bound address. Tests for foreign Origin/Host.
3. `/api/execute`: remove, or route through `ToolExecutor` with the permission/risk gate and confirmation. Do not leave the unrestricted path.
4. `--lan`/`0.0.0.0`: refuse to start without auth enabled.
5. Stop returning `str(exception)` to clients; log with an id.

## P1: correctness and honesty
6. Browser fallback: make `create_default_session()` return an "unavailable" error, not `MockBrowserSession`, outside tests; add a test.
7. Ollama: decide. Either add a real provider (`/api/tags` discovery, `/api/chat` streaming, timeout/connection handling) with tests, or drop the claim from the brief and docs.
8. `RestrictedSandbox`: implement real restrictions or remove it.
9. Gate Android-only tools off Windows registration; reconcile the 105-tool count.

## P2: CI and hygiene
10. `ruff check --fix` (212 safe fixes), hand-fix 24 F841, 10 B011 (use `pytest.fail`/`pytest.raises`), 4 F811; `ruff format` the 5 files, so the existing CI lint job passes.
11. Untrack `.pytest_tmp/`, add it and `tests/__pycache__` to `.gitignore`.
12. Review and commit/stash the 55 uncommitted changes first, so repairs diff cleanly.

## P3: pipeline (existing: `ci.yml`, `codeql.yml`, `release.yml`)
13. Keep the matrix test job. Add: `mypy` step, `pip-audit`, gitleaks, a pytest coverage floor, and an integration job that boots the server and asserts the auth/CORS behaviour.
14. Run the lint job on Windows as well, or pin the ruff version so local and CI agree.
15. Docs: generate tool/provider counts from code; fix project naming (Ultron vs JARVIS) and startup instructions.

## Stage 3 verification
Re-run the full suite, ruff, mypy, build with `build.ps1`, launch the app, and manually walk: chat, voice, one safe tool per category, and an auth-denied request.

---

## Status after Stage 2 (2026-12-18)

DONE: API token + Host/Origin checks + no CORS; sanitized 500s; `/api/execute` token-gated with off switch; UI confirmation prompts (high/critical); browser mock fallback removed; Ollama provider; ruff/format/mypy clean on `ultron/` and `desktop/`; CI gained mypy and pip-audit jobs; `.pytest_tmp/` untracked; Android token support; README/SECURITY.md corrected.

REMAINING (by priority):
1. Run CI on GitHub and fix whatever it finds (new jobs never ran there).
2. Test with real services: Ollama, Playwright browsing, the dialog in a real window, Android build (no JDK/SDK here).
3. DONE: `/api/execute` now needs UI approval (critical, never remembered). Keep-or-remove is still your call.
4. PARTLY DONE: "Allow for this session" added (not for critical tools; in memory; `POST /api/permissions/revoke-all`, no UI button yet). Default threshold is still `high`; lower it to `medium` with `ULTRON_CONFIRM_MIN_RISK` if you want mouse/keyboard automation prompted.
5. `RestrictedSandbox` still applies no restrictions: implement or remove.
6. Android-only tools registered on Windows: gate registration by platform.
7. Desktop shutdown/tray/process lifecycle: never exercised.
8. SSE `timeout = 30` on the stdlib server: unverified for long streams.
9. Android `JarvisApi` / `web_dashboard.py` follow-ups; add Kotlin unit tests.
10. Hygiene: 24 F841 in tests, `openai.py` alias, `ultron/tests/` inside the package, duplicate dashboard, stale docs/*.md and root clutter, 130+ uncommitted changes to review and commit.
11. Not run: pip-audit, secret scan of git history, vulture dead-code scan, frontend walk-through in a browser, packaging build.
12. Project naming (Ultron vs JARVIS) and streaming responses are product decisions.

## Status after Stage 3 (follow-up pass)

Verified live or by running tools:
- Confirmation dialog: rendered in a real browser for a CRITICAL `execute_command` (echo only). Deny clicked in the UI reached the server and `/api/execute` returned 403. The Allow click was not performed by the assistant (approving a prompt is left to the operator); the allow path is covered by unit tests.
- Real Playwright + Chromium: navigate, read title/text, fill, click and screenshot succeeded against a local page. The "unavailable" session is used only when Playwright is not installed.
- CI workflow parsed with PyYAML: jobs test, lint, typecheck, audit, build; build needs test, lint, typecheck. Not run on GitHub.
- pip-audit: 66 findings in the dev environment (certifi, pillow, urllib3, pyasn1, opentelemetry-api, setuptools, pip). Upgraded in the venv; re-audit reports none; full suite still passes (1329).
- Git history scan for key-shaped strings and key/cert files across all 25 commits: nothing found.

Corrections / changes:
- Android-only tools were already gated (`ultron/tools/catalog.py`, modules that import `_termux` are skipped off-Android). The earlier "registered on Windows" claim was wrong; the registry has 105 tools and none of the Termux ones.
- `LocalSandbox` no longer passes credential-looking environment variables (KEY, TOKEN, SECRET, PASSWORD, ...) to commands. `RestrictedSandbox` is no longer a placeholder: it starts commands with an allow-listed environment. Neither is an isolation boundary, and nothing in the app uses them yet.
- 24 unused-variable (F841) findings in tests fixed; `ruff check tests` is clean.

Still BLOCKED here: real Ollama server (not installed), Android compile (no JDK/SDK), GitHub CI run and PR (no `gh`), desktop shutdown/tray (excluded by request).
