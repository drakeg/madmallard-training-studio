import os, sqlite3, json, html, secrets, hmac
from werkzeug.security import generate_password_hash, check_password_hash
from flask import Flask, request, redirect, abort, render_template_string, Response, session
app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 1024 * 1024
def database_path():
    if os.getenv('VERCEL') == '1':
        return '/tmp/training.sqlite3'
    return os.getenv('TRAINING_DB') or 'training.sqlite3'
DB = database_path()
app.secret_key = os.getenv('TRAINING_SECRET') or secrets.token_hex(32)
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax', SESSION_COOKIE_SECURE=os.getenv('VERCEL') == '1')
def db():
    c = sqlite3.connect(DB)
    c.execute('CREATE TABLE IF NOT EXISTS revisions (id INTEGER PRIMARY KEY, title TEXT NOT NULL, steps TEXT NOT NULL, approved INTEGER NOT NULL DEFAULT 0)')
    c.execute('CREATE TABLE IF NOT EXISTS owner (id INTEGER PRIMARY KEY CHECK(id=1), username TEXT NOT NULL, password_hash TEXT NOT NULL)')
    return c

def demo_mode():
    return os.getenv('VERCEL') == '1'

def csrf():
    if 'csrf' not in session:
        session['csrf'] = secrets.token_urlsafe(32)
    return session['csrf']

@app.context_processor
def security_context():
    return {'csrf': csrf}

@app.before_request
def protect():
    if request.method == 'POST' and (not session.get('csrf') or not hmac.compare_digest(session['csrf'].encode(), request.form.get('csrf', '').encode())):
        abort(403)
    if demo_mode():
        return
    if request.endpoint in ('health', 'login', 'setup'):
        return
    if not session.get('owner'):
        return redirect('/login')

AUTH = """<!doctype html><html lang="en"><meta charset="utf-8"><title>Owner access</title><h1>{{ heading }}</h1><p>{{ message }}</p><form method="post"><input type="hidden" name="csrf" value="{{ csrf() }}"><label>Username <input name="username" required maxlength="80" autocomplete="username"></label><label>Password <input type="password" name="password" required maxlength="256"></label>{% if setup %}<label>Setup token <input type="password" name="token" required></label>{% endif %}<button>Continue</button></form></html>"""

@app.route('/setup', methods=['GET','POST'])
def setup():
    if demo_mode(): abort(404)
    with db() as c:
        if c.execute('SELECT 1 FROM owner').fetchone(): return redirect('/login')
    token = os.getenv('TRAINING_SETUP_TOKEN')
    if not token: return 'Set TRAINING_SETUP_TOKEN before owner registration.', 503
    if request.method == 'POST':
        if not hmac.compare_digest(token.encode(), request.form.get('token','').encode()): abort(403)
        username = request.form.get('username','').strip()
        password = request.form.get('password','')
        if not 1 <= len(username) <= 80 or not 12 <= len(password) <= 256: abort(400)
        try:
            with db() as c:
                c.execute('INSERT INTO owner VALUES (1,?,?)',(username,generate_password_hash(password)))
        except sqlite3.IntegrityError:
            return redirect('/login')
        return redirect('/login')
    return render_template_string(AUTH, heading='Create owner account', message='Use the setup token from your deployment configuration.', setup=True)

@app.route('/login', methods=['GET','POST'])
def login():
    if demo_mode(): return redirect('/')
    with db() as c:
        owner = c.execute('SELECT username,password_hash FROM owner WHERE id=1').fetchone()
    if not owner: return redirect('/setup')
    if request.method == 'POST':
        if request.form.get('username') == owner[0] and check_password_hash(owner[1],request.form.get('password','')):
            session.clear()
            session['owner'] = True
            return redirect('/')
        return render_template_string(AUTH,heading='Owner login',message='Invalid credentials.',setup=False),401
    return render_template_string(AUTH,heading='Owner login',message='',setup=False)

@app.post('/logout')
def logout():
    session.clear()
    return redirect('/login')

PAGE = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Training Studio</title><style>body{font:18px system-ui;max-width:850px;margin:3rem auto;padding:1rem;background:#f6f4ed;color:#173d35}textarea,input{width:100%;font:inherit}button{padding:.7rem}article{border-top:1px solid;padding:1rem 0}</style><h1>Training Studio</h1>{% if demo %}<p role="alert"><strong>Temporary public demo:</strong> use fictional data only. Records are shared and may disappear at any time.</p>{% endif %}{% if not demo %}<form method="post" action="/logout"><input type="hidden" name="csrf" value="{{ csrf() }}"><button>Sign out</button></form>{% endif %}<p>Draft, approve, and export a consistent procedure.</p><form method="post" action="/draft"><input type="hidden" name="csrf" value="{{ csrf() }}"><label>Procedure title<input name="title" required maxlength="120"></label><label>Steps (one per line; include source timestamps)<textarea name="steps" rows="8" required></textarea></label><button>Save new revision</button></form>{% for id,title,steps,approved in rows %}<article><h2>{{title}} · Revision {{id}}</h2><ol>{% for step in steps %}<li>{{step}}</li>{% endfor %}</ol>{% if approved %}<a href="/export/{{id}}/checklist">Checklist</a> · <a href="/export/{{id}}/diagram">Mermaid source</a>{% else %}<form method="post" action="/approve/{{id}}"><input type="hidden" name="csrf" value="{{ csrf() }}"><button>Approve this revision</button></form>{% endif %}</article>{% endfor %}</html>"""
@app.get('/')
def index():
    with db() as c:
        rows = [(i,t,json.loads(s),a) for i,t,s,a in c.execute('SELECT * FROM revisions ORDER BY id DESC')]
    return render_template_string(PAGE, rows=rows, demo=os.getenv('VERCEL') == '1')
@app.post('/draft')
def draft():
    title = request.form.get('title','').strip()
    steps = [s.strip() for s in request.form.get('steps','').splitlines() if s.strip()]
    if not title or len(title)>120 or not 1<=len(steps)<=15 or any(len(s)>500 for s in steps): abort(400)
    with db() as c:
        c.execute('INSERT INTO revisions(title,steps) VALUES (?,?)',(title,json.dumps(steps)))
    return redirect('/')
@app.post('/approve/<int:i>')
def approve(i):
    with db() as c:
        if not c.execute('UPDATE revisions SET approved=1 WHERE id=?',(i,)).rowcount: abort(404)
    return redirect('/')
@app.get('/export/<int:i>/<kind>')
def export(i,kind):
    with db() as c:
        row=c.execute('SELECT title,steps FROM revisions WHERE id=? AND approved=1',(i,)).fetchone()
    if not row: abort(404)
    title, raw = row
    steps=json.loads(raw)
    if kind=='checklist':
        body=f'{title} — revision {i}\n'+'\n'.join('[ ] '+s for s in steps)
    elif kind=='diagram':
        # Mermaid entity escapes prevent labels from introducing syntax.
        def safe(s):
            return ''.join(ch if ch.isalnum() or ch in ' .,:/-' else f'#{ord(ch)};' for ch in s)
        body=f'%% Revision {i}\nflowchart TD\n'+'\n'.join(f'  S{n}["{safe(s)}"]' for n,s in enumerate(steps))+'\n'+'\n'.join(f'  S{n} --> S{n+1}' for n in range(len(steps)-1))
    else: abort(404)
    return Response(body,mimetype='text/plain',headers={'Content-Disposition':f'attachment; filename=revision-{i}-{kind}.txt'})
@app.get('/health')
def health():
    with db() as c: c.execute('SELECT 1')
    return {'status':'ok'}
