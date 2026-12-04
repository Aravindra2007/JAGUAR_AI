
# 🐆 JAGUAR AI — Voice-Driven Desktop Assistant

<div align="center">

[![Python](https://img.shields.io/badge/Python-3.11%2B-blue?style=for-the-badge&logo=python)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-Apache%202.0-green?style=for-the-badge)](LICENSE)
[![Platform](https://img.shields.io/badge/Desktop-Windows-0078d4?style=for-the-badge)](#-requirements)
[![Backend](https://img.shields.io/badge/Backend-Flask%20%2B%20FastAPI-black?style=for-the-badge)](#-architecture)

A voice + text personal assistant that connects large language models to your desktop.
Talk to it, chat with it in the browser, or call it from a mobile app — and it can plan
multi-step tasks, open apps and sites, work with files in a workspace, and control the
keyboard and mouse, **always asking for your approval before it changes anything.**

[Features](#-features) • [Quick start](#-quick-start) • [Configuration](#%EF%B8%8F-configuration) • [Architecture](#-architecture) • [Deployment](#-deployment) • [Security](#-security-model)

</div>

---

## 📋 Table of Contents

- [Features](#-features)
- [Tech stack](#%EF%B8%8F-tech-stack)
- [Requirements](#-requirements)
- [Quick start](#-quick-start)
- [Configuration](#%EF%B8%8F-configuration)
- [Usage](#-usage)
- [Architecture](#-architecture)
- [HTTP APIs](#-http-apis)
- [Project structure](#-project-structure)
- [Security model](#-security-model)
- [Deployment](#-deployment)
- [Testing](#-testing)
- [Troubleshooting](#-troubleshooting)
- [Contributing](#-contributing)
- [License](#-license)

---

## ✨ Features

**🎤 Voice and chat**
- Wake words: *"Hey Jaguar"*, *"Hi Jaguar"*, *"Hello Jaguar"*, *"Okay Jaguar"*, or just *"Jaguar"*
- Speech recognition via Google Speech Recognition; replies spoken with pyttsx3 / gTTS
- Languages: **English, Hindi, Telugu, Tamil, Kannada**
- A real **Stop** button that interrupts speech mid-sentence
- ChatGPT-style web chat with a live status HUD, plus an optional always-on-top desktop overlay

**🧠 Multiple LLM providers** — choose per user from the web UI
| Provider | Default model |
|---|---|
| Gemini (default) | `gemini-3.5-flash-lite` |
| OpenAI | `gpt-4o-mini` |
| Claude (Anthropic) | `claude-sonnet-5` |
| Ollama (local) | `llama3` |

**🛠️ Desktop tools** (enabled with **Enable local tools** in the UI)
- Open apps (Notepad, Calculator, Paint, VS Code, Chrome, File Explorer, Command Prompt)
- Open allowlisted websites (Google, YouTube, Gmail, GitHub, Wikipedia, IRCTC, redBus, …)
- List, read and write files and create/open folders — **inside the configured workspace only**
- Run a small set of read-only shell commands (`whoami`, `date`, `ipconfig`, `systeminfo`, …)
- Set reminders
- Click (by on-screen text via Tesseract OCR, or by coordinates), type text, press keys and hotkeys

**🧩 Planning and autonomy**
- The LLM turns a request into a structured JSON plan (max 12 steps) with dependencies
- Plans are validated (unknown tools, bad arguments, cycles), run in dependency order, and pause/resume around each approval
- An observation engine independently verifies file, folder and reminder outcomes
- An **autonomous mode** (`jaguar_core/`) for longer goals, with optional Playwright browser automation, runnable in the background with a pollable job ID

**👤 Accounts and memory**
- Registration with email OTP verification, login, and a profile page (Firebase/Firestore)
- Chat history and uploaded-file metadata in Firestore
- User-scoped long-term memory, preferences and task results in Supabase (saved only when you approve)
- Upload PDF, DOCX, TXT/MD/CSV/JSON or images (up to 20 MB) and ask questions about them

**📱 Mobile-ready API** — a FastAPI service with Firebase ID-token auth for chat, voice, tasks, memory, preferences and TTS.

---

## 🛠️ Tech Stack

| Area | Technology |
|---|---|
| Language | Python 3.11+ |
| Web GUI | Flask, Flask-Login, Jinja2 templates |
| Mobile API | FastAPI, Uvicorn, Pydantic |
| Alternative UIs | Streamlit, Tkinter overlay, PyQt6 control panel |
| LLMs | `google-genai`, `openai`, `anthropic`, `ollama` |
| Speech | SpeechRecognition (+ PyAudio), pyttsx3, gTTS, pygame, edge-tts, openai-whisper |
| Automation | PyAutoGUI, pytesseract, Pillow, pyperclip, psutil, Playwright |
| Files | PyPDF2, python-docx |
| Data | Firebase Admin (Auth/Firestore), Supabase (memory + file storage) |
| Serving | Gunicorn (Linux), Waitress (Windows), Docker, Fly.io, Procfile PaaS |

---

## 📦 Requirements

- **Python 3.11+**
- **Windows** for the full desktop experience (app launching, shell tools and desktop control target Windows). The web/API backend also runs on Linux (Docker, VPS, PaaS).
- A microphone and speakers for voice mode
- A **Firebase** project (service-account credentials) — required for accounts and history
- A **Supabase** project — for memory, preferences and file uploads
- An API key for at least one LLM provider, or a local [Ollama](https://ollama.com) install
- Optional: [Tesseract OCR](https://github.com/UB-Mannheim/tesseract/wiki) for clicking by on-screen text and reading images
- Optional: an SMTP account (e.g. Gmail app password) to send verification OTP emails

---

## 🚀 Quick Start

```bash
# 1. Clone
git clone https://github.com/Aravindra2007/JAGUAR_AI.git
cd JAGUAR_AI

# 2. Virtual environment
python -m venv venv
venv\Scripts\activate          # Windows
# source venv/bin/activate     # Linux/macOS

# 3. Dependencies
pip install --upgrade pip
pip install -r requirements.txt
playwright install chromium    # optional: browser automation

# 4. Configuration
copy .env.example .env         # Windows  (cp on Linux/macOS)
# then edit .env — see Configuration below

# 5. Database: apply the Supabase migration (once)
#    supabase/migrations/202611110001_cloud_memory.sql

# 6. Run
python main.py
```

`main.py` starts the reminder service and the Flask server (which also starts the voice
listener) and opens **http://127.0.0.1:5000**. Create an account, verify the emailed OTP,
sign in, then choose your LLM provider in the settings panel.

> **Windows tip:** if `pip install PyAudio` fails, install a prebuilt wheel (e.g. `pip install pipwin && pipwin install pyaudio`). The listener still loads without it, but voice input needs it.

---

## ⚙️ Configuration

Configuration is read from `.env` (loaded automatically by `python-dotenv`).

### Core

| Variable | Required | Description |
|---|---|---|
| `JAGUAR_SECRET_KEY` | In production | Flask session key. Generate with `python -c "import secrets; print(secrets.token_hex(32))"`. A random key is used in development if unset. |
| `JAGUAR_ENV` | No | Set to `production` in deployments (makes the secret key mandatory). |

### Firebase (accounts, history, OTP)

| Variable | Description |
|---|---|
| `FIREBASE_PROJECT_ID` | Firebase project ID |
| `FIREBASE_CREDENTIALS_PATH` | Path to a service-account JSON file (local) |
| `FIREBASE_CREDENTIALS_JSON` | Service-account JSON as a string (Docker / PaaS) |

Deploy the Firestore composite indexes once (history falls back to in-memory until they are built):

```bash
firebase deploy --only firestore:indexes --project <your-project-id>
```

### Supabase (memory and uploads — server-side only)

| Variable | Description |
|---|---|
| `SUPABASE_URL` | `https://<project>.supabase.co` |
| `SUPABASE_SECRET_KEY` | Server-side secret key — never expose to clients |
| `SUPABASE_BUCKET` | Storage bucket for uploads (default in example: `Jaguar_Ai_Uploads`) |

### LLM

Provider, model and API key are set **per user in the web UI** (settings panel →
`/set-llm-config`). You can also set a server default for Gemini:

| Variable | Description |
|---|---|
| `LLM_PROVIDER` | `Gemini` (default), `OpenAI`, `Claude (Anthropic)`, or `Ollama (local)` |
| `GEMINI_API_KEY` | Default Gemini key |
| `GEMINI_MODEL` | Default Gemini model (`gemini-3.5-flash-lite`) |

Ollama is expected at `http://localhost:11434` (`OLLAMA_HOST` in Docker Compose).

### Email (OTP verification)

| Variable | Default |
|---|---|
| `MAIL_USERNAME` / `MAIL_PASSWORD` | — (required to send OTPs) |
| `MAIL_SERVER` | `smtp.gmail.com` |
| `MAIL_PORT` | `587` |

### Advanced

| Variable | Description |
|---|---|
| `JAGUAR_CORS_ORIGINS` | Comma-separated origins allowed to call the mobile API |
| `JAGUAR_MOUNT_MOBILE_API` | `1` to mount the FastAPI app at `/mobile` inside the Flask WSGI app |
| `JAGUAR_TRUSTED_ACTIONS` | Comma-separated `surface:action` pairs that skip the approval prompt — use with care |

---

## 💬 Usage

### Ways to run

| Command | What it starts |
|---|---|
| `python main.py` | Flask GUI + voice listener + reminders, opens the browser |
| `python app.py` | Flask GUI (with voice listener) only |
| `streamlit run streamlit_app.py` | Alternative Streamlit UI |
| `uvicorn api.mobile_api:app --reload` | Mobile API only (Swagger at `/docs`) |
| `deploy\start.bat` | Production-like local run (Waitress + Uvicorn) |

### Example requests

| Say or type | What happens |
|---|---|
| "Hey Jaguar, open notepad" | Asks for approval, then launches Notepad |
| "Open YouTube" | Opens the allowlisted site after approval |
| "Create a folder called notes and write my todo list in it" | Plans two steps, asks before each, verifies the result |
| "What's in report.txt?" | Reads the file from your workspace |
| "Remind me at 5 PM to call mom" | Schedules a reminder |
| "Click the Search button" | Finds the label on screen with OCR and clicks it after approval |
| "Type Hello Jaguar" / "Press ctrl+f" | Keyboard control, with approval |
| *(upload a PDF)* "Summarize this" | Answers using the extracted text |

Approve or deny with the on-screen buttons, or say *yes* / *no*. Unclear voice answers are
re-asked; silence is not treated as a denial. Pending approvals expire after five minutes.

---

## 🏗️ Architecture

```
 🎤 Microphone ─▶ listener.py (wake word + STT) ─┐
 💬 Web chat  ─▶ app.py  /command ───────────────┼─▶ router.py
 📱 Mobile    ─▶ api/mobile_api.py  /chat ───────┘      │
                                                         ├─ keyword commands (commands.py)
                                                         ├─ specialist agents + LLM (agents.py, llm_client.py)
                                                         └─ local tools enabled?
                                                                 │
                                       planner.py  ──▶  JSON plan (≤ 12 steps)
                                                                 │
                                   plan_executor.py  (validate deps, run in order)
                                                                 │
                                   tool_executor.py + tools.py  (allowlists, workspace jail)
                                                                 │
                                   confirmations.py / action_authorization.py  ⏳ approve?
                                                                 │
                                          OS side effect  ──▶  observer.py (verify)
                                                                 │
                       speaker.py (TTS)  ·  db.py (Firestore)  ·  jaguar_core/memory.py (Supabase)
```

| Module | Responsibility |
|---|---|
| `listener.py`, `wakeword.py`, `languages.py` | Microphone loop, wake-word detection, language codes |
| `router.py`, `commands.py`, `nlu.py`, `agents.py` | Intent routing: fast keyword commands, then LLM agents |
| `llm_client.py` | One `ask()` interface over Gemini, OpenAI, Claude and Ollama (streaming + tool use) |
| `planner.py`, `plan_executor.py`, `task_state.py` | Plan generation, validation, dependency-aware execution, pause/resume |
| `tools.py`, `tool_executor.py` | Tool definitions, allowlists, workspace path checks, execution |
| `action_authorization.py`, `confirmations.py` | Approval tokens and voice/UI confirmation |
| `observer.py` | Post-action verification and failure classification |
| `speaker.py` | Interruptible text-to-speech |
| `reminder_manager.py` | Background reminder scheduler |
| `auth.py`, `email_utils.py`, `db.py` | Accounts, OTP email, Firestore persistence |
| `supabase_storage.py` | Uploaded-file storage |
| `file_reader.py` | Text extraction from PDF / DOCX / text / images (OCR) |
| `overlay.py`, `control_gui.py`, `os_bridge.py`, `os_tools.py` | Tkinter overlay and PyQt6 control panel |
| `jaguar_core/` | Autonomous agent: planner, executor, personality, Supabase memory, browser/system automation |
| `api/` | FastAPI mobile backend and its Flask bridge |

---

## 🔌 HTTP APIs

All routes except `/health` require login (Flask session) or a Firebase ID token (mobile API).

**Flask GUI (`app.py`, port 5000)**

| Route | Purpose |
|---|---|
| `POST /command` | Send a text command |
| `GET /status` | Listener status, current text, speaking flag |
| `POST /start`, `POST /stop`, `POST /mute`, `POST /stop-speaking` | Voice controls |
| `POST /confirm` | Approve / deny a pending action |
| `GET/POST /llm-config`, `POST /set-llm-config` | Per-user LLM settings |
| `GET /history`, `POST /clear` | Chat history |
| `POST /upload` | Attach a file to the next question |
| `GET/POST /language` | Speech language |
| `POST /autonomous`, `GET /autonomous/<id>`, `POST /autonomous/<id>/confirm`, `GET /autonomous-jobs` | Autonomous jobs |
| `GET/POST /personality` | Tone / style preferences |
| `GET/POST /memory`, `PUT/DELETE /memory/<id>`, `POST /memory/recall`, `GET /memory/results` | Long-term memory |
| `/login`, `/register`, `/verify`, `/logout`, `/profile` | Authentication (`auth.py`) |
| `GET /health` | Liveness probe |

**Mobile API (`api/mobile_api.py`, port 8000)** — send `Authorization: Bearer <Firebase ID token>`;
the token's verified email must match an existing Jaguar account.

`GET /health` · `POST /chat` · `POST /voice` · `POST /task` · `GET /task/{id}` · `POST /task/{id}/confirm` ·
`GET /tasks` · `POST /memory/recall` · `POST /memory/remember` · `GET /memory` · `PUT/DELETE /memory/{id}` ·
`GET/POST /preferences` · `POST /tts` — interactive docs at `/docs` and `/redoc`.

---

## 📁 Project Structure

```
JAGUAR_AI/
├── main.py                 # Desktop entry point (Flask + voice + reminders + browser)
├── app.py                  # Flask GUI and routes
├── wsgi.py                 # Production WSGI entry (optionally mounts /mobile)
├── streamlit_app.py        # Alternative Streamlit UI
├── auth.py · db.py · email_utils.py · supabase_storage.py
├── router.py · commands.py · nlu.py · agents.py · llm_client.py
├── planner.py · plan_executor.py · task_state.py · observer.py
├── tools.py · tool_executor.py · action_authorization.py · confirmations.py
├── listener.py · wakeword.py · speaker.py · languages.py · reminder_manager.py
├── file_reader.py · state.py
├── overlay.py · control_gui.py · os_bridge.py · os_tools.py
│
├── jaguar_core/            # Autonomous agent (v2)
│   ├── autonomous.py · planner.py · executor.py · memory.py · personality.py
│   └── automation/         # browser.py (Playwright) · system.py (PyAutoGUI) · public_proxy.py
├── jaguar_ai/AGENT.md      # Notes on the v2 autonomous agent
├── api/                    # mobile_api.py (FastAPI) · router_bridge.py
├── templates/              # login, register, verify, profile, index (chat UI)
├── static/                 # Images and icons
├── supabase/migrations/    # SQL for memory / preferences tables
├── tests/                  # unittest suite
├── deploy/                 # start.sh/.bat, gunicorn, nginx, systemd, deployment guide
├── Dockerfile · docker-compose.yml · fly.toml · Procfile
├── firebase.json · firestore.indexes.json
├── requirements.txt · .env.example
└── SETUP_NEW_FEATURES.md   # Changelog of the login / upload / UI build
```

---

## 🔐 Security Model

- **Human in the loop:** every mutating action (launching apps, opening sites, writing files, creating/opening folders, shell commands, clicks and keystrokes) needs explicit approval. Approval tokens are single-use and expire after five minutes.
- **Workspace jail:** file tools resolve paths inside the configured workspace and reject anything that escapes it.
- **Allowlists:** only listed apps and websites can be opened; shell commands are limited to `whoami`, `date`, `time`, `tasklist`, `systeminfo`, `where`, `hostname`, `ipconfig`, `echo`, and shell metacharacters (`& | ; > < $ …`) are rejected.
- **Safe desktop control:** OCR clicks are refused when the label is missing or ambiguous; typed text and key names are length- and allowlist-limited.
- **Verified outcomes:** the observer reports unverifiable results instead of claiming success, and classifies failures so permission errors are not retried.
- **Accounts:** hashed passwords, rate-limited OTP resends, per-user isolation of LLM settings, memory and confirmations.
- **Secrets:** keep `.env` and service-account files out of git; the Supabase secret key is server-side only.

Please report vulnerabilities privately to the maintainer rather than in a public issue.

---

## 🐳 Deployment

See **[deploy/README.md](deploy/README.md)** for full details.

```bash
# Docker Compose — Flask GUI on :5000, mobile API on :8000
export JAGUAR_SECRET_KEY=$(python -c "import secrets; print(secrets.token_hex(32))")
docker compose up --build
```

- **Docker image** runs both services via `deploy/start.sh` (Gunicorn + Uvicorn) and includes Tesseract, ffmpeg and Chromium. Build with `--build-arg PLAYWRIGHT_BROWSERS=0` to slim it down.
- **Fly.io:** `fly launch --copy-config && fly deploy` (uses `fly.toml`, health check on `/health`).
- **Railway / Heroku-style PaaS:** the `Procfile` runs `gunicorn wsgi:app`; set `JAGUAR_MOUNT_MOBILE_API=1` to serve the mobile API at `/mobile` on the same port.
- **VPS:** `deploy/systemd.service`, `deploy/nginx.conf` and `deploy/gunicorn.conf.py`.

> Run the Flask service with **one worker**: the voice listener, pending confirmations and task state are kept in process memory.
> Desktop-control and voice features need a real desktop session; on a server they are unavailable and the app works as a chat/API backend.

---

## 🧪 Testing

The suite in `tests/` uses `unittest` and mocks external services:

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v
# or: pip install pytest && pytest tests
```

It covers plan validation and execution, confirmation isolation, autonomous authorization, desktop-control safety, browser SSRF protection, OTP and registration security, mobile auth, cloud memory and uploads, and the LLM client.

---

## 🐛 Troubleshooting

| Problem | Fix |
|---|---|
| Microphone not detected | `python -c "import speech_recognition as sr; print(sr.Microphone.list_microphone_names())"`, and check PyAudio is installed |
| `JAGUAR_SECRET_KEY must be configured in production` | Set `JAGUAR_SECRET_KEY`, or unset `JAGUAR_ENV` for local development |
| "Firebase" errors on startup | Check `FIREBASE_PROJECT_ID` and `FIREBASE_CREDENTIALS_PATH` / `FIREBASE_CREDENTIALS_JSON` |
| No OTP email | Set `MAIL_USERNAME` / `MAIL_PASSWORD` (Gmail needs an app password) |
| LLM replies fail | Re-enter the provider and API key in the settings panel; for Ollama make sure `ollama serve` is running and the model is pulled |
| Text-based click refused | Install Tesseract OCR and make sure the label is visible and unique |
| History is empty right after deploy | Firestore indexes are still building; wait a few minutes |
| Overlay doesn't appear | Check Tkinter: `python -m tkinter` |

---

## 🤝 Contributing

1. Fork the repo and create a branch: `git checkout -b feature/my-feature`
2. Make your change and add tests under `tests/`
3. Run the test suite
4. Open a pull request describing what changed and why

Good areas to help with: Linux/macOS desktop support, more languages, Whisper-based STT in the GUI, more tools, and UI polish.

---

## 📝 License

Licensed under the **Apache License 2.0** — see [LICENSE](LICENSE).

## 🙏 Acknowledgments

Google Speech Recognition and gTTS, pyttsx3, Tesseract OCR, Playwright, Firebase, Supabase,
and the OpenAI, Anthropic, Google Gemini and Ollama teams.

<div align="center">

**Made with ❤️ by [Aravindra2007](https://github.com/Aravindra2007)**

⭐ If JAGUAR AI is useful to you, consider starring the repo!

</div>
