"""Database access: Postgres when DATABASE_URL or POSTGRES_URL is set (Vercel/Neon), SQLite otherwise.

App SQL uses `?` placeholders and portable syntax (ON CONFLICT, RETURNING) that both engines accept.
"""
import os
import sqlite3

try:
    import psycopg
except ImportError:  # SQLite-only installs
    psycopg = None

Error = (sqlite3.Error,) + ((psycopg.Error,) if psycopg else ())
IntegrityError = (sqlite3.IntegrityError,) + ((psycopg.IntegrityError,) if psycopg else ())

SCHEMA = [
    'CREATE TABLE IF NOT EXISTS revisions (id {pk}, title TEXT NOT NULL, steps TEXT NOT NULL, approved INTEGER NOT NULL DEFAULT 0)',
    'CREATE TABLE IF NOT EXISTS owner (id INTEGER PRIMARY KEY CHECK(id=1), username TEXT NOT NULL, password_hash TEXT NOT NULL)',
    'CREATE TABLE IF NOT EXISTS recordings (id {pk}, name TEXT NOT NULL, media {blob} NOT NULL, created_at TEXT NOT NULL DEFAULT {now})',
    'CREATE TABLE IF NOT EXISTS brands (id {pk}, organization TEXT NOT NULL, portal TEXT NOT NULL, primary_color TEXT NOT NULL)',
    "INSERT INTO brands(organization,portal,primary_color) SELECT 'Your organization','Training Studio','#173d35' WHERE NOT EXISTS (SELECT 1 FROM brands)",
    'CREATE TABLE IF NOT EXISTS approval_brands (revision INTEGER PRIMARY KEY, brand INTEGER NOT NULL)',
    'CREATE TABLE IF NOT EXISTS transcripts (recording INTEGER PRIMARY KEY, body TEXT NOT NULL)',
    'CREATE TABLE IF NOT EXISTS transcription_jobs (recording INTEGER PRIMARY KEY, status TEXT NOT NULL, error TEXT, token TEXT, lease_until {bigint})',
    'CREATE TABLE IF NOT EXISTS revision_sources (revision INTEGER PRIMARY KEY, recording INTEGER NOT NULL, cues TEXT NOT NULL)',
    'CREATE TABLE IF NOT EXISTS revision_history (revision INTEGER PRIMARY KEY, procedure_id INTEGER NOT NULL, parent INTEGER)',
    'INSERT INTO revision_history(revision,procedure_id) SELECT id,id FROM revisions WHERE true ON CONFLICT DO NOTHING',
    'CREATE INDEX IF NOT EXISTS revision_history_procedure ON revision_history(procedure_id,revision)',
    'CREATE TABLE IF NOT EXISTS ai_settings (id INTEGER PRIMARY KEY CHECK(id=1), model TEXT NOT NULL)',
    'CREATE TABLE IF NOT EXISTS revision_exceptions (revision INTEGER PRIMARY KEY, rules TEXT NOT NULL)',
    'CREATE TABLE IF NOT EXISTS ai_config (id INTEGER PRIMARY KEY CHECK(id=1), provider TEXT NOT NULL, model TEXT NOT NULL, endpoint TEXT)',
    'CREATE TABLE IF NOT EXISTS ai_keys (provider TEXT PRIMARY KEY, api_key TEXT NOT NULL)',
    "INSERT INTO ai_config(id,provider,model) SELECT 1,'ollama',model FROM ai_settings WHERE model<>'' ON CONFLICT DO NOTHING",
    'CREATE TABLE IF NOT EXISTS brand_assets (brand INTEGER NOT NULL, kind TEXT NOT NULL, mime TEXT NOT NULL, data {blob} NOT NULL, PRIMARY KEY(brand,kind))',
    'CREATE TABLE IF NOT EXISTS login_attempts (key TEXT PRIMARY KEY, failures INTEGER NOT NULL, locked_until {bigint} NOT NULL)',
    'CREATE TABLE IF NOT EXISTS owner_sessions (id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL)',
    # People. `owner` and `owner_sessions` are kept only as the source for this one-time migration.
    "CREATE TABLE IF NOT EXISTS users (id {pk}, username TEXT NOT NULL UNIQUE, name TEXT NOT NULL, password_hash TEXT NOT NULL, role TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, version INTEGER NOT NULL DEFAULT 1, must_change INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT {now})",
    "INSERT INTO users(username,name,password_hash,role,version) SELECT lower(username),username,password_hash,'admin',COALESCE((SELECT version FROM owner_sessions WHERE id=1),1) FROM owner WHERE NOT EXISTS (SELECT 1 FROM users)",
    'CREATE TABLE IF NOT EXISTS completions (user_id INTEGER NOT NULL, revision INTEGER NOT NULL, completed_at TEXT NOT NULL DEFAULT {now}, PRIMARY KEY(user_id,revision))',
    'CREATE TABLE IF NOT EXISTS archived_procedures (procedure_id INTEGER PRIMARY KEY)',
    'CREATE TABLE IF NOT EXISTS approvals (revision INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, approved_at TEXT NOT NULL DEFAULT {now})',
    'CREATE TABLE IF NOT EXISTS videos (revision INTEGER PRIMARY KEY, data {blob} NOT NULL)',
    'CREATE TABLE IF NOT EXISTS video_jobs (revision INTEGER PRIMARY KEY, status TEXT NOT NULL, error TEXT, token TEXT, lease_until {bigint})',
    'CREATE TABLE IF NOT EXISTS worker_status (id INTEGER PRIMARY KEY CHECK(id=1), seen_at {bigint} NOT NULL)',
    # Jobs. A procedure without a job applies to everyone, so existing workspaces keep working unchanged.
    'CREATE TABLE IF NOT EXISTS jobs (id {pk}, name TEXT NOT NULL UNIQUE)',
    'CREATE TABLE IF NOT EXISTS user_jobs (user_id INTEGER NOT NULL, job_id INTEGER NOT NULL, PRIMARY KEY(user_id,job_id))',
    'CREATE TABLE IF NOT EXISTS procedure_jobs (procedure_id INTEGER NOT NULL, job_id INTEGER NOT NULL, PRIMARY KEY(procedure_id,job_id))',
    # Recordings held in object storage; their `media` column is empty.
    'CREATE TABLE IF NOT EXISTS recording_objects (recording INTEGER PRIMARY KEY, bucket TEXT NOT NULL, key TEXT NOT NULL, size {bigint} NOT NULL)',
    'CREATE TABLE IF NOT EXISTS pending_uploads (key TEXT PRIMARY KEY, name TEXT NOT NULL, size {bigint} NOT NULL, user_id INTEGER NOT NULL, created_at {bigint} NOT NULL)',
    # Step photos. Revisions share a photo until it is replaced, so older revisions keep theirs.
    'CREATE TABLE IF NOT EXISTS photos (id {pk}, data {blob} NOT NULL)',
    'CREATE TABLE IF NOT EXISTS revision_photos (revision INTEGER PRIMARY KEY, photos TEXT NOT NULL)',
    # Due dates: days allowed per procedure, and when people and procedures joined a job (job 0: became active again).
    'CREATE TABLE IF NOT EXISTS training_due (procedure_id INTEGER PRIMARY KEY, days INTEGER NOT NULL, since TEXT NOT NULL)',
    'CREATE TABLE IF NOT EXISTS job_dates (kind TEXT NOT NULL, item INTEGER NOT NULL, job_id INTEGER NOT NULL, since TEXT NOT NULL, PRIMARY KEY(kind,item,job_id))',
    'CREATE TABLE IF NOT EXISTS reminder_log (user_id INTEGER PRIMARY KEY, sent_at {bigint} NOT NULL)',
    'CREATE TABLE IF NOT EXISTS mail_config (id INTEGER PRIMARY KEY CHECK(id=1), host TEXT NOT NULL, port INTEGER NOT NULL, username TEXT NOT NULL, password TEXT NOT NULL, sender TEXT NOT NULL, site_url TEXT NOT NULL, auto INTEGER NOT NULL DEFAULT 0)',
    'CREATE TABLE IF NOT EXISTS password_links (token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, expires_at {bigint} NOT NULL)',
    # Two-factor sign-in. `last_step` stops a code from being used twice.
    'CREATE TABLE IF NOT EXISTS two_factor (user_id INTEGER PRIMARY KEY, secret TEXT NOT NULL, confirmed INTEGER NOT NULL DEFAULT 0, last_step {bigint} NOT NULL DEFAULT 0)',
    'CREATE TABLE IF NOT EXISTS recovery_codes (user_id INTEGER NOT NULL, code TEXT NOT NULL, PRIMARY KEY(user_id,code))',
    # Automatic backups. `site` is part of their file names, so sites sharing a bucket only clean up their own.
    "CREATE TABLE IF NOT EXISTS backup_schedule (id INTEGER PRIMARY KEY CHECK(id=1), every TEXT NOT NULL, media INTEGER NOT NULL, keep INTEGER NOT NULL, site TEXT NOT NULL, since {bigint} NOT NULL, attempt_at {bigint} NOT NULL DEFAULT 0, saved_at {bigint} NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '')",
    # When admins were last emailed about failing backups, and the last automatic run of other daily work.
    'CREATE TABLE IF NOT EXISTS backup_alerts (id INTEGER PRIMARY KEY CHECK(id=1), sent_at {bigint} NOT NULL)',
    "CREATE TABLE IF NOT EXISTS task_runs (name TEXT PRIMARY KEY, ran_at {bigint} NOT NULL, error TEXT NOT NULL DEFAULT '')",
    # Site rules for signing in. Not part of backups, so restoring an older one can't loosen them.
    'CREATE TABLE IF NOT EXISTS sign_in_rules (id INTEGER PRIMARY KEY CHECK(id=1), admin_two_factor INTEGER NOT NULL)',
    'CREATE TABLE IF NOT EXISTS app_secret (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL)',
]
SQLITE_TYPES = {'pk': 'INTEGER PRIMARY KEY', 'blob': 'BLOB', 'now': 'CURRENT_TIMESTAMP', 'bigint': 'INTEGER'}
POSTGRES_TYPES = {'pk': 'SERIAL PRIMARY KEY', 'blob': 'BYTEA', 'bigint': 'BIGINT',
                  'now': "(to_char(now() AT TIME ZONE 'UTC','YYYY-MM-DD HH24:MI:SS'))"}
WRITE_LOCK = 7310  # pg advisory lock id; serializes writers like SQLite's BEGIN IMMEDIATE


def database_url():
    return os.getenv('DATABASE_URL') or os.getenv('POSTGRES_URL')


class PostgresConnection:
    """Small sqlite3-style wrapper: execute() with `?` params, `with c:` commits or rolls back."""
    is_postgres = True

    def __init__(self, url):
        if psycopg is None:
            raise RuntimeError('DATABASE_URL/POSTGRES_URL is set but psycopg is not installed')
        self.raw = psycopg.connect(url)

    def execute(self, sql, params=()):
        return self.raw.execute(sql.replace('?', '%s'), params)

    def commit(self): self.raw.commit()
    def rollback(self): self.raw.rollback()
    def close(self): self.raw.close()
    def __enter__(self): return self

    def __exit__(self, exc_type, *_):
        self.rollback() if exc_type else self.commit()


_pg_ready = set()


def connect(sqlite_path):
    url = database_url()
    if url:
        c = PostgresConnection(url)
        if url not in _pg_ready:
            with c:
                c.execute('SELECT pg_advisory_xact_lock(?)', (WRITE_LOCK,))
                for sql in SCHEMA:
                    c.execute(sql.format(**POSTGRES_TYPES))
            _pg_ready.add(url)
        return c
    c = sqlite3.connect(sqlite_path)
    for sql in SCHEMA:
        c.execute(sql.format(**SQLITE_TYPES))
    c.commit()
    return c


def begin_write(c):
    """Start a write transaction that blocks other writers until commit."""
    if getattr(c, 'is_postgres', False):
        c.execute('SELECT pg_advisory_xact_lock(?)', (WRITE_LOCK,))
    else:
        c.execute('BEGIN IMMEDIATE')
