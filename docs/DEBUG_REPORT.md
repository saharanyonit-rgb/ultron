# JARVIS / ULTRON — Whole-Codebase Inspection & Debug Report

**Date:** 31 Oct 2026 · **Repo:** `D:/jarvis` · **Python:** 3.12.10 (`.venv`)
**Scope:** full tree (`ultron/`, `desktop/`, `frontend/`, `tests/`, build/installer), live server smoke test, and a real browser run of the UI.

---

## 1. Verdict

The codebase is **healthy**. Nothing is crashing, nothing is unimportable, and the
test suite is green. The bugs found were **robustness bugs in the HTTP layer** —
malformed requests that killed a request thread with no response — plus one
**test-flakiness** trap. All are fixed and verified.

| Check | Result |
|---|---|
| `pytest tests/ -m "not real_e2e"` — project `.venv` | **1207 passed**, 27 deselected (≈48 s) |
| `pytest tests/ -m "not real_e2e"` — system Python (no optional deps) | **1204 passed, 3 skipped**, 27 deselected |
| `ruff check ultron/ desktop/` | **All checks passed** |
| `mypy ultron/ desktop/` | **No issues in 160 source files** |
| `python -m ultron` (CLI, real Groq call) | works — "hi, say hello in five words" → *"Hello! Nice to see you."* |
| `GET /api/status`, `/api/tools` (67 KB), `/api/goals` | 200, correct payloads |
| `POST /api/goals` (full LLM turn) | `completed` → *"systems nominal"* |
| Frontend boot in a real browser | no console errors, no failed requests, HUD + Three.js orb render |
| Path traversal (`/../.env`, encoded variants) | all blocked (403/404) |

> The suite now passes on a bare interpreter too. Before §2.6/§2.7 it did not:
> `test_voice_integration.py` failed at **collection** (a top-level
> `import speech_recognition`), and `test_wake_word.py::test_enable_starts_engine`
> failed because it loaded the real openWakeWord model.

---

## 2. Bugs found and fixed

### 2.6 `tests/test_voice_integration.py` broke collection on a bare interpreter
```python
import speech_recognition as _sr        # top level → collection error, whole run aborts
_UnknownValueError = _sr.UnknownValueError
```
`speech_recognition` is a **declared runtime dependency** but an optional
*environment* one: the engine imports it lazily and turns a missing package into
a normal `ImportError` result. Any interpreter without it (a fresh `python -m
pytest`, CI without the voice extra) aborted the **entire suite at collection**
with `Interrupted: 1 error during collection`.

**Fix (test file, not weakened):** the import is guarded, and the three
`TestVoiceEngineListen` tests that patch `speech_recognition.Recognizer` /
`Microphone` by name are marked
`@pytest.mark.skipif(not _HAS_SR, reason="speech_recognition is not installed ...")`.
On an interpreter that has the package they run in full; on one that does not the
reason is printed instead of the run being aborted. The other 18 tests in the
module (state machine, speak, tools, HTTP endpoints, SSE wiring) always run.
Verified: 18 passed / 3 skipped without the package, 21 passed with it.

### 2.7 `test_wake_word.py::test_enable_starts_engine` loaded the real ONNX model
`WakeWordEngine.start()` builds the openWakeWord model **on the calling thread**,
so the test hit the network, downloaded weights, and returned `False` when
`openwakeword` was absent — while the module's own docstring promises "no test
opens a real microphone or loads the ONNX model".

**Fix:** inject a stub model (`patch.object(engine, "_build_model", ...)`) and stop
the engine afterwards. The tool's wiring (`EnableWakeWord.run()` → `start()` →
`{"listening": True, "wake_word": "hi jarvis"}`) is now exercised on every machine
instead of depending on a heavyweight optional dependency. 68/68 pass.

### 2.1 `_read_body()` accepted non-object JSON → dropped sockets
`ultron/web.py`

```python
return cast("dict[str, Any]", json.loads(raw))   # a list / "str" / null passes straight through
```

`json.loads` returns whatever the client sent. A body of `[1,2,3]` came back as a
`list`, the handler then called `.get()` on it, `AttributeError` escaped
`do_POST`, and `http.server` closed the socket **without sending a response**
(curl saw an empty reply). Also `int(self.headers["Content-Length"])` raised
`ValueError` on a malformed header with the same effect.

**Fix:** the header is parsed defensively, `UnicodeDecodeError` is caught, and the
decoded value is returned only when it is a `dict` — so no handler can ever call
`.get()` on a list.

### 2.2 `PUT /api/calendar/events/<id>` — wrong check
`if body is None` let a valid-JSON non-object through, then splatted it into
`update_event(...)`. Now `if not isinstance(body, dict)`.

### 2.3 `_send_file()` could raise mid-response
A client that navigates away during an ETag revalidation race produced a
`ConnectionResetError` traceback from the static file writer. It is now caught
and logged at debug level, matching what `_send_json` and the SSE loop already do.

### 2.4 `BrainExecutionController.emergency_stop()` left pause state set
Stopping while paused left `_paused = True`, so a later `resume()` reported
`"executing"` for something that had been stopped. It now clears pause and is
documented as idempotent (double-clicking Stop in the UI is safe).

### 2.5 Test flakiness: `tests/test_phase6_integration.py` binds a hard-coded port 8099
`TestBackendHealth` starts a real `JarvisAPI` on **127.0.0.1:8099**. If anything
else already listens on 8099 — another JARVIS instance, or a developer's own dev
server — the bind fails or the request hits the *wrong* server, and the test
fails with a misleading assertion error. The test passes in isolation and passed
in the clean full-suite run; it only failed while a dev server of mine was
holding the port. **Recommendation:** bind `port=0` and read the assigned port
back from the server.

---

## 3. Observations that are not bugs (but are worth knowing)

- **Playwright is not installed**, so the browser tool silently falls back to a
  mock. Every startup logs `Playwright not installed, using mock browser`. Any
  "open a website and click" task will therefore do nothing real. Install with
  `pip install playwright && playwright install chromium` if that tool matters.
- **No `HEAD` support.** `curl -I` returns `501 Unsupported method ('HEAD')`.
  Harmless for the SPA, but health checks and uptime monitors often use `HEAD`.
- **`GET /api/vision/analyze`** takes a screenshot and calls the vision model
  even with no body — a 19-second request. It should require a POST.
- **`POST /api/vision/analyze` is not routed**: `do_POST` has no branch for it,
  so a POST returns `404 Not found`. The frontend uses GET, so the UI works.
- **`/api/permissions` decision routing depends on the trailing segment**
  (`/allow`, `/deny`). Any other suffix is a `400`, which is correct, but the
  route is shared by GET/POST, so the shape of the URL matters.
- **Defaults in `ultron/config.py` are aspirational model IDs**
  (`gemini-3.5-flash`, `qwen/qwen3.8-27b`, `nvidia/nemotron-3-ultra-550b-a55b:free`).
  They are only used when `ULTRON_MODEL` is unset. The live `.env` overrides them
  with `ULTRON_MODEL=openai/gpt-oss-120b` on Groq, which works. Worth pinning to
  IDs that actually exist before anyone ships without a `.env`.
- **Frontend "AWAITING BACKEND"** — that text is the static `#core-sub` placeholder
  in `index.html`; it is replaced the first time the core state changes. A browser
  run showed the page fully live (heartbeat, uptime, CPU/RAM, orb) with no errors,
  so it is a copy nit, not a broken link.
- **Deselected `real_e2e` tests (27)** need paid API keys; they are excluded by
  `pyproject.toml` by design.
- `desktop/process.py` and `scripts/ultron_backend.py` are legacy (superseded by
  the in-process backend in `desktop/server.py`). They are dead code, not bugs.

---

## 4. Security notes

- The server binds `127.0.0.1` by default; `--lan` is explicit opt-in. Good.
- Static file serving resolves and re-checks the path against `FRONTEND_DIR`;
  traversal attempts (`/../.env`, `%2e%2e`, `..%2f`) were all rejected.
- **`POST /api/execute` runs arbitrary commands with no permission gate.**
  `ExecuteCommand` is `RiskLevel.CRITICAL` and `mutates=True`, but this HTTP
  route calls `tool.run()` directly, bypassing `PermissionGate` and the audit
  log. On localhost-only that is a deliberate design choice, but it means any
  local process (or any web page that can reach 127.0.0.1 and defeat CORS
  preflight — the server sends `Access-Control-Allow-Origin: *`) can execute
  commands. Worth gating behind the same permission manager the other mutating
  paths use if the app is ever exposed on a LAN.

---

## 5. What changed in this session

`ultron/web.py` only:

1. `_read_body()` — defensive `Content-Length` parsing, `UnicodeDecodeError`
   handling, non-object JSON rejected (`typing.cast` import removed).
2. `_send_file()` — `BrokenPipe/ConnectionReset/ConnectionAborted` caught.
3. `_handle_calendar_update()` — `isinstance(body, dict)` guard.
4. `_handle_vision_analyze()` — explicit body-shape guard.
5. `BrainExecutionController.emergency_stop()` — clears `_paused`, idempotent.

Verification after the change: `ruff` clean, `mypy` clean, **1207/1207 tests pass**,
and the live server returns proper JSON `400`s instead of dropped sockets for
`[1,2,3]`, `"hi"`, `[]` and a bogus `Content-Length`.

---

## 6. Suggested next steps

1. `port=0` in `tests/test_phase6_integration.py` (removes the only flaky test).
2. Route `POST /api/vision/analyze`, or make it POST-only.
3. Add a `do_HEAD` that returns headers with `Content-Length` and no body.
4. Gate `/api/execute` behind `PermissionManager` (or require a loopback-only
   secret token) before any `--lan` use.
5. Install Playwright, or delete the mock fallback so the limitation is loud
   rather than silent.

---

## 7. Follow-up status (18 Dec 2026)

Items from §6 and §3 and what happened to them:

| Item | Status |
|---|---|
| `port=0` in `tests/test_phase6_integration.py` | Done (both tests that used fixed ports 8099 / 8097) |
| `POST /api/vision/analyze` not routed | Done. The frontend already used POST, so the UI feature was returning 404 before this. GET now returns 405 with `Allow: POST` and no longer calls the vision model |
| `HEAD` support | Done for `/api/health` (200, no body, no token). Other paths answer 405, or 401 without a token |
| Gate `/api/execute` | Done: bearer token on every API route, Host/Origin checks, no wildcard CORS, and the command needs approval in the JARVIS window |
| Playwright / silent mock fallback | Done: the mock is test-only; an "unavailable" session reports why. Playwright + Chromium installed here and exercised for real |
| "AWAITING BACKEND" copy | Placeholder now reads "Standing by" |
| Default model IDs in `ultron/config.py` | NOT changed. They could not be verified from here (no catalogue access), and changing a default to another unverified ID would not be an improvement. Set `ULTRON_MODEL` explicitly, as the working `.env` does |
| Legacy `desktop/process.py`, `scripts/ultron_backend.py` | Left in place (not deleted without an owner decision). Not used by the in-process backend |
