# Troubleshooting

## Signing in

**"That email and password don't match an active account."** Check for a typo, then ask an admin to reset your password. The same message appears if your account has been deactivated.

**"Too many failed sign-ins."** Wait 15 minutes. People sharing one internet connection share the limit of five attempts.

**"This link no longer works."** It expired, was used already, or a newer one was sent. Look for the latest message, or ask for a new link.

**The email never arrives.** Look in the spam folder. For privacy, the site doesn't say whether an address has an account, so check the spelling. An admin can send a test under Email.

**You're suddenly signed out.** Your role or password was changed, someone restored a backup, or you pressed Sign out everywhere. Sign in again.

**The site shows the setup page again and your data is gone.** On Vercel, this means no database is connected, so storage was temporary. An admin should connect Neon and redeploy.

**The only admin forgot their password.** Whoever runs the server can reset it with [one command](deployment.md#reset-a-forgotten-password).

**"That code didn't work."** Codes work once, so wait for the next one. If every code is refused, turn on automatic date and time on your phone.

**Lost the phone with the authenticator app.** Enter a recovery code, or ask another admin to turn off two-factor sign-in for you. A sole admin can have it [turned off from the server](deployment.md#turn-off-two-factor-sign-in).

**You can only open the two-factor page.** Your site requires two-factor sign-in for admins. [Set it up](admin-guide.md#two-factor-sign-in) and everything opens again.

## Procedures

**Staff can't see a procedure.** It hasn't been approved, it's archived, or it belongs to a job they don't have. Check its label in the register and the Jobs page.

**"A newer revision exists."** Someone saved a correction after you opened the page. Go back to Procedures and work from the latest one.

**Someone is marked "Updated" but says they finished.** They signed off an earlier revision. They need to read and sign off the current one.

**"Your session expired or this page was open too long."** Copy anything you typed, go back, reload the page and try again.

**"That photo could not be read."** Use a JPEG, PNG or WebP picture. On an iPhone, choosing the photo from your library normally converts it; files saved as HEIC don't work.

**"These photos are too large to send together."** On a hosted site, everything saved at once must fit in about 4 MB, which is roughly 12 to 20 photos after the browser shrinks them. Nothing you typed is lost. Remove a few, save, then correct the procedure to add the rest.

## Email

**"The mail server rejected the user name or password."** Gmail and many others need an app password instead of your normal one.

**"The mail server could not be reached."** Check the server name and port. Hosts such as Vercel block port 25; use 587 or 465.

**Automatic reminders don't go out.** They need a due date on the procedure and the box ticked under Email. The Email page shows a problem with the last attempt. Outside Vercel, the background worker or [another scheduler](deployment.md#daily-tasks) has to be running.

## Automatic backups

**"No automatic backup has run lately."** Nothing is starting them. With Docker, start the background worker. On Vercel, check that the project's Cron Jobs list shows `/tasks/daily`, and that the site has been deployed to production since it was added.

**"The last automatic backup started but didn't finish."** It probably ran into the server's time limit. Leave recordings, videos and photos out of the automatic backup, and save a full one yourself now and then.

## Recordings and AI

**"That file isn't a recording this app can read."** The content isn't a supported audio or video format, whatever its name ends in. Export it as MP3, M4A or WAV.

**"This file has no sound that can be read."** The recording is damaged, incomplete or silent video. Export or record it again.

**Upload fails on a hosted site.** Without recording storage, files over about 4 MB are refused. Compress it, record a shorter clip, paste a transcript, or ask an admin to connect storage.

**"The upload was interrupted" every time.** The bucket probably doesn't allow uploads from this site's address. An admin should open Recording storage, press Check storage and add the rule it shows.

**"Your storage bucket can't be used for backups right now."** The bucket is unreachable, or its access key may not list files. Run the check under Recording storage, then check the key's permissions.

**"This recording is in a storage bucket this server is not connected to."** The `S3_` settings are missing or name another bucket. On a background worker, copy them from the site.

**Transcription or video stays on "Queued".** The background worker isn't running. An admin can check the admin console and start it. Meanwhile you can paste a transcript.

**"Configure WHISPER_MODEL with a local model file first."** The worker can't find its speech model. An admin should check that the file is in the `models` folder and that `WHISPER_MODEL_FILE` matches its name.

**"No local model servers found."** Ollama or LM Studio must be running where Training Studio runs. From Docker, use `http://host.docker.internal:11434` as the server address. A hosted site can't reach your computer, so choose a cloud provider.

**"The provider rejected the API key."** Create a new key on the provider's site and save it in AI settings. Check that billing is active there.

**"Transcript too large for AI drafting."** Choose the lines by hand, or split the transcript in two.

## Printing

**The logo is missing from a PDF or video.** The image file may be damaged, or it was added after the procedure was approved. Upload a fresh PNG, then correct and re-approve the procedure.

**Some letters print as boxes.** See [Characters that don't print](exports-and-video.md#characters-that-dont-print).
