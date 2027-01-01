# Recordings, transcripts and AI

The easiest way to write a procedure is to have someone explain the job while they do it. You then pick the useful lines and turn them into steps.

## Record a walkthrough

A phone is fine. Ask the person to say what they are doing and why, one action at a time. A few minutes is usually enough. Tell everyone being recorded, and don't capture guest names or card details.

## Upload it

Go to **Recording library** and choose a WAV, MP3, M4A, MP4, WebM, OGG or FLAC file.

| | Your own server | Vercel with recording storage | Vercel without it |
|---|---|---|---|
| Largest file | 50 MiB | 50 MiB | About 4 MB |
| Total storage | 500 MiB | 500 MiB | 500 MiB, or your database plan's limit if lower |
| Automatic transcription | Up to 20 minutes per recording | Needs a worker running elsewhere | Needs a worker running elsewhere |

An admin can [connect recording storage](deployment.md#recording-storage). Uploads then show their progress; keep the page open until yours finishes.

The app looks at the content of each file, not its name, and refuses anything that isn't a recording. A damaged recording can still pass this check; transcription then tells you that it has no readable sound.

## Get a transcript

**Automatically.** Open the recording and press **Transcribe this recording**. It joins a queue that the background worker handles. The audio isn't sent to a cloud service. If the page says the worker isn't running, an admin needs to [start it](deployment.md#background-worker).

**By pasting.** Many phones, meeting tools and video sites can produce a transcript. Paste it on the recording's page, or use **Paste a transcript** in the library if you don't need to keep the audio. SRT and WebVTT keep their times. Plain text works too, with each line treated as one item.

**Fix mistakes.** Open the transcript and use **Correct the transcript** for misheard words. Do it before you build steps, because procedures keep the words they were made from.

## Build the procedure

Press **Build procedure**. Every line of the transcript appears with its original words.

1. Tick the lines that are real steps, up to 15.
2. Rewrite each as a short instruction.
3. If a line only adds to the step before it, tick **Part of the step above** and put the full wording in that step. Both lines stay attached as its source.
4. Add up to four photos to a ticked line if it helps. See [Add photos](writing-procedures.md#add-photos).
5. Give it a title and press **Save as draft for approval**.

Steps are saved in transcript order. You can reorder them later with **Correct**. The original words stay attached to each step, so a reviewer can check the source.

Deleting a recording also deletes its transcript. Procedures keep the lines they were built from.

## Let AI suggest steps

If an admin has set up AI, a **Suggest steps** button appears. The AI ticks lines and proposes wording. Ask for suggestions first, because they replace your ticks, wording and photos. Nothing is saved until you press save, and an admin still has to approve it.

Small local models need more editing than large ones. Check each suggestion against the original words. AI can drop a safety step or change a number.

## Set up AI (admins)

Go to **AI settings**. AI is optional, and everything else works without it.

- **Local models.** Run [Ollama](https://ollama.com) or [LM Studio](https://lmstudio.ai) on the same computer or network as Training Studio and press **Scan for local models**. Transcripts stay on your network. A hosted site can't reach your computer.
- **Cloud providers.** Choose ChatGPT, Claude or Gemini, paste an API key, press **Find available models**, pick one and save. The provider charges you for use.

What is sent: the transcript's text, and only when someone presses **Suggest steps**. The audio and staff details are never sent. With a cloud provider, its own privacy terms apply to that text.

Keys are stored in your database and shown only as their last four characters. Remove one with **Remove saved key**.
