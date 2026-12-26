# Releases
No production release yet. Use semantic versioning from v1.0.0 (see Sprint 9 in SPRINTS.md).

## Unreleased
- Recordings up to 50 MiB on hosted sites, uploaded straight to a private S3-compatible bucket. Optional.
- Jobs: choose which procedures apply to whom. Existing workspaces are unchanged until a job is added.
- Whole-handbook PDF with contents, for everyone, one job or yourself.
- `python manage.py reset-password` for a locked-out admin.
- `validate.py` and a workflow that test real speech and AI models.
- Fixed: AI drafting with Claude sent a setting that current Claude models reject, so every request failed.
- Staff, editor and admin accounts with temporary passwords. The existing owner becomes the first admin and signs in again once.
- My training, sign-off, training records and CSV export.
- PDF checklist, SVG diagram, captioned video and offline package.
- Add, remove and reorder steps; archive procedures.
- Paste SRT, WebVTT or plain-text transcripts.
- Backup and restore between SQLite and Postgres.
- In-app help from `docs/`, setup guide, sample procedures and readable error pages.
- `TRAINING_SECRET` is optional.
- Fixed: the Docker image left out `database.py`, so the container could not start.
- AI drafting with Ollama, LM Studio, ChatGPT, Claude and Gemini.
- Postgres (Neon) storage when `DATABASE_URL` or `POSTGRES_URL` is set; SQLite remains the default.
- Login throttling, "Sign out everywhere", customer logo and favicon, recording deletion.
