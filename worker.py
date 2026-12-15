"""Durable transcription queue (SQLite or Postgres); run separately from the web process."""
import time
import secrets
from contextlib import closing
import database
from app import db
from transcription import transcribe

LEASE_SECONDS = 1200


def run_one(adapter=transcribe):
    now = int(time.time())
    token = secrets.token_hex(16)
    with closing(db()) as c, c:
        database.begin_write(c)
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
                c.execute('INSERT INTO transcripts VALUES (?,?) ON CONFLICT DO NOTHING',(i,body))
    return True


if __name__ == '__main__':
    while True:
        if not run_one():
            time.sleep(2)
