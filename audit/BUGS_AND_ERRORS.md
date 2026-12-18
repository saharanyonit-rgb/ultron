# Bugs and Errors

"Confirmed" means reproduced or directly read in code. "Suspected" means plausible but not reproduced.

| ID | Sev | Status | Location | Finding |
|---|---|---|---|---|
| B-01 | CRITICAL | Confirmed | `ultron/web.py:271,991-1012` | `POST /api/execute` runs any command with no auth, no permission or risk gate, and the response is readable cross-origin. Live probe: `echo audit_probe` returned `success: true`. |
| B-02 | HIGH | Confirmed | `ultron/browser.py:392-409,217-228` | `create_default_session()` returns `MockBrowserSession` if Playwright is missing or an event loop is running. `click`/`fill` then report `success=True` and `screenshot` returns `{"placeholder": "screenshot_data"}`. Log said "Playwright not installed, using mock browser". Users and the LLM get false success. |
| B-03 | HIGH | Confirmed | `ultron/llm/` | No Ollama provider, despite the "Local AI: Ollama" expectation. `ultron/core/router.py:55` treats the word "ollama" as an unsupported-capability keyword. |
| B-04 | MEDIUM | Confirmed | `ultron/web.py:1011` | `except Exception as e: self._send_json({"error": str(e)}, 500)` returns raw exception text to the client and hides the failing class. No logging at that site. |
| B-05 | MEDIUM | Confirmed | `.github/workflows/ci.yml` lint job | CI runs `ruff check` and `ruff format --check` on `ultron/ desktop/`. Locally ruff reports 256 findings (121 F401, 34 I001, 24 F841, etc.) and 5 files need reformatting, so CI lint fails. |
| B-06 | MEDIUM | Confirmed | `ultron/web.py:117` | ETag is `md5(body)` computed by reading the whole file per request. Works but is wasteful, and `hashlib.md5` can trigger FIPS/Bandit flags. Low risk (not security use). |
| B-07 | LOW | Confirmed | `ultron/llm/openai.py` vs `openai_.py` | Alias shim file. `openai.py` is a 5-line re-export of `openai_.py`; the code imports `openai_` directly. Naming exists only to dodge shadowing. Both files are modified in the working tree. |
| B-08 | LOW | Confirmed | `tests/` (~35 sites) | F841 unused variables and `assert False` (B011). `assert False` is stripped under `python -O`, so those negative checks pass vacuously. Not modified; flagged only. |
| B-09 | LOW | Confirmed | git index | `.pytest_tmp/*` (13 files) is tracked, and `tests/__pycache__` exists. `.gitignore` does not list `.pytest_tmp/`. |
| B-10 | INFO | Suspected | `ultron/web.py` threaded server `timeout = 30` | SSE (`/api/events`) on a stdlib threaded server with a 30 s socket timeout may drop long-lived streams; not exercised. |
| B-11 | INFO | Suspected | `desktop/*` | Windows process/tray lifecycle (shutdown cleanup) not run; BLOCKED. |

---

## Stage 2 status (2026-12-18)

| ID | Status | Notes |
|---|---|---|
| B-01 | FIXED | See SECURITY_AUDIT.md (token, Host/Origin checks, no CORS). |
| B-02 | FIXED | `create_default_session()` now returns `UnavailableBrowserSession`, which fails every action with a reason ("Playwright is not installed..." or "running inside an asyncio event loop..."). `MockBrowserSession` is test-only and must be passed explicitly. 8 older tests that silently depended on the mock now request it explicitly; 8 new tests in `tests/test_browser_unavailable.py`. Real Playwright browsing was NOT tested (not installed here). **Behaviour change:** inside a running event loop the browser tools now report an error instead of fake success. |
| B-04 | FIXED | 500 responses no longer include exception text. |
| B-05 | FIXED locally | `ruff check ultron desktop`: clean. `ruff format --check`: clean. CI itself was not run. |
| B-06 | FIXED | ETag uses sha256. |
| B-08 | PARTIAL | 10 `assert False` replaced with `raise AssertionError(...)`. 24 unused-variable (F841) findings remain in `tests/` (CI does not lint tests). |
| B-09 | FIXED | `.pytest_tmp/` untracked (`git rm --cached`, files kept on disk) and added to `.gitignore`. |
| B-03, B-07, B-10, B-11 | OPEN | Ollama provider (needs your decision), openai alias, SSE timeout, desktop lifecycle. |

Also found and fixed: `.gitignore` had an unanchored `data/` rule that hid the whole Android `data` package from git; it is now `/data/`.

CI (`.github/workflows/ci.yml`): added a mypy job and a `pip-audit` job (advisory, `continue-on-error`), least-privilege `permissions`, run cancellation, and the build job now waits on test, lint and typecheck. Not run on GitHub; the new jobs are unverified there.

---

## Ollama provider (2026-12-18)

| ID | Status | Notes |
|---|---|---|
| B-03 | FIXED in code; NOT verified against a real Ollama | New `ultron/llm/ollama.py` (`OllamaProvider`): `/api/chat` with tool calling, `/api/tags` model discovery, `health_check()` that requires the configured model to be installed (accepts `name` for `name:latest`), typed errors (unreachable, timeout, missing model with the real list of installed models and `ollama pull` hint, 5xx, malformed). Registered as provider `ollama` in config, `build_provider` and the brain provider factory; no API key needed. Server URL: `ULTRON_API_BASE_URL`, else `OLLAMA_HOST`, else `http://127.0.0.1:11434`. Documented in `.env.example`. |

Evidence: 30 tests in `tests/test_ollama_provider.py` (mock transport, a real local HTTP server, and a closed port). The opt-in live test (`-m real_e2e`) was **SKIPPED: no Ollama server is running on this machine**, so behaviour against genuine Ollama output is BLOCKED/unverified. Full suite: 1280 passed.

Not implemented: streaming. The `LLMProvider` interface is request/response, so the provider requests `stream=false`; token streaming needs an interface change. Vision is not supported.
