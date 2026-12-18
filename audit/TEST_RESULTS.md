# Test Results

Environment: Windows 11, Python 3.12.10, `D:\jarvis\.venv`. Run from `D:\jarvis`.

| # | Command | Exit | Result |
|---|---|---|---|
| 1 | `.venv/Scripts/python.exe -m compileall -q ultron desktop scripts tests -x "skills\|__pycache__"` | 0 | PASS, no syntax errors |
| 2 | `.venv/Scripts/python.exe -m pytest tests -q -x --no-header -p no:cacheprovider --tb=short -m "not real_e2e"` | 0 | **PASS: 1207 passed, 0 failed, 27 deselected (marker `real_e2e`), 2 warnings** (`aifc`/`audioop` deprecations from speech_recognition) in 68.9 s |
| 3 | `.venv/Scripts/python.exe -m mypy ultron desktop` | 0 | PASS: no issues in 160 source files |
| 4 | `.venv/Scripts/python.exe -m ruff check ultron desktop scripts tests --statistics` | non-zero | **FAIL: 256 findings** (F401 121, I001 34, UP006 24, F841 24, UP045 18, B011 10, UP035 10, W292 7, F811 4, F541 2, UP017 1, UP024 1); 212 auto-fixable |
| 5 | `.venv/Scripts/python.exe -m ruff format --check ultron desktop` | non-zero | **FAIL: 5 files would be reformatted**, 155 already formatted |
| 6 | Live probe: `JarvisAPI(port=18765).start()` + urllib GET/POST (see SECURITY_AUDIT.md) | n/a | GETs 200 with CORS `*`; `/api/execute` 200 and ran `echo`; traversal 403; empty goal 400 |
| 7 | Registry load: `ToolRegistry()` | 0 | 105 tools registered; printed "Playwright not installed, using mock browser" |
| 8 | `curl http://127.0.0.1:11434/api/tags` | n/a | **BLOCKED**: no response, Ollama not running or not installed |

Scope note for #2: the ruff run covered `tests/` too, while CI lints only `ultron/ desktop/`. Counts for those two directories alone would be lower.

## BLOCKED / not run

- `real_e2e` tests (27): need live providers and keys.
- Ollama model discovery/chat/streaming: no Ollama, and no provider exists.
- Frontend in browser, console errors, button-by-button check.
- Voice/wake word, desktop tray/pywebview launch, `build.ps1`/PyInstaller, Android.
- `pip-audit`, `vulture`.

A passing suite is not proof the product works. The mock browser fallback (B-02) means some browser tests can pass against a mock.
