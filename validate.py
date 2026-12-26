"""Validate speech recognition and AI drafting on this machine, with real models.

  python validate.py whisper walkthrough.m4a [more files]   needs WHISPER_MODEL, whisper-cli and FFmpeg
  python validate.py ai                                     the provider saved in AI settings, plus local servers found
  python validate.py ai --provider anthropic --model NAME   one provider; its key comes from AI settings or the environment

Put the correct words in walkthrough.txt beside a recording to get a word error rate. Results are printed
as table rows for validation/RESULTS.md. The AI run sends only the made-up transcript below.
"""
import argparse
import os
import re
import sys
import time
from contextlib import closing
from pathlib import Path

import ai_drafting
import app
from drafting import cues_from_transcript
from transcription import transcribe

# Small talk, a correction, numbers and warnings: what goes wrong when a real walkthrough is summarized.
TRANSCRIPT = """Okay so this is how I close the pool at night, hang on, let me shut this door.
First thing, at nine o'clock you walk the deck and tell everybody the pool is closing.
My nephew was swimming here last week, he loves it.
Make sure nobody is in the water before you do anything else.
Then lock the gate behind the last guest.
Test the water, chlorine has to be between 1 and 3 parts per million.
Never mix the chlorine and the acid, keep them on separate shelves.
Turn off the slide pump, no wait, the slide pump is the left switch, leave the filter pump running.
Write the chlorine reading and the time in the pool log.
And that's it, then I usually go get a coffee."""
MUST_KEEP = {'nobody in the water': r'nobody|no one|no-one|everyone.{0,20}out|empty|clear of', 'lock the gate': r'lock.{0,40}gate', 'range 1 to 3': r'\b(1|one)\b.{0,12}\b(3|three)\b',
             'never mix chemicals': r'(never|not|don.t|avoid|separate).*(mix|acid|shel)|(mix|acid).*(never|not|separate)', 'filter pump stays on': r'filter pump.{0,40}(on|running)|(leave|keep).{0,30}filter pump',
             'log the reading': r'\blog\b|record|write'}
SMALL_TALK = r'nephew|coffee|shut this door'


def score(steps):
    """(safety facts missing, small talk kept) for a list of instructions."""
    text = [s.lower() for s in steps]
    return [name for name, pattern in MUST_KEEP.items() if not any(re.search(pattern, s) for s in text)], [s for s in steps if re.search(SMALL_TALK, s.lower())]


def words(text): return re.findall(r"[a-z0-9']+", text.lower())


def word_error_rate(reference, heard):
    a, b = words(reference), words(heard)
    row = list(range(len(b) + 1))
    for i, expected in enumerate(a, 1):
        previous, row[0] = row[0], i
        for j, actual in enumerate(b, 1):
            previous, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, previous + (expected != actual))
    return row[-1] / max(1, len(a))


def run_whisper(files):
    failed = False
    print('| Recording | Model | Seconds taken | Speech ends | Lines | Word error rate |\n|---|---|---|---|---|---|')
    for path in map(Path, files):
        started = time.monotonic()
        try:
            body = transcribe(path.read_bytes())
        except Exception as exc:
            failed = True
            print(f'| {path.name} | {Path(os.getenv("WHISPER_MODEL", "not set")).name} | FAILED: {exc} | | | |')
            continue
        taken, cues, reference = time.monotonic() - started, cues_from_transcript(body), path.with_suffix('.txt')
        rate = f'{word_error_rate(reference.read_text(encoding="utf-8"), " ".join(c[2] for c in cues)):.0%}' if reference.is_file() else 'no reference'
        print(f'| {path.name} | {Path(os.environ["WHISPER_MODEL"]).name} | {taken:.1f} | {cues[-1][1] if cues else "none"} | {len(cues)} | {rate} |')
    return failed


def configs(provider, model):
    with closing(app.db()) as c:
        saved = app.load_ai_config(c)
        keys = dict(c.execute('SELECT provider,api_key FROM ai_keys').fetchall())
    if provider: return [{'provider': provider, 'model': model, 'api_key': keys.get(provider, ''), 'endpoint': saved['endpoint'] if saved and saved['provider'] == provider else ''}]
    local = [{'provider': p, 'model': models[0]} for p, models in ai_drafting.scan_local().items() if not saved or p != saved['provider']]
    return ([saved] if saved else []) + local


def run_ai(chosen):
    failed, cues = False, cues_from_transcript(TRANSCRIPT)
    print('| Provider | Model | Seconds | Steps | Safety facts missing | Small talk kept |\n|---|---|---|---|---|---|')
    details = []
    for config in chosen:
        label, started = ai_drafting.PROVIDERS[config['provider']][0], time.monotonic()
        try:
            steps = [text for _, text in sorted(ai_drafting.suggest(cues, config).items())]
        except ValueError as exc:
            failed = True
            print(f'| {label} | {config["model"]} | FAILED: {exc} | | | |')
            continue
        lost, noise = score(steps)
        failed = failed or bool(lost)
        print(f'| {label} | {config["model"]} | {time.monotonic() - started:.1f} | {len(steps)} | {", ".join(lost) or "none"} | {len(noise)} |')
        details.append(f'\n{label}, {config["model"]}:\n' + '\n'.join(f'{n}. {s}' for n, s in enumerate(steps, 1)))
    print('\n'.join(details))
    return failed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('whisper').add_argument('files', nargs='+')
    ai = commands.add_parser('ai')
    ai.add_argument('--provider', choices=ai_drafting.PROVIDERS)
    ai.add_argument('--model')
    args = parser.parse_args(argv)
    if args.command == 'whisper': return int(run_whisper(args.files))
    if bool(args.provider) != bool(args.model): parser.error('Give --provider and --model together.')
    chosen = configs(args.provider, args.model)
    if not chosen: raise SystemExit('Nothing to test: no provider is saved in AI settings and no local model server was found.')
    return int(run_ai(chosen))


if __name__ == '__main__':
    sys.exit(main())
