"""Durable SQLite transcription queue; run separately from the web process."""
import time
import secrets
from contextlib import closing
from app import db, demo_mode
from transcription import transcribe

LEASE_SECONDS = 1200


def run_one(adapter=transcribe):
    if demo_mode():
        raise RuntimeError('Worker unavailable in hosted demo')
    now = int(time.time())
    token = secrets.token_hex(16)
    with closing(db()) as c, c:
        c.execute('BEGIN IMMEDIATE')
        c.execute("UPDATE transcription_jobs SET status='failed',error='Worker interrupted; retry the job.', token=NULL WHERE status='running' AND lease_until<=?", (now,))
        row = c.execute("SELECT recording FROM transcription_jobs WHERE status='queued' ORDER BY recording LIMIT 1").fetchone()
        if not row:
            return False
        i = row[0]
        c.execute("UPDATE transcription_jobs SET status='running',token=?,lease_until=?,error=NULL WHERE recording=?", (token, now+LEASE_SECONDS,i))
        media = c.execute('SELECT media FROM recordings WHERE id=?',(i,)).fetchone()[0]
    try:
        body = adapter(media)
        if not body.strip():
            raise ValueError('No speech transcript was produced.')
    except Exception as exc:
        message = str(exc) if isinstance(exc, ValueError) else 'Transcription failed. Check local tools, model and media format.'
        with closing(db()) as c, c:
            c.execute("UPDATE transcription_jobs SET status='failed',error=?,token=NULL WHERE recording=? AND token=?", (message[:500],i,token))
    else:
        with closing(db()) as c, c:
            changed = c.execute("UPDATE transcription_jobs SET status='complete',token=NULL WHERE recording=? AND token=?", (i,token)).rowcount
            if changed:
                c.execute('INSERT OR IGNORE INTO transcripts VALUES (?,?)',(i,body))
    return True


if __name__ == '__main__':
    while True:
        if not run_one():
            time.sleep(2)
