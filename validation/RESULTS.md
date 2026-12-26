# Model validation results

Produced by the [Validate models](../.github/workflows/validate-models.yml) workflow on a standard GitHub-hosted Linux runner without a GPU, 26 December 2026. Repeat it there, or on your own computer with `validate.py`.

## Speech recognition

whisper.cpp v1.8.3, the version in the worker image. Lower word error rate is better.

| Recording | Length | tiny.en: time, errors | base.en: time, errors |
|---|---|---|---|
| Human speech, clean (whisper.cpp's own sample) | 11 s | 1.0 s, 0% | 1.8 s, 0% |
| Pool closing walkthrough, computer voice | 45 s | 3.1 s, 6% | 5.1 s, 5% |
| Same, with background noise, compressed M4A | 45 s | 3.0 s, 12% | 5.1 s, 2% |
| Human speech repeated | 7 min 20 s | 22.7 s | 46.3 s |

`base.en` handled noise better and still ran more than eight times faster than real time, so it stays the recommended model.

**Not covered:** real people talking in a real park, with wind, accents, traffic or two speakers. Three such recordings are still needed. A computer voice is easier to understand than most of them.

## AI drafting

One made-up walkthrough with small talk, a spoken correction and six safety facts.

| Provider | Model | Time | Safety facts kept | Errors to fix by hand |
|---|---|---|---|---|
| Ollama | llama3.2:3b | 16 s | 6 of 6 | Two meaningless steps, such as "Omit irrelevant text" |
| Ollama | qwen2.5:3b | 16 s | 6 of 6 | Copied the wording, including the spoken correction and a line about coffee |
| OpenAI-compatible path, served by Ollama | llama3.2:3b | 10 s | 6 of 6 | As above |
| OpenAI-compatible path, served by Ollama | qwen2.5:3b | 11 s | 6 of 6 | As above |
| ChatGPT, Claude, Gemini | | | Not run: needs API keys | |
| LM Studio itself | | | Not run | |

Models this small give a rough draft that needs editing. The facts are checked by keyword, so a person still has to read the steps.

## Found and fixed

- Claude: the request included `temperature`, which current Claude models reject. Fixed from Anthropic's documentation; not yet confirmed with a key.
- OpenAI-compatible servers: qwen2.5:3b returned an unusable answer. The app now asks for structured output and falls back for servers without it.
- A longer prompt was tried and dropped. It made qwen2.5:3b lose the chemical warning.
