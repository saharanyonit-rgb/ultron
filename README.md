<div align="center">
# ⚡ ULTRON - JARVIS-Style Personal AI Desktop Assistant
[![CI](https://github.com/saharanyonit-rgb/ultron/actions/workflows/ci.yml/badge.svg)](https://github.com/saharanyonit-rgb/ultron/actions/workflows/ci.yml)
[![CodeQL](https://github.com/saharanyonit-rgb/ultron/actions/workflows/codeql.yml/badge.svg)](https://github.com/saharanyonit-rgb/ultron/actions/workflows/codeql.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/platform-Windows-lightgrey.svg)](https://www.microsoft.com/windows)
**13 LLM providers (including local Ollama) · 100+ tools · 6 specialized brains · 3-tier memory · Desktop + Android**
[Download Latest Release](https://github.com/saharanyonit-rgb/ultron/releases/latest) · [Architecture](ARCHITECTURE.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md)
</div>
---
## What is Ultron?
Ultron is a modular, **JARVIS-style AI desktop assistant** for Windows. Talk to it in plain text (or by voice), and it plans, routes, and executes - using the right tool, the right model, and the right brain for each task.
```
You → "Research quantum error correction, write a report, and email it to me"
       ↓
  Research Brain → Planning Brain → Coding Brain → Verification Brain
       ↓                ↓                ↓
   Web search     Task graph       Format report    → Email sent ✓
```
**The assistant runs on your machine.** The server binds to `127.0.0.1` by default, requires an API token on every `/api` call, and keeps memory, notes and logs in local files. It has no built-in analytics or telemetry. Your prompts are sent to whichever model provider you configure; to keep everything on the machine, use the local [Ollama](#run-fully-local-with-ollama) provider.
---
## Features at a Glance
| Layer | What's there |
|---|---|
| **LLM Providers** | Ollama (local), Google Gemini, OpenAI, Anthropic, NVIDIA, OpenRouter, Groq, Grok, Azure OpenAI, Cohere, Mistral, Perplexity, AWS Bedrock |
| **Specialized Brains** | Planning, Research, Coding, Computer, Verification, Fast |
| **Tools** | 105 registered - files, browser, clipboard, calendar, screenshots, voice, web APIs, system, database, and more. Some (SMS, contacts, touch, battery) target the Android/Termux companion and do nothing on Windows. |
| **Memory** | 3-tier: in-session → persistent (JSONL) → semantic (keyword-based retrieval, not embeddings) |
| **Orchestration** | Simple, Phase-5 autonomous (TaskGraph), and Phase-7 multi-brain |
| **Interfaces** | CLI, Web UI (SSE streaming), Windows Desktop (pystray), Android companion |
| **Security** | Per-run API token, Host/Origin checks and no CORS on the web API, tool risk classification, audit log, secret redaction. The dashboard asks you before high-risk mutating tools run (shell commands, file writes and moves, git push, killing processes, shutdown); the sandbox does not isolate processes. See [Security](#security). |
| **Tests** | `pytest` suite; tests that call live model providers (`real_e2e`) are excluded by default. See [Running Tests](#running-tests). |
---
## Quick Start
### Option A - Download the Windows Executable
If a release is published, grab **JARVIS.exe** from [Releases](https://github.com/saharanyonit-rgb/ultron/releases/latest), copy `.env.example` → `.env` next to it, add a provider key (or choose Ollama), and run it. To build it yourself, see [BUILD.md](BUILD.md).
### Option B - Run from Source
```powershell
git clone https://github.com/saharanyonit-rgb/ultron.git
cd ultron
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev,desktop]"
Copy-Item .env.example .env
# Edit .env - set ULTRON_PROVIDER and the matching API key
```
**Terminal mode:**
```powershell
python -m ultron
```
**Web UI (http://127.0.0.1:8080):**
```powershell
python -m ultron --web
```
The page you open receives the API token automatically. Other clients (scripts, the Android app) must send it as `Authorization: Bearer <token>`. The token is random per run; set `ULTRON_API_TOKEN` to make it fixed. `--lan` binds all interfaces, prints the token at startup and should only be used on networks you trust.
**Desktop shell (system tray):**
```powershell
python -m desktop
```
---
## Configuration
Copy `.env.example` to `.env` and set your provider:
```env
ULTRON_PROVIDER=openrouter
ULTRON_OPENROUTER_API_KEY=your_key_here
WAKE_WORD=hi jarvis
LOG_LEVEL=INFO
```
See `.env.example` for every option.
### Supported Providers
| Provider | Env var | Free tier |
|---|---|---|
| **OpenRouter** | `ULTRON_OPENROUTER_API_KEY` | ✅ Free models available |
| **Ollama** (local) | none; optional `OLLAMA_HOST` | ✅ Runs on your hardware |
| **Google Gemini** | `GEMINI_API_KEY` | ✅ Free tier |
| **NVIDIA** | `ULTRON_NVIDIA_API_KEY` | ✅ Free tier |
| **OpenAI** | `OPENAI_API_KEY` | - |
| **Anthropic** | `ANTHROPIC_API_KEY` | - |
| **Groq** | `ULTRON_GROQ_API_KEY` | ✅ Free tier |
| **xAI (Grok)** | `ULTRON_GROK_API_KEY` | - |
| **Azure OpenAI** | `AZURE_OPENAI_API_KEY` | - |
| **Cohere** | `COHERE_API_KEY` | - |
| **Mistral** | `MISTRAL_API_KEY` | - |
| **Perplexity** | `PERPLEXITY_API_KEY` | - |
| **AWS Bedrock** | `AWS_ACCESS_KEY_ID` + `AWS_SECRET_ACCESS_KEY` | - |

Free-tier availability and limits are set by each provider and can change.

### Run fully local with Ollama
1. Install [Ollama](https://ollama.com), start it (`ollama serve`) and pull a model that supports tool calling: `ollama pull llama3.1`
2. In `.env`:
```env
ULTRON_PROVIDER=ollama
ULTRON_MODEL=llama3.1
# Only if Ollama is not on 127.0.0.1:11434:
# OLLAMA_HOST=192.168.1.20:11434
```
Replies are returned whole rather than streamed token by token, and image analysis is not supported with this provider. If the server is down or the model is missing, JARVIS reports the exact problem instead of answering.

### Browser tools
The browser tools need Playwright (`pip install playwright` then `playwright install`). Without it they report "Browser unavailable" rather than pretending to work.
---
## Project Structure
```
ultron/               # Core Python package
  core/               # Brain, Agent, Router
  llm/                # One file per LLM provider (13 providers incl. Ollama)
  brains/             # Specialized brain orchestration (Phase 7)
  tools/              # 105 registered tools
  memory/             # In-session, persistent, semantic
  actions/            # Permission gates, audit logging
  orchestrator.py     # Phase-5 autonomous TaskGraph orchestrator
  web.py              # HTTP + SSE API server
  web_security.py     # API token, Host/Origin checks
  cli.py              # Terminal REPL entry point
  config.py           # Typed config + .env parser
frontend/             # Vanilla HTML/CSS/JS web UI (zero deps)
desktop/              # Windows desktop shell (pystray)
android/              # Android companion app source
tests/                # pytest suite
scripts/              # Dev utilities and launcher helpers
docs/                 # Architecture docs and audit reports
```
---
## Running Tests
```powershell
python -m pytest tests/ -v
python -m pytest tests/ --cov=ultron --cov-report=term-missing
python -m pytest tests/ -v -m real_e2e   # live providers/services; needs keys or a running Ollama
```
Lint, format and types, as CI runs them:
```powershell
ruff check ultron desktop
ruff format --check ultron desktop
mypy ultron desktop
```
---
## Architecture
See [ARCHITECTURE.md](ARCHITECTURE.md) for the full breakdown.
| Path | When | How |
|---|---|---|
| Simple | Quick questions | Brain → Agent → LLM + tools |
| Phase 5 | Autonomous goals | Orchestrator → TaskGraph → parallel |
| Phase 7 | Complex, multi-domain | BrainOrchestrator → specialized brains |
---
## Contributing
See [CONTRIBUTING.md](CONTRIBUTING.md).
---
## Security
See [SECURITY.md](SECURITY.md). The server is `127.0.0.1`-only by default and every `/api` request needs the API token.

Know the limits: `execute_command` and other high-risk tools run with your user's full permissions. **Confirmations:** the web and desktop app show an Allow/Deny prompt before any mutating tool rated `high` or `critical` runs. Choose **Allow for this session** to stop being asked about that tool until JARVIS restarts (not offered for `critical` tools such as `execute_command`, which always ask). Commands sent to `POST /api/execute` need the same approval. If no dashboard window is open to answer, the action is denied (the terminal REPL asks on stdin instead). Tune with `ULTRON_CONFIRM_MIN_RISK` (`low`, `medium`, `high`, `critical`; default `high`) or turn the prompts off with `ULTRON_WEB_CONFIRMATIONS=false`. `ULTRON_REQUIRE_PERMISSION=true` still asks on stdin for every mutating tool when the dashboard is disabled. Tools rated below the threshold, such as mouse and keyboard automation, run without asking, so treat any model you connect as able to act as you on this PC. `POST /api/execute` can be disabled with `ULTRON_DISABLE_EXECUTE_API=1`.
---
## License
[MIT](LICENSE) - © saharanyonit-rgb
