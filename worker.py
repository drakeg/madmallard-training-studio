"""Durable transcription and video queue (SQLite or Postgres); run separately from the web process.

`python worker.py` keeps polling, sends training reminders and saves backups if an admin turned them on. `python worker.py --once` empties the queue and exits, which suits a
hosted database that should be allowed to go idle.
"""
import sys
import time
import secrets
from contextlib import closing
import database
from app import db, load_media, load_snapshot, run_scheduled_backup, send_reminders
from mailer import MailError
from transcription import transcribe
from video import render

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
    try:
        body = adapter(load_media(i))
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


def run_video(renderer=render):
    now, token = int(time.time()), secrets.token_hex(16)
    with closing(db()) as c, c:
        database.begin_write(c)
        c.execute("UPDATE video_jobs SET status='failed',error='Worker interrupted; retry the video.',token=NULL WHERE status='running' AND lease_until<=?", (now,))
        row = c.execute("SELECT revision FROM video_jobs WHERE status='queued' ORDER BY revision LIMIT 1").fetchone()
        if not row:
            return False
        i = row[0]
        c.execute("UPDATE video_jobs SET status='running',token=?,lease_until=?,error=NULL WHERE revision=?", (token, now+LEASE_SECONDS, i))
        snap = load_snapshot(c, i)
    try:
        if not snap: raise ValueError('The procedure is no longer available.')
        data = renderer(snap)
    except Exception as exc:
        message = str(exc) if isinstance(exc, ValueError) else 'Video rendering failed. Check that FFmpeg is installed where the worker runs.'
        with closing(db()) as c, c:
            c.execute("UPDATE video_jobs SET status='failed',error=?,token=NULL WHERE revision=? AND token=?", (message[:500], i, token))
    else:
        with closing(db()) as c, c:
            if c.execute("UPDATE video_jobs SET status='complete',token=NULL WHERE revision=? AND token=?", (i, token)).rowcount:
                c.execute('INSERT INTO videos VALUES (?,?) ON CONFLICT(revision) DO UPDATE SET data=excluded.data', (i, data))
    return True


def heartbeat():
    with closing(db()) as c, c:
        c.execute('INSERT INTO worker_status VALUES (1,?) ON CONFLICT(id) DO UPDATE SET seen_at=excluded.seen_at', (int(time.time()),))


def remind():
    """Automatic training reminders, when an admin has turned them on."""
    try: sent = send_reminders(auto=True)[0]
    except MailError as exc: print(f'Reminders not sent: {exc}', file=sys.stderr)
    else:
        if sent: print(f'Sent {sent} training reminder(s).')


def back_up():
    """Save an automatic backup, when one is due. An admin sees any problem on the Backup page."""
    done = run_scheduled_backup()
    if done is not None: print('Saved an automatic backup.' if done else 'The automatic backup failed. See the Backup page.', file=sys.stdout if done else sys.stderr)


if __name__ == '__main__':
    beat = reminded = 0
    while True:
        if time.time() - reminded >= 3600:
            remind(); back_up(); reminded = time.time()
        if '--once' not in sys.argv and time.time() - beat >= 60:
            heartbeat(); beat = time.time()
        if not (run_one() or run_video()):
            if '--once' in sys.argv: break
            time.sleep(2)
