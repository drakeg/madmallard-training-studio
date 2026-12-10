"""Extract source cues without inventing instructions."""
import re

STAMP = r'\d{2}:\d{2}:\d{2},\d{3}'


def cues_from_srt(body):
    cues = []
    for block in re.split(r'\n\s*\n', body.replace('\r\n', '\n').strip()):
        lines = block.splitlines()
        if len(lines) < 3 or not lines[0].isdigit():
            continue
        match = re.fullmatch(f'({STAMP}) --> ({STAMP})', lines[1].strip())
        text = ' '.join(' '.join(lines[2:]).split())
        if match and text and match[1] < match[2]:
            cues.append((match[1], match[2], text))
    return cues
