# Mad Mallard Training Studio
[![Python](https://img.shields.io/badge/Python-3.15-blue?logo=python)](https://python.org/) [![Flask](https://img.shields.io/badge/Flask-web-black?logo=flask)](https://flask.palletsprojects.com/) [![SQLite](https://img.shields.io/badge/SQLite-storage-blue?logo=sqlite)](https://sqlite.org/) [![Postgres](https://img.shields.io/badge/Postgres-Neon-blue?logo=postgresql)](https://neon.com/) [![Docker](https://img.shields.io/badge/Docker-Compose-blue?logo=docker)](https://docs.docker.com/compose/)

[![CI](https://github.com/drakeg/madmallard-training-studio/actions/workflows/ci.yml/badge.svg)](https://github.com/drakeg/madmallard-training-studio/actions/workflows/ci.yml) [![License](https://img.shields.io/github/license/drakeg/madmallard-training-studio)](LICENSE) [![Issues](https://img.shields.io/github/issues/drakeg/madmallard-training-studio)](https://github.com/drakeg/madmallard-training-studio/issues) [![PRs](https://img.shields.io/github/issues-pr/drakeg/madmallard-training-studio)](https://github.com/drakeg/madmallard-training-studio/pulls)

Local-first walkthrough to approved staff training packages. Initial buyer: independent RV parks. Pilot price hypothesis: $549; demand not yet validated.

## Prototype
Manual entry of up to 15 steps, immutable saved step content, approval and text checklist/Mermaid source exports from the same revision. whisper.cpp, AI drafting, rendered diagrams, video and current-revision tracking are planned, not implemented.

Run `docker compose up --build -d` and open http://localhost:8098. Data persists in a named volume. Loopback only by default. Owner authentication and CSRF protection are available locally; use HTTPS before exposing credentials on untrusted networks. Use fictional data only.

Try a fictional late arrival: check reservation, confirm assigned site, place welcome packet in lockbox, record handoff. Approve before exporting.

Tests: `python -m unittest -v` after installing requirements (SQLite); set `DATABASE_URL` to an empty, disposable Postgres database to run them against Postgres — the tests drop its `public` schema. See SPRINTS.md, BACKLOG.md and THIRD_PARTY.md. MIT original code.

## Vercel
Vercel runs the full app with owner setup, login and every page. Connect a Neon Postgres database (Vercel Storage → Neon); the app uses Postgres whenever `DATABASE_URL` or `POSTGRES_URL` is set, so data and the owner account persist. Tables are created on first request. Without either variable it falls back to `/tmp/training.sqlite3` (ignoring `TRAINING_DB`), which resets when Vercel recycles the instance. Set a stable `TRAINING_SECRET`. Uploads are limited by Vercel's 4.5 MB request size, and transcription needs the worker, which does not run on Vercel. Docker keeps its persistent volume.

## Owner setup (Docker)
Set `TRAINING_SECRET` to a strong random value in `.env` before starting Compose (for example, `openssl rand -hex 32`). On first start, open the site: it sends you to `/setup`, where you enter your email and a password of at least 12 characters to create the admin account. No setup token is needed, so complete this step right after deploying. Credentials are hashed in the database; registration closes after the first account. Sign-in locks for 15 minutes after 5 failed attempts from one IP or 20 against the account. Saving the account, or choosing Sign out everywhere, ends every signed-in session.

## Recording library
Authenticated local owners can upload and download WAV, MP3, M4A, MP4, WebM, OGG and FLAC files. Limits: 50 MiB/file and 500 MiB of stored media total. Files are stored in the persistent SQLite volume and downloaded as attachments; extensions are checked but media contents are not decoded or validated yet. Transcription, deletion, and larger media support remain planned.

## White-label MVP requirement (planned)
Customers will configure their identity once and receive consistently branded portal, checklist, diagram, video and portable training package. See WHITE_LABEL.md for acceptance criteria. The full package is not implemented yet.

## Branding Studio
Authenticated local owners can set an organization name, portal name and dark primary color at `/branding`. Settings are stored as immutable brand revisions; approval captures the active brand for checklist and Mermaid source exports. Older approvals use the original default brand. Logo, favicon, secondary colors, PDF/video and portable packages remain planned.

## Local transcription (host installation)
Install FFmpeg and whisper.cpp CLI using your platform package manager. Set `WHISPER_MODEL` to the absolute path of a compatible local model; optional `FFMPEG_BIN` and `WHISPER_BIN` override executable names. Start the authenticated app using `waitress-serve --listen=127.0.0.1:8098 app:app` after installing requirements. Open a recording and choose Transcript. The adapter extracts mono PCM audio, limits duration to 20 minutes and stores timestamped SRT text. Processing is asynchronous and CPU-only. Run `python worker.py` in a second terminal with the same TRAINING_DB and WHISPER_MODEL. No automatic model downloads.

### Docker transcription worker
Place a compatible Whisper model in the configured `WHISPER_MODELS_DIR` (default `./models`); set `WHISPER_MODEL_FILE` to its filename. No model is bundled or downloaded automatically. Run `docker compose --profile transcription up --build -d`. The optional worker builds whisper.cpp v1.8.3 and installs FFmpeg, shares the database volume, and mounts models read-only. Queued jobs survive restarts; interrupted running jobs become retryable after a 20-minute lease. The UI refreshes every five seconds.

## Source-linked procedure drafts
Open a completed recording transcript and choose Create procedure from transcript. Select up to 15 timestamped cues, rewrite the suggested verbatim text as instructions, and save an unapproved revision. Approved checklist exports include source recording and per-step timestamp ranges. The original cue text is stored with the revision. This is an extractive editor, not AI inference; decisions, exception handling and AI drafting remain planned.

## Procedure revision history
Choose Create corrected revision on the latest version of a procedure. The saved correction is an unapproved child revision, preserving original step order and source references. Only the latest draft may be approved. The dashboard distinguishes current approved, historical approved, pending and superseded drafts; previous approved exports remain accessible and unchanged. Existing standalone revisions migrate to independent procedure histories. Adding, removing and reordering steps in existing revisions remains planned.

## AI drafting (optional)
Admin console → AI drafting. Either press **Scan for local models** to find Ollama (port 11434) and LM Studio or another OpenAI-compatible server (port 1234) running where Training Studio runs, then pick a model; or choose a provider — Ollama, OpenAI-compatible, ChatGPT (OpenAI), Claude (Anthropic) or Gemini (Google) — paste an API key for cloud providers, press **Find available models**, and save. Keys are stored per provider in the database, shown only as their last four characters, and can be removed; `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` and `GEMINI_API_KEY` also work. `OLLAMA_URL` still sets the default Ollama address (Docker Desktop: http://host.docker.internal:11434). The hosted Vercel site can't reach models on your own computer, so use a cloud provider there. Transcript text is sent only when you press "Suggest steps" while drafting; suggestions are validated against the source cues and nothing is saved or approved until you submit it.

## Procedure exceptions
Corrected revisions support up to three conditional stop rules. Evaluate each condition before its selected step; if true, perform the exception action and stop the normal procedure. Approved checklist and Mermaid source exports include these rules. Arbitrary branching and resume destinations are not yet supported.

## Workspace interface
A shared, responsive application shell and locally served stylesheet cover the dashboard, recordings, transcript, procedure editors, branding, AI settings and authentication. The saved customer accent is used throughout. No third-party font or CSS network dependency. Existing brand snapshots are preserved; new installations use a neutral organization name.

## Administration
Sign in as the owner and select Admin console (/admin) to manage branding, AI drafting and the owner account, and inspect workspace activity. Staff roles and hosted authentication remain planned.
