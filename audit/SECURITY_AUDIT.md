# Security Audit

No secrets are reproduced here. `.env` exists, is gitignored (`git check-ignore` confirms) and is not tracked; only `.env.example` is tracked. Its values were not printed.

| ID | Sev | Status | Finding | Remediation |
|---|---|---|---|---|
| S-01 | CRITICAL | Confirmed (live) | `ultron/web.py`: no authentication on any route. `POST /api/execute` ran `echo` with a foreign `Origin` and `Host` header and returned 200 with `Access-Control-Allow-Origin: *`. Any web page the user visits can fire `fetch('http://127.0.0.1:<port>/api/execute')` (CORS preflight is answered permissively at `do_OPTIONS`) and run commands as the user. | Per-install bearer token on every `/api/*` request, injected into the served UI; remove `/api/execute` or route it through the tool executor with confirmation. |
| S-02 | HIGH | Confirmed | CORS `*` on all JSON responses and SSE (`web.py:97,315,386`). | Same-origin only; allow-list the app origin. |
| S-03 | HIGH | Confirmed (by code) | No `Host` header validation, so DNS rebinding works even if CORS is fixed. | Reject requests whose `Host` is not the bound host:port. |
| S-04 | HIGH | Confirmed | `cli.py:257` `--lan` binds `0.0.0.0` and exposes S-01 to the whole network. | Force token auth and warn when binding non-loopback. |
| S-05 | HIGH | Confirmed | `ExecuteCommand` is documented "Unrestricted... full system access", `shell=True` on Windows (`execute.py`). Risk is labelled CRITICAL but the web endpoint instantiates it directly, skipping `ToolExecutor` permission checks. Other mutating tools (`write_file_full`, `move_file_full`, `kill_process`, `system_shutdown`, `run_automation`) share the executor path. | One enforcement point (executor); confirmation for CRITICAL. |
| S-06 | MEDIUM | Confirmed | `/api/execute` and others return `str(exception)` to clients (`web.py:1011`), leaking paths/internals. | Log server-side; return a generic error plus id. |
| S-07 | MEDIUM | Confirmed | `RestrictedSandbox` gives no restriction (X-03); the `LocalSandbox` runs commands via `subprocess.Popen` without isolation. | Real isolation or remove. |
| S-08 | LOW | Verified OK | Static serving blocks traversal: `/..%5c..%5cpyproject.toml` returned 403. `.env` is not tracked. | None. |
| S-09 | INFO | Not run | Dependency CVE scan (`pip-audit`) and secret scan of git history were not run. `.env.example` modified in the working tree; check it holds placeholders only. | Add `pip-audit` and gitleaks to CI. |
| S-10 | INFO | Not run | `ultron/network_security.py` private-range SSRF guard exists; its coverage of `http_request`/`fetch_webpage` was only seen via tests, not probed. | Review. |

Positive: `.gitignore` covers `.env`; CI has a CodeQL workflow; a network-security test suite exists and passes.

---

## Stage 2 remediation status (2026-12-18)

| ID | Status | What changed |
|---|---|---|
| S-01 | FIXED, verified | Per-run bearer token on every `/api/*` route (new `ultron/web_security.py`, enforced in `JarvisRequestHandler._guard`). Re-ran the original exploit (foreign Origin and Host): now 403. No token: 401. Valid token: 200. |
| S-02 | FIXED | All `Access-Control-Allow-*` headers removed; preflight now returns 204 only to same-origin callers, 403 otherwise. |
| S-03 | FIXED | `Host` must be an IP literal, `localhost`, or listed in `ULTRON_ALLOWED_HOSTS`; a present `Origin` must match `Host`; `Sec-Fetch-Site: cross-site` refused. The token page cannot be fetched under a rebinding hostname (tested). |
| S-04 | PARTIAL | `--lan` still binds 0.0.0.0, but every API call now needs the token, which is printed at startup. Set `ULTRON_API_TOKEN` for a stable value. |
| S-05 | PARTIAL | `/api/execute` now needs the token, has a kill switch (`ULTRON_DISABLE_EXECUTE_API=1`), validates the command type and logs each call. **Not fixed:** `PermissionGate` allows every call by default (a confirming `SecurePermissionGate` exists but is CLI-only and opt-in via `ULTRON_REQUIRE_PERMISSION`), so routing through `ToolExecutor` would add audit only. Real confirmation prompts need a product decision. |
| S-06 | FIXED | Eight handlers no longer return `str(exception)`; they log server-side and return a generic 500. |

Other changes: ETag hash moved from md5 to sha256; `GET /api/health` (public, returns `{"status":"ok"}`) replaces `/api/status` for the CLI and desktop liveness checks; the UI reads the token from a meta tag injected into served HTML, and the live event stream sends it as a query parameter (EventSource cannot set headers).

Known follow-ups: the Android client (`android/.../JarvisApi.kt`) and `ultron/web_dashboard.py` do not send the token yet and will get 401 until updated. Tests that encoded the old behaviour (wildcard CORS, unauthenticated calls) were updated to match; 36 new tests are in `tests/test_web_security.py`.

---

## Confirmation prompts (2026-12-18)

S-05 follow-up: new `WebConfirmGate` (`ultron/actions/permissions.py`) is now the gate for the web/desktop app (`desktop/server.py`, and `python -m ultron` when the dashboard is on). Mutating tools rated high/critical (default; `ULTRON_CONFIRM_MIN_RISK`) raise a `permission_required` event and block until the user answers in the UI (the existing dialog; the frontend now queues simultaneous prompts instead of dropping them) or 5 minutes pass (= denied). It fails closed: no bound manager, or no connected event stream, denies immediately; the terminal REPL falls back to a stdin prompt. `ULTRON_WEB_CONFIRMATIONS=false` disables it.

Evidence: 22 tests in `tests/test_web_confirm_gate.py`, including an end-to-end allow/deny round trip over HTTP with a real SSE subscriber, a check that an unauthenticated caller cannot answer a prompt, secret redaction in the prompt payload, and `ToolExecutor` refusing to run a denied tool. Full suite 1302 passed.

Not verified: the dialog in a real browser/desktop window (frontend change checked with `node --check` only), and a full live agent run with a real model. Limits: tools rated below the threshold (e.g. mouse/keyboard automation, which are medium) run unprompted by default; the `/api/execute` endpoint is token-protected but does not itself prompt; there is no "remember my choice".

Update: `POST /api/execute` now requires approval in the UI (CRITICAL; denied if no window is connected; skipped only with `ULTRON_WEB_CONFIRMATIONS=false`). "Allow for this session" (`{"remember": true}` on the allow endpoint) keeps approvals in server memory only, never for CRITICAL tools; `POST /api/permissions/revoke-all` clears them. 13 new tests (fake tools; the only command ever run is `echo`). Full suite 1315 passed. The new button was only syntax-checked, not seen in a browser.
