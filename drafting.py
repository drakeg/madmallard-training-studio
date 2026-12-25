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


def _vtt_to_srt(body):
    """Normalize WebVTT timing lines (optional hours, dot milliseconds, cue settings) to SRT form."""
    def stamp(value):
        return ('00:' if value.count(':') == 1 else '') + value.replace('.', ',')
    blocks, n = [], 0
    for block in re.split(r'\n\s*\n', body.replace('\r\n', '\n').strip()):
        lines = block.splitlines()
        for k, line in enumerate(lines):
            match = re.match(r'((?:\d{2}:)?\d{2}:\d{2}[.,]\d{3})\s+-->\s+((?:\d{2}:)?\d{2}:\d{2}[.,]\d{3})', line)
            if match:
                n += 1
                text = re.sub(r'<[^>]*>', '', ' '.join(lines[k+1:]))
                blocks.append(f'{n}\n{stamp(match[1])} --> {stamp(match[2])}\n{text}')
                break
    return '\n\n'.join(blocks)


def cues_from_transcript(body):
    """Cues from SRT, WebVTT, or plain text. Plain text has no times, so its cues are labelled by line."""
    if '-->' in body:
        return cues_from_srt(body) or cues_from_srt(_vtt_to_srt(body))
    lines = [' '.join(line.split()) for line in body.splitlines() if line.strip()]
    if len(lines) == 1:  # one pasted paragraph: split into sentences
        lines = re.split(r'(?<=[.!?])\s+', lines[0])
    return [(f'Line {n}', f'Line {n}', text) for n, text in enumerate(lines, 1)]
