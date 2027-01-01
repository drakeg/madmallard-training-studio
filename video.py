"""Branded training video: one captioned slide per step (and per extra photo), encoded with FFmpeg. Runs in the worker."""
import io
import os
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

from renderers import BOLD, REGULAR, afterwards, font, logo_image, rules_by_step, step_photos, wrap

SIZE = (1280, 720)


def seconds(text):
    """Reading time at a relaxed pace, between 4 and 14 seconds."""
    return max(4, min(14, round(2 + len(text.split()) / 2.2)))


def slide(snap, label, text, warn=False, logo=None, photo=None):
    color = snap['brand'][3]
    image = Image.new('RGB', SIZE, '#fff8e8' if warn else '#ffffff')
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 1280, 84), fill=color)
    draw.text((60, 42), wrap(snap['brand'][1], font(BOLD, 28), 1160)[0], font=font(BOLD, 28), fill='white', anchor='lm')
    top = 150
    if logo:
        art = logo.copy(); art.thumbnail((420, 170))
        image.paste(art, (60, 120), art); top = 330
    draw.text((60, top), label, font=font(BOLD, 30), fill='#855316' if warn else color)
    room = 1160
    if photo:
        try:
            with Image.open(io.BytesIO(photo)) as art:
                art.thumbnail((520, 520)); image.paste(art.convert('RGB'), (1220 - art.width, 115 + (540 - art.height) // 2)); room = 600
        except Exception: pass  # a damaged photo must not stop the video
    size = 52
    while True:  # shrink long steps until they fit above the footer
        lines = wrap(text, font(REGULAR, size), room)
        if len(lines) * size * 1.35 <= 650 - top - 60 or size <= 20: break
        size -= 2
    for n, line in enumerate(lines):
        draw.text((60, top + 60 + n * size * 1.35), line, font=font(REGULAR, size), fill='#20323a')
    draw.text((60, 688), wrap(f'{snap["title"]} · revision {snap["revision"]}', font(REGULAR, 18), 1160)[0], font=font(REGULAR, 18), fill='#52656d', anchor='lm')
    return image


def slides(snap):
    grouped = rules_by_step(snap)
    yield slide(snap, snap['brand'][2], snap['title'], logo=logo_image(snap)), 5
    for n, step in enumerate(snap['steps']):
        for condition, action, resume in grouped.get(n, []):
            text = f'If {condition}: {action} {afterwards(n, resume)}'
            yield slide(snap, f'Before step {n+1}, check', text, warn=True), seconds(text)
        pictures = step_photos(snap, n)
        label = f'Step {n+1} of {len(snap["steps"])}'
        yield slide(snap, label, step, photo=pictures[0] if pictures else None), seconds(step)
        for picture in pictures[1:]:  # the same words stay up while the picture changes
            yield slide(snap, label, step, photo=picture), 4
    yield slide(snap, 'Done', 'Sign off this procedure in the training portal.'), 4


def render(snap):
    with tempfile.TemporaryDirectory() as folder:
        root, listing = Path(folder), []
        for n, (image, duration) in enumerate(slides(snap)):
            image.save(root / f'{n}.png')
            listing.append(f'file {n}.png\nduration {duration}')
        listing.append(f'file {n}.png')  # the concat demuxer ignores the last duration without a repeat
        (root / 'list.txt').write_text('\n'.join(listing))
        subprocess.run([os.getenv('FFMPEG_BIN', 'ffmpeg'), '-nostdin', '-v', 'error', '-f', 'concat', '-i', 'list.txt', '-vf', 'fps=12,format=yuv420p',
                        '-c:v', 'libx264', '-preset', 'veryfast', '-tune', 'stillimage', '-movflags', '+faststart', '-map_metadata', '-1', 'out.mp4'],
                       cwd=root, check=True, timeout=600, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return (root / 'out.mp4').read_bytes()
