# Mad Mallard Training Studio
[![Python](https://img.shields.io/badge/Python-3.15-blue?logo=python)](https://python.org/) [![Flask](https://img.shields.io/badge/Flask-web-black?logo=flask)](https://flask.palletsprojects.com/) [![SQLite](https://img.shields.io/badge/SQLite-storage-blue?logo=sqlite)](https://sqlite.org/) [![Postgres](https://img.shields.io/badge/Postgres-Neon-blue?logo=postgresql)](https://neon.com/) [![Docker](https://img.shields.io/badge/Docker-Compose-blue?logo=docker)](https://docs.docker.com/compose/)

[![CI](https://github.com/drakeg/madmallard-training-studio/actions/workflows/ci.yml/badge.svg)](https://github.com/drakeg/madmallard-training-studio/actions/workflows/ci.yml) [![License](https://img.shields.io/github/license/drakeg/madmallard-training-studio)](LICENSE) [![Issues](https://img.shields.io/github/issues/drakeg/madmallard-training-studio)](https://github.com/drakeg/madmallard-training-studio/issues) [![PRs](https://img.shields.io/github/issues-pr/drakeg/madmallard-training-studio)](https://github.com/drakeg/madmallard-training-studio/pulls)

Turn the way your best people work into approved procedures that staff read and sign off. Built for independent RV parks and campgrounds.

## What it does
- **Capture** routines by typing, recording, or pasting a transcript. Optional AI suggests steps.
- **Approve** one current version of each procedure. Older revisions stay on file, and you can see what changed.
- **Assign** procedures by job, so people only see what they need, with due dates and email reminders.
- **Train** staff with their own sign-in and sign-off, and export who has completed what.
- **Show** steps with photos, and what to do when something is different: stop, or continue at another step.
- **Share** a printed handbook, branded PDF checklists, flow diagrams, captioned videos and offline packages.
- **Protect** the workspace with two-factor sign-in, optional or required for admins, and automatic backups that email you when one fails.

## Quick start
**Vercel:** import the repository, connect a Neon database under Storage, redeploy, open the site and create your admin account.

**Docker:**
```
docker compose up --build -d
```
Open http://localhost:8098 and create your admin account right away, because the first visitor gets it. No setup token or secret is needed.

Full instructions, limits and settings: [Installing and hosting](docs/deployment.md).

## Documentation
The same guides appear in the app under Help, filtered by role.

| For | Guide |
|---|---|
| Everyone | [Getting started](docs/getting-started.md) · [Troubleshooting](docs/troubleshooting.md) |
| Staff | [Reading and signing off procedures](docs/staff-guide.md) |
| Editors | [Writing, approving and tracking](docs/writing-procedures.md) · [Recordings, transcripts and AI](docs/recordings-and-ai.md) · [Printouts, diagrams, video and packages](docs/exports-and-video.md) |
| Admins | [Administrator guide](docs/admin-guide.md) · [Backup and restore](docs/backup-and-restore.md) · [Installing and hosting](docs/deployment.md) |

## Development
```
pip install -r requirements.txt
python -m unittest -v
waitress-serve --listen=127.0.0.1:8098 app:app
```
Tests use SQLite. To run them on Postgres, set `DATABASE_URL` to an empty, disposable database, because they drop its `public` schema. FFmpeg is needed for the video test.

| File | Contents |
|---|---|
| `app.py` | Routes, permissions, procedures and training |
| `database.py` | Schema and the SQLite/Postgres layer |
| `renderers.py`, `video.py` | Every branded output |
| `worker.py`, `transcription.py` | Background queue |
| `ai_drafting.py`, `drafting.py` | AI providers and transcript parsing |
| `media.py`, `changes.py` | Upload checks and photos, revision comparison |
| `twofactor.py` | Authenticator and recovery codes |
| `mailer.py` | Outgoing email over SMTP |
| `storage.py` | Recordings and backups in an S3-compatible bucket |
| `manage.py`, `validate.py` | Commands for locked-out admins, checks with real models |
| `backup.py`, `help_center.py` | Backup and restore, in-app help |

Project plan: [SPRINTS.md](SPRINTS.md) · [BACKLOG.md](BACKLOG.md) · [RELEASES.md](RELEASES.md) · [CONTRIBUTING.md](CONTRIBUTING.md). Third-party components: [THIRD_PARTY.md](THIRD_PARTY.md). MIT license.
