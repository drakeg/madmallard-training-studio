# Installing and hosting

## Choose where it runs

| | Vercel with Neon | Docker on your own computer |
|---|---|---|
| Good for | Staff using phones anywhere | One office, larger recordings |
| Always available | Yes | While the computer is on |
| Largest upload | 50 MiB with [recording storage](#recording-storage), otherwise about 4 MB | 50 MiB |
| Transcription and video | Needs a worker on another computer | Built in |
| Local AI models | No | Yes |

## Vercel with Neon

1. Import the GitHub repository into Vercel.
2. In the project, open **Storage**, create a **Neon** database and connect it. This sets `DATABASE_URL` for you.
3. Redeploy so the site picks up the database.
4. Open the site **right away** and create your admin account.

No other settings are needed. Tables are created on the first visit. If you skip step 2, the site runs on temporary storage and loses everything when Vercel restarts it.

## Recording storage

Optional. With a private storage bucket connected, browsers send recordings straight to it, so Vercel's limit of about 4 MB no longer applies. Any S3-compatible service works, such as Cloudflare R2, AWS S3 or Backblaze B2. These steps use R2:

1. In Cloudflare, open **R2** and create a bucket just for Training Studio. Leave public access off.
2. Create an R2 API token with **Object Read & Write** permission, limited to that bucket.
3. In Vercel, open the project's **Settings → Environment Variables** and add:

| Variable | Value |
|---|---|
| `S3_ENDPOINT` | `https://ACCOUNT_ID.r2.cloudflarestorage.com`, without the bucket name |
| `S3_BUCKET` | The bucket's name |
| `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` | From the token |
| `S3_REGION` | Leave out for R2. For AWS, the bucket's region, such as `us-east-1` |

4. Redeploy, then open **Admin console → Recording storage** and press **Check storage**.
5. If "Allow uploads from this site" fails, copy the rule shown there into the bucket's **CORS policy** and check again. A token limited to one bucket usually can't change this itself.

Links to files are signed and expire: one hour for an upload, five minutes for a download. Recordings already in the database keep working there. To free that space, press **Move to the bucket** on the same page, and again until none are left. [Backups](backup-and-restore.md) can also be saved to the bucket; this needs permission to list files, which Object Read & Write includes on R2 and `s3:ListBucket` gives on AWS. If you change your site's address, run the check again.

A [background worker](#background-worker) that serves a hosted site needs the same `S3_` settings in its `.env`. Without them it can't read the recordings.

## Email

Optional. With a mail account connected, the site sends invitations, password links, training reminders and backup warnings. Any provider with SMTP works, including an ordinary Gmail account.

1. Open **Admin console → Email**.
2. Enter the server, port, user name and password. For Gmail, use `smtp.gmail.com`, port `587`, your address and an [app password](https://myaccount.google.com/apppasswords).
3. Check the address of this site. Links in messages use it, so enter the one your staff use.
4. Save, then press **Send me a test**.

Port 465 uses encryption from the start; other ports switch to it before the password is sent. The site won't send the password without encryption, except to a mail server on the same computer. Many providers limit how many messages you can send a day.

If you change the site's address later, change it here too.

## Docker

You need Docker with Compose.

```
git clone https://github.com/drakeg/madmallard-training-studio
cd madmallard-training-studio
docker compose up --build -d
```

Open <http://localhost:8098> and create your admin account. Data is kept in the `training-data` volume. `docker compose down` keeps it; adding `-v` deletes it.

By default only this computer can open the site. To let others on your network in, copy `.env.example` to `.env`, set `BIND_ADDRESS=0.0.0.0` and start it again. Put an HTTPS reverse proxy in front before using it beyond a network you trust.

## Daily tasks

Two things run by themselves once an admin turns them on: [automatic backups](backup-and-restore.md#automatic-backups) under **Backup**, which need recording storage, and [training reminders](admin-guide.md#due-dates-and-reminders) under **Email**. Something has to start them:

- **Vercel** calls `/tasks/daily` once a day, between 14:00 and 15:00 UTC, which is morning in North America. To change the hour, edit `vercel.json`. This works on the free plan, for the production site only.
- **The background worker** checks every hour. `--once` checks once.
- **Without either**, have any scheduler open that address daily, for example with cron: `0 9 * * * curl -fsS http://localhost:8098/tasks/daily`. The earlier address `/tasks/backup` does the same

The address needs no sign-in. It only does what is already due, tries each task at most once an hour, and reveals nothing about the site. A stranger who found it could at most choose the hour a due reminder goes out. To close it to others anyway, set `CRON_SECRET` to a long random value and redeploy. Vercel then sends it by itself; other schedulers must send the header `Authorization: Bearer` followed by the value.

## Settings

All are optional and set as environment variables, or in `.env` for Docker.

| Variable | Purpose |
|---|---|
| `DATABASE_URL` or `POSTGRES_URL` | Postgres database. Without one, a SQLite file is used |
| `TRAINING_DB` | Path of the SQLite file |
| `TRAINING_SECRET` | Key that signs sign-in cookies. If unset, one is created and kept in the database |
| `PORT`, `BIND_ADDRESS` | Where Docker listens. Default `127.0.0.1:8098` |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY` | AI keys, instead of saving them in AI settings. In Docker, add them to `compose.yaml` |
| `OLLAMA_URL` | Address of Ollama |
| `CRON_SECRET` | Optional password for [`/tasks/daily`](#daily-tasks) |
| `S3_ENDPOINT`, `S3_BUCKET`, `S3_REGION`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` | [Recording storage](#recording-storage) |
| `WHISPER_MODELS_DIR`, `WHISPER_MODEL_FILE` | Folder and file name of the speech model for the Docker worker |
| `WHISPER_MODEL`, `WHISPER_BIN`, `FFMPEG_BIN` | Paths used when running the worker without Docker |

## Background worker

The worker is a separate program that transcribes recordings, makes videos, sends automatic reminders and saves automatic backups. The rest of the site works without it.

### Start it with Docker

1. For transcription, download a Whisper model such as `ggml-base.en.bin` from the [whisper.cpp models page](https://huggingface.co/ggerganov/whisper.cpp) into the `models` folder. Videos don't need a model.
2. Run `docker compose --profile transcription up --build -d`.

The first build compiles whisper.cpp and takes several minutes. The admin console shows **Background worker: Running** within a minute of it starting.

### Use it with a hosted site

Vercel can't run the worker, but a computer of yours can do the work for the hosted site. Put the Neon connection string in `.env` as `DATABASE_URL`, then clear the queue whenever you need to:

```
docker compose --profile transcription run --rm worker python worker.py --once
```

`--once` empties the queue, sends any automatic reminders and saves any automatic backup that are due, and exits, which lets Neon go idle and saves its free compute hours. With `DATABASE_URL` set, the local copy of the site uses the hosted database too, so take care which one you're editing.

### Run it without Docker

Install FFmpeg and whisper.cpp, set `WHISPER_MODEL` to the model's full path, and run `python worker.py` with the same database settings as the site.

## Reset a forgotten password

If nobody can sign in as an admin, whoever runs the server can set a new temporary password. It works for any active account, signs that person out everywhere and clears sign-in lockouts.

With Docker:

```
docker compose exec studio python manage.py reset-password you@example.com
```

For a hosted site, put the site's Neon connection string in `.env` as `DATABASE_URL` and run this on your own computer:

```
docker compose run --rm studio python manage.py reset-password you@example.com
```

Without Docker, run `python manage.py reset-password you@example.com` with the same database settings as the site. The command says which database it changed. There is deliberately no web page for this.

## Turn off two-factor sign-in

If the only admin lost both their phone and their recovery codes, use the same commands with `turn-off-two-factor` in place of `reset-password`:

```
docker compose exec studio python manage.py turn-off-two-factor you@example.com
```

The password stays the same. Set it up again under My account.

## Check speech and AI models

`validate.py` tests real models on your own computer and prints accuracy and timing:

```
python validate.py whisper walkthrough.m4a
python validate.py ai
```

Run `python validate.py --help` for details. The AI check sends a short made-up transcript to the provider, which may charge a small amount.

## Upgrade

Download a [backup](backup-and-restore.md) first. Vercel deploys each change merged to `main`. For Docker, run `git pull` and then the same `docker compose` command you started with. Database changes are applied automatically.

Upgrading from the single-owner version turns the owner into the first admin with the same email and password. Everyone signs in again once.
