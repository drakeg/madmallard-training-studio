"""Two-factor sign-in with time-based codes (RFC 6238), as used by every common authenticator app.

Secrets have to be readable by the server to check a code. Recovery codes are stored only as hashes.
"""
import base64
import hashlib
import hmac
import secrets
import time
import urllib.parse

from reportlab.graphics.barcode import qrencoder

PERIOD, DIGITS = 30, 6
RECOVERY_CODES = 10
LETTERS = 'abcdefghjkmnpqrstuvwxyz23456789'  # nothing that looks like something else


def new_secret(): return base64.b32encode(secrets.token_bytes(20)).decode()


def code_at(secret, step):
    digest = hmac.new(base64.b32decode(secret), step.to_bytes(8, 'big'), hashlib.sha1).digest()
    start = digest[-1] & 15
    return str((int.from_bytes(digest[start:start + 4], 'big') & 0x7fffffff) % 10 ** DIGITS).zfill(DIGITS)


def clean(typed): return ''.join(ch for ch in typed[:100].lower() if ch.isascii() and ch.isalnum())


def match(secret, typed, after=0, now=None):
    """The time step a code belongs to, or None. Allows a clock 30 seconds off, and never a step used before."""
    current = int(time.time() if now is None else now) // PERIOD
    found = None
    for step in (current - 1, current, current + 1):
        if hmac.compare_digest(code_at(secret, step), clean(typed)) and step > after: found = step
    return found


def new_recovery_codes():
    raw = [''.join(secrets.choice(LETTERS) for _ in range(12)) for _ in range(RECOVERY_CODES)]
    return ['-'.join((r[:4], r[4:8], r[8:])) for r in raw]


def recovery_hash(typed): return hashlib.sha256(clean(typed).encode()).hexdigest()


def enable(c, user):
    """Turn it on for someone whose code was just checked. Returns recovery codes to show once."""
    c.execute('UPDATE two_factor SET confirmed=1 WHERE user_id=?', (user,))
    return replace_recovery_codes(c, user)


def replace_recovery_codes(c, user):
    codes = new_recovery_codes()
    c.execute('DELETE FROM recovery_codes WHERE user_id=?', (user,))
    for code in codes: c.execute('INSERT INTO recovery_codes VALUES (?,?)', (user, recovery_hash(code)))
    return codes


def disable(c, user):
    """Returns whether it was on."""
    c.execute('DELETE FROM recovery_codes WHERE user_id=?', (user,))
    return bool(c.execute('DELETE FROM two_factor WHERE user_id=? RETURNING confirmed', (user,)).fetchone())


def is_on(c, user): return bool(c.execute('SELECT 1 FROM two_factor WHERE user_id=? AND confirmed=1', (user,)).fetchone())


def use_code(c, user, typed, recovery=True):
    """Check and spend a code from the app, or a recovery code. The caller holds the write lock, so a code can't be used twice."""
    row = c.execute('SELECT secret,last_step FROM two_factor WHERE user_id=?', (user,)).fetchone()
    if not row: return False
    step = match(row[0], typed, row[1])
    if step:
        c.execute('UPDATE two_factor SET last_step=? WHERE user_id=?', (step, user))
        return True
    return recovery and bool(c.execute('DELETE FROM recovery_codes WHERE user_id=? AND code=? RETURNING user_id', (user, recovery_hash(typed))).fetchone())


def setup_uri(secret, issuer, account):
    issuer = issuer.replace(':', ' ')  # a colon separates issuer and account
    return f'otpauth://totp/{urllib.parse.quote(f"{issuer}:{account}", safe="")}?' + urllib.parse.urlencode({'secret': secret, 'issuer': issuer}, quote_via=urllib.parse.quote)


def qr_svg(text):
    """An inline SVG, so the secret never appears in a URL or leaves the server for an image service."""
    code = qrencoder.QRCode(None, qrencoder.QRErrorCorrectLevel.M)
    code.addData(text)
    code.make()
    size = code.getModuleCount()
    path = ''.join(f'M{x + 4} {y + 4}h1v1h-1z' for y in range(size) for x in range(size) if code.isDark(y, x))
    return (f'<svg class="qr" viewBox="0 0 {size + 8} {size + 8}" role="img" aria-label="QR code for your authenticator app" shape-rendering="crispEdges">'
            f'<path fill="#fff" d="M0 0h{size + 8}v{size + 8}H0z"/><path fill="#000" d="{path}"/></svg>')
