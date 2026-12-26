# Installing and hosting

## Choose where it runs

| | Vercel with Neon | Docker on your own computer |
|---|---|---|
| Good for | Staff using phones anywhere | One office, larger recordings |
| Always available | Yes | While the computer is on |
| Largest upload | About 4 MB | 50 MiB |
| Transcription and video | Needs a worker on another computer | Built in |
| Local AI models | No | Yes |

## Vercel with Neon

1. Import the GitHub repository into Vercel.
2. In the project, open **Storage**, create a **Neon** database and connect it. This sets `DATABASE_URL` for you.
3. Redeploy so the site picks up the database.
4. Open the site **right away** and create your admin account.

No other settings are needed. Tables are created on the first visit. If you skip step 2, the site runs on temporary storage and loses everything when Vercel restarts it.

## Docker

You need Docker with Compose.

```
git clone https://github.com/drakeg/madmallard-training-studio
cd madmallard-training-studio
docker compose up --build -d
```

Open <http://localhost:8098> and create your admin account. Data is kept in the `training-data` volume. `docker compose down` keeps it; adding `-v` deletes it.

By default only this computer can open the site. To let others on your network in, copy `.env.example` to `.env`, set `BIND_ADDRESS=0.0.0.0` and start it again. Put an HTTPS reverse proxy in front before using it beyond a network you trust.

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
| `WHISPER_MODELS_DIR`, `WHISPER_MODEL_FILE` | Folder and file name of the speech model for the Docker worker |
| `WHISPER_MODEL`, `WHISPER_BIN`, `FFMPEG_BIN` | Paths used when running the worker without Docker |

## Background worker

The worker is a separate program that transcribes recordings and makes videos. The rest of the site works without it.

### Start it with Docker

1. For transcription, download a Whisper model such as `ggml-base.en.bin` from the [whisper.cpp models page](https://huggingface.co/ggerganov/whisper.cpp) into the `models` folder. Videos don't need a model.
2. Run `docker compose --profile transcription up --build -d`.

The first build compiles whisper.cpp and takes several minutes. The admin console shows **Background worker: Running** within a minute of it starting.

### Use it with a hosted site

Vercel can't run the worker, but a computer of yours can do the work for the hosted site. Put the Neon connection string in `.env` as `DATABASE_URL`, then clear the queue whenever you need to:

```
docker compose --profile transcription run --rm worker python worker.py --once
```

`--once` empties the queue and exits, which lets Neon go idle and saves its free compute hours. With `DATABASE_URL` set, the local copy of the site uses the hosted database too, so take care which one you're editing.

### Run it without Docker

Install FFmpeg and whisper.cpp, set `WHISPER_MODEL` to the model's full path, and run `python worker.py` with the same database settings as the site.

## Upgrade

Download a [backup](backup-and-restore.md) first. Vercel deploys each change merged to `main`. For Docker, run `git pull` and then the same `docker compose` command you started with. Database changes are applied automatically.

Upgrading from the single-owner version turns the owner into the first admin with the same email and password. Everyone signs in again once.
