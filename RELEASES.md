# Releases
No production release yet. Use semantic versioning from v1.0.0 (see Sprint 9 in SPRINTS.md). The running version is shown in the admin console and set by `VERSION` in `app.py`.

## v1.0.0 (release candidate, not tagged)

**Upgrading.** Download a backup, then deploy. New tables are added on the first visit and nothing needs converting. Checked by creating a site with the Sprint 8 code and opening it with this version, on SQLite and Postgres: sign-ins and sign-offs were kept, every export of an approved revision was byte for byte the same, and a Sprint 8 backup restored. Going back to older code after saving photos, combined source lines or exceptions that continue isn't supported; restore the backup instead.

**To release:** set `VERSION` to `1.0.0`, remove "release candidate" here, merge, then tag that commit `v1.0.0`.

### Added in Sprint 13
- Up to four photos per step, on the page and in the PDF, handbook, video and offline package. Adding a photo no longer replaces the one already there.
- Add photos while building a procedure from a transcript.
- Exceptions can continue at any step instead of stopping. Shown on the page and in every export, with a line to that step in the flow diagram.
- The sample check-in procedure uses the new kind of exception.

Nothing needs converting. Exports of procedures approved before this are byte for byte the same, checked against the Sprint 12 code.

### Added in Sprint 12
- Every admin is emailed when an automatic backup fails, and weekly until one works. Needs email connected.
- Automatic training reminders on Vercel, without a worker. Problems show on the Email page.
- Require two-factor sign-in for every admin, under People. Off until an admin turns it on.
- The daily Vercel cron job now calls `/tasks/daily` between 14:00 and 15:00 UTC, instead of `/tasks/backup` between 09:00 and 10:00, so reminders arrive in the morning in North America. `/tasks/backup` still works and does the same.

**Check after upgrading:** if **Send reminders automatically** was already ticked on a hosted site, reminders start going out the next day.

### Added in Sprint 11
- Two-factor sign-in for admins with any authenticator app, with recovery codes. Optional and off until an admin turns it on.
- `python manage.py turn-off-two-factor` for a sole admin who lost their phone.
- Automatic daily or weekly backups to the storage bucket, with old ones cleaned up. Off until an admin turns them on.
- `vercel.json` adds one daily Vercel cron job. It does nothing while automatic backups are off.

### Added in Sprint 10
- Save, list, download, delete and restore full backups in the storage bucket, so Vercel's request limit no longer applies to them.
- Move recordings from the database to the bucket.

### Added in Sprint 9
- Email invitations, self-service password reset and training reminders through any SMTP account. Optional.
- Due dates, overdue status in training records and the CSV file. The CSV has two new columns at the end.
- Photos on steps, in the page, PDF, handbook, video and offline package.
- What changed between revisions, for reviewers and for staff who signed an earlier one.
- Search and filters in the procedure register.
- Correct a saved transcript; attach several transcript lines to one step.
- Recordings are recognized by content, and damaged ones get a clear message.
- In-app help uses the customer's portal name.

### Earlier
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
