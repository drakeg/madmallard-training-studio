import csv, hmac, io, json, os, re, secrets, time
from contextlib import closing
from pathlib import PurePath
import database
import backup
import renderers
import storage
from drafting import cues_from_transcript
from ai_drafting import suggest, list_models, scan_local, PROVIDERS
from help_center import TOPICS, HELP_FOR, topic_html
from werkzeug.exceptions import HTTPException
from werkzeug.security import generate_password_hash, check_password_hash
from flask import Flask, request, redirect, abort, render_template, Response, session, send_file, g
from flask.sessions import SecureCookieSessionInterface
app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 1024 * 1024
def database_path():
    if os.getenv('VERCEL') == '1':
        return '/tmp/training.sqlite3'
    return os.getenv('TRAINING_DB') or 'training.sqlite3'
DB = database_path()
app.secret_key = os.getenv('TRAINING_SECRET') or None
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax', SESSION_COOKIE_SECURE=os.getenv('VERCEL') == '1')
def db():
    return database.connect(DB)

class StoredSecretSessions(SecureCookieSessionInterface):
    """Without TRAINING_SECRET, create a signing key once and keep it in the database, so sign-ins survive restarts."""
    def get_signing_serializer(self, app):
        if not app.secret_key:
            with closing(db()) as c, c:
                c.execute('INSERT INTO app_secret VALUES (1,?) ON CONFLICT DO NOTHING', (secrets.token_hex(32),))
                app.secret_key = c.execute('SELECT value FROM app_secret WHERE id=1').fetchone()[0]
        return super().get_signing_serializer(app)
app.session_interface = StoredSecretSessions()

def csrf():
    if 'csrf' not in session:
        session['csrf'] = secrets.token_urlsafe(32)
    return session['csrf']

# --- people and permissions ---------------------------------------------------------------------------
ROLES = {'staff': (0, 'Staff', 'Reads approved procedures and signs them off.'),
         'editor': (1, 'Editor', 'Also records, writes and corrects procedures, and sees training records.'),
         'admin': (2, 'Admin', 'Also approves procedures and manages people, branding, AI and backups.')}
PUBLIC = {'health', 'login', 'setup', 'static', 'brand_asset'}
ACCESS = {**dict.fromkeys(('index', 'training', 'procedure', 'complete', 'export', 'help_index', 'help_topic', 'account', 'logout', 'handbook'), 0),
          **dict.fromkeys(('draft', 'samples', 'edit_revision', 'recordings', 'recording_download', 'recording_delete', 'recording_transcript',
                           'upload_start', 'upload_finish', 'paste_transcript', 'source_draft', 'training_records', 'training_csv', 'request_video'), 1)}
# Every endpoint missing from PUBLIC and ACCESS is admin-only, so a new route is private by default.

@app.context_processor
def page_context():
    with closing(db()) as c:
        brand = current_brand(c)
        assets = {k for (k,) in c.execute('SELECT kind FROM brand_assets WHERE brand=?',(brand[0],))}
    user = g.get('user')
    return {'csrf': csrf, 'brand': brand, 'brand_assets': assets, 'user': user, 'level': ROLES[user['role']][0] if user else -1,
            'roles': ROLES, 'hosted': os.getenv('VERCEL') == '1', 'help_slug': HELP_FOR.get(request.endpoint), 'cue_label': renderers.cue_label}

@app.before_request
def protect():
    g.user = None
    if request.endpoint in (None, 'static', 'health', 'brand_asset'):
        return
    if session.get('uid'):
        with closing(db()) as c:
            row = c.execute('SELECT id,username,name,role,version,must_change FROM users WHERE id=? AND active=1', (session['uid'],)).fetchone()
        if row and row[4] == session.get('sv'):
            g.user = dict(zip(('id', 'username', 'name', 'role', 'version', 'must_change'), row))
        else:
            session.clear()
    allowed = bool(g.user) and ROLES[g.user['role']][0] >= ACCESS.get(request.endpoint, 2)
    if allowed and request.endpoint == 'recordings' and request.method == 'POST':
        request.max_content_length = 51 * 1024 * 1024
    if allowed and request.endpoint == 'restore' and request.method == 'POST':
        request.max_content_length = backup.MAX_UNPACKED
    if request.method == 'POST' and (not session.get('csrf') or not hmac.compare_digest(session['csrf'].encode(), request.form.get('csrf', '').encode())):
        abort(403, 'Your session expired or this page was open too long. Go back, reload the page and try again.')
    if request.endpoint in PUBLIC:
        return
    if not g.user:
        return redirect('/login')
    if g.user['must_change'] and request.endpoint not in ('account', 'logout'):
        return redirect('/account')
    if not allowed:
        abort(403, f'Your account ({ROLES[g.user["role"]][1]}) does not have access to this page. Ask an admin if you need it.')

ERROR_TITLES = {400: 'Something in that form needs fixing', 403: 'You can\'t open this', 404: 'Not found', 409: 'Someone got there first',
                413: 'That file is too large', 415: 'That file type isn\'t supported', 422: 'That can\'t be used yet'}
@app.errorhandler(HTTPException)
def friendly_error(exc):
    code = exc.code or 500
    if code < 400: return exc
    own = exc.description != type(exc).description  # only show messages written for people
    default = 'The page or item does not exist, was deleted, or is not approved yet.' if code == 404 else 'Go back and check what you entered.' if code == 400 else 'Go back and try again.'
    message = exc.description if own else default
    if request.accept_mimetypes.best == 'application/json': return {'error': message}, code  # the upload script asks for JSON
    return render_template('error.html', heading=ERROR_TITLES.get(code, 'Something went wrong'), message=message), code

LOCKOUT_SECONDS = 15 * 60

def client_ip():
    if os.getenv('VERCEL') == '1':
        return request.headers.get('x-real-ip') or request.remote_addr or 'unknown'
    return request.remote_addr or 'unknown'

def login_keys(username):
    return [('ip:' + client_ip(), 5), ('account:' + username[:80], 20)]

def login_locked(c, now, keys):
    for key, limit in keys:
        row = c.execute('SELECT failures,locked_until FROM login_attempts WHERE key=?', (key,)).fetchone()
        if row and row[0] >= limit and row[1] > now: return True
    return False

def record_failure(c, now, keys):
    """Count failures in a rolling 15-minute window; reaching the limit locks the key for the rest of it."""
    c.execute('DELETE FROM login_attempts WHERE locked_until<=?', (now,))
    for key, _ in keys:
        c.execute('INSERT INTO login_attempts VALUES (?,1,?) ON CONFLICT(key) DO UPDATE SET failures=login_attempts.failures+1,locked_until=excluded.locked_until', (key, now + LOCKOUT_SECONDS))

def valid_email(value):
    return 3 <= len(value) <= 80 and '@' in value and value.isprintable()

@app.route('/setup', methods=['GET','POST'])
def setup():
    with closing(db()) as c:
        if c.execute('SELECT 1 FROM users').fetchone(): return redirect('/login')
    if request.method == 'POST':
        username = request.form.get('username','').strip().lower()
        password = request.form.get('password','')
        if not valid_email(username): abort(400, 'Enter a valid email address.')
        if not 12 <= len(password) <= 256: abort(400, 'Use a password of 12 to 256 characters.')
        with closing(db()) as c, c:
            database.begin_write(c)
            if not c.execute('SELECT 1 FROM users').fetchone():
                c.execute("INSERT INTO users(username,name,password_hash,role) VALUES (?,?,?,'admin')", (username, username.split('@')[0] or username, generate_password_hash(password)))
        return redirect('/login')
    return render_template("auth.html", heading='Create your admin account', message='Nobody has set up this site yet. The account you create here controls everything: people, branding, approvals and backups. Use a password of at least 12 characters.', setup=True)

UNUSED_HASH = generate_password_hash(secrets.token_hex(16))  # keeps timing similar for unknown emails

@app.route('/login', methods=['GET','POST'])
def login():
    with closing(db()) as c:
        if not c.execute('SELECT 1 FROM users').fetchone(): return redirect('/setup')
    if g.user and request.method == 'GET': return redirect('/')
    if request.method == 'POST':
        now = int(time.time())
        username = request.form.get('username','').strip().lower()
        keys = login_keys(username)
        with closing(db()) as c, c:
            database.begin_write(c)
            locked = login_locked(c, now, keys)
            row = c.execute('SELECT id,password_hash,version FROM users WHERE username=? AND active=1', (username,)).fetchone()
            ok = not locked and check_password_hash(row[1] if row else UNUSED_HASH, request.form.get('password','')) and bool(row)
            if ok:
                for key, _ in keys: c.execute('DELETE FROM login_attempts WHERE key=?',(key,))
            elif not locked:
                record_failure(c, now, keys)
        if locked:
            return render_template("auth.html",heading='Sign in',message='Too many failed sign-ins. Try again in 15 minutes.',setup=False),429
        if ok:
            session.clear()
            session['uid'], session['sv'] = row[0], row[2]
            return redirect('/')
        return render_template("auth.html",heading='Sign in',message='That email and password don\'t match an active account.',setup=False),401
    return render_template("auth.html",heading='Sign in',message='',setup=False)

@app.post('/logout')
def logout():
    session.clear()
    return redirect('/login')

@app.route('/account', methods=['GET','POST'])
def account():
    error = None
    if request.method == 'POST':
        username = request.form.get('username','').strip().lower()
        name = request.form.get('name','').strip()
        password = request.form.get('new_password','')
        with closing(db()) as c, c:
            database.begin_write(c)
            stored = c.execute('SELECT password_hash FROM users WHERE id=?', (g.user['id'],)).fetchone()[0]
            if not check_password_hash(stored, request.form.get('current_password','')): error = 'Current password is incorrect.'
            elif not valid_email(username) or not 1 <= len(name) <= 80 or not name.isprintable(): error = 'Enter your name and a valid email address.'
            elif password and not 12 <= len(password) <= 256: error = 'Use a new password of 12 to 256 characters.'
            elif g.user['must_change'] and (not password or check_password_hash(stored, password)): error = 'Choose your own new password to replace the temporary one.'
            elif c.execute('SELECT 1 FROM users WHERE username=? AND id<>?', (username, g.user['id'])).fetchone(): error = 'Another account already uses that email.'
            else:
                c.execute('UPDATE users SET username=?,name=?,password_hash=?,must_change=0,version=version+1 WHERE id=?', (username, name, generate_password_hash(password) if password else stored, g.user['id']))
        if not error:
            session.clear()
            return redirect('/login')
    return render_template('account.html', error=error), 400 if error else 200

@app.post('/account/sessions/revoke')
def revoke_sessions():
    with closing(db()) as c, c:
        c.execute('UPDATE users SET version=version+1 WHERE id=?', (g.user['id'],))
    session.clear()
    return redirect('/login')
ACCESS['revoke_sessions'] = 0

@app.route('/admin/people', methods=['GET','POST'])
def people():
    error = temporary = None
    if request.method == 'POST':
        action, role = request.form.get('action'), request.form.get('role','staff')
        if role not in ROLES or action not in ('add', 'role', 'reset', 'deactivate', 'activate'): abort(400)
        password = secrets.token_urlsafe(12)
        with closing(db()) as c, c:
            database.begin_write(c)
            if action == 'add':
                username, name = request.form.get('username','').strip().lower(), request.form.get('name','').strip()
                if not valid_email(username) or not 1 <= len(name) <= 80 or not name.isprintable(): error = 'Enter a name and a valid email address.'
                elif c.execute('SELECT 1 FROM users WHERE username=?', (username,)).fetchone(): error = 'An account with that email already exists.'
                else:
                    i = c.execute('INSERT INTO users(username,name,password_hash,role,must_change) VALUES (?,?,?,?,1) RETURNING id', (username, name, generate_password_hash(password), role)).fetchone()[0]
                    for (job,) in c.execute('SELECT id FROM jobs').fetchall():
                        if str(job) in request.form.getlist('job'): c.execute('INSERT INTO user_jobs VALUES (?,?)', (i, job))
                    temporary = (username, password)
            else:
                target = request.form.get('user','')
                row = c.execute('SELECT id,username FROM users WHERE id=?', (int(target),)).fetchone() if target.isascii() and target.isdigit() and len(target) < 10 else None
                if not row: abort(404)
                if row[0] == g.user['id']: error = 'You can\'t change your own access here. Use My account, or ask another admin.'
                elif action == 'role': c.execute('UPDATE users SET role=?,version=version+1 WHERE id=?', (role, row[0]))
                elif action == 'reset':
                    c.execute('UPDATE users SET password_hash=?,must_change=1,version=version+1 WHERE id=?', (generate_password_hash(password), row[0]))
                    c.execute('DELETE FROM login_attempts WHERE key=?', ('account:' + row[1],))
                    temporary = (row[1], password)
                else: c.execute('UPDATE users SET active=?,version=version+1 WHERE id=?', (int(action == 'activate'), row[0]))
        if not error and not temporary: return redirect('/admin/people')
    with closing(db()) as c:
        rows = c.execute('SELECT id,name,username,role,active,must_change FROM users ORDER BY active DESC,lower(name)').fetchall()
        jobs, held = c.execute('SELECT id,name FROM jobs ORDER BY lower(name)').fetchall(), job_names(c, 'user')
    response = app.make_response(render_template('people.html', rows=rows, jobs=jobs, held=held, error=error, temporary=temporary))
    response.headers['Cache-Control'] = 'no-store'
    return response, 400 if error else 200

# --- jobs -----------------------------------------------------------------------------------------------
JOB_LINKS = {'user': 'user_jobs', 'procedure': 'procedure_jobs'}

def job_names(c, kind):
    """{user or procedure id: [job names]}; ids without a job are absent."""
    grouped = {}
    for i, name in c.execute(f'SELECT l.{kind}_id,j.name FROM {JOB_LINKS[kind]} l JOIN jobs j ON j.id=l.job_id ORDER BY lower(j.name)'):
        grouped.setdefault(i, []).append(name)
    return grouped

def assignments(c):
    """A function telling whether a procedure applies to a person: no job means everyone, otherwise a shared job is needed."""
    held, needed = {}, {}
    for kind, target in (('user', held), ('procedure', needed)):
        for i, job in c.execute(f'SELECT {kind}_id,job_id FROM {JOB_LINKS[kind]}'): target.setdefault(i, set()).add(job)
    return lambda user, p: p not in needed or bool(needed[p] & held.get(user, set()))

@app.route('/admin/jobs', methods=['GET','POST'])
def jobs():
    if request.method == 'POST':
        action, name, job = request.form.get('action'), request.form.get('name','').strip(), request.form.get('job', type=int)
        if action not in ('add', 'save', 'delete'): abort(400)
        if action != 'delete' and (not 1 <= len(name) <= 60 or not name.isprintable()): abort(400, 'Give the job a name of up to 60 characters.')
        with closing(db()) as c, c:
            database.begin_write(c)
            if action != 'add' and not c.execute('SELECT 1 FROM jobs WHERE id=?', (job,)).fetchone(): abort(404)
            if action != 'delete' and any(i != job and other.casefold() == name.casefold() for i, other in c.execute('SELECT id,name FROM jobs').fetchall()):
                abort(409, 'There is already a job with that name.')
            if action == 'add': job = c.execute('INSERT INTO jobs(name) VALUES (?) RETURNING id', (name,)).fetchone()[0]
            elif action == 'save':
                c.execute('UPDATE jobs SET name=? WHERE id=?', (name, job))
                for kind, table in JOB_LINKS.items():
                    # Only rows listed on the page change, so archived procedures and inactive people keep their jobs.
                    listed, ticked = set(request.form.getlist('listed_' + kind)), set(request.form.getlist(kind))
                    known = [i for (i,) in c.execute('SELECT id FROM users' if kind == 'user' else 'SELECT DISTINCT procedure_id FROM revision_history').fetchall()]
                    for i in known:
                        if str(i) not in listed: continue
                        c.execute(f'DELETE FROM {table} WHERE {kind}_id=? AND job_id=?', (i, job))
                        if str(i) in ticked: c.execute(f'INSERT INTO {table} VALUES (?,?)', (i, job))
            else:
                for table in JOB_LINKS.values(): c.execute(f'DELETE FROM {table} WHERE job_id=?', (job,))
                c.execute('DELETE FROM jobs WHERE id=?', (job,))
        return redirect('/admin/jobs' if action == 'delete' else f'/admin/jobs?saved={job}#job-{job}')
    with closing(db()) as c:
        rows = c.execute('SELECT id,name FROM jobs ORDER BY lower(name)').fetchall()
        links = {kind: set(c.execute(f'SELECT {kind}_id,job_id FROM {table}').fetchall()) for kind, table in JOB_LINKS.items()}
        staff = c.execute('SELECT id,name FROM users WHERE active=1 ORDER BY lower(name)').fetchall()
        procedures = sorted(((item['id'], item['latest']['title']) for item in register(c) if not item['archived']), key=lambda row: row[1].casefold())
    # Procedures that would silently become everyone's if this job were deleted.
    only = {job: [t for p, t in procedures if {j for q, j in links['procedure'] if q == p} == {job}] for job, _ in rows}
    everyone = [t for p, t in procedures if not any(q == p for q, _ in links['procedure'])]
    return render_template('jobs.html', rows=rows, links=links, staff=staff, procedures=procedures, only=only, everyone=everyone, saved=request.args.get('saved', type=int))

# --- procedures ---------------------------------------------------------------------------------------
CURRENT = """SELECT h.procedure_id,MAX(r.id) FROM revisions r JOIN revision_history h ON h.revision=r.id
  WHERE r.approved=1 AND h.procedure_id NOT IN (SELECT procedure_id FROM archived_procedures) GROUP BY h.procedure_id"""

def current_revisions(c):
    """{procedure: current approved revision} for everything staff should follow."""
    return dict(c.execute(CURRENT).fetchall())

def load_snapshot(c, revision, approved_only=True):
    row = c.execute('SELECT title,steps,approved FROM revisions WHERE id=?', (revision,)).fetchone()
    if not row or (approved_only and not row[2]): return None
    source = c.execute('SELECT recording,cues FROM revision_sources WHERE revision=?', (revision,)).fetchone()
    if row[2]:
        brand = c.execute('SELECT id,organization,portal,primary_color FROM brands WHERE id=COALESCE((SELECT brand FROM approval_brands WHERE revision=?),1)', (revision,)).fetchone()
    else: brand = current_brand(c)
    logo = c.execute("SELECT data FROM brand_assets WHERE brand=? AND kind='logo'", (brand[0],)).fetchone()
    approval = c.execute('SELECT a.approved_at,u.name FROM approvals a JOIN users u ON u.id=a.user_id WHERE a.revision=?', (revision,)).fetchone()
    return {'revision': revision, 'title': row[0], 'steps': json.loads(row[1]), 'approved': bool(row[2]), 'exceptions': load_exceptions(c, revision),
            'recording': source[0] if source else None, 'sources': json.loads(source[1]) if source else None, 'brand': tuple(brand),
            'logo': bytes(logo[0]) if logo else None, 'approved_at': approval[0] if approval else None, 'approved_by': approval[1] if approval else None}

def register(c):
    """Procedures newest first, each with its revisions newest first."""
    archived = {p for (p,) in c.execute('SELECT procedure_id FROM archived_procedures')}
    brand, brands = current_brand(c)[0], dict(c.execute('SELECT revision,brand FROM approval_brands').fetchall())
    grouped = {}
    for i, title, steps, approved, p in c.execute('SELECT r.id,r.title,r.steps,r.approved,h.procedure_id FROM revisions r JOIN revision_history h ON h.revision=r.id ORDER BY h.procedure_id DESC,r.id DESC'):
        grouped.setdefault(p, []).append({'id': i, 'title': title, 'steps': json.loads(steps), 'approved': bool(approved)})
    result = []
    for p, revisions in grouped.items():
        current = next((r['id'] for r in revisions if r['approved']), None)
        for r in revisions:
            r['state'] = 'Current approved' if r['id'] == current else 'Historical approved' if r['approved'] else 'Pending approval' if r is revisions[0] else 'Superseded draft'
        result.append({'id': p, 'latest': revisions[0], 'current': current, 'revisions': revisions, 'archived': p in archived, 'stale_brand': bool(current) and brands.get(current, 1) != brand})
    return result

@app.get('/')
def index():
    if ROLES[g.user['role']][0] == 0: return training()
    with closing(db()) as c:
        rows, audience = register(c), job_names(c, 'procedure')
        steps = [('Set your campground name, color and logo', '/branding', current_brand(c)[0] > 1),
                 ('Write your first procedure', '#new-procedure', bool(rows)),
                 ('Approve it so staff can see it', '/help/writing-procedures', any(r['current'] for r in rows)),
                 ('Add the people you are training', '/admin/people', c.execute('SELECT COUNT(*) FROM users').fetchone()[0] > 1)] if g.user['role'] == 'admin' else []
    return render_template("dashboard.html", rows=rows, audience=audience, guide=steps if any(not done for *_, done in steps) else [])

def insert_revision(c, title, steps, rules=(), procedure=None, parent=None, source=None):
    revision = c.execute('INSERT INTO revisions(title,steps) VALUES (?,?) RETURNING id', (title, json.dumps(steps))).fetchone()[0]
    c.execute('INSERT INTO revision_history VALUES (?,?,?)', (revision, procedure or revision, parent))
    if rules: c.execute('INSERT INTO revision_exceptions VALUES (?,?)', (revision, json.dumps(rules)))
    if source: c.execute('INSERT INTO revision_sources VALUES (?,?,?)', (revision, *source))
    return revision

@app.post('/draft')
def draft():
    title = request.form.get('title','').strip()
    steps = [s.strip() for s in request.form.get('steps','').splitlines() if s.strip()]
    if not 1 <= len(title) <= 120: abort(400, 'Give the procedure a title of up to 120 characters.')
    if not 1 <= len(steps) <= MAX_STEPS: abort(400, f'Write between 1 and {MAX_STEPS} steps, one per line. Split longer routines into separate procedures.')
    if any(len(s) > 500 for s in steps): abort(400, 'Keep each step to 500 characters or fewer.')
    with closing(db()) as c, c: insert_revision(c, title, steps)
    return redirect('/')

MAX_STEPS = 15
SAMPLES = [('Sample: Late arrival check-in', ['Open the arrivals list and find every booking not checked in by closing time.', 'Confirm the assigned site is empty and the power pedestal works.', 'Put the site map, gate code and Wi-Fi card in an envelope marked with the guest name.', 'Place the envelope in the after-hours box and lock it.', 'Text the guest the site number and where to find the envelope.', 'Write the handoff in the night log.'],
            [[1, 'the assigned site is occupied or the power is out', 'Assign another site of the same type and update the booking, then start this procedure again.'], [4, 'the booking has no phone number', 'Call the on-duty manager for instructions.']]),
           ('Sample: Site turnover after checkout', ['Confirm in the booking system that the guest has checked out.', 'Walk the site and remove all trash.', 'Empty the fire ring once the ashes are cold.', 'Rinse the sewer connection and close the cap.', 'Test the water spigot and each power outlet.', 'Mark the site as ready.'],
            [[2, 'the ashes are still warm', 'Pour water over them, mark the site as not ready and come back in an hour.']]),
           ('Sample: Opening the office', ['Unlock the front door and turn on the lights.', 'Read the night log.', 'Check the after-hours box for envelopes and payments.', 'Print today\'s arrivals and departures.', 'Turn the sign to Open.'], [])]

@app.post('/samples')
def samples():
    with closing(db()) as c, c:
        database.begin_write(c)
        if c.execute('SELECT 1 FROM revisions').fetchone(): abort(409, 'Samples can only be added while the register is empty.')
        for title, steps, rules in SAMPLES: insert_revision(c, title, steps, rules)
    return redirect('/')

@app.post('/approve/<int:i>')
def approve(i):
    with closing(db()) as c, c:
        database.begin_write(c)
        row=c.execute('SELECT r.approved,h.procedure_id FROM revisions r JOIN revision_history h ON h.revision=r.id WHERE r.id=?',(i,)).fetchone()
        if not row: abort(404)
        if row[0]: return redirect(f'/procedures/{row[1]}')
        latest=c.execute('SELECT MAX(revision) FROM revision_history WHERE procedure_id=?',(row[1],)).fetchone()[0]
        if i!=latest: abort(409,'A newer draft exists. Approve the latest revision instead.')
        c.execute('UPDATE revisions SET approved=1 WHERE id=?',(i,))
        c.execute('INSERT INTO approval_brands VALUES (?,?) ON CONFLICT DO NOTHING',(i,current_brand(c)[0]))
        c.execute('INSERT INTO approvals(revision,user_id) VALUES (?,?) ON CONFLICT DO NOTHING',(i,g.user['id']))
    return redirect(f'/procedures/{row[1]}')

@app.post('/procedures/<int:p>/archive')
def archive(p):
    with closing(db()) as c, c:
        if not c.execute('SELECT 1 FROM revision_history WHERE procedure_id=?', (p,)).fetchone(): abort(404)
        if request.form.get('restore'): c.execute('DELETE FROM archived_procedures WHERE procedure_id=?', (p,))
        else: c.execute('INSERT INTO archived_procedures VALUES (?) ON CONFLICT DO NOTHING', (p,))
    return redirect('/')

@app.get('/procedures/<int:p>')
def procedure(p):
    level = ROLES[g.user['role']][0]
    with closing(db()) as c:
        current = current_revisions(c).get(p)
        assigned = assignments(c)(g.user['id'], p)
        if not level and current and not assigned: abort(403, 'This procedure isn\'t part of your job. Ask an admin if you think it should be.')
        history = [i for (i,) in c.execute('SELECT revision FROM revision_history WHERE procedure_id=? ORDER BY revision DESC', (p,))]
        wanted = request.args.get('revision', type=int) if level else None
        revision = wanted if wanted in history else None if wanted else current or (history[0] if level and history else None)
        snap = load_snapshot(c, revision, approved_only=not level) if revision else None
        if not snap: abort(404)
        done = c.execute('SELECT completed_at FROM completions WHERE user_id=? AND revision=?', (g.user['id'], revision)).fetchone()
        job = c.execute('SELECT status,error FROM video_jobs WHERE revision=?', (revision,)).fetchone()
        video = bool(c.execute('SELECT 1 FROM videos WHERE revision=?', (revision,)).fetchone())
        worker, audience = worker_seen(c), job_names(c, 'procedure').get(p, [])
    return render_template('procedure.html', assigned=assigned, audience=audience, p=p, snap=snap, current=current, latest=history[0], rules=renderers.rules_by_step(snap), done=done[0] if done else None, job=job, video=video, worker=worker)

@app.get('/export/<int:i>/<kind>')
def export(i,kind):
    if kind not in ('checklist', 'diagram', 'pdf', 'svg', 'video', 'package'): abort(404)
    level = ROLES[g.user['role']][0]
    with closing(db()) as c:
        if not level and i not in assigned_revisions(c, g.user['id']): abort(404)
        # Editors may preview the diagram of a draft; every download requires approval.
        snap = load_snapshot(c, i, approved_only=not (level and kind == 'svg' and request.args.get('inline')))
        video = c.execute('SELECT data FROM videos WHERE revision=?', (i,)).fetchone() if kind in ('video', 'package') else None
    if not snap or (kind == 'video' and not video): abort(404)
    video = bytes(video[0]) if video else None
    if kind == 'checklist': body, mime, ext = renderers.checklist_text(snap), 'text/plain', 'checklist.txt'
    elif kind == 'diagram': body, mime, ext = renderers.mermaid(snap), 'text/plain', 'diagram.txt'
    elif kind == 'pdf': body, mime, ext = renderers.pdf(snap), 'application/pdf', 'checklist.pdf'
    elif kind == 'svg': body, mime, ext = renderers.svg(snap), 'image/svg+xml', 'diagram.svg'
    elif kind == 'video': body, mime, ext = video, 'video/mp4', 'video.mp4'
    else: body, mime, ext = renderers.package(snap, video), 'application/zip', 'package.zip'
    inline = request.args.get('inline') and kind in ('svg', 'video', 'pdf')
    response = send_file(io.BytesIO(body.encode() if isinstance(body, str) else body), mimetype=mime, as_attachment=not inline, download_name=f'revision-{i}-{ext}', max_age=0)
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response

@app.get('/handbook.pdf')
def handbook():
    """Every current procedure as one PDF. Staff get their own; editors get all, one job's, or ?mine=1."""
    mine = ROLES[g.user['role']][0] == 0 or bool(request.args.get('mine'))
    job = None if mine else request.args.get('job', type=int)
    with closing(db()) as c:
        audience, label = job_names(c, 'procedure'), g.user['name'] if mine else ''
        current = current_revisions(c)
        if mine: wanted = assigned_revisions(c, g.user['id'])
        elif job:
            row = c.execute('SELECT name FROM jobs WHERE id=?', (job,)).fetchone()
            if not row: abort(404)
            label, wanted = row[0], {r for p, r in current.items() if p not in audience or row[0] in audience[p]}
        else: wanted = set(current.values())
        entries = [(load_snapshot(c, r), audience.get(p, [])) for p, r in current.items() if r in wanted]
        if not entries: abort(404, 'There are no approved procedures to print yet.')
        brand = current_brand(c)
        logo = c.execute("SELECT data FROM brand_assets WHERE brand=? AND kind='logo'", (brand[0],)).fetchone()
    body = renderers.handbook(entries, tuple(brand), bytes(logo[0]) if logo else None, label, time.strftime('%Y-%m-%d', time.gmtime()))
    response = send_file(io.BytesIO(body), mimetype='application/pdf', as_attachment=True, download_name='handbook.pdf', max_age=0)
    response.headers['Cache-Control'] = 'no-store'
    return response

@app.post('/export/<int:i>/video')
def request_video(i):
    with closing(db()) as c, c:
        if not load_snapshot(c, i): abort(404)
        c.execute("INSERT INTO video_jobs(revision,status) VALUES (?,'queued') ON CONFLICT(revision) DO UPDATE SET status='queued',error=NULL,token=NULL,lease_until=NULL WHERE video_jobs.status='failed'", (i,))
        p = c.execute('SELECT procedure_id FROM revision_history WHERE revision=?', (i,)).fetchone()[0]
    return redirect(f'/procedures/{p}?revision={i}#video')

def worker_seen(c):
    """True when the background worker reported in during the last three minutes, or is busy with a job."""
    now = int(time.time())
    return any(c.execute(sql, (limit,)).fetchone() for sql, limit in (
        ('SELECT 1 FROM worker_status WHERE seen_at>?', now - 180),
        ("SELECT 1 FROM transcription_jobs WHERE status='running' AND lease_until>?", now),
        ("SELECT 1 FROM video_jobs WHERE status='running' AND lease_until>?", now)))

@app.get('/health')
def health():
    with closing(db()) as c: c.execute('SELECT 1')
    return {'status':'ok'}

# --- training and sign-off ----------------------------------------------------------------------------
def training_status(c):
    """Current procedures and each person's status: 'done', 'outdated' (signed an older revision) or 'todo'."""
    current = current_revisions(c)
    titles = dict(c.execute('SELECT id,title FROM revisions').fetchall())
    owner = dict(c.execute('SELECT revision,procedure_id FROM revision_history').fetchall())
    signed = {}
    for user, revision, when in c.execute('SELECT user_id,revision,completed_at FROM completions'):
        signed.setdefault((user, owner.get(revision)), {})[revision] = when
    def status(user, p):
        seen = signed.get((user, p), {})
        return ('done', seen[current[p]]) if current[p] in seen else ('outdated', max(seen.values())) if seen else ('todo', None)
    return sorted(((p, r, titles[r]) for p, r in current.items()), key=lambda row: row[2].casefold()), status

def assigned_revisions(c, user):
    applies = assignments(c)
    return {r for p, r in current_revisions(c).items() if applies(user, p)}

@app.get('/training')
def training():
    with closing(db()) as c:
        (procedures, status), applies = training_status(c), assignments(c)
    rows = [(p, r, title, *status(g.user['id'], p)) for p, r, title in procedures if applies(g.user['id'], p)]
    return render_template('training.html', rows=sorted(rows, key=lambda row: row[3] == 'done'), done=sum(row[3] == 'done' for row in rows))

@app.post('/training/<int:i>/complete')
def complete(i):
    with closing(db()) as c, c:
        if i not in current_revisions(c).values(): abort(409, 'This procedure changed while you were reading it. Open it again to see the current version.')
        if i not in assigned_revisions(c, g.user['id']): abort(403, 'This procedure isn\'t part of your job, so there is nothing to sign off.')
        c.execute('INSERT INTO completions(user_id,revision) VALUES (?,?) ON CONFLICT DO NOTHING', (g.user['id'], i))
    return redirect('/training')

def training_matrix():
    with closing(db()) as c:
        (procedures, status), applies = training_status(c), assignments(c)
        held = job_names(c, 'user')
        users = c.execute('SELECT id,name,username,role FROM users WHERE active=1 ORDER BY lower(name)').fetchall()
    return procedures, [(name, username, role, [status(i, p) if applies(i, p) else ('na', None) for p, _, _ in procedures], held.get(i, [])) for i, name, username, role in users]

@app.get('/training/records')
def training_records():
    procedures, rows = training_matrix()
    return render_template('records.html', procedures=procedures, rows=rows)

@app.get('/training/records.csv')
def training_csv():
    procedures, rows = training_matrix()
    def cell(v): return "'" + v if v[:1] in ('=', '+', '-', '@', '\t', '\r') else v  # stop spreadsheets running formulas
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(['Name', 'Email', 'Role', 'Jobs', 'Procedure', 'Current revision', 'Status', 'Signed off (UTC)'])
    for name, username, role, states, held in rows:
        for (_, revision, title), (state, when) in zip(procedures, states):
            if state == 'na': continue
            writer.writerow([cell(name), cell(username), ROLES[role][1], cell(', '.join(held)), cell(title), revision, {'done': 'Complete', 'outdated': 'Needs review of new revision', 'todo': 'Not started'}[state], when or ''])
    return Response(out.getvalue(), mimetype='text/csv', headers={'Content-Disposition': 'attachment; filename=training-records.csv'})

# --- recordings and transcripts -----------------------------------------------------------------------
MAX_RECORDING = 50 * 1024 * 1024
MAX_LIBRARY = 500 * 1024 * 1024

MEDIA_SIZE = 'SELECT r.id,COALESCE(o.size,length(r.media)) AS size FROM recordings r LEFT JOIN recording_objects o ON o.recording=r.id'

def library_size(c):
    return int(c.execute(f'SELECT COALESCE(SUM(size),0) FROM ({MEDIA_SIZE}) sizes').fetchone()[0])

def recording_name(value):
    name = PurePath(value.replace(chr(92), '/')).name
    if not 1<=len(name)<=200 or any(ord(ch)<32 or ord(ch)==127 for ch in name): abort(400, 'Rename the file: its name is too long or has unusual characters.')
    if PurePath(name).suffix.lower() not in {'.wav','.mp3','.m4a','.mp4','.webm','.ogg','.flac'}: abort(415,'Use a WAV, MP3, M4A, MP4, WebM, OGG or FLAC file.')
    return name

def stored_object(c, i):
    """(key, size) for a recording in object storage, else None."""
    row = c.execute('SELECT bucket,key,size FROM recording_objects WHERE recording=?', (i,)).fetchone()
    if row and row[0] != storage.bucket(): raise storage.StorageError('This recording is in a storage bucket this server is not connected to.')
    return row[1:] if row else None

def load_media(i):
    with closing(db()) as c:
        found = stored_object(c, i)
        if not found: return bytes(c.execute('SELECT media FROM recordings WHERE id=?', (i,)).fetchone()[0])
    return storage.get(*found)

PENDING_SECONDS = 24 * 3600

@app.post('/recordings/uploads')
def upload_start():
    """Step 1 of a direct upload: check the file's name and size, and hand the browser a signed link."""
    if not storage.configured(): abort(409, 'Recording storage is not set up on this server.')
    name, size = recording_name(request.form.get('name', '')), request.form.get('size', type=int)
    if not size or size < 1: abort(400, 'That file is empty.')
    if size > MAX_RECORDING: abort(413, 'Recordings can be up to 50 MiB each.')
    now, key = int(time.time()), f'recordings/{secrets.token_hex(16)}{PurePath(name).suffix.lower()}'
    with closing(db()) as c:  # clear out uploads that were started but never finished
        stale = [k for (k,) in c.execute('SELECT key FROM pending_uploads WHERE created_at<? LIMIT 20', (now - PENDING_SECONDS,)).fetchall()]
    for old in stale:
        try: storage.delete(old)
        except storage.StorageError: break
        with closing(db()) as c, c: c.execute('DELETE FROM pending_uploads WHERE key=?', (old,))
    with closing(db()) as c, c:
        database.begin_write(c)
        waiting = int(c.execute('SELECT COALESCE(SUM(size),0) FROM pending_uploads WHERE created_at>?', (now - 3600,)).fetchone()[0])
        if library_size(c) + waiting + size > MAX_LIBRARY: abort(413, 'The library is full (500 MiB). Delete recordings you no longer need.')
        c.execute('INSERT INTO pending_uploads VALUES (?,?,?,?,?)', (key, name, size, g.user['id'], now))
    return {'key': key, 'url': storage.upload_link(key, size)}

@app.post('/recordings/uploads/finish')
def upload_finish():
    """Step 2: confirm that storage really holds the file, then add it to the library."""
    key = request.form.get('key', '')
    with closing(db()) as c:
        row = c.execute('SELECT name,size FROM pending_uploads WHERE key=? AND user_id=?', (key, g.user['id'])).fetchone()
    if not row: abort(404, 'That upload has expired. Choose the file again.')
    if storage.size(key) != row[1]: abort(422, 'The upload did not complete. Choose the file again.')
    with closing(db()) as c, c:
        if c.execute('DELETE FROM pending_uploads WHERE key=? RETURNING key', (key,)).fetchone():
            i = c.execute('INSERT INTO recordings(name,media) VALUES (?,?) RETURNING id', (row[0], b'')).fetchone()[0]
            c.execute('INSERT INTO recording_objects VALUES (?,?,?,?)', (i, storage.bucket(), key, row[1]))
    return {'next': '/recordings'}

@app.errorhandler(storage.StorageError)
def storage_failed(exc):
    if request.accept_mimetypes.best == 'application/json': return {'error': str(exc)}, 502
    return render_template('error.html', heading='Recording storage has a problem', message=f'{exc} Nothing was changed.'), 502

@app.route('/recordings', methods=['GET','POST'])
def recordings():
    if request.method == 'POST':
        upload = request.files.get('recording')
        if not upload or not upload.filename: abort(400)
        name = recording_name(upload.filename)
        data = upload.stream.read(MAX_RECORDING+1)
        if not data: abort(400,'That file is empty.')
        if len(data)>MAX_RECORDING: abort(413,'Recordings can be up to 50 MiB each.')
        with closing(db()) as c, c:
            database.begin_write(c)
            if library_size(c)+len(data)>MAX_LIBRARY: abort(413,'The library is full (500 MiB). Delete recordings you no longer need.')
            c.execute('INSERT INTO recordings(name,media) VALUES (?,?)',(name,data))
        return redirect('/recordings')
    with closing(db()) as c:
        rows=c.execute('SELECT m.id,m.name,s.size,m.created_at,(SELECT COUNT(*) FROM transcripts WHERE recording=m.id) FROM recordings m JOIN ('+MEDIA_SIZE+') s ON s.id=m.id ORDER BY m.id DESC').fetchall()
    return render_template("recordings.html",rows=rows,direct=storage.configured())

@app.get('/recordings/<int:i>')
def recording_download(i):
    with closing(db()) as c:
        row=c.execute('SELECT name,media FROM recordings WHERE id=?',(i,)).fetchone()
        found=stored_object(c,i)
    if found:
        if storage.size(found[0]) is None: abort(404,'The audio is no longer in recording storage. Its transcript, if any, is still here.')
        response=redirect(storage.download_link(found[0],row[0]))
        response.headers['Cache-Control']='no-store'
        return response
    if not row or not len(row[1]): abort(404)
    response=send_file(io.BytesIO(row[1]),mimetype='application/octet-stream',as_attachment=True,download_name=row[0],max_age=0)
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['Cache-Control']='no-store'
    return response

@app.post('/recordings/<int:i>/delete')
def recording_delete(i):
    with closing(db()) as c: found=stored_object(c,i)
    if found: storage.delete(found[0])  # first, so a storage failure leaves the entry in place to try again
    with closing(db()) as c, c:
        if not c.execute('DELETE FROM recordings WHERE id=? RETURNING id',(i,)).fetchone(): abort(404)
        c.execute('DELETE FROM recording_objects WHERE recording=?',(i,))
        c.execute('DELETE FROM transcripts WHERE recording=?',(i,))
        c.execute('DELETE FROM transcription_jobs WHERE recording=?',(i,))
    return redirect('/recordings')

def current_brand(c):
    return c.execute('SELECT id,organization,portal,primary_color FROM brands ORDER BY id DESC LIMIT 1').fetchone()


BRAND_ASSET_LIMITS = {'logo': 512 * 1024, 'favicon': 128 * 1024}
IMAGE_TYPES = ((b'\x89PNG\r\n\x1a\n', 'image/png'), (b'\xff\xd8\xff', 'image/jpeg'), (b'RIFF', 'image/webp'))

def read_image(kind, limit):
    upload = request.files.get(kind)
    if not upload or not upload.filename: return None
    data = upload.stream.read(limit + 1)
    if len(data) > limit: abort(413, f'The {kind} must be at most {limit // 1024} KB.')
    for magic, mime in IMAGE_TYPES:
        if data.startswith(magic) and (mime != 'image/webp' or data[8:12] == b'WEBP'):
            return mime, data
    abort(415, f'The {kind} must be a PNG, JPEG or WebP image.')

@app.get('/brand/<int:i>/<kind>')
def brand_asset(i, kind):
    if kind not in BRAND_ASSET_LIMITS: abort(404)
    with closing(db()) as c:
        row=c.execute('SELECT mime,data FROM brand_assets WHERE brand=? AND kind=?',(i,kind)).fetchone()
    if not row: abort(404)
    response=send_file(io.BytesIO(row[1]),mimetype=row[0],max_age=86400)
    response.headers['X-Content-Type-Options']='nosniff'
    return response

@app.route('/branding', methods=['GET','POST'])
def branding():
    if request.method == 'POST':
        org=request.form.get('organization','').strip()
        portal=request.form.get('portal','').strip()
        color=request.form.get('primary_color','').lower()
        if not all(1<=len(v)<=100 and v.isprintable() for v in (org,portal)) or not re.fullmatch(r'#[0-9a-f]{6}',color): abort(400)
        channels=[int(color[n:n+2],16)/255 for n in (1,3,5)]
        luminance=sum(w*(v/12.92 if v<=0.04045 else ((v+0.055)/1.055)**2.4) for w,v in zip((0.2126,0.7152,0.0722),channels))
        if 1.05/(luminance+0.05)<4.5 or (0.91+0.05)/(luminance+0.05)<4.5: abort(400,'Choose a darker color for readable text.')
        uploads={kind:read_image(kind,limit) for kind,limit in BRAND_ASSET_LIMITS.items()}
        with closing(db()) as c, c:
            previous=current_brand(c)[0]
            brand=c.execute('INSERT INTO brands(organization,portal,primary_color) VALUES (?,?,?) RETURNING id',(org,portal,color)).fetchone()[0]
            for kind in BRAND_ASSET_LIMITS:
                if uploads[kind]:
                    c.execute('INSERT INTO brand_assets VALUES (?,?,?,?)',(brand,kind,*uploads[kind]))
                elif not request.form.get('remove_'+kind):
                    c.execute('INSERT INTO brand_assets SELECT ?,kind,mime,data FROM brand_assets WHERE brand=? AND kind=?',(brand,previous,kind))
        return redirect('/branding')
    return render_template("branding.html")


def transcript_text():
    body = request.form.get('transcript','').replace('\r\n', '\n').strip()
    if not 1 <= len(body) <= 200000: abort(400, 'Paste a transcript of up to 200,000 characters.')
    if not cues_from_transcript(body): abort(400, 'No text could be read from that transcript. Paste SRT, WebVTT or plain text.')
    return body

@app.post('/transcripts')
def paste_transcript():
    name, body = request.form.get('name','').strip(), transcript_text()
    if not 1 <= len(name) <= 120 or not name.isprintable(): abort(400, 'Give the transcript a name of up to 120 characters.')
    with closing(db()) as c, c:  # an empty media value marks a transcript without a recording
        i = c.execute('INSERT INTO recordings(name,media) VALUES (?,?) RETURNING id', (name, b'')).fetchone()[0]
        c.execute('INSERT INTO transcripts VALUES (?,?)', (i, body))
    return redirect(f'/recordings/{i}/draft')

@app.route('/recordings/<int:i>/transcript', methods=['GET','POST'])
def recording_transcript(i):
    with closing(db()) as c:
        row=c.execute('SELECT name FROM recordings WHERE id=?',(i,)).fetchone()
        saved=c.execute('SELECT body FROM transcripts WHERE recording=?',(i,)).fetchone()
    if not row: abort(404)
    if request.method=='POST' and not saved:
        with closing(db()) as c, c:
            if 'transcript' in request.form:
                c.execute('INSERT INTO transcripts VALUES (?,?) ON CONFLICT DO NOTHING',(i,transcript_text()))
                c.execute('DELETE FROM transcription_jobs WHERE recording=?',(i,))
            else:
                c.execute("INSERT INTO transcription_jobs(recording,status) VALUES (?, 'queued') ON CONFLICT(recording) DO UPDATE SET status='queued',error=NULL,token=NULL,lease_until=NULL WHERE transcription_jobs.status='failed'",(i,))
        return redirect(request.path)
    with closing(db()) as c:
        job=c.execute('SELECT status,error FROM transcription_jobs WHERE recording=?',(i,)).fetchone()
        worker=worker_seen(c)
    return render_template("transcript.html",name=row[0],saved=saved,job=job,i=i,worker=worker)


@app.route('/recordings/<int:i>/draft', methods=['GET','POST'])
def source_draft(i):
    with closing(db()) as c:
        row=c.execute('SELECT recordings.name,transcripts.body FROM recordings JOIN transcripts ON recordings.id=transcripts.recording WHERE recordings.id=?',(i,)).fetchone()
    if not row: abort(404)
    cues=cues_from_transcript(row[1])
    if not cues: abort(422,'This transcript has no readable text to build steps from.')
    suggestions={}
    error=None
    with closing(db()) as c:
        config=load_ai_config(c)
    if request.method=='POST' and request.form.get('action')=='suggest':
        if not config: abort(400,'Choose an AI provider and model in AI settings first.')
        try:
            suggestions=suggest(cues,config)
        except ValueError as exc:
            error=str(exc)
    elif request.method=='POST':
        title=request.form.get('title','').strip()
        selections=request.form.getlist('cue')
        if not 1<=len(title)<=120 or not 1<=len(selections)<=MAX_STEPS or len(set(selections))!=len(selections): abort(400,f'Give the procedure a title and tick between 1 and {MAX_STEPS} lines to include.')
        steps=[]; sources=[]
        for selection in selections:
            if not selection.isascii() or not selection.isdigit() or len(selection)>6: abort(400)
            n=int(selection)
            if str(n)!=selection or not 0<=n<len(cues): abort(400)
            step=request.form.get('step_'+selection,'').strip()
            if not 1<=len(step)<=500: abort(400)
            steps.append(step); sources.append(cues[n])
        with closing(db()) as c,c:
            revision=insert_revision(c,title,steps,source=(i,json.dumps(sources)))
        return redirect(f'/procedures/{revision}')
    return render_template("source_draft.html",i=i,name=row[0],cues=cues,suggestions=suggestions,error=error,enabled=bool(config),provider_label=PROVIDERS[config['provider']][0] if config else '')


@app.route('/revisions/<int:i>/edit', methods=['GET','POST'])
def edit_revision(i):
    with closing(db()) as c,c:
        if request.method=='POST': database.begin_write(c)
        row=c.execute('SELECT r.title,r.steps,h.procedure_id FROM revisions r JOIN revision_history h ON h.revision=r.id WHERE r.id=?',(i,)).fetchone()
        if not row: abort(404)
        title,raw,procedure=row
        steps=json.loads(raw)
        source=c.execute('SELECT recording,cues FROM revision_sources WHERE revision=?',(i,)).fetchone()
        cues=json.loads(source[1]) if source else None
        exceptions=load_exceptions(c,i)
        latest=c.execute('SELECT MAX(revision) FROM revision_history WHERE procedure_id=?',(procedure,)).fetchone()[0]
        if latest!=i: abort(409,'A newer revision exists. Return to the procedure register and correct that one.')
        if request.method=='POST':
            new_title=request.form.get('title','').strip()
            new_steps=[v.strip() for v in request.form.getlist('step')]
            # Each step carries a key: its old position ("0", "1", ...) or "n<number>" for an added step.
            # Keys let sources and exceptions follow their step through reordering.
            keys=request.form.getlist('step_key') or [str(n) for n in range(len(steps))]
            if not 1<=len(new_title)<=120: abort(400,'Give the procedure a title of up to 120 characters.')
            if len(keys)!=len(new_steps) or len(set(keys))!=len(keys) or not 1<=len(new_steps)<=MAX_STEPS: abort(400,f'A procedure needs between 1 and {MAX_STEPS} steps.')
            if any(not 1<=len(v)<=500 for v in new_steps): abort(400,'Each step needs text of up to 500 characters. Remove steps you no longer need.')
            old={str(n) for n in range(len(steps))}
            if any(k not in old and not re.fullmatch(r'n[0-9]{1,4}',k) for k in keys): abort(400)
            try:
                rules=parse_exceptions(request.form,keys) if 'exceptions_present' in request.form else [[keys.index(str(n)),q,a] for n,q,a in exceptions if str(n) in keys]
            except ValueError as exc: abort(400,str(exc))
            moved=[cues[int(k)] if k in old else None for k in keys] if source else None
            insert_revision(c,new_title,new_steps,rules,procedure,i,(source[0],json.dumps(moved)) if source and any(moved) else None)
            return redirect(f'/procedures/{procedure}?revision={c.execute("SELECT MAX(revision) FROM revision_history WHERE procedure_id=?",(procedure,)).fetchone()[0]}')
    return render_template("edit_revision.html",i=i,p=procedure,title=title,steps=steps,cues=cues,rules=exceptions+[None]*(3-len(exceptions)),max_steps=MAX_STEPS)


# The deployment operator controls the network destination, not browser input.
def load_ai_config(c):
    row=c.execute('SELECT provider,model,endpoint FROM ai_config WHERE id=1').fetchone()
    if not row or row[0] not in PROVIDERS or not row[1]: return None
    key=c.execute('SELECT api_key FROM ai_keys WHERE provider=?',(row[0],)).fetchone()
    return {'provider':row[0],'model':row[1],'endpoint':row[2] or '','api_key':key[0] if key else ''}

MODEL_ID=re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}')

@app.route('/settings/ai', methods=['GET','POST'])
def ai_settings():
    with closing(db()) as c:
        saved=load_ai_config(c)
        keys=dict(c.execute('SELECT provider,api_key FROM ai_keys').fetchall())
    form={'provider':saved['provider'] if saved else 'ollama','model':saved['model'] if saved else '','endpoint':saved['endpoint'] if saved else ''}
    models=[]; found=None; error=None
    action=request.form.get('action') if request.method=='POST' else None
    if action=='off':
        with closing(db()) as c,c: c.execute('DELETE FROM ai_config WHERE id=1')
        return redirect('/settings/ai?off=1')
    if action=='scan':
        found=scan_local()
        if not found: error='No local model servers found. Ollama or LM Studio must be running on the same computer or network as Training Studio.'
    elif action in ('models','save','forget_key'):
        provider=request.form.get('provider','')
        if provider not in PROVIDERS: abort(400)
        local=PROVIDERS[provider][1]=='local'
        endpoint=request.form.get('endpoint','').strip() if local else ''
        if endpoint and not re.fullmatch(r'https?://[^\s/$.?#][^\s]{0,250}',endpoint): abort(400)
        key=request.form.get('api_key','').strip() if not local else ''
        if len(key)>500 or not key.isprintable(): abort(400)
        model=request.form.get('model','').strip()
        form={'provider':provider,'model':model,'endpoint':endpoint}
        with closing(db()) as c,c:
            if action=='forget_key':
                c.execute('DELETE FROM ai_keys WHERE provider=?',(provider,)); keys.pop(provider,None)
            elif key:
                c.execute('INSERT INTO ai_keys VALUES (?,?) ON CONFLICT(provider) DO UPDATE SET api_key=excluded.api_key',(provider,key)); keys[provider]=key
        config={'provider':provider,'model':model,'endpoint':endpoint,'api_key':keys.get(provider,'')}
        if action=='models':
            try: models=list_models(config)
            except ValueError as exc: error=str(exc)
            else:
                if not models: error='Connected, but no models were found.'
                elif model not in models: form['model']=models[0]
        elif action=='save':
            if not MODEL_ID.fullmatch(model): error='Choose a model.'
            else:
                with closing(db()) as c,c:
                    c.execute('INSERT INTO ai_config VALUES (1,?,?,?) ON CONFLICT(id) DO UPDATE SET provider=excluded.provider,model=excluded.model,endpoint=excluded.endpoint',(provider,model,endpoint or None))
                return redirect('/settings/ai?saved=1')
    message='Saved. AI suggestions are now available when you draft from a recording.' if request.args.get('saved') else 'AI drafting is turned off.' if request.args.get('off') else None
    return render_template("ai_settings.html",saved=saved,form=form,models=models,found=found,message=message,error=error,providers=PROVIDERS,
        key_hint={p:'••••'+k[-4:] for p,k in keys.items()},env_keys={p:bool(v[3] and os.getenv(v[3])) for p,v in PROVIDERS.items()})


def load_exceptions(c, revision):
    row=c.execute('SELECT rules FROM revision_exceptions WHERE revision=?',(revision,)).fetchone()
    return json.loads(row[0]) if row else []


def parse_exceptions(form, keys):
    indices=form.getlist('exception_step')
    conditions=form.getlist('exception_condition')
    actions=form.getlist('exception_action')
    if not len(indices)==len(conditions)==len(actions)<=3:
        raise ValueError('At most three complete exception rows are allowed.')
    rules=[]
    seen=set()
    for raw,condition,action in zip(indices,conditions,actions):
        condition=condition.strip(); action=action.strip()
        if not raw and not condition and not action: continue
        if raw not in keys or not 1<=len(condition)<=200 or not 1<=len(action)<=500 or not condition.isprintable() or not action.isprintable():
            raise ValueError('Each exception needs a step that still exists, a condition and an action, each on a single line.')
        key=(keys.index(raw),condition.casefold())
        if key in seen: raise ValueError('Two exceptions on the same step have the same condition.')
        seen.add(key); rules.append([key[0],condition,action])
    return sorted(rules,key=lambda r:r[0])

# --- administration -----------------------------------------------------------------------------------
@app.get('/admin')
def admin():
    with closing(db()) as c:
        config=load_ai_config(c)
        count=lambda sql: c.execute(sql).fetchone()[0]
        facts=[('Procedures staff can see',len(current_revisions(c))),('Recordings',count('SELECT COUNT(*) FROM recordings')),
               ('Media storage used',f"{library_size(c)/1048576:.1f} of {MAX_LIBRARY//1048576} MiB")]
        for label,table in (('transcription','transcription_jobs'),('video','video_jobs')):
            jobs=dict(c.execute(f'SELECT status,COUNT(*) FROM {table} GROUP BY status').fetchall())
            facts.append((f'{label.capitalize()} jobs',f"{jobs.get('queued',0)} queued, {jobs.get('running',0)} running, {jobs.get('failed',0)} failed"))
        facts.append(('Background worker','Running' if worker_seen(c) else 'Not running'))
        jobs=count('SELECT COUNT(*) FROM jobs')
        people=count('SELECT COUNT(*) FROM users WHERE active=1')
    return render_template('admin.html',model=(PROVIDERS[config['provider']][0]+' · '+config['model']) if config else 'Off',facts=facts,people=people,jobs=jobs,storage_state=storage_state())

def storage_state():
    missing=storage.missing()
    return 'on' if not missing else 'off' if len(missing)==len(storage.SETTINGS) else 'partial'

@app.route('/admin/storage', methods=['GET','POST'])
def storage_page():
    origin=request.host_url.rstrip('/')
    if os.getenv('VERCEL')=='1': origin='https://'+request.host
    results=storage.check(origin) if request.method=='POST' and storage.configured() else None
    return render_template('storage.html',state=storage_state(),missing=storage.missing(),results=results,rules=json.dumps(storage.cors_rules(origin),indent=2),bucket=storage.bucket())

@app.get('/admin/backup')
def backup_page():
    return render_template('backup.html')

@app.post('/admin/backup')
def backup_download():
    with closing(db()) as c:
        out=backup.create(c,include_media=bool(request.form.get('media')))
    response=send_file(out,mimetype='application/zip',as_attachment=True,download_name=time.strftime('training-studio-backup-%Y-%m-%d.zip',time.gmtime()),max_age=0)
    response.headers['Cache-Control']='no-store'
    return response

@app.post('/admin/restore')
def restore():
    upload=request.files.get('backup')
    if request.form.get('confirm','').strip().upper()!='REPLACE': abort(400,'Type REPLACE to confirm. Nothing was changed.')
    if not upload or not upload.filename: abort(400,'Choose a backup file. Nothing was changed.')
    try:
        with closing(db()) as c,c:
            database.begin_write(c)
            backup.restore(c,upload.stream)
    except ValueError as exc: abort(400,f'{exc} Nothing was changed.')
    session.clear()
    return redirect('/login')

# --- help ---------------------------------------------------------------------------------------------
@app.get('/help')
def help_index():
    level=ROLES[g.user['role']][0]
    return render_template('help.html',topics=[t for t in TOPICS if t[2]<=level],slug=None,body=None)

@app.get('/help/<slug>')
def help_topic(slug):
    level=ROLES[g.user['role']][0]
    topics=[t for t in TOPICS if t[2]<=level]
    if slug not in {t[0] for t in topics}: abort(404)
    return render_template('help.html',topics=topics,slug=slug,body=topic_html(slug))
