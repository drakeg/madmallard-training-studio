# Troubleshooting

## Signing in

**"That email and password don't match an active account."** Check for a typo, then ask an admin to reset your password. The same message appears if your account has been deactivated.

**"Too many failed sign-ins."** Wait 15 minutes. People sharing one internet connection share the limit of five attempts.

**You're suddenly signed out.** Your role or password was changed, someone restored a backup, or you pressed Sign out everywhere. Sign in again.

**The site shows the setup page again and your data is gone.** On Vercel, this means no database is connected, so storage was temporary. An admin should connect Neon and redeploy.

**The only admin forgot their password.** Nobody can reset it from inside the site. Whoever runs the server needs to change it in the database, which is why we suggest keeping two admins.

## Procedures

**Staff can't see a procedure.** It hasn't been approved, or it's archived. Check its label in the register.

**"A newer revision exists."** Someone saved a correction after you opened the page. Go back to Procedures and work from the latest one.

**Someone is marked "Updated" but says they finished.** They signed off an earlier revision. They need to read and sign off the current one.

**"Your session expired or this page was open too long."** Copy anything you typed, go back, reload the page and try again.

## Recordings and AI

**Upload fails on a hosted site.** The file is over about 4 MB. Compress it, record a shorter clip, or paste a transcript.

**Transcription or video stays on "Queued".** The background worker isn't running. An admin can check the admin console and start it. Meanwhile you can paste a transcript.

**"Configure WHISPER_MODEL with a local model file first."** The worker can't find its speech model. An admin should check that the file is in the `models` folder and that `WHISPER_MODEL_FILE` matches its name.

**"No local model servers found."** Ollama or LM Studio must be running where Training Studio runs. From Docker, use `http://host.docker.internal:11434` as the server address. A hosted site can't reach your computer, so choose a cloud provider.

**"The provider rejected the API key."** Create a new key on the provider's site and save it in AI settings. Check that billing is active there.

**"Transcript too large for AI drafting."** Choose the lines by hand, or split the transcript in two.

## Printing

**The logo is missing from a PDF or video.** The image file may be damaged, or it was added after the procedure was approved. Upload a fresh PNG, then correct and re-approve the procedure.

**Some letters print as boxes.** See [Characters that don't print](exports-and-video.md#characters-that-dont-print).
