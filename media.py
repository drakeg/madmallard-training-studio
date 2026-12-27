"""Checks on uploaded files. Names and browser-supplied types are never trusted; the content decides."""
import io

from PIL import Image, ImageOps

HEAD = 4096  # bytes needed to recognize a recording
STILL_IMAGES = (b'heic', b'heix', b'hevc', b'mif1', b'msf1', b'avif')


def recording_type(head):
    """The container a recording's first bytes belong to, or None. The worker does the full decode."""
    if head[:4] in (b'RIFF', b'RF64') and head[8:12] == b'WAVE': return 'wav'
    if head[:4] == b'fLaC': return 'flac'
    if head[:4] == b'OggS': return 'ogg'
    if head[:4] == b'\x1aE\xdf\xa3': return 'webm'
    if head[4:8] in (b'ftyp', b'moov', b'mdat', b'wide', b'free', b'skip'):
        return None if head[4:8] == b'ftyp' and head[8:12] in STILL_IMAGES else 'mp4'
    if head[:3] == b'ID3': return 'mp3'
    start = head.lstrip(b'\0')  # some recorders pad the start of an MP3
    if len(start) > 3 and start[0] == 0xFF and start[1] & 0xE0 == 0xE0 and start[1] & 0x18 != 0x08 and start[1] & 0x06 and start[2] >> 4 != 15 and start[2] & 0x0C != 0x0C: return 'mp3'
    return None


PHOTO_EDGE = 1280
MAX_PIXELS = 64_000_000  # a 48-megapixel phone photo fits


def photo(data):
    """Decode a photo and return a fresh, upright JPEG. Re-encoding drops location and other metadata."""
    try:
        with Image.open(io.BytesIO(data), formats=('JPEG', 'PNG', 'WEBP')) as image:
            if image.width * image.height > MAX_PIXELS: raise ValueError('That photo has too many pixels. Use a smaller one.')
            image.draft('RGB', (PHOTO_EDGE, PHOTO_EDGE))
            image = ImageOps.exif_transpose(image)
            image.thumbnail((PHOTO_EDGE, PHOTO_EDGE))
            rgba = image.convert('RGBA')
            flat = Image.new('RGB', rgba.size, 'white')
            flat.paste(rgba, mask=rgba)
    except ValueError as exc:
        if str(exc).startswith('That photo'): raise
        raise ValueError('That photo could not be read. Use a JPEG, PNG or WebP image.') from None
    except Exception:  # Pillow raises many types for damaged files
        raise ValueError('That photo could not be read. Use a JPEG, PNG or WebP image.') from None
    out = io.BytesIO()
    flat.save(out, 'JPEG', quality=80, optimize=True)
    return out.getvalue()
