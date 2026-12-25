"""Branded outputs for one approved procedure revision.

Every renderer takes the same snapshot dict (see app.load_snapshot), so checklist, diagram, PDF, video
and offline package always agree on steps, exceptions and brand:
  revision, title, steps, exceptions [[step index, condition, action]], sources [cue or None] or None,
  recording, brand (id, organization, portal, color), logo (bytes or None), approved_at (str or None)
"""
import hashlib
import io
import json
import zipfile
from functools import lru_cache
from html import escape
from pathlib import Path

from PIL import Image, ImageFont
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Image as PdfImage
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from reportlab.platypus.flowables import Flowable

FONTS = Path(__file__).parent / 'fonts'
REGULAR, BOLD = str(FONTS / 'DejaVuSans.ttf'), str(FONTS / 'DejaVuSans-Bold.ttf')


def clean(text):
    """Drop control characters that XML and PDF cannot carry."""
    return ''.join(ch if ch.isprintable() else ' ' for ch in text)


def cue_label(cue):
    return cue[0] if cue[0] == cue[1] else f'{cue[0]} - {cue[1]}'


def rules_by_step(snap):
    grouped = {}
    for step, condition, action in snap['exceptions']:
        grouped.setdefault(step, []).append((condition, action))
    return grouped


# --- text -------------------------------------------------------------------------------------------

def checklist_text(snap):
    brand = snap['brand']
    body = f'{brand[1]} | {brand[2]} — brand revision {brand[0]}\n{snap["title"]} — revision {snap["revision"]}\n' + '\n'.join('[ ] ' + s for s in snap['steps'])
    if snap['exceptions']:
        body += '\n\nExceptions (stop the normal procedure and follow the specified action):'
        for step, condition, action in snap['exceptions']:
            body += f'\nStep {step+1}: If {condition}, then {action}'
    if snap['sources']:
        body += f'\n\nSource recording {snap["recording"]}\n' + '\n'.join(f'Step {n}: {cue_label(cue)}' for n, cue in enumerate(snap['sources'], 1) if cue)
    return body


def mermaid(snap):
    # Mermaid entity escapes prevent labels from introducing syntax.
    def safe(s):
        return ''.join(ch if ch.isalnum() or ch in ' .,:/-' else f'#{ord(ch)};' for ch in s)
    brand, steps, grouped = snap['brand'], snap['steps'], rules_by_step(snap)

    def entry(n): return f'D{n}_0' if n in grouped else f'S{n}'
    lines = [f'%% Revision {snap["revision"]}; brand revision {brand[0]}', 'flowchart TD', f'  Brand["{safe(brand[1])} — {safe(brand[2])}"]',
             f'  Brand --> {entry(0)}', f'  classDef branded fill:{brand[3]},color:#ffffff,stroke:{brand[3]};', '  class Brand branded;']
    for n, step in enumerate(steps):
        lines.append(f'  S{n}["{safe(step)}"]')
        rules = grouped.get(n, [])
        for j, (condition, action) in enumerate(rules):  # exceptions are checked BEFORE the step
            following = f'D{n}_{j+1}' if j + 1 < len(rules) else f'S{n}'
            lines += [f'  D{n}_{j}{{"{safe(condition)}?"}}', f'  D{n}_{j} -->|Yes| E{n}_{j}["{safe(action)}"]', f'  E{n}_{j} --> STOP', f'  D{n}_{j} -->|No| {following}']
        if n + 1 < len(steps):
            lines.append(f'  S{n} --> {entry(n+1)}')
    if grouped:
        lines.append('  STOP([Stop normal procedure])')
    return '\n'.join(lines)


# --- SVG --------------------------------------------------------------------------------------------

@lru_cache(maxsize=32)
def font(path, size):
    return ImageFont.truetype(path, size)


def wrap(text, face, width):
    lines, line = [], ''
    for word in clean(text).split():
        while face.getlength(word) > width:  # split words longer than a whole line
            cut = len(word)
            while cut > 1 and face.getlength(word[:cut]) > width: cut -= 1
            if line: lines.append(line); line = ''
            lines.append(word[:cut]); word = word[cut:]
        trial = f'{line} {word}'.strip()
        if face.getlength(trial) > width:
            lines.append(line); line = word
        else:
            line = trial
    return lines + [line] if line else lines or ['']


def svg(snap):
    brand, color = snap['brand'], snap['brand'][3]
    grouped = rules_by_step(snap)
    LEFT, WIDE, RIGHT, SIDE, GAP, LH = 30, 400, 520, 290, 34, 20
    width = RIGHT + SIDE + 30 if grouped else LEFT * 2 + WIDE
    face, middle, out = font(REGULAR, 14), LEFT + WIDE // 2, []

    def text(lines, x, y, fill='#20323a', weight='normal', anchor='start', size=14):
        for n, line in enumerate(lines):
            out.append(f'<text x="{x}" y="{y + n*LH}" fill="{fill}" font-size="{size}" font-weight="{weight}" text-anchor="{anchor}">{escape(line)}</text>')

    def arrow(x1, y1, x2, y2):
        out.append(f'<path d="M{x1} {y1}L{x2} {y2}" stroke="#52656d" stroke-width="1.5" marker-end="url(#arrow)"/>')

    heading = wrap(snap['title'], font(BOLD, 18), width - 60)
    y = 24 + 16
    text([f'{brand[1]} — {brand[2]}'], LEFT, y, fill=color, weight='bold')
    y += 28
    for line in heading:
        text([line], LEFT, y, weight='bold', size=18); y += 24
    text([f'Revision {snap["revision"]}'], LEFT, y - 2, fill='#52656d', size=12)
    y += 20
    out.append(f'<rect x="{middle-55}" y="{y}" width="110" height="32" rx="16" fill="{color}"/>')
    text(['Start'], middle, y + 21, fill='#fff', weight='bold', anchor='middle')
    y += 32
    for n, step in enumerate(snap['steps']):
        for condition, action in grouped.get(n, []):
            ask, act = wrap(f'{condition}?' if not condition.endswith('?') else condition, face, WIDE - 70), wrap(action, face, SIDE - 28)
            height = max(len(ask) * LH + 28, len(act) * LH + 48)
            arrow(middle, y, middle, y + GAP - 2); y += GAP
            mid = y + height / 2
            out.append(f'<path d="M{LEFT} {mid}L{LEFT+24} {y}H{LEFT+WIDE-24}L{LEFT+WIDE} {mid}L{LEFT+WIDE-24} {y+height}H{LEFT+24}Z" fill="#fff8e8" stroke="#855316"/>')
            text(ask, middle, mid - len(ask) * LH / 2 + 15, anchor='middle')
            arrow(LEFT + WIDE, mid, RIGHT - 2, mid)
            text(['Yes'], LEFT + WIDE + 30, mid - 7, fill='#855316', size=12)
            out.append(f'<rect x="{RIGHT}" y="{y}" width="{SIDE}" height="{height}" fill="#fff" stroke="#855316" stroke-dasharray="5 3"/>')
            text(act, RIGHT + 14, y + 25)
            text(['Stop the normal procedure'], RIGHT + 14, y + height - 12, fill='#855316', weight='bold', size=12)
            y += height
            text(['No'], middle + 10, y + 21, fill='#52656d', size=12)
        lines = wrap(step, face, WIDE - 74)
        height = len(lines) * LH + 24
        arrow(middle, y, middle, y + GAP - 2); y += GAP
        out.append(f'<rect x="{LEFT}" y="{y}" width="{WIDE}" height="{height}" fill="#fff" stroke="{color}" stroke-width="1.5"/>')
        text([str(n + 1)], LEFT + 24, y + 27, fill=color, weight='bold', anchor='middle')
        text(lines, LEFT + 52, y + 27)
        y += height
    arrow(middle, y, middle, y + GAP - 2); y += GAP
    out.append(f'<rect x="{middle-55}" y="{y}" width="110" height="32" rx="16" fill="{color}"/>')
    text(['Done'], middle, y + 21, fill='#fff', weight='bold', anchor='middle')
    total = y + 32 + 24
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {total}" width="{width}" height="{total}" role="img" aria-label="{escape("Flow diagram: " + clean(snap["title"]), quote=True)}" font-family="\'DejaVu Sans\',Verdana,sans-serif">'
            '<defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0L10 5L0 10z" fill="#52656d"/></marker></defs>'
            f'<rect width="{width}" height="{total}" fill="#fff"/>' + ''.join(out) + '</svg>')


# --- PDF --------------------------------------------------------------------------------------------

def logo_image(snap):
    """Decoded logo as RGBA, or None when missing or unreadable (outputs then use the name only)."""
    if not snap['logo']:
        return None
    try:
        with Image.open(io.BytesIO(snap['logo'])) as image:
            image.load()
            image = image.convert('RGBA')
            image.thumbnail((900, 400))
            return image
    except Exception:  # Pillow raises many types for damaged files; a bad logo must not block exports
        return None


class CheckBox(Flowable):
    width = height = 12

    def __init__(self, color):
        super().__init__()
        self.color = color

    def wrap(self, *_): return 12, 14

    def draw(self):
        self.canv.setStrokeColor(self.color); self.canv.setLineWidth(1.2); self.canv.rect(0, 0, 11, 11)


def pdf(snap):
    if 'Studio' not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont('Studio', REGULAR)); pdfmetrics.registerFont(TTFont('Studio-Bold', BOLD))
    brand, accent, muted = snap['brand'], HexColor(snap['brand'][3]), HexColor('#52656d')
    body = ParagraphStyle('body', fontName='Studio', fontSize=11, leading=16, wordWrap='LTR', splitLongWords=1)
    small = ParagraphStyle('small', parent=body, fontSize=8.5, leading=12, textColor=muted)
    warn = ParagraphStyle('warn', parent=body, fontSize=10, leading=14, textColor=HexColor('#704a16'))
    title = ParagraphStyle('title', parent=body, fontName='Studio-Bold', fontSize=19, leading=25)
    org = ParagraphStyle('org', parent=body, fontName='Studio-Bold', textColor=accent)

    def p(text, style): return Paragraph(escape(clean(text)), style)
    logo = logo_image(snap)
    story = []
    if logo:
        buffer = io.BytesIO(); logo.save(buffer, 'PNG'); buffer.seek(0)
        scale = min(180 / logo.width, 54 / logo.height)
        story += [PdfImage(buffer, logo.width * scale, logo.height * scale, hAlign='LEFT'), Spacer(1, 8)]
    approved = f' · Approved {snap["approved_at"][:10]}' if snap['approved_at'] else ''
    story += [p(f'{brand[1]} — {brand[2]}', org), Spacer(1, 4), p(snap['title'], title), Spacer(1, 4),
              p(f'Revision {snap["revision"]}{approved}', small), Spacer(1, 14)]
    grouped, sources = rules_by_step(snap), snap['sources'] or []
    for n, step in enumerate(snap['steps']):
        block = []
        for condition, action in grouped.get(n, []):
            box = Table([[[Paragraph(f'<font name="Studio-Bold">Before step {n+1}:</font> if {escape(clean(condition))}', warn),
                           Paragraph(f'{escape(clean(action))} <font name="Studio-Bold">Then stop here.</font>', warn)]]], colWidths=[6.5 * inch])
            box.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), HexColor('#fff8e8')), ('BOX', (0, 0), (-1, -1), .7, HexColor('#e9d4aa')), ('LEFTPADDING', (0, 0), (-1, -1), 10)]))
            block += [box, Spacer(1, 6)]
        cell = [p(step, body)]
        if n < len(sources) and sources[n]:
            cell.append(p(f'Source: recording {snap["recording"]}, {cue_label(sources[n])}', small))
        row = Table([[CheckBox(accent), Paragraph(f'<font name="Studio-Bold">{n+1}</font>', body), cell]], colWidths=[24, 28, 6.5 * inch - 52])
        row.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LINEBELOW', (0, 0), (-1, -1), .5, HexColor('#cbd7db')), ('BOTTOMPADDING', (0, 0), (-1, -1), 8)]))
        story.append(KeepTogether(block + [row, Spacer(1, 4)]))
    sign = Table([['Completed by', '', 'Date', '']], colWidths=[1.1 * inch, 3 * inch, .6 * inch, 1.8 * inch], rowHeights=[34])
    sign.setStyle(TableStyle([('FONT', (0, 0), (-1, -1), 'Studio', 9), ('TEXTCOLOR', (0, 0), (-1, -1), muted), ('VALIGN', (0, 0), (-1, -1), 'BOTTOM'),
                              ('LINEBELOW', (1, 0), (1, 0), .7, muted), ('LINEBELOW', (3, 0), (3, 0), .7, muted)]))
    story += [Spacer(1, 12), sign]

    def footer(canvas, doc):
        canvas.setStrokeColor(accent); canvas.setLineWidth(3); canvas.line(inch, letter[1] - .6 * inch, letter[0] - inch, letter[1] - .6 * inch)
        canvas.setFont('Studio', 8); canvas.setFillColor(muted)
        canvas.drawString(inch, .55 * inch, f'Revision {snap["revision"]} · Brand revision {brand[0]}')
        canvas.drawRightString(letter[0] - inch, .55 * inch, f'Page {doc.page}')
    out = io.BytesIO()
    SimpleDocTemplate(out, pagesize=letter, leftMargin=inch, rightMargin=inch, topMargin=.85 * inch, bottomMargin=.85 * inch,
                      title=clean(snap['title']), author=clean(brand[1]), creator=clean(brand[2]), invariant=1).build(story, onFirstPage=footer, onLaterPages=footer)
    return out.getvalue()


# --- offline package --------------------------------------------------------------------------------

NOTICES = 'This package contains your own training content.\n\nThe PDF and video use the DejaVu Sans typeface. Its license follows.\n\n'


def package(snap, video=None):
    """A ZIP that opens without internet access. The same revision always produces the same files."""
    brand, grouped, logo = snap['brand'], rules_by_step(snap), logo_image(snap)
    e = lambda s: escape(clean(s), quote=True)
    files = {'checklist.txt': checklist_text(snap).encode(), 'checklist.pdf': pdf(snap), 'diagram.svg': svg(snap).encode(),
             'NOTICES.txt': (NOTICES + (FONTS / 'LICENSE.txt').read_text(encoding='utf-8')).encode()}
    if logo:
        buffer = io.BytesIO(); logo.save(buffer, 'PNG'); files['logo.png'] = buffer.getvalue()
    if video:
        files['video.mp4'] = video
    steps = ''
    for n, step in enumerate(snap['steps']):
        steps += ''.join(f'<li class="stop"><strong>Before step {n+1}:</strong> if {e(c)}<br>{e(a)} <strong>Then stop here.</strong></li>' for c, a in grouped.get(n, []))
        steps += f'<li><label><input type="checkbox"> <b>{n+1}</b> <span>{e(step)}</span></label></li>'
    files['index.html'] = f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(snap["title"])} | {e(brand[2])}</title>
<style>body{{font:17px/1.55 system-ui,sans-serif;color:#20323a;max-width:820px;margin:0 auto;padding:24px;border-top:6px solid {brand[3]}}}h1{{line-height:1.2}}a{{color:{brand[3]}}}ul{{list-style:none;padding:0}}li{{border-bottom:1px solid #cbd7db;padding:12px 0}}label{{display:flex;gap:12px;align-items:baseline}}.stop{{background:#fff8e8;color:#704a16;padding:12px;border:1px solid #e9d4aa}}img,video{{max-width:100%}}.logo{{max-height:72px}}small{{color:#52656d}}</style></head><body>
{'<img class="logo" src="logo.png" alt="">' if logo else ''}<p>{e(brand[1])} — {e(brand[2])}</p><h1>{e(snap["title"])}</h1><small>Revision {snap["revision"]}</small>
<ul>{steps}</ul>{'<h2>Video</h2><video controls src="video.mp4"></video>' if video else ''}<h2>Flow diagram</h2><img src="diagram.svg" alt="Flow diagram of the steps above">
<p><a href="checklist.pdf">Printable checklist (PDF)</a> · <a href="checklist.txt">Plain text</a></p></body></html>'''.encode()
    manifest = {'title': snap['title'], 'revision': snap['revision'], 'brand_revision': brand[0], 'organization': brand[1], 'approved_at': snap['approved_at'],
                'files': {name: hashlib.sha256(data).hexdigest() for name, data in sorted(files.items())}}
    files['manifest.json'] = json.dumps(manifest, indent=2, ensure_ascii=False).encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        for name, data in sorted(files.items()):
            info = zipfile.ZipInfo(name, (2020, 1, 1, 0, 0, 0)); info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    return out.getvalue()
