import csv, hashlib, hmac, io, json, os, re, secrets, time
from contextlib import closing
from datetime import date, timedelta
from pathlib import PurePath
import database
import backup
import changes
import mailer
import media
import renderers
import storage
import twofactor
from drafting import cues_from_transcript
from ai_drafting import suggest, list_models, scan_local, PROVIDERS
from help_center import TOPICS, HELP_FOR, topic_html
from werkzeug.exceptions import HTTPException
from werkzeug.security import generate_password_hash, check_password_hash
from flask import Flask, request, redirect, abort, render_template, Response, session, send_file, g
from flask.sessions import SecureCookieSessionInterface
VERSION = '1.0.0-rc.1'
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
PUBLIC = {'health', 'daily_tasks', 'login', 'login_code', 'setup', 'static', 'brand_asset', 'forgot', 'choose_password'}
ACCESS = {**dict.fromkeys(('index', 'training', 'procedure', 'complete', 'export', 'help_index', 'help_topic', 'account', 'two_factor', 'logout', 'handbook', 'step_photo'), 0),
          **dict.fromkeys(('draft', 'samples', 'edit_revision', 'recordings', 'recording_download', 'recording_delete', 'recording_transcript',
                           'upload_start', 'upload_finish', 'paste_transcript', 'source_draft', 'training_records', 'training_csv', 'request_video', 'remind'), 1)}
# Every endpoint missing from PUBLIC and ACCESS is admin-only, so a new route is private by default.

PHOTO_REQUEST = 24 * 1024 * 1024
def photo_limit():
    """Bytes of photos the browser may send at once. Vercel refuses requests over 4.5 MB before they reach the app."""
    return 4_000_000 if os.getenv('VERCEL') == '1' else PHOTO_REQUEST - 2 * 1024 * 1024

def two_factor_required(c):
    """Whether every admin has to use two-factor sign-in."""
    return bool(c.execute('SELECT 1 FROM sign_in_rules WHERE admin_two_factor=1').fetchone())

@app.context_processor
def page_context():
    with closing(db()) as c:
        brand = current_brand(c)
        assets = {k for (k,) in c.execute('SELECT kind FROM brand_assets WHERE brand=?',(brand[0],))}
    user = g.get('user')
    return {'csrf': csrf, 'brand': brand, 'brand_assets': assets, 'user': user, 'level': ROLES[user['role']][0] if user else -1,
            'roles': ROLES, 'hosted': os.getenv('VERCEL') == '1', 'help_slug': HELP_FOR.get(request.endpoint), 'cue_label': renderers.cue_label, 'source_label': renderers.source_label}

@app.before_request
def protect():
    g.user = None
    if request.endpoint in (None, 'static', 'health', 'brand_asset', 'daily_tasks'):
        return
    if session.get('uid'):
        with closing(db()) as c:
            row = c.execute('SELECT id,username,name,role,version,must_change FROM users WHERE id=? AND active=1', (session['uid'],)).fetchone()
            must_protect = bool(row) and row[3] == 'admin' and two_factor_required(c) and not twofactor.is_on(c, row[0])
        if row and row[4] == session.get('sv'):
            g.user = dict(zip(('id', 'username', 'name', 'role', 'version', 'must_change'), row), must_protect=must_protect)
        else:
            session.clear()
    allowed = bool(g.user) and ROLES[g.user['role']][0] >= ACCESS.get(request.endpoint, 2)
    if allowed and request.endpoint == 'recordings' and request.method == 'POST':
        request.max_content_length = 51 * 1024 * 1024
    if allowed and request.endpoint in ('edit_revision', 'source_draft') and request.method == 'POST':
        request.max_content_length = PHOTO_REQUEST
        request.max_form_memory_size, request.max_form_parts = 2 * 1024 * 1024, 20000  # a long transcript has two or three fields per line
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
    if g.user['must_protect'] and request.endpoint not in ('two_factor', 'account', 'revoke_sessions', 'logout'):
        return redirect('/account/two-factor')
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
            needs_code = ok and twofactor.is_on(c, row[0])
            if ok:
                for key, _ in keys: c.execute('DELETE FROM login_attempts WHERE key=?',(key,))
            elif not locked:
                record_failure(c, now, keys)
        if locked:
            return render_template("auth.html",heading='Sign in',message='Too many failed sign-ins. Try again in 15 minutes.',setup=False,mail=mail_on()),429
        if ok:
            session.clear()
            if needs_code:
                session['pending'], session['pending_sv'], session['pending_at'] = row[0], row[2], now
                return redirect('/login/code')
            session['uid'], session['sv'] = row[0], row[2]
            return redirect('/')
        return render_template("auth.html",heading='Sign in',message='That email and password don\'t match an active account.',setup=False,mail=mail_on()),401
    return render_template("auth.html",heading='Sign in',message='Your password is saved. Sign in with it.' if request.args.get('saved') else '',setup=False,mail=mail_on())

CODE_SECONDS = 10 * 60  # time to enter a code after the password

def spend_code(c, user, typed, now):
    """'ok', 'wrong' or 'locked'. Wrong codes have their own limit, which a correct password doesn't reset."""
    keys = [(f'code:{user}', 5)]
    if login_locked(c, now, keys): return 'locked'
    if twofactor.use_code(c, user, typed):
        c.execute('DELETE FROM login_attempts WHERE key=?', (keys[0][0],))
        return 'ok'
    record_failure(c, now, keys)
    return 'wrong'

CODE_ERRORS = {'wrong': 'That code didn\'t work. Codes change every 30 seconds and work once, so try the next one. If it keeps failing, check that your phone sets its time automatically.',
               'locked': 'Too many wrong codes. Try again in 15 minutes.'}

@app.route('/login/code', methods=['GET','POST'])
def login_code():
    if g.user: return redirect('/')
    now, user, result = int(time.time()), session.get('pending'), None
    if not user or now > session.get('pending_at', 0) + CODE_SECONDS:
        session.clear()
        return redirect('/login')
    with closing(db()) as c, c:
        if request.method == 'POST': database.begin_write(c)
        row = c.execute('SELECT version FROM users WHERE id=? AND active=1', (user,)).fetchone()
        current = bool(row) and row[0] == session.get('pending_sv') and twofactor.is_on(c, user)
        if current and request.method == 'POST': result = spend_code(c, user, request.form.get('code',''), now)
    if not current:  # the account changed since the password was entered
        session.clear()
        return redirect('/login')
    if result == 'ok':
        session.clear()
        session['uid'], session['sv'] = user, row[0]
        return redirect('/')
    return render_template('login_code.html', error=CODE_ERRORS.get(result)), {None: 200, 'wrong': 401, 'locked': 429}[result]

@app.route('/account/two-factor', methods=['GET','POST'])
def two_factor():
    """Any admin can turn it on. Someone who stops being an admin keeps it until they turn it off."""
    user, now, error, context = g.user['id'], int(time.time()), None, {}
    with closing(db()) as c, c:
        if request.method == 'POST': database.begin_write(c)
        on, brand, action = twofactor.is_on(c, user), current_brand(c), request.form.get('action')
        if not on and g.user['role'] != 'admin': abort(403, 'Two-factor sign-in is for admin accounts.')
        stage = 'on' if on else 'off'
        if request.method == 'POST':
            if action not in (('codes', 'off') if on else ('start', 'confirm')): abort(409, 'This page was out of date. Open My account and try again.')
            keys = [(f'code:{user}', 5)]
            stored = c.execute('SELECT password_hash FROM users WHERE id=?', (user,)).fetchone()[0]
            if login_locked(c, now, keys): error = 'Too many wrong tries. Try again in 15 minutes.'
            elif action != 'confirm' and not check_password_hash(stored, request.form.get('password','')):
                record_failure(c, now, keys); error = 'Current password is incorrect.'
            elif action == 'start':
                twofactor.disable(c, user)
                c.execute('INSERT INTO two_factor(user_id,secret) VALUES (?,?)', (user, twofactor.new_secret())); stage = 'setup'
            elif action == 'confirm':
                stage = 'setup'
                if not c.execute('SELECT 1 FROM two_factor WHERE user_id=?', (user,)).fetchone(): abort(409, 'This page was out of date. Open My account and try again.')
                if twofactor.use_code(c, user, request.form.get('code',''), recovery=False): stage, context, g.user['must_protect'] = 'codes', {'codes': twofactor.enable(c, user), 'fresh': True}, False
                else: error = CODE_ERRORS['wrong']  # not counted: the secret is on this very page
            else:
                result = spend_code(c, user, request.form.get('code',''), now)
                if result != 'ok': error = CODE_ERRORS[result]
                elif action == 'codes': stage, context = 'codes', {'codes': twofactor.replace_recovery_codes(c, user), 'fresh': False}
                else: twofactor.disable(c, user); stage = 'off'
            if not error and action in ('confirm', 'off'):  # end this person's other sessions, but not this one
                session['sv'] = c.execute('UPDATE users SET version=version+1 WHERE id=? RETURNING version', (user,)).fetchone()[0]
        if stage == 'setup':
            secret = c.execute('SELECT secret FROM two_factor WHERE user_id=?', (user,)).fetchone()[0]
            uri = twofactor.setup_uri(secret, brand[2], g.user['username'])
            context = {'qr': twofactor.qr_svg(uri), 'uri': uri, 'key': ' '.join(secret[n:n + 4] for n in range(0, len(secret), 4))}
        if stage == 'on': context = {'left': c.execute('SELECT COUNT(*) FROM recovery_codes WHERE user_id=?', (user,)).fetchone()[0]}
        required = g.user['role'] == 'admin' and two_factor_required(c)
    if request.method == 'POST' and action == 'off' and not error: return redirect('/account/two-factor' if required else '/account')
    response = app.make_response((render_template('two_factor.html', stage=stage, error=error, required=required, **context), 400 if error else 200))
    response.headers['Cache-Control'] = 'no-store'
    return response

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
    with closing(db()) as c: protected = twofactor.is_on(c, g.user['id'])
    return render_template('account.html', error=error, protected=protected), 400 if error else 200

@app.post('/account/sessions/revoke')
def revoke_sessions():
    with closing(db()) as c, c:
        c.execute('UPDATE users SET version=version+1 WHERE id=?', (g.user['id'],))
    session.clear()
    return redirect('/login')
ACCESS['revoke_sessions'] = 0

# --- email: invitations and password links ----------------------------------------------------------------
INVITE_HOURS, RESET_HOURS = 7 * 24, 1

def mail_on():
    with closing(db()) as c: return bool(mailer.load(c))

def token_hash(token): return hashlib.sha256(token.encode()).hexdigest()

def password_link(c, config, user, hours):
    """A new single-use link. Only a hash of it is stored. The address comes from settings, never from the request."""
    token, now = secrets.token_urlsafe(32), int(time.time())
    c.execute('DELETE FROM password_links WHERE user_id=? OR expires_at<=?', (user, now))
    c.execute('INSERT INTO password_links VALUES (?,?,?)', (token_hash(token), user, now + hours * 3600))
    return f'{config["site_url"]}/password/{token}'

def invitation(brand, name, link):
    return (f'Your {brand[2]} account', f'Hello {name},\n\n{brand[1]} has set up an account for you, so you can read and sign off your training.\n\n'
            f'Choose your password here:\n{link}\n\nThe link works once, for 7 days. If it has expired, ask your manager for a new one.')

@app.route('/forgot', methods=['GET','POST'])
def forgot():
    with closing(db()) as c: config, brand = mailer.load(c), current_brand(c)
    if not config: return redirect('/login')
    error = None
    if request.method == 'POST':
        username, now = request.form.get('username','').strip().lower(), int(time.time())
        keys, message = [('forgot-ip:' + client_ip(), 5), ('forgot:' + username[:80], 3)], None
        with closing(db()) as c, c:
            database.begin_write(c)
            locked = login_locked(c, now, keys)
            if not locked:
                record_failure(c, now, keys)
                row = c.execute('SELECT id,name FROM users WHERE username=? AND active=1', (username,)).fetchone()
                if row:
                    link = password_link(c, config, row[0], RESET_HOURS)
                    message = (username, f'Reset your {brand[2]} password', f'Hello {row[1]},\n\nChoose a new password here:\n{link}\n\nThe link works once, for one hour. If you didn\'t ask for this, ignore this message; your password stays the same.')
        if locked: error = 'Too many requests. Try again in 15 minutes.'
        else:
            try: mailer.send(config, brand[1], [message] if message else [])  # connects either way, so timing doesn't reveal who has an account
            except mailer.MailError: error = 'The message could not be sent right now. Ask an admin to reset your password.'
        if not error: return render_template('password.html', heading='Check your email', message='If that address has an account, a link to choose a new password is on its way. It works for one hour.', form=None)
    return render_template('password.html', heading='Reset your password', message='Enter the email you sign in with and we\'ll send you a link.', form='email', error=error), 400 if error else 200

@app.route('/password/<token>', methods=['GET','POST'])
def choose_password(token):
    error, now = None, int(time.time())
    with closing(db()) as c, c:
        if request.method == 'POST': database.begin_write(c)
        row = c.execute('SELECT u.id,u.username FROM password_links l JOIN users u ON u.id=l.user_id WHERE l.token=? AND l.expires_at>? AND u.active=1', (token_hash(token), now)).fetchone()
        if row and request.method == 'POST':
            password = request.form.get('new_password','')
            if not 12 <= len(password) <= 256: error = 'Use a password of 12 to 256 characters.'
            else:
                c.execute('UPDATE users SET password_hash=?,must_change=0,version=version+1 WHERE id=?', (generate_password_hash(password), row[0]))
                c.execute('DELETE FROM password_links WHERE user_id=?', (row[0],))
                c.execute('DELETE FROM login_attempts WHERE key=?', ('account:' + row[1],))
    if row and request.method == 'POST' and not error:
        session.clear()
        return redirect('/login?saved=1')
    if row: body, code = render_template('password.html', heading='Choose your password', message=f'This is for {row[1]}.', form='password', error=error), 400 if error else 200
    else: body, code = render_template('password.html', heading='This link no longer works', message='It has expired, was already used, or was replaced by a newer one. Ask for a new link.', form=None), 404
    response = app.make_response((body, code))
    response.headers['Referrer-Policy'], response.headers['Cache-Control'] = 'no-referrer', 'no-store'
    return response

def site_origin():
    return 'https://' + request.host if os.getenv('VERCEL') == '1' else request.host_url.rstrip('/')

@app.route('/admin/email', methods=['GET','POST'])
def mail_settings():
    with closing(db()) as c: saved, brand = mailer.load(c), current_brand(c)
    error = message = None
    form = saved or {'host': '', 'port': 587, 'username': '', 'sender': '', 'site_url': site_origin(), 'auto': 0}
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'off':
            with closing(db()) as c, c:
                c.execute('DELETE FROM mail_config'); c.execute('DELETE FROM password_links'); c.execute("DELETE FROM task_runs WHERE name='reminders'")
            return redirect('/admin/email')
        if action == 'test':
            try: refused = mailer.send(saved, brand[1], [(g.user['username'], f'Test from {brand[2]}', f'Email from {brand[2]} works.\n\n{saved["site_url"] if saved else ""}')])
            except mailer.MailError as exc: error = str(exc)
            else:
                if refused: error = f'The mail server refused {g.user["username"]}.'
                else: message = f'Test sent to {g.user["username"]}. Check that it arrived, and look in the spam folder too.'
        elif action == 'save':
            text = {k: request.form.get(k,'').strip() for k in ('host', 'username', 'sender', 'site_url')}
            form = {**text, 'site_url': text['site_url'].rstrip('/'), 'port': request.form.get('port', type=int), 'auto': int(bool(request.form.get('auto')))}
            # A saved password is only ever sent to the server it was entered for.
            keep = saved['password'] if saved and (saved['host'], saved['username']) == (form['host'], form['username']) else ''
            password = request.form.get('password','').replace(' ', '') if form['host'].endswith('gmail.com') else request.form.get('password','')
            password = password or keep
            if not re.fullmatch(r'[A-Za-z0-9.-]{1,200}', form['host']): error = 'Enter the mail server name, such as smtp.example.com.'
            elif not form['port'] or not 1 <= form['port'] <= 65535: error = 'Enter the port, usually 587 or 465.'
            elif not re.fullmatch(r'[^\s@<>,;"]{1,64}@[^\s@<>,;"]{1,190}', form['sender']) or not form['sender'].isascii(): error = 'Enter the address messages come from.'
            elif not re.fullmatch(r'https?://[^\s/?#@]{1,200}', form['site_url']): error = 'Enter this site\'s address without anything after the name, such as https://training.example.com.'
            elif len(form['username']) > 200 or len(password) > 500 or not form['username'].isprintable() or not password.isprintable(): error = 'Check the user name and password.'
            elif form['username'] and not password: error = 'Enter the password for this mail server.'
            else:
                with closing(db()) as c, c:
                    database.begin_write(c)
                    c.execute('DELETE FROM mail_config')
                    c.execute("DELETE FROM task_runs WHERE name='reminders'")  # an earlier problem may be fixed now
                    c.execute('INSERT INTO mail_config VALUES (1,?,?,?,?,?,?,?)', (form['host'], form['port'], form['username'], password if form['username'] else '', form['sender'], form['site_url'], form['auto']))
                return redirect('/admin/email?saved=1')
    if request.args.get('saved') and not error and not message: message = 'Saved. Send yourself a test message to check it.'
    with closing(db()) as c: problem = reminder_problem(c)
    return render_template('email.html', problem=problem, saved=saved, form=form, error=error, message=message), 400 if error else 200

@app.route('/admin/people', methods=['GET','POST'])
def people():
    error = temporary = invite = None
    with closing(db()) as c: config = mailer.load(c)
    if request.method == 'POST':
        action, role = request.form.get('action'), request.form.get('role','staff')
        if role not in ROLES or action not in ('add', 'role', 'reset', 'invite', 'deactivate', 'activate', 'two_factor_off') or (action == 'invite' and not config): abort(400)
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
                    if config and request.form.get('invite'): invite = (username, name, password_link(c, config, i, INVITE_HOURS))
            else:
                target = request.form.get('user','')
                row = c.execute('SELECT id,username,name,active FROM users WHERE id=?', (int(target),)).fetchone() if target.isascii() and target.isdigit() and len(target) < 10 else None
                if not row: abort(404)
                if row[0] == g.user['id']: error = 'You can\'t change your own access here. Use My account, or ask another admin.'
                elif action == 'role': c.execute('UPDATE users SET role=?,version=version+1 WHERE id=?', (role, row[0]))
                elif action == 'invite':
                    if not row[3]: abort(400)
                    invite = (row[1], row[2], password_link(c, config, row[0], INVITE_HOURS))
                elif action == 'two_factor_off':
                    twofactor.disable(c, row[0])
                    c.execute('UPDATE users SET version=version+1 WHERE id=?', (row[0],))
                    c.execute('DELETE FROM login_attempts WHERE key=?', (f'code:{row[0]}',))
                elif action == 'reset':
                    c.execute('UPDATE users SET password_hash=?,must_change=1,version=version+1 WHERE id=?', (generate_password_hash(password), row[0]))
                    c.execute('DELETE FROM login_attempts WHERE key=?', ('account:' + row[1],))
                    temporary = (row[1], password)
                else:
                    c.execute('UPDATE users SET active=?,version=version+1 WHERE id=?', (int(action == 'activate'), row[0]))
                    c.execute('DELETE FROM password_links WHERE user_id=?', (row[0],))
                    if action == 'activate': start_clock(c, 'user', row[0])
        if invite:
            with closing(db()) as c: brand = current_brand(c)
            try: failed = mailer.send(config, brand[1], [(invite[0], *invitation(brand, *invite[1:]))]) and 'The mail server refused that address.'
            except mailer.MailError as exc: failed = str(exc)
            if not failed: return redirect(f'/admin/people?invited={row[0] if action == "invite" else i}')
            error = f'The email was not sent. {failed}' + (' The account was added; use the temporary password below.' if temporary else '')
        if not error and not temporary: return redirect('/admin/people')
    with closing(db()) as c:
        rows = c.execute('SELECT id,name,username,role,active,must_change,(SELECT COUNT(*) FROM two_factor t WHERE t.user_id=users.id AND t.confirmed=1) FROM users ORDER BY active DESC,lower(name)').fetchall()
        invited = c.execute('SELECT username FROM users WHERE id=?', (request.args.get('invited', type=int),)).fetchone()
        jobs, held = c.execute('SELECT id,name FROM jobs ORDER BY lower(name)').fetchall(), job_names(c, 'user')
        required, own = two_factor_required(c), twofactor.is_on(c, g.user['id'])
    missing = sum(role == 'admin' and active and not protected for _, _, _, role, active, _, protected in rows)
    response = app.make_response(render_template('people.html', required=required, own=own, missing=missing, rows=rows, jobs=jobs, held=held, error=error, temporary=temporary, mail=bool(config), invited=invited[0] if invited and not error else None))
    response.headers['Cache-Control'] = 'no-store'
    return response, 400 if error else 200

@app.post('/admin/people/two-factor')
def require_two_factor():
    """Admins without it can only reach their account and the page that sets it up, from their next click."""
    on = request.form.get('require')
    if on not in ('0', '1'): abort(400)
    with closing(db()) as c, c:
        database.begin_write(c)
        if on == '1' and not twofactor.is_on(c, g.user['id']): abort(409, 'Set up two-factor sign-in on your own account first. Then you can require it from the other admins.')
        c.execute('INSERT INTO sign_in_rules VALUES (1,?) ON CONFLICT(id) DO UPDATE SET admin_two_factor=excluded.admin_two_factor', (int(on),))
    return redirect('/admin/people')

# --- jobs -----------------------------------------------------------------------------------------------
JOB_LINKS = {'user': 'user_jobs', 'procedure': 'procedure_jobs'}

def start_clock(c, kind, item, job=0):
    """Remember when a person or procedure joined a job, so nobody is overdue for something they just got."""
    c.execute('INSERT INTO job_dates VALUES (?,?,?,?) ON CONFLICT(kind,item,job_id) DO UPDATE SET since=excluded.since', (kind, item, job, utc_now()))

def utc_now(): return time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime())

def job_names(c, kind):
    """{user or procedure id: [job names]}; ids without a job are absent."""
    grouped = {}
    for i, name in c.execute(f'SELECT l.{kind}_id,j.name FROM {JOB_LINKS[kind]} l JOIN jobs j ON j.id=l.job_id ORDER BY lower(j.name)'):
        grouped.setdefault(i, []).append(name)
    return grouped

def job_links(c):
    """({person: {jobs}}, {procedure: {jobs}})"""
    held, needed = {}, {}
    for kind, target in (('user', held), ('procedure', needed)):
        for i, job in c.execute(f'SELECT {kind}_id,job_id FROM {JOB_LINKS[kind]}'): target.setdefault(i, set()).add(job)
    return held, needed

def assignments(c):
    """A function telling whether a procedure applies to a person: no job means everyone, otherwise a shared job is needed."""
    held, needed = job_links(c)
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
                    has = {i for (i,) in c.execute(f'SELECT {kind}_id FROM {table} WHERE job_id=?', (job,)).fetchall()}
                    for i in known:
                        if str(i) not in listed or (i in has) == (str(i) in ticked): continue
                        if i in has:
                            c.execute(f'DELETE FROM {table} WHERE {kind}_id=? AND job_id=?', (i, job))
                            if kind == 'procedure': start_clock(c, kind, i)  # it may now apply to everyone
                        else:
                            c.execute(f'INSERT INTO {table} VALUES (?,?)', (i, job))
                            start_clock(c, kind, i, job)
            else:
                for (p,) in c.execute('SELECT procedure_id FROM procedure_jobs WHERE job_id=?', (job,)).fetchall(): start_clock(c, 'procedure', p)
                for table in (*JOB_LINKS.values(), 'job_dates'): c.execute(f'DELETE FROM {table} WHERE job_id=?', (job,))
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

def cue_groups(raw):
    """Source cues per step as lists. Older revisions stored one bare cue, or null, for each step."""
    return [[] if not entry else [entry] if isinstance(entry[0], str) else entry for entry in raw]

def photo_ids(c, revision, steps):
    """Photo ids per step as lists. Older revisions stored one bare id, or null, for each step."""
    row = c.execute('SELECT photos FROM revision_photos WHERE revision=?', (revision,)).fetchone()
    return [[] if not entry else [entry] if isinstance(entry, int) else entry for entry in json.loads(row[0])] if row else [[] for _ in range(steps)]

MAX_PHOTOS = 4  # per step

def read_photos(allowed=None):
    """{step key: [JPEG bytes]} from this request's photo_<key> fields. Fields for other keys are ignored."""
    chosen = {}
    for field, upload in request.files.items(multi=True):
        key = field[6:] if field.startswith('photo_') else None
        if key is None or not upload.filename or (allowed is not None and key not in allowed): continue
        chosen.setdefault(key, []).append(upload)
    if len(chosen) > MAX_STEPS or any(len(files) > MAX_PHOTOS for files in chosen.values()): abort(400, f'A step can have up to {MAX_PHOTOS} photos.')
    try: return {key: [media.photo(upload.stream.read()) for upload in files] for key, files in chosen.items()}
    except ValueError as exc: abort(415, str(exc))

def save_photos(c, uploads):
    """Store them and return {step key: [photo ids]}."""
    size = sum(len(data) for files in uploads.values() for data in files)
    if size and library_size(c) + size > MAX_LIBRARY: abort(413, 'The library is full (500 MiB). Delete recordings you no longer need.')
    return {key: [c.execute('INSERT INTO photos(data) VALUES (?) RETURNING id', (data,)).fetchone()[0] for data in files] for key, files in uploads.items()}

def load_snapshot(c, revision, approved_only=True, photos=True):
    row = c.execute('SELECT title,steps,approved FROM revisions WHERE id=?', (revision,)).fetchone()
    if not row or (approved_only and not row[2]): return None
    source = c.execute('SELECT recording,cues FROM revision_sources WHERE revision=?', (revision,)).fetchone()
    if row[2]:
        brand = c.execute('SELECT id,organization,portal,primary_color FROM brands WHERE id=COALESCE((SELECT brand FROM approval_brands WHERE revision=?),1)', (revision,)).fetchone()
    else: brand = current_brand(c)
    logo = c.execute("SELECT data FROM brand_assets WHERE brand=? AND kind='logo'", (brand[0],)).fetchone()
    approval = c.execute('SELECT a.approved_at,u.name FROM approvals a JOIN users u ON u.id=a.user_id WHERE a.revision=?', (revision,)).fetchone()
    steps = json.loads(row[1])
    ids, pictures = photo_ids(c, revision, len(steps)), {}
    for i in {i for step in ids for i in step}:  # a backup without media leaves photos empty; treat those as absent
        found = c.execute('SELECT data FROM photos WHERE id=? AND length(data)>0' if photos else 'SELECT 1 FROM photos WHERE id=? AND length(data)>0', (i,)).fetchone()
        if found: pictures[i] = bytes(found[0]) if photos else b''
    ids = [[i for i in step if i in pictures] for step in ids]
    return {'revision': revision, 'title': row[0], 'steps': steps, 'photo_ids': ids, 'photos': [[pictures[i] for i in step] for step in ids] if photos and pictures else [], 'approved': bool(row[2]), 'exceptions': load_exceptions(c, revision),
            'recording': source[0] if source else None, 'sources': cue_groups(json.loads(source[1])) if source else None, 'brand': tuple(brand),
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
    find, state, job = request.args.get('q','').strip()[:100], request.args.get('state',''), request.args.get('job','')
    with closing(db()) as c:
        rows, audience = register(c), job_names(c, 'procedure')
        job_rows = [name for (name,) in c.execute('SELECT name FROM jobs ORDER BY lower(name)')]
        steps = [('Set your campground name, color and logo', '/branding', current_brand(c)[0] > 1),
                 ('Write your first procedure', '#new-procedure', bool(rows)),
                 ('Approve it so staff can see it', '/help/writing-procedures', any(r['current'] for r in rows)),
                 ('Add the people you are training', '/admin/people', c.execute('SELECT COUNT(*) FROM users').fetchone()[0] > 1)] if g.user['role'] == 'admin' else []
    def wanted(item):
        text = ' '.join([item['latest']['title'], *item['latest']['steps']]).casefold()
        return (all(word in text for word in find.casefold().split()) and (not job or (job == '-' and item['id'] not in audience) or job in audience.get(item['id'], []))
                and (state != 'pending' or not item['latest']['approved']) and (state != 'approved' or item['current']))
    shown = [item for item in rows if wanted(item)]
    return render_template("dashboard.html", rows=rows, shown=shown, find=find, state=state, job=job, jobs=job_rows, audience=audience, guide=steps if any(not done for *_, done in steps) else [])

def insert_revision(c, title, steps, rules=(), procedure=None, parent=None, source=None, photos=()):
    revision = c.execute('INSERT INTO revisions(title,steps) VALUES (?,?) RETURNING id', (title, json.dumps(steps))).fetchone()[0]
    c.execute('INSERT INTO revision_history VALUES (?,?,?)', (revision, procedure or revision, parent))
    if rules: c.execute('INSERT INTO revision_exceptions VALUES (?,?)', (revision, json.dumps(rules)))
    if source: c.execute('INSERT INTO revision_sources VALUES (?,?,?)', (revision, *source))
    if any(photos): c.execute('INSERT INTO revision_photos VALUES (?,?)', (revision, json.dumps(photos)))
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
            [[1, 'the assigned site is occupied or the power is out', 'Assign another site of the same type and update the booking.', 1], [4, 'the booking has no phone number', 'Call the on-duty manager for instructions.']]),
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
        if request.form.get('restore'):
            c.execute('DELETE FROM archived_procedures WHERE procedure_id=?', (p,))
            start_clock(c, 'procedure', p)
        else: c.execute('INSERT INTO archived_procedures VALUES (?) ON CONFLICT DO NOTHING', (p,))
    return redirect('/')

@app.post('/procedures/<int:p>/due')
def set_due(p):
    raw = request.form.get('days','').strip()
    days = int(raw) if raw.isascii() and raw.isdigit() and len(raw) < 4 else 0
    if raw and not 1 <= days <= 365: abort(400, 'Enter a number of days from 1 to 365, or leave it empty for no due date.')
    with closing(db()) as c, c:
        database.begin_write(c)
        known = [i for (i,) in c.execute('SELECT DISTINCT procedure_id FROM revision_history').fetchall()]
        if p not in known: abort(404)
        for i in known if request.form.get('all') else [p]:
            if not days: c.execute('DELETE FROM training_due WHERE procedure_id=?', (i,))
            else:  # a new or changed rule counts from today, so it can't make anyone late at once
                c.execute('INSERT INTO training_due VALUES (?,?,?) ON CONFLICT(procedure_id) DO UPDATE SET days=excluded.days,since=excluded.since WHERE training_due.days<>excluded.days', (i, days, utc_now()))
    return redirect(f'/procedures/{p}?due=1#due')

@app.get('/revisions/<int:i>/photos/<int:n>')
@app.get('/revisions/<int:i>/photos/<int:n>/<int:k>')
def step_photo(i, n, k=1):
    with closing(db()) as c:
        if ROLES[g.user['role']][0] == 0 and i not in assigned_revisions(c, g.user['id']): abort(404)
        ids = photo_ids(c, i, 0)
        row = c.execute('SELECT data FROM photos WHERE id=?', (ids[n - 1][k - 1],)).fetchone() if 1 <= n <= len(ids) and 1 <= k <= len(ids[n - 1]) else None
    if not row or not len(row[0]): abort(404)
    response = send_file(io.BytesIO(bytes(row[0])), mimetype='image/jpeg', max_age=3600)
    response.headers['X-Content-Type-Options'], response.headers['Cache-Control'] = 'nosniff', 'private, max-age=3600'
    return response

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
        snap = load_snapshot(c, revision, approved_only=not level, photos=False) if revision else None
        if not snap: abort(404)
        # What to compare with: editors choose, or get the version staff had before. Staff get the last version they signed.
        approved = [i for (i,) in c.execute('SELECT r.id FROM revisions r JOIN revision_history h ON h.revision=r.id WHERE h.procedure_id=? AND r.approved=1 ORDER BY r.id DESC', (p,))]
        signed = {i for (i,) in c.execute('SELECT revision FROM completions WHERE user_id=?', (g.user['id'],))}
        chosen = request.args.get('compare', type=int) if level else None
        base = chosen if chosen in history and chosen != revision else next((i for i in approved if i < revision and (level or (i in signed and revision not in signed))), None)
        diff = changes.compare(load_snapshot(c, base, approved_only=False, photos=False), snap) if base else None
        due = c.execute('SELECT days FROM training_due WHERE procedure_id=?', (p,)).fetchone()
        mine = training_status(c)[1](g.user['id'], p) if revision == current and assigned else None
        done = c.execute('SELECT completed_at FROM completions WHERE user_id=? AND revision=?', (g.user['id'], revision)).fetchone()
        job = c.execute('SELECT status,error FROM video_jobs WHERE revision=?', (revision,)).fetchone()
        video = bool(c.execute('SELECT 1 FROM videos WHERE revision=?', (revision,)).fetchone())
        worker, audience = worker_seen(c), job_names(c, 'procedure').get(p, [])
    return render_template('procedure.html', diff=diff, base=base, history=history, chosen=bool(chosen), days=due[0] if due else None, mine=mine, assigned=assigned, audience=audience, p=p, snap=snap, current=current, latest=history[0], rules=renderers.rules_by_step(snap), afterwards=renderers.afterwards, done=done[0] if done else None, job=job, video=video, worker=worker)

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
    """Current procedures, and a function giving a person's (state, signed at, due date, late) for one of them.

    States are 'done', 'outdated' (signed an older revision) and 'todo'.
    """
    current = current_revisions(c)
    titles = dict(c.execute('SELECT id,title FROM revisions').fetchall())
    owner = dict(c.execute('SELECT revision,procedure_id FROM revision_history').fetchall())
    signed = {}
    for user, revision, when in c.execute('SELECT user_id,revision,completed_at FROM completions'):
        signed.setdefault((user, owner.get(revision)), {})[revision] = when
    rules = {p: (days, since) for p, days, since in c.execute('SELECT procedure_id,days,since FROM training_due')}
    approved = dict(c.execute('SELECT revision,approved_at FROM approvals').fetchall())
    created = dict(c.execute('SELECT id,created_at FROM users').fetchall())
    dates = {(kind, item, job): since for kind, item, job, since in c.execute('SELECT kind,item,job_id,since FROM job_dates')}
    held, needed = job_links(c)
    today = time.strftime('%Y-%m-%d', time.gmtime(time.time() - 12 * 3600))  # late only once the day is over everywhere
    def due(user, p):
        """Days count from the latest of: rule set, revision approved, person added or reactivated, job assigned."""
        if p not in rules: return None
        days, since = rules[p]
        starts = [since, created.get(user), approved.get(current[p]), dates.get(('user', user, 0)), dates.get(('procedure', p, 0))]
        shared = needed.get(p, set()) & held.get(user, set())
        if shared: starts.append(min(max(dates.get(('user', user, j), ''), dates.get(('procedure', p, j), '')) for j in shared))
        return (date.fromisoformat(max(filter(None, starts))[:10]) + timedelta(days=days)).isoformat()
    def status(user, p):
        seen = signed.get((user, p), {})
        if current[p] in seen: return 'done', seen[current[p]], None, False
        when = due(user, p)
        return ('outdated', max(seen.values())) + (when, bool(when) and when < today) if seen else ('todo', None, when, bool(when) and when < today)
    return sorted(((p, r, titles[r]) for p, r in current.items()), key=lambda row: row[2].casefold()), status

def assigned_revisions(c, user):
    applies = assignments(c)
    return {r for p, r in current_revisions(c).items() if applies(user, p)}

@app.get('/training')
def training():
    with closing(db()) as c:
        (procedures, status), applies = training_status(c), assignments(c)
    rows = [(p, r, title, *status(g.user['id'], p)) for p, r, title in procedures if applies(g.user['id'], p)]
    return render_template('training.html', rows=sorted(rows, key=lambda row: (row[3] == 'done', row[5] or '9999')), done=sum(row[3] == 'done' for row in rows))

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
    return procedures, [(name, username, role, [status(i, p) if applies(i, p) else ('na', None, None, False) for p, _, _ in procedures], held.get(i, [])) for i, name, username, role in users]

@app.get('/training/records')
def training_records():
    procedures, rows = training_matrix()
    late = sum(any(state[3] for state in row[3]) for row in rows)
    counts = [request.args.get(k, type=int) for k in ('sent', 'recent', 'refused')] if 'sent' in request.args else None
    return render_template('records.html', procedures=procedures, rows=rows, late=late, mail=mail_on(), counts=counts)

def send_reminders(auto=False):
    """Email everyone with unfinished training. Returns (sent, reminded recently, refused).

    Automatic runs only cover what is late or due within two days, at most every three days for each person.
    The button covers everything unfinished, at most once a day for each person.
    """
    now, soon = int(time.time()), time.strftime('%Y-%m-%d', time.gmtime(time.time() + 2 * 86400))
    with closing(db()) as c:
        config, brand = mailer.load(c), current_brand(c)
        if auto and not (config and config['auto']): return 0, 0, 0
        (procedures, status), applies = training_status(c), assignments(c)
        people = c.execute('SELECT id,name,username FROM users WHERE active=1').fetchall()
    if not config: raise mailer.MailError('Email is not set up.')
    messages, recent = {}, 0
    for i, name, address in people:
        items = [(due, late, state, title) for p, _, title in procedures if applies(i, p) for state, _, due, late in [status(i, p)] if state != 'done']
        if auto: items = [item for item in items if item[0] and item[0] <= soon]
        if not items: continue
        with closing(db()) as c, c:  # claim first, so the button and the worker can't both write to someone
            gap = 3 * 86400 if auto else 20 * 3600
            if not c.execute('INSERT INTO reminder_log VALUES (?,?) ON CONFLICT(user_id) DO UPDATE SET sent_at=excluded.sent_at WHERE reminder_log.sent_at<=? RETURNING user_id', (i, now, now - gap)).fetchone():
                recent += 1; continue
        lines = [f'- {title}' + (' (changed since you signed it off)' if state == 'outdated' else '') + (f': overdue since {due}' if late else f': due {due}' if due else '')
                 for due, late, state, title in sorted(items, key=lambda item: (item[0] or '9999', item[3].casefold()))]
        messages[i] = (address, f'Training to finish at {brand[1]}', f'Hello {name},\n\nThese procedures still need your sign-off:\n\n' + '\n'.join(lines) + f'\n\nRead them here:\n{config["site_url"]}/training')
    if not messages: return 0, recent, 0
    try: refused = mailer.send(config, brand[1], list(messages.values()))
    except mailer.MailError:
        with closing(db()) as c, c:
            for i in messages: c.execute('DELETE FROM reminder_log WHERE user_id=?', (i,))
        raise
    return len(messages) - len(refused), recent, len(refused)

def run_scheduled_reminders():
    """Send automatic reminders, if an admin turned them on. Returns (sent, problem), or None when there was nothing to do.

    At most one attempt an hour, so nobody can use the public address to keep signing in to the mail server.
    """
    now, sent, problem = int(time.time()), 0, ''
    with closing(db()) as c, c:
        config = mailer.load(c)
        if not (config and config['auto']): return None
        if not c.execute("INSERT INTO task_runs(name,ran_at) VALUES ('reminders',?) ON CONFLICT(name) DO UPDATE SET ran_at=excluded.ran_at WHERE task_runs.ran_at<=? RETURNING name", (now, now - 3600)).fetchone(): return None
    try: sent = send_reminders(auto=True)[0]
    except mailer.MailError as exc: problem = str(exc)
    except Exception:
        app.logger.exception('Automatic reminders failed'); problem = 'Something went wrong. The server log has the details.'
    with closing(db()) as c, c: c.execute("UPDATE task_runs SET error=? WHERE name='reminders'", (problem,))
    return sent, problem

def reminder_problem(c):
    row = c.execute("SELECT error FROM task_runs WHERE name='reminders'").fetchone()
    return row[0] if row and row[0] else None

@app.post('/training/remind')
def remind():
    try: sent, recent, refused = send_reminders()
    except mailer.MailError as exc: abort(409, f'{exc} No reminders were sent.')
    return redirect(f'/training/records?sent={sent}&recent={recent}&refused={refused}')

@app.get('/training/records.csv')
def training_csv():
    procedures, rows = training_matrix()
    def cell(v): return "'" + v if v[:1] in ('=', '+', '-', '@', '\t', '\r') else v  # stop spreadsheets running formulas
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(['Name', 'Email', 'Role', 'Jobs', 'Procedure', 'Current revision', 'Status', 'Signed off (UTC)', 'Due', 'Overdue'])
    for name, username, role, states, held in rows:
        for (_, revision, title), (state, when, due, late) in zip(procedures, states):
            if state == 'na': continue
            writer.writerow([cell(name), cell(username), ROLES[role][1], cell(', '.join(held)), cell(title), revision, {'done': 'Complete', 'outdated': 'Needs review of new revision', 'todo': 'Not started'}[state], when or '', due or '', 'Yes' if late else ''])
    return Response(out.getvalue(), mimetype='text/csv', headers={'Content-Disposition': 'attachment; filename=training-records.csv'})

# --- recordings and transcripts -----------------------------------------------------------------------
MAX_RECORDING = 50 * 1024 * 1024
MAX_LIBRARY = 500 * 1024 * 1024

MEDIA_SIZE = 'SELECT r.id,COALESCE(o.size,length(r.media)) AS size FROM recordings r LEFT JOIN recording_objects o ON o.recording=r.id'

def library_size(c):
    return sum(int(c.execute(sql).fetchone()[0]) for sql in (f'SELECT COALESCE(SUM(size),0) FROM ({MEDIA_SIZE}) sizes', 'SELECT COALESCE(SUM(length(data)),0) FROM photos'))

def recording_name(value):
    name = PurePath(value.replace(chr(92), '/')).name
    if not 1<=len(name)<=200 or any(ord(ch)<32 or ord(ch)==127 for ch in name): abort(400, 'Rename the file: its name is too long or has unusual characters.')
    if PurePath(name).suffix.lower() not in {'.wav','.mp3','.m4a','.mp4','.webm','.ogg','.flac'}: abort(415,'Use a WAV, MP3, M4A, MP4, WebM, OGG or FLAC file.')
    return name

NOT_MEDIA = 'That file isn\'t a recording this app can read, whatever its name says. Export it as MP3, M4A or WAV and try again. Nothing was added.'

def stored_object(c, i):
    """(key, size) for a recording in object storage, else None."""
    row = c.execute('SELECT bucket,key,size FROM recording_objects WHERE recording=?', (i,)).fetchone()
    if row and row[0] != storage.bucket(): raise storage.StorageError('This recording is in a storage bucket this server is not connected to.')
    return row[1:] if row else None

def load_media(i):
    with closing(db()) as c:
        found = stored_object(c, i)
        if not found:
            data = bytes(c.execute('SELECT media FROM recordings WHERE id=?', (i,)).fetchone()[0])
            found = None if data else stored_object(c, i)  # it may have been moved to the bucket between the two reads
            if not found: return data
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
    if not media.recording_type(storage.head(key, media.HEAD)):
        storage.delete(key)
        with closing(db()) as c, c: c.execute('DELETE FROM pending_uploads WHERE key=?', (key,))
        abort(415, NOT_MEDIA)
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
        if not media.recording_type(data[:media.HEAD]): abort(415,NOT_MEDIA)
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
    if request.method=='POST' and saved:
        if 'transcript' not in request.form: return redirect(request.path)
        body=transcript_text()
        with closing(db()) as c, c: c.execute('UPDATE transcripts SET body=? WHERE recording=?',(body,i))
        return redirect(request.path+'?saved=1')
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
        joined=list(dict.fromkeys(request.form.getlist('join')))
        selections=[n for n in request.form.getlist('cue') if n not in joined]
        if not 1<=len(title)<=120 or not 1<=len(selections)<=MAX_STEPS or len(set(selections))!=len(selections): abort(400,f'Give the procedure a title and tick between 1 and {MAX_STEPS} lines to include.')
        steps=[]; sources=[]; order=[]
        for selection in selections:
            if not selection.isascii() or not selection.isdigit() or len(selection)>6: abort(400)
            n=int(selection)
            if str(n)!=selection or not 0<=n<len(cues): abort(400)
            step=request.form.get('step_'+selection,'').strip()
            if not 1<=len(step)<=500: abort(400)
            steps.append(step); sources.append([cues[n]]); order.append(n)
        for raw in joined:  # an extra line belongs to the last step above it
            above=[k for k in order if k<int(raw)] if raw.isascii() and raw.isdigit() and len(raw)<7 and int(raw)<len(cues) else []
            if not above: abort(400,'“Part of the step above” needs a ticked step above it.')
            sources[order.index(max(above))].append(cues[int(raw)])
        uploads=read_photos(selections)
        with closing(db()) as c,c:
            database.begin_write(c)
            stored=save_photos(c,uploads)
            revision=insert_revision(c,title,steps,source=(i,json.dumps(sources)),photos=[stored.get(k,[]) for k in selections])
        return redirect(f'/procedures/{revision}')
    return render_template("source_draft.html",i=i,name=row[0],cues=cues,suggestions=suggestions,error=error,max_photos=MAX_PHOTOS,photo_limit=photo_limit(),enabled=bool(config),provider_label=PROVIDERS[config['provider']][0] if config else '')


@app.route('/revisions/<int:i>/edit', methods=['GET','POST'])
def edit_revision(i):
    uploads=read_photos(request.form.getlist('step_key') or None) if request.method=='POST' else {}
    with closing(db()) as c,c:
        if request.method=='POST': database.begin_write(c)
        row=c.execute('SELECT r.title,r.steps,h.procedure_id FROM revisions r JOIN revision_history h ON h.revision=r.id WHERE r.id=?',(i,)).fetchone()
        if not row: abort(404)
        title,raw,procedure=row
        steps=json.loads(raw)
        source=c.execute('SELECT recording,cues FROM revision_sources WHERE revision=?',(i,)).fetchone()
        cues=cue_groups(json.loads(source[1])) if source else None
        photos=photo_ids(c,i,len(steps))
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
                rules=parse_exceptions(request.form,keys) if 'exceptions_present' in request.form else move_exceptions(exceptions,keys)
            except ValueError as exc: abort(400,str(exc))
            moved=[cues[int(k)] if k in old else [] for k in keys] if source else None
            # New photos go after the ones that were kept.
            kept={k:[photo for n,photo in enumerate(photos[int(k)],1) if str(n) not in request.form.getlist('remove_photo_'+k)] if k in old else [] for k in keys}
            if any(len(kept[k])+len(uploads.get(k,[]))>MAX_PHOTOS for k in keys): abort(400,f'A step can have up to {MAX_PHOTOS} photos. Remove one before adding another.')
            stored=save_photos(c,uploads)
            pictures=[kept[k]+stored.get(k,[]) for k in keys]
            insert_revision(c,new_title,new_steps,rules,procedure,i,(source[0],json.dumps(moved)) if source and any(moved) else None,pictures)
            return redirect(f'/procedures/{procedure}?revision={c.execute("SELECT MAX(revision) FROM revision_history WHERE procedure_id=?",(procedure,)).fetchone()[0]}')
    return render_template("edit_revision.html",i=i,p=procedure,title=title,steps=steps,cues=cues,photos=photos,rules=exceptions+[None]*(3-len(exceptions)),max_steps=MAX_STEPS,max_photos=MAX_PHOTOS,photo_limit=photo_limit())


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


def move_exceptions(rules, keys):
    """Point saved exceptions at the new positions of their steps; `keys` are the old positions in the new order."""
    at={k:n for n,k in enumerate(keys)}
    if any(str(r[0]) in at and len(r)>3 and str(r[3]) not in at for r in rules): raise ValueError('An exception continues at a step you removed. Choose where it goes instead.')
    return sorted(([at[str(r[0])],r[1],r[2],*(at[str(t)] for t in r[3:])] for r in rules if str(r[0]) in at),key=lambda r:r[0])


def parse_exceptions(form, keys):
    indices=form.getlist('exception_step')
    conditions=form.getlist('exception_condition')
    actions=form.getlist('exception_action')
    following=form.getlist('exception_next') or ['stop']*len(indices)
    if not len(indices)==len(conditions)==len(actions)==len(following)<=3:
        raise ValueError('At most three complete exception rows are allowed.')
    rules=[]
    seen=set()
    for raw,condition,action,after in zip(indices,conditions,actions,following):
        condition=condition.strip(); action=action.strip()
        if not raw and not condition and not action: continue
        if raw not in keys or not 1<=len(condition)<=200 or not 1<=len(action)<=500 or not condition.isprintable() or not action.isprintable():
            raise ValueError('Each exception needs a step that still exists, a condition and an action, each on a single line.')
        if after!='stop' and after not in keys: raise ValueError('Choose what happens after each exception: stop, or a step that still exists.')
        key=(keys.index(raw),condition.casefold())
        if key in seen: raise ValueError('Two exceptions on the same step have the same condition.')
        seen.add(key); rules.append([key[0],condition,action]+([] if after=='stop' else [keys.index(after)]))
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
        admins=count("SELECT COUNT(*) FROM users WHERE active=1 AND role='admin'")
        facts.append(('Admins using two-factor sign-in',f"{count("SELECT COUNT(*) FROM users u JOIN two_factor t ON t.user_id=u.id WHERE t.confirmed=1 AND u.active=1 AND u.role='admin'")} of {admins}"))
        schedule,reminders=backup_state(c),reminder_problem(c)
        jobs=count('SELECT COUNT(*) FROM jobs')
        people=count('SELECT COUNT(*) FROM users WHERE active=1')
    return render_template('admin.html',model=(PROVIDERS[config['provider']][0]+' · '+config['model']) if config else 'Off',facts=facts,people=people,jobs=jobs,storage_state=storage_state(),schedule=schedule,reminders=reminders,mail=mail_on(),version=VERSION)

def storage_state():
    missing=storage.missing()
    return 'on' if not missing else 'off' if len(missing)==len(storage.SETTINGS) else 'partial'

@app.route('/admin/storage', methods=['GET','POST'])
def storage_page():
    origin=site_origin()
    results=storage.check(origin) if request.method=='POST' and storage.configured() else None
    with closing(db()) as c: waiting=c.execute(IN_DATABASE).fetchone()
    return render_template('storage.html',state=storage_state(),waiting=waiting,moved=request.args.get('moved',type=int),missing=storage.missing(),results=results,rules=json.dumps(storage.cors_rules(origin),indent=2),bucket=storage.bucket())

IN_DATABASE='SELECT COUNT(*),COALESCE(SUM(length(media)),0) FROM recordings WHERE length(media)>0'
MOVE_SECONDS=20

@app.post('/admin/storage/move')
def storage_move():
    """Move recordings from the database to the bucket, one at a time, stopping before a hosted request would time out."""
    if not storage.configured(): abort(409,'Recording storage is not set up on this server.')
    started,moved=time.monotonic(),0
    while time.monotonic()-started<MOVE_SECONDS:
        with closing(db()) as c: row=c.execute('SELECT id,name,media FROM recordings WHERE length(media)>0 ORDER BY id LIMIT 1').fetchone()
        if not row: break
        data,key=bytes(row[2]),f'recordings/{secrets.token_hex(16)}{PurePath(row[1]).suffix.lower()}'
        storage.put(key,data)
        if storage.size(key)!=len(data): raise storage.StorageError('A recording did not arrive complete, so it was kept in the database.')
        with closing(db()) as c, c:
            database.begin_write(c)
            kept=c.execute("UPDATE recordings SET media=? WHERE id=? AND length(media)>0 RETURNING id",(b'',row[0])).fetchone()
            if kept: c.execute('INSERT INTO recording_objects VALUES (?,?,?,?)',(row[0],storage.bucket(),key,len(data)))
        if kept: moved+=1
        else: storage.delete(key)  # deleted, or moved by someone else, in the meantime
    return redirect(f'/admin/storage?moved={moved}')

@app.get('/admin/backup')
def backup_page():
    stored,problem=[],None
    if storage.configured():
        try: stored=backup.stored()
        except storage.StorageError as exc: problem=str(exc)
    with closing(db()) as c: schedule=backup_state(c)
    return render_template('backup.html',mail=mail_on(),schedule=schedule,intervals=INTERVALS,direct=storage.configured() and not problem,stored=stored,problem=problem,done=request.args.get('done'))

@app.post('/admin/backup')
def backup_download():
    full=bool(request.form.get('media'))
    try:
        with closing(db()) as c: out=backup.create(c,include_media=full)
    except OSError: abort(413,'This server ran out of temporary space for the backup. Leave out recordings, videos and photos, or run the backup on your own computer.')
    if request.form.get('to')=='storage':
        with out: storage.put_file(backup.PREFIX+backup.new_name('full' if full else 'light'),out)
        return redirect('/admin/backup?done=saved')
    response=send_file(out,mimetype='application/zip',as_attachment=True,download_name=time.strftime('training-studio-backup-%Y-%m-%d.zip',time.gmtime()),max_age=0)
    response.headers['Cache-Control']='no-store'
    return response

INTERVALS={'day':(1,'Every day'),'week':(7,'Every week')}
ALERT_SECONDS=7*86400  # how often to repeat the message while backups keep failing
UNFINISHED='The last automatic backup started but didn\'t finish. It may have been too large for this server\'s time limit.'
RETRY_SECONDS=3600  # also how long a run may take before another may start

def backup_state(c):
    """The schedule with what an admin needs to know about it, or None when it was never set."""
    row=c.execute('SELECT every,media,keep,since,attempt_at,saved_at,error FROM backup_schedule WHERE id=1').fetchone()
    if not row: return None
    state=dict(zip(('every','media','keep','since','attempt_at','saved_at','error'),row))
    now,on=int(time.time()),state['every'] in INTERVALS
    unfinished=state['attempt_at']>state['saved_at'] and not state['error']
    state.update(on=on,running=on and unfinished and state['attempt_at']>now-RETRY_SECONDS,saved=time.strftime('%Y-%m-%d %H:%M',time.gmtime(state['saved_at'])) if state['saved_at'] else None,problem=None)
    if on and not state['running']:
        if state['error']: state['problem']=state['error']
        elif unfinished: state['problem']=UNFINISHED
        elif now-max(state['saved_at'],state['since'])>(INTERVALS[state['every']][0]+2)*86400: state['problem']='No automatic backup has run lately. Check that something starts them.'
    return state

@app.post('/admin/backup/schedule')
def backup_schedule():
    every,keep=request.form.get('every'),request.form.get('keep',type=int)
    if every not in ('off',*INTERVALS): abort(400)
    if every!='off' and not storage.configured(): abort(409,'Recording storage is not set up on this server.')
    if every!='off' and (not keep or not 1<=keep<=60): abort(400,'Keep between 1 and 60 automatic backups.')
    now=int(time.time())
    with closing(db()) as c, c:
        database.begin_write(c)
        c.execute('DELETE FROM backup_alerts')  # the next failure is news again
        # A cleared error must not look like a run that never finished.
        if every=='off': c.execute("UPDATE backup_schedule SET every='off',attempt_at=CASE WHEN error<>'' THEN saved_at ELSE attempt_at END,error='' WHERE id=1")
        else: c.execute("INSERT INTO backup_schedule(id,every,media,keep,site,since) VALUES (1,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET every=excluded.every,media=excluded.media,keep=excluded.keep,since=excluded.since",
                        (every,int(bool(request.form.get('media'))),keep,secrets.token_hex(4),now))
    return redirect('/admin/backup?done=schedule')

def alert_admins(problem,saved_at,saved=False):
    """Email every active admin that automatic backups need attention: at once, then weekly until one works. Never raises."""
    now=int(time.time())
    try:
        with closing(db()) as c, c:
            config,brand=mailer.load(c),current_brand(c)
            if not config: return
            admins=[a for (a,) in c.execute("SELECT username FROM users WHERE role='admin' AND active=1 ORDER BY id").fetchall()]
            if not c.execute('INSERT INTO backup_alerts VALUES (1,?) ON CONFLICT(id) DO UPDATE SET sent_at=excluded.sent_at WHERE backup_alerts.sent_at<=? RETURNING id',(now,now-ALERT_SECONDS)).fetchone(): return
        last=time.strftime('%Y-%m-%d %H:%M UTC',time.gmtime(saved_at)) if saved_at else 'none yet'
        subject=f'{brand[2]}: automatic backups need attention' if saved else f'{brand[2]}: automatic backup failed'
        text=(f'Hello,\n\nThere is a problem with the automatic backups of {brand[2]}:\n\n{problem}\n\nLast automatic backup saved: {last}\n\n'
              f'The next run tries again. See the Backup page:\n{config["site_url"]}/admin/backup\n\nEvery admin gets this message. It is repeated once a week until a backup works.')
        if len(mailer.send(config,brand[1],[(a,subject,text) for a in admins]))==len(admins): raise mailer.MailError('The mail server refused every admin\'s address.')
    except Exception as exc:
        app.logger.warning('Admins were not emailed about the backup problem: %s',exc if isinstance(exc,mailer.MailError) else repr(exc))
        with closing(db()) as c, c: c.execute('DELETE FROM backup_alerts WHERE sent_at=?',(now,))  # so the next run tries again

def run_scheduled_backup():
    """Save an automatic backup if one is due, then delete this site's oldest ones. Returns None when nothing was due, else whether it worked.

    Safe to call at any time and from several places: only one caller gets to run, and a failure is retried after an hour at the earliest.
    """
    now=int(time.time())
    with closing(db()) as c, c:
        database.begin_write(c)
        row=c.execute('SELECT every,media,keep,site,saved_at,attempt_at,error FROM backup_schedule WHERE id=1 AND attempt_at<=?',(now-RETRY_SECONDS,)).fetchone()
        # Whole UTC days, so a trigger that runs a little earlier than yesterday still counts.
        if not row or row[0] not in INTERVALS or now//86400-row[4]//86400<INTERVALS[row[0]][0]: return None
        c.execute("UPDATE backup_schedule SET attempt_at=?,error='' WHERE id=1",(now,))
    _,full,keep,site,saved_at,attempt_at,earlier=row
    if attempt_at>saved_at and not earlier: alert_admins(UNFINISHED,saved_at)  # before starting, because this run may be cut off as well
    error,saved='',False
    try:
        if not storage.configured(): raise storage.StorageError('Recording storage is not set up on this server.')
        with closing(db()) as c: out=backup.create(c,include_media=bool(full))
        key=backup.PREFIX+backup.new_name('auto-full' if full else 'auto-light',site)
        with out:
            storage.put_file(key,out)
            if storage.size(key)!=out.seek(0,os.SEEK_END):
                storage.delete(key); raise storage.StorageError('The backup did not arrive complete.')
        saved=True
        backup.clean_up(site,keep)
    except storage.StorageError as exc: error=f'The backup was saved, but old ones could not be deleted. {exc}' if saved else str(exc)
    except OSError: error='This server ran out of temporary space for the backup.'
    except Exception:
        app.logger.exception('Automatic backup failed'); error='Something went wrong. The server log has the details.'
    with closing(db()) as c, c:
        c.execute('UPDATE backup_schedule SET error=?,saved_at=CASE WHEN ?=1 THEN ? ELSE saved_at END WHERE id=1',(error,int(saved),now))
        if not error: c.execute('DELETE FROM backup_alerts')
    if error: alert_admins(error,now if saved else saved_at,saved)
    return saved

@app.get('/tasks/daily')
@app.get('/tasks/backup')  # the address before reminders were added; other schedulers may still use it
def daily_tasks():
    """Called daily by Vercel (vercel.json) or any scheduler. Harmless to strangers: it only does what is already due and says nothing about the site."""
    secret=os.getenv('CRON_SECRET')
    if secret and not hmac.compare_digest(f'Bearer {secret}'.encode(),request.headers.get('Authorization','').encode()): return {'status':'refused'},401
    reminders=run_scheduled_reminders()  # first, because a large backup may use up the time limit
    failed=run_scheduled_backup() is False or bool(reminders and reminders[1])
    return {'status':'failed' if failed else 'ok'},500 if failed else 200,{'Cache-Control':'no-store'}

def stored_backup(name):
    if not backup.STORED.fullmatch(name): abort(404)
    return backup.PREFIX+name

@app.get('/admin/backups/<name>')
def stored_backup_download(name):
    response=redirect(storage.download_link(stored_backup(name),'training-studio-backup-'+name))
    response.headers['Cache-Control']='no-store'
    return response

@app.post('/admin/backups/<name>/delete')
def stored_backup_delete(name):
    storage.delete(stored_backup(name))
    return redirect('/admin/backup?done=deleted')

@app.post('/admin/backups/uploads')
def backup_upload_start():
    if not storage.configured(): abort(409,'Recording storage is not set up on this server.')
    size=request.form.get('size',type=int)
    if not size or size<1: abort(400,'That file is empty.')
    if size>backup.MAX_UNPACKED: abort(413,'This backup is too large to restore here.')
    name=backup.new_name('uploaded')
    return {'key':name,'url':storage.upload_link(backup.PREFIX+name,size)}

@app.post('/admin/backups/uploads/finish')
def backup_upload_finish():
    key=stored_backup(request.form.get('key',''))
    if not storage.size(key): abort(422,'The upload did not complete. Choose the file again.')
    if storage.head(key,4)!=b'PK\x03\x04':
        storage.delete(key); abort(415,'That file is not a Training Studio backup. Nothing was added.')
    return {'next':'/admin/backup?done=uploaded'}

@app.post('/admin/restore')
def restore():
    upload,stored=request.files.get('backup'),request.form.get('stored')
    if request.form.get('confirm','').strip().upper()!='REPLACE': abort(400,'Type REPLACE to confirm. Nothing was changed.')
    if not stored and (not upload or not upload.filename): abort(400,'Choose a backup file. Nothing was changed.')
    try: source=storage.get_file(stored_backup(stored),backup.MAX_UNPACKED) if stored else upload.stream
    except storage.StorageError: raise
    except OSError: abort(413,'This server ran out of temporary space for the backup. Nothing was changed.')
    try:
        with source, closing(db()) as c,c:
            database.begin_write(c)
            backup.restore(c,source)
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
    with closing(db()) as c: brand=current_brand(c)
    return render_template('help.html',topics=topics,slug=slug,body=topic_html(slug,brand[2]))
