"""Whole-workspace backup and restore as one ZIP, portable between SQLite and Postgres.

Recordings in object storage are copied into a backup that includes media, so it can be restored anywhere.
Without media, the backup keeps their location, which works again on a site using the same bucket.

AI provider keys, email settings, password links, two-factor secrets and rules, the backup schedule, the session secret and
login-attempt counters are deliberately left out.
"""
import json
import re
import secrets
import tempfile
import time
import zipfile

import database
import storage

FORMAT = 1
TABLES = ['revisions', 'recordings', 'brands', 'approval_brands', 'transcripts', 'transcription_jobs', 'revision_sources', 'revision_history',
          'revision_exceptions', 'ai_config', 'brand_assets', 'users', 'completions', 'archived_procedures', 'approvals', 'videos', 'video_jobs',
          'jobs', 'user_jobs', 'procedure_jobs', 'recording_objects', 'photos', 'revision_photos', 'training_due', 'job_dates']
SERIAL = ('revisions', 'recordings', 'brands', 'users', 'jobs', 'photos')
LARGE = {'recordings': 'id', 'videos': 'revision', 'photos': 'id'}  # read one row at a time to limit memory
MAX_UNPACKED = 700 * 1024 * 1024
PREFIX = 'backups/'
STORED = re.compile(r'(\d{8}T\d{6}Z)-(full|light|uploaded|auto-full|auto-light)-([0-9a-f]{8})\.zip')


def new_name(kind, tag=None): return f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{kind}-{tag or secrets.token_hex(4)}.zip"


def stored():
    """[(name, kind, 'YYYY-MM-DD HH:MM', size)], newest first. Read from the bucket itself, so it survives losing the database."""
    found = []
    for key, size in storage.files(PREFIX):
        match = STORED.fullmatch(key.removeprefix(PREFIX))
        if match: found.append((match[0], match[2], time.strftime('%Y-%m-%d %H:%M', time.strptime(match[1], '%Y%m%dT%H%M%SZ')), size))
    return sorted(found, reverse=True)


def clean_up(site, keep):
    """Delete all but the newest `keep` automatic backups made by this site. Other backups are never touched."""
    mine = [name for name, kind, _, _ in stored() if kind.startswith('auto-') and STORED.fullmatch(name)[3] == site]
    for name in mine[keep:]: storage.delete(PREFIX + name)


def columns(c, table):
    return [d[0] for d in c.execute(f'SELECT * FROM {table} LIMIT 0').description]


def create(c, include_media=True):
    """Return an open temporary file holding the ZIP."""
    out = tempfile.TemporaryFile()
    data, count = {}, 0
    objects = {i: (key, size) for i, key, size in c.execute('SELECT recording,key,size FROM recording_objects').fetchall()} if include_media else {}
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        for table in TABLES:
            names = columns(c, table)
            if table in LARGE:
                key = LARGE[table]
                ids = [i for (i,) in c.execute(f'SELECT {key} FROM {table} ORDER BY {key}').fetchall()]
                source = (c.execute(f'SELECT * FROM {table} WHERE {key}=?', (i,)).fetchone() for i in ids)
                if table == 'videos' and not include_media: source = ()
            elif table == 'recording_objects' and include_media: source = ()  # their files are already inside this backup
            else:
                source = c.execute(f'SELECT * FROM {table}').fetchall()
            rows = []
            for row in source:
                row = list(row)
                found = objects.get(row[names.index('id')]) if table == 'recordings' and include_media else None
                if table == 'recordings' and include_media and not found and not len(row[names.index('media')]):  # moved to the bucket since we started
                    found = c.execute('SELECT key,size FROM recording_objects WHERE recording=?', (row[names.index('id')],)).fetchone()
                if found:
                    try: row[names.index('media')] = storage.get(*found)
                    except storage.StorageError as exc: raise storage.StorageError(f'Recording "{row[names.index("name")]}": {exc}') from None
                for n, value in enumerate(row):
                    if isinstance(value, (bytes, memoryview)):
                        value = bytes(value) if include_media or table not in LARGE else b''
                        count += 1
                        name = f'blobs/{count}.bin'
                        z.writestr(name, value)
                        row[n] = {'blob': name}
                rows.append(row)
            data[table] = {'columns': names, 'rows': rows}
        z.writestr('backup.json', json.dumps({'app': 'training-studio', 'format': FORMAT, 'created': int(time.time()), 'tables': data}))
    out.seek(0)
    return out


def restore(c, stream):
    """Replace the whole workspace. The caller owns the transaction, so any error leaves data untouched."""
    # Two-factor sign-in stays on for people who are both here now and in the backup, matched by email.
    protected = c.execute('SELECT u.username,t.secret,t.last_step,t.user_id FROM two_factor t JOIN users u ON u.id=t.user_id WHERE t.confirmed=1').fetchall()
    spare = c.execute('SELECT user_id,code FROM recovery_codes').fetchall()
    try:
        z = zipfile.ZipFile(stream)
        if sum(i.file_size for i in z.infolist()) > MAX_UNPACKED: raise ValueError('This backup is too large to restore here.')
        data = json.loads(z.read('backup.json'))
        if data['app'] != 'training-studio' or data['format'] != FORMAT: raise ValueError('This file is not a supported Training Studio backup.')
        tables = data['tables']
        users = [dict(zip(tables['users']['columns'], row)) for row in tables['users']['rows']]
        if not any(u['role'] == 'admin' and u['active'] == 1 for u in users): raise ValueError('This backup has no active admin account, so nobody could sign in after restoring it.')
        for table in TABLES:
            known, part = columns(c, table), tables.get(table, {'columns': [], 'rows': []})
            names = part['columns']
            if any(n not in known for n in names): raise ValueError('This backup was made by a newer version of Training Studio.')
            c.execute(f'DELETE FROM {table}')
            for row in part['rows']:
                if len(row) != len(names): raise ValueError('This backup is damaged.')
                values = [z.read(v['blob']) if isinstance(v, dict) else v for v in row]
                c.execute(f'INSERT INTO {table}({",".join(names)}) VALUES ({",".join("?" * len(names))})', values)
        if not tables['brands']['rows']: raise ValueError('This backup is damaged.')
    except ValueError:
        raise
    except (zipfile.BadZipFile, KeyError, TypeError, AttributeError, EOFError) as exc:
        raise ValueError('This file is not a readable Training Studio backup.') from exc
    except database.Error as exc:
        raise ValueError('This backup is damaged or incomplete.') from exc
    c.execute('DELETE FROM recording_objects WHERE bucket<>?', (storage.bucket(),))  # unreachable from this site
    c.execute('DELETE FROM password_links')  # they point at accounts that may now be someone else's
    c.execute('DELETE FROM reminder_log')
    c.execute('DELETE FROM two_factor')
    c.execute('DELETE FROM recovery_codes')
    for username, secret, step, old in protected:
        found = c.execute('SELECT id FROM users WHERE username=?', (username,)).fetchone()
        if not found: continue
        c.execute('INSERT INTO two_factor VALUES (?,?,1,?)', (found[0], secret, step))
        for user, code in spare:
            if user == old: c.execute('INSERT INTO recovery_codes VALUES (?,?)', (found[0], code))
    c.execute('UPDATE users SET version=?', (int(time.time()),))  # ends every signed-in session
    if getattr(c, 'is_postgres', False):
        for table in SERIAL:
            c.execute(f"SELECT setval(pg_get_serial_sequence('{table}','id'),(SELECT COALESCE(MAX(id),0)+1 FROM {table}),false)")
