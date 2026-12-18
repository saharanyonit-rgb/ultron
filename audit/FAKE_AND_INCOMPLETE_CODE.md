# Fake, Placeholder and Incomplete Code

Ordinary `pass` statements were not auto-classified as bugs. The scan found `TODO` only in vendored three.js; no `FIXME`; one real `NotImplementedError` is by design.

| ID | File:line | Item | Assessment | Real implementation needs |
|---|---|---|---|---|
| X-01 | `ultron/browser.py:196-228,392-409` | `MockBrowserPage`/`MockBrowserSession` used as a production fallback | **Fake success in production path.** Intended for tests but wired into `create_default_session()`. | Return a failed/unavailable result when Playwright is absent; keep mocks test-only. |
| X-02 | `ultron/browser.py:227` | `screenshot()` returns `"screenshot_data"` | Dummy data presented as a result. | Real PNG bytes, or an explicit error. |
| X-03 | `ultron/sandbox.py:232-245` | `RestrictedSandbox` ("placeholder for future implementation") just delegates to `LocalSandbox` | Name implies restrictions that do not exist. Misleading for security. | Implement restrictions (job objects, fs jail) or remove the class. |
| X-04 | `ultron/llm/base.py:94-96` | Vision `NotImplementedError` | Acceptable: abstract default for providers without vision. | n/a |
| X-05 | `ultron/agents/setup.py:151` | Demo "Build a todo app with React" plan | Demo/sample path; check it is not reachable from normal flows. | Move to examples or tests. |
| X-06 | `ultron/web.py:1182` (comment) | Notes a past bug where status reported a hardcoded default | Historical; fixed per comment. | n/a |
| X-07 | `ultron/web_dashboard.py` | Second, inline-HTML dashboard alongside `frontend/` | Possible duplicate UI; unverified which is served. | Confirm and remove the unused one. |
| X-08 | `desktop/`, `ultron/tools/touch.py`, `phone_control.py`, `sms_tools.py`, `contacts_tools.py` | Android/Termux-only tools registered on a Windows desktop | Tools that cannot work on Windows are advertised in the 105. Not executed. | Gate registration by platform. |
| X-09 | `README.md`, `pyproject.toml` | Claims "11 LLM providers, 60+ tools, 6 brains" | Counts are stale (14 provider files, 105 tools). | Generate from code. |
| X-10 | Root | `notes/reported-speech-class10.md`, `orb.html` tracked at repo root; `docs/*REPORT.md` and `SECURITY_AUDIT_REPORT.md` older reports | Unrelated or stale files. Not deleted. | Review, then remove or move. |

Dead-code/orphan candidates (not proven): `ultron/tests/` (inside the package), `ultron/web_dashboard.py`, `ultron/llm/openai.py` alias. A proper import-graph check (e.g. `vulture`) was not run.

Confirmed *not* fake: the frontend states that values come from the backend ("nothing is simulated"), and the cross-check found no JS-called `/api/*` path without a server route.
