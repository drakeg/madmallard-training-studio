# Agile project plan

**Product goal.** An independent RV park can capture how its best people work, approve it, train seasonal staff on it, and show who has signed it off, without outside help.

**First customer.** Owner or manager of one park with roughly 3 to 25 seasonal staff. The $549 pilot price is a hypothesis and has not been tested.

## How we work

- **Sprint size.** Large batches: build a lot, test, fix, repeat. A sprint ends when its goal is met, not on a date.
- **Board.** This file holds sprint goals and stories. [BACKLOG.md](BACKLOG.md) holds everything not yet scheduled, in priority order. [RELEASES.md](RELEASES.md) records what shipped.
- **Review.** Each batch is one PR. The PR lists what was tested and what was not.
- **Estimates.** S, M or L. An L story that can't be finished in one PR gets split.

### Definition of ready
The story names who it is for, has acceptance criteria someone else could check, and needs no paid service without approval.

### Definition of done
- Tests pass on SQLite and Postgres, and the Docker images build in CI.
- New pages work by keyboard and at 390 px wide, and were looked at in a real browser.
- New routes state which role may use them. Anything unlisted is admin-only.
- The matching page in `docs/` is updated. It is also the in-app help.
- Existing data upgrades automatically, and backup and restore covers any new table.

## Status

| Sprint | Goal | Status |
|---|---|---|
| 0 | Manual procedure to approved checklist | Merged |
| 1 | Owner sign-in, recordings and local transcription | Merged |
| 2 | Source-linked drafting, exceptions, branding, AI providers | Merged, AI providers in PR #26 |
| 3 | Durable hosting: Postgres, login throttling, logo | Merged |
| 4 | Staff accounts, roles and training sign-off | Merged in PR #27 |
| 5 | Branded outputs: PDF, diagram, video, offline package | Merged in PR #27 |
| 6 | Flexible editing and a complete hosted workflow | Merged in PR #27 |
| 7 | Backup, restore and in-app documentation | Merged in PR #27 |
| 8 | Pilot readiness | Merged in PR #28; three checks still need the owner |
| 9 | Pilot and paid launch | Launch readiness merged in PR #29; the pilot itself needs a park |
| 10 | Hosted backups without the size limit | Merged in PR #30 |
| 11 | Safer admin accounts and automatic backups | Merged in PR #31 |
| 12 | The site speaks up by itself | Merged in PR #32 |
| 13 | Procedures that match the real job | In review |

## Sprint 4: Staff accounts, roles and sign-off (merged)
**Goal:** every person signs in as themselves, and a manager can prove who has read what.

- As an admin I can add, deactivate and re-role people and reset passwords. *Done when the last admin can't lock themselves out, and temporary passwords must be replaced.* (L)
- As staff I see only current approved procedures and can sign them off. *Done when drafts, old revisions and admin pages are refused, not just hidden.* (M)
- As a manager I see who is complete, out of date or not started, and can export it. *Done when approving a correction marks earlier sign-offs "Updated".* (M)
- As the existing owner I keep my login after upgrading. (S)

## Sprint 5: Branded outputs (merged)
**Goal:** one approved revision produces every format, all matching.

- Printable PDF with tick boxes, exceptions and sign-off line. (M)
- Flow diagram as SVG, shown on the page and downloadable. (M)
- Captioned MP4 made by the worker, with retry on failure. (L)
- Offline ZIP with HTML index and checksum manifest. *Done when the same revision always gives an identical file with no vendor branding.* (M)

**Decision:** video uses FFmpeg with our own slides instead of HyperFrames. It needs no browser or Node runtime in the worker, and shares fonts and layout data with the PDF. Revisit if customers ask for motion or narration.

## Sprint 6: Flexible editing and hosted workflow (merged)
**Goal:** every feature that can work on Vercel does, and corrections aren't limited to rewording.

- Add, remove and reorder steps while sources and exceptions follow their step. (M)
- Paste SRT, WebVTT or plain-text transcripts, so drafting works without a worker. (M)
- Point a worker at the hosted database, with `--once` so Neon can go idle. (S)
- No `TRAINING_SECRET` needed; a key is created and stored. (S)
- Archive procedures, setup guide, sample procedures, readable error pages. (M)

## Sprint 7: Backup, restore and documentation (merged)
**Goal:** a new admin can set up and run the site without asking us.

- One-file backup and restore that also moves between SQLite and Postgres. *Done when a damaged file changes nothing.* (L)
- Nine guides covering staff, editors, admins, hosting and troubleshooting, shown in the app by role and linked from each page. (L)

## Sprint 8: Pilot readiness (merged)
**Goal:** a stranger at a real park gets from sign-up to first staff sign-off in under an hour.

- As an editor I can upload a full-length recording to the hosted site. *Accept: 50 MiB uploads straight to object storage, bypassing Vercel's request limit; private links; deletion works.* (L) Built and tested against a local S3 server; not yet tried with a real bucket on Vercel.
- As an admin I choose which procedures apply to which job, such as front desk or maintenance. *Accept: My training and records only show assigned procedures.* (M) Done.
- As an admin I can reset a forgotten sole-admin password from the server. *Accept: a documented command; no web route.* (S) Done.
- As a manager I can print the whole handbook as one PDF with a contents page. (M) Done.
- As the team we have validated transcription with a real Whisper model and real park audio. *Accept: three recordings, error notes, timing on ordinary hardware.* (M) Partly done: a real model runs in CI on sample speech. Real park recordings are still needed. See [results](validation/RESULTS.md).
- As the team we have validated AI drafting with each provider. *Accept: a recorded result per provider on the same transcript.* (M) Partly done: local models run in CI. ChatGPT, Claude and Gemini need keys.

## Sprint 9: Pilot and paid launch (in progress)
**Goal:** one park pays.

### Launch readiness (merged)
Everything that doesn't need a real park, plus the P1 backlog items a pilot is most likely to ask for.

- White-label acceptance run from [WHITE_LABEL.md](WHITE_LABEL.md) with a full fictional brand. (M) Done, with an automated test. See [results](validation/WHITE_LABEL_RESULTS.md).
- Tested upgrade path and v1.0.0 release notes. (S) Done. The tag itself waits for the pilot.
- Pilot plan, observation log and pricing questions, ready to use. (S) Done: [validation/PILOT.md](validation/PILOT.md).
- As an admin I can invite people by email, and people can reset their own password. *Accept: single-use links that expire; works with any SMTP account; everything still works without email.* (L) Done.
- As a manager I can set due dates and send reminders. *Accept: nobody is overdue for something they were just given.* (L) Done.
- As an editor I can add a photo to a step. *Accept: it appears in every output except the diagram; location data is removed; old revisions don't change.* (L) Done.
- As a reviewer or returning staff member I see what changed between revisions. (M) Done.
- As an editor I can search the register, correct a transcript and attach several source lines to a step. (M) Done.
- Uploads that aren't recordings are refused by their content. (S) Done. The full decode happens in the worker, because hosted sites have no FFmpeg.

### Needs the owner or a park
- Run a two-week pilot with one real park; record where they get stuck. (L)
- Decide pricing from pilot evidence, and choose hosted, self-installed or both. (M)
- Tag v1.0.0. (S)
- The three Sprint 8 checks at the top of [BACKLOG.md](BACKLOG.md).

## Sprint 10: Hosted backups (merged)
**Goal:** a park on Vercel can back up and restore everything, not just the text.

- As an admin I can save a full backup to the bucket and restore from it. *Accept: larger than 4.5 MB in both directions; a damaged file changes nothing; backups are still listed after losing the database.* (L) Done.
- As an admin I can bring a backup file from another server. *Accept: uploads straight to the bucket; files that aren't ZIPs are refused.* (M) Done.
- As an admin I can move older recordings out of the database. *Accept: each is checked in the bucket before it is removed; safe to stop and continue.* (M) Done.

Tried in a browser against a local S3 server and Postgres with an 18 MB backup, including by keyboard and at 390 px. Not yet tried with a real bucket on Vercel.

## Sprint 11: Safer admin accounts and automatic backups (merged)
**Goal:** a stolen admin password isn't enough to get in, and a forgotten backup doesn't cost a park its records.

- As an admin I can add a phone code to my sign-in. *Accept: the password alone opens nothing; each code works once; wrong codes lock; no paid service.* (L) Done.
- As an admin who lost a phone I can get back in. *Accept: recovery codes, another admin, or a server command; a password reset alone doesn't remove the protection.* (M) Done.
- As an admin I can have backups saved daily or weekly. *Accept: works on Vercel's free plan and with the Docker worker; two runs at once save one backup; failures are shown in the app.* (L) Done.
- As an admin I choose how many automatic backups to keep. *Accept: deletes only after a new one is safely stored; never touches manual or uploaded backups or another site's.* (M) Done.

Tried in a browser on Postgres with a local S3 server: scanning the QR code, signing in with an app code and a recovery code by keyboard, and a scheduled run, at 1280 and 390 px. Not yet tried with a real phone app, a real bucket or Vercel's own scheduler.

## Sprint 12: The site speaks up by itself (merged)
**Goal:** nobody has to keep checking a page to know that backups, training and admin accounts are in order.

- As an admin I get an email when an automatic backup fails. *Accept: every active admin is told at the first failure, then weekly until one works; a run that was cut off is reported by the next; a mail problem never stops a backup.* (M) Done.
- As a manager on a hosted site I have reminders sent without a worker. *Accept: uses the one daily Vercel cron job; a public address can't be used to flood people or the mail server; problems are shown in the app.* (M) Done.
- As an admin I can require two-factor sign-in from every admin. *Accept: covers people already signed in and future admins; nobody is locked out; restoring a backup doesn't lift it.* (M) Done.
- Fixed: a reminder test that failed on any run after 12:00 UTC, which had turned CI red on `main`. (S)
- Fixed: turning automatic backups off after a failure and on again reported a run that "didn't finish". (S)

Tried in a browser on Postgres with a local mail server and a local S3 stand-in, at 1280 and 390 px: requiring two-factor by keyboard while another admin was signed in, that admin setting it up, and daily runs with storage and then mail down. Not yet tried with Vercel's own scheduler, a real mail account or a real bucket.

## Sprint 13: Procedures that match the real job (in review)
**Goal:** an editor can show a step from every angle it needs, and say how staff get back on track after a problem.

- As an editor I can add several photos to a step. *Accept: up to four; one camera shot at a time works; they follow their step; older revisions keep theirs; every output has them.* (M) Done.
- As an editor I can add photos while building from a transcript. *Accept: only ticked lines send anything; a bad photo saves nothing; long transcripts still save.* (M) Done.
- As an editor I can have an exception continue at another step. *Accept: earlier, same or later step; shown the same on the page and in the text, PDF, diagram, video and offline package; removing the step it continues at never turns into "stop" silently.* (L) Done.
- Exports of already approved revisions don't change by a single byte. (S) Done: text, diagrams, PDF, handbook, video slides and package compared with the Sprint 12 code.

**Decision:** an exception that continues at its own step goes on to the step without repeating the check. Otherwise a condition that stays true, such as "the guest has a dog", would never end.

Tried in a browser on Postgres at 1280 and 390 px: a transcript draft with photos added in several goes, removing photos by keyboard, and a correction with all three kinds of continuing exception. The PDF, diagram and offline package were looked at as well. Not yet tried with a real phone camera or on Vercel.

## Risks

| Risk | Response |
|---|---|
| Demand is unproven | Recruit the pilot park before building past Sprint 8 |
| Vercel's 4.5 MB limit blocks media and backups | Both go through object storage; transcript paste needs no storage |
| AI drops a safety step | Suggestions are never saved automatically, sources stay visible, approval is admin-only |
| Sign-off mistaken for proof of skill | Stated in the staff and editor guides |
