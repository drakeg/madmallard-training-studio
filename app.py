import os, sqlite3, json, html, secrets, hmac, io, re
from pathlib import PurePath
from drafting import cues_from_srt
from ai_drafting import suggest
from contextlib import closing
from werkzeug.security import generate_password_hash, check_password_hash
from flask import Flask, request, redirect, abort, render_template_string, Response, session, send_file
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
    c.execute('CREATE TABLE IF NOT EXISTS recordings (id INTEGER PRIMARY KEY, name TEXT NOT NULL, media BLOB NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)')
    c.execute('CREATE TABLE IF NOT EXISTS brands (id INTEGER PRIMARY KEY, organization TEXT NOT NULL, portal TEXT NOT NULL, primary_color TEXT NOT NULL)')
    c.execute("INSERT OR IGNORE INTO brands VALUES (1,'Mad Mallard','Training Studio','#173d35')")
    c.execute('CREATE TABLE IF NOT EXISTS approval_brands (revision INTEGER PRIMARY KEY, brand INTEGER NOT NULL)')
    c.execute('CREATE TABLE IF NOT EXISTS transcripts (recording INTEGER PRIMARY KEY, body TEXT NOT NULL)')
    c.execute("CREATE TABLE IF NOT EXISTS transcription_jobs (recording INTEGER PRIMARY KEY, status TEXT NOT NULL, error TEXT, token TEXT, lease_until INTEGER)")
    c.execute('CREATE TABLE IF NOT EXISTS revision_sources (revision INTEGER PRIMARY KEY, recording INTEGER NOT NULL, cues TEXT NOT NULL)')
    c.execute('CREATE TABLE IF NOT EXISTS revision_history (revision INTEGER PRIMARY KEY, procedure_id INTEGER NOT NULL, parent INTEGER)')
    c.execute('INSERT OR IGNORE INTO revision_history(revision,procedure_id) SELECT id,id FROM revisions')
    c.execute('CREATE INDEX IF NOT EXISTS revision_history_procedure ON revision_history(procedure_id,revision)')
    c.execute('CREATE TABLE IF NOT EXISTS ai_settings (id INTEGER PRIMARY KEY CHECK(id=1), model TEXT NOT NULL)')
    c.execute('CREATE TABLE IF NOT EXISTS revision_exceptions (revision INTEGER PRIMARY KEY, rules TEXT NOT NULL)')
    c.commit()
    return c

def demo_mode():
    return os.getenv('VERCEL') == '1'

def csrf():
    if 'csrf' not in session:
        session['csrf'] = secrets.token_urlsafe(32)
    return session['csrf']

@app.context_processor
def security_context():
    with closing(db()) as c:
        brand = current_brand(c)
    return {'csrf': csrf, 'brand': brand}

@app.before_request
def protect():
    if request.endpoint in ('recordings', 'recording_download', 'branding', 'recording_transcript', 'source_draft', 'ai_settings') and demo_mode():
        abort(404)
    if request.endpoint in ('recordings', 'recording_download', 'branding', 'recording_transcript', 'source_draft', 'ai_settings') and not session.get('owner'):
        return redirect('/login')
    if request.endpoint == 'recordings' and request.method == 'POST':
        request.max_content_length = 51 * 1024 * 1024
    if request.method == 'POST' and (not session.get('csrf') or not hmac.compare_digest(session['csrf'].encode(), request.form.get('csrf', '').encode())):
        abort(403)
    if demo_mode():
        return
    if request.endpoint in ('health', 'login', 'setup'):
        return
    if not session.get('owner'):
        return redirect('/login')

AUTH = """<!doctype html><html lang="en"><meta charset="utf-8"><title>{{brand[2]}} | Owner access</title><h1>{{brand[1]}} — {{ heading }}</h1><p>{{ message }}</p><form method="post"><input type="hidden" name="csrf" value="{{ csrf() }}"><label>Username <input name="username" required maxlength="80" autocomplete="username"></label><label>Password <input type="password" name="password" required maxlength="256"></label>{% if setup %}<label>Setup token <input type="password" name="token" required></label>{% endif %}<button>Continue</button></form></html>"""

@app.route('/setup', methods=['GET','POST'])
def setup():
    if demo_mode(): abort(404)
    with closing(db()) as c, c:
        if c.execute('SELECT 1 FROM owner').fetchone(): return redirect('/login')
    token = os.getenv('TRAINING_SETUP_TOKEN')
    if not token: return 'Set TRAINING_SETUP_TOKEN before owner registration.', 503
    if request.method == 'POST':
        if not hmac.compare_digest(token.encode(), request.form.get('token','').encode()): abort(403)
        username = request.form.get('username','').strip()
        password = request.form.get('password','')
        if not 1 <= len(username) <= 80 or not 12 <= len(password) <= 256: abort(400)
        try:
            with closing(db()) as c, c:
                c.execute('INSERT INTO owner VALUES (1,?,?)',(username,generate_password_hash(password)))
        except sqlite3.IntegrityError:
            return redirect('/login')
        return redirect('/login')
    return render_template_string(AUTH, heading='Create owner account', message='Use the setup token from your deployment configuration.', setup=True)

@app.route('/login', methods=['GET','POST'])
def login():
    if demo_mode(): return redirect('/')
    with closing(db()) as c, c:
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

PAGE = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>{{brand[2]}}</title><style>body{font:18px system-ui;max-width:850px;margin:3rem auto;padding:1rem;background:#f6f4ed;color:{{brand[3]}}}textarea,input{width:100%;font:inherit}button{padding:.7rem}article{border-top:1px solid;padding:1rem 0}</style><h1>{{brand[2]}}</h1><p>{{brand[1]}}</p>{% if demo %}<p role="alert"><strong>Temporary public demo:</strong> use fictional data only. Records are shared and may disappear at any time.</p>{% endif %}{% if not demo %}<form method="post" action="/logout"><input type="hidden" name="csrf" value="{{ csrf() }}"><button>Sign out</button></form>{% endif %}{% if not demo %}<p><a href="/recordings">Recording library</a> · <a href="/branding">Branding Studio</a> · <a href="/settings/ai">AI settings</a></p>{% endif %}<p>Draft, approve, and export a consistent procedure.</p><form method="post" action="/draft"><input type="hidden" name="csrf" value="{{ csrf() }}"><label>Procedure title<input name="title" required maxlength="120"></label><label>Steps (one per line; include source timestamps)<textarea name="steps" rows="8" required></textarea></label><button>Save new revision</button></form>{% for id,title,steps,approved,procedure,latest,current in rows %}<article><h2>{{title}} · Revision {{id}}</h2><p>Procedure {{procedure}} · {% if approved and id==current %}Current approved{% elif approved %}Historical approved{% elif id==latest %}Pending approval{% else %}Superseded draft{% endif %}</p>{% if id==latest %}<p><a href="/revisions/{{id}}/edit">Create corrected revision</a></p>{% endif %}<ol>{% for step in steps %}<li>{{step}}</li>{% endfor %}</ol>{% if approved %}<a href="/export/{{id}}/checklist">Checklist</a> · <a href="/export/{{id}}/diagram">Mermaid source</a>{% elif id==latest %}<form method="post" action="/approve/{{id}}"><input type="hidden" name="csrf" value="{{ csrf() }}"><button>Approve this revision</button></form>{% endif %}</article>{% endfor %}</html>"""
@app.get('/')
def index():
    with closing(db()) as c, c:
        rows = [(i,t,json.loads(s),a,p,l,k) for i,t,s,a,p,l,k in c.execute("""SELECT r.id,r.title,r.steps,r.approved,h.procedure_id,
          (SELECT MAX(revision) FROM revision_history WHERE procedure_id=h.procedure_id),
          (SELECT MAX(x.id) FROM revisions x JOIN revision_history y ON y.revision=x.id WHERE y.procedure_id=h.procedure_id AND x.approved=1)
          FROM revisions r JOIN revision_history h ON h.revision=r.id ORDER BY h.procedure_id DESC,r.id DESC""")]
    return render_template_string(PAGE, rows=rows, demo=os.getenv('VERCEL') == '1')
@app.post('/draft')
def draft():
    title = request.form.get('title','').strip()
    steps = [s.strip() for s in request.form.get('steps','').splitlines() if s.strip()]
    if not title or len(title)>120 or not 1<=len(steps)<=15 or any(len(s)>500 for s in steps): abort(400)
    with closing(db()) as c, c:
        c.execute('INSERT INTO revisions(title,steps) VALUES (?,?)',(title,json.dumps(steps)))
    return redirect('/')
@app.post('/approve/<int:i>')
def approve(i):
    with closing(db()) as c, c:
        c.execute('BEGIN IMMEDIATE')
        row=c.execute('SELECT r.approved,h.procedure_id FROM revisions r JOIN revision_history h ON h.revision=r.id WHERE r.id=?',(i,)).fetchone()
        if not row: abort(404)
        if row[0]: return redirect('/')
        latest=c.execute('SELECT MAX(revision) FROM revision_history WHERE procedure_id=?',(row[1],)).fetchone()[0]
        if i!=latest: abort(409,'A newer draft exists. Approve the latest revision instead.')
        c.execute('UPDATE revisions SET approved=1 WHERE id=?',(i,))
        c.execute('INSERT OR IGNORE INTO approval_brands VALUES (?,?)',(i,current_brand(c)[0]))
    return redirect('/')
@app.get('/export/<int:i>/<kind>')
def export(i,kind):
    with closing(db()) as c, c:
        row=c.execute('SELECT title,steps FROM revisions WHERE id=? AND approved=1',(i,)).fetchone()
        source=c.execute('SELECT recording,cues FROM revision_sources WHERE revision=?',(i,)).fetchone()
        exceptions=load_exceptions(c,i)
        brand=c.execute('SELECT id,organization,portal,primary_color FROM brands WHERE id=COALESCE((SELECT brand FROM approval_brands WHERE revision=?),1)',(i,)).fetchone()
    if not row: abort(404)
    title, raw = row
    steps=json.loads(raw)
    if kind=='checklist':
        body=f'{brand[1]} | {brand[2]} — brand revision {brand[0]}\n{title} — revision {i}\n'+'\n'.join('[ ] '+s for s in steps)
    elif kind=='diagram':
        # Mermaid entity escapes prevent labels from introducing syntax.
        def safe(s):
            return ''.join(ch if ch.isalnum() or ch in ' .,:/-' else f'#{ord(ch)};' for ch in s)
        body=f'%% Revision {i}; brand revision {brand[0]}\nflowchart TD\n  Brand["{safe(brand[1])} — {safe(brand[2])}"]\n  Brand --> S0\n  classDef branded fill:{brand[3]},color:#ffffff,stroke:{brand[3]};\n  class Brand branded;\n'+'\n'.join(f'  S{n}["{safe(s)}"]' for n,s in enumerate(steps))+'\n'+'\n'.join(f'  S{n} --> S{n+1}' for n in range(len(steps)-1))
    else: abort(404)
    if exceptions and kind=='checklist':
        body+='\n\nExceptions (stop the normal procedure and follow the specified action):'
        for step,condition,action in exceptions:
            body+=f'\nStep {step+1}: If {condition}, then {action}'
    if exceptions and kind=='diagram':
        # Check exception conditions BEFORE the normal step. An exception ends this path.
        grouped={}
        for step,condition,action in exceptions:
            grouped.setdefault(step,[]).append((condition,action))
        def entry(n): return f'D{n}_0' if n in grouped else f'S{n}'
        lines=[f'%% Revision {i}; brand revision {brand[0]}','flowchart TD',f'  Brand["{safe(brand[1])} — {safe(brand[2])}"]',f'  Brand --> {entry(0)}',f'  classDef branded fill:{brand[3]},color:#ffffff,stroke:{brand[3]};','  class Brand branded;']
        for n,step_text in enumerate(steps):
            lines.append(f'  S{n}["{safe(step_text)}"]')
            rules=grouped.get(n,[])
            for j,(condition,action) in enumerate(rules):
                d=f'D{n}_{j}'; e=f'E{n}_{j}'
                next_node=f'D{n}_{j+1}' if j+1<len(rules) else f'S{n}'
                lines.extend([f'  {d}{{"{safe(condition)}?"}}',f'  {d} -->|Yes| {e}["{safe(action)}"]',f'  {e} --> STOP',f'  {d} -->|No| {next_node}'])
            if n+1<len(steps): lines.append(f'  S{n} --> {entry(n+1)}')
        lines.append('  STOP([Stop normal procedure])')
        body='\n'.join(lines)
    if source and kind=='checklist':
        body+='\n\nSource recording '+str(source[0])+'\n'+'\n'.join(f'Step {n}: {cue[0]} - {cue[1]}' for n,cue in enumerate(json.loads(source[1]),1))
    return Response(body,mimetype='text/plain',headers={'Content-Disposition':f'attachment; filename=revision-{i}-{kind}.txt'})
@app.get('/health')
def health():
    with closing(db()) as c, c: c.execute('SELECT 1')
    return {'status':'ok'}

RECORDINGS = """<!doctype html><html lang="en"><meta charset="utf-8"><title>{{brand[2]}} | Recordings</title><h1>{{brand[1]}} — Recording library</h1><p><a href="/">Back to procedures</a></p><p>Local recordings only. Maximum 50 MiB per file. Local transcription requires a configured Whisper model.</p><form method="post" enctype="multipart/form-data"><input type="hidden" name="csrf" value="{{ csrf() }}"><label>Audio or video <input type="file" name="recording" accept=".wav,.mp3,.m4a,.mp4,.webm,.ogg,.flac" required></label><button>Upload recording</button></form><ul>{% for id,name,size,created in rows %}<li><a href="/recordings/{{id}}">{{name}}</a> ({{size}} bytes) — {{created}} UTC · <a href="/recordings/{{id}}/transcript">Transcript</a></li>{% endfor %}</ul></html>"""
MAX_RECORDING = 50 * 1024 * 1024
MAX_LIBRARY = 500 * 1024 * 1024

@app.route('/recordings', methods=['GET','POST'])
def recordings():
    if request.method == 'POST':
        upload = request.files.get('recording')
        if not upload or not upload.filename: abort(400)
        name = PurePath(upload.filename.replace(chr(92), '/')).name
        if len(name)>200 or any(ord(ch)<32 or ord(ch)==127 for ch in name): abort(400)
        if PurePath(name).suffix.lower() not in {'.wav','.mp3','.m4a','.mp4','.webm','.ogg','.flac'}: abort(415)
        data = upload.stream.read(MAX_RECORDING+1)
        if not data: abort(400)
        if len(data)>MAX_RECORDING: abort(413)
        with closing(db()) as c, c:
            c.execute('BEGIN IMMEDIATE')
            total = c.execute('SELECT COALESCE(SUM(length(media)),0) FROM recordings').fetchone()[0]
            if total+len(data)>MAX_LIBRARY: abort(413)
            c.execute('INSERT INTO recordings(name,media) VALUES (?,?)',(name,data))
        return redirect('/recordings')
    with closing(db()) as c:
        rows=c.execute('SELECT id,name,length(media),created_at FROM recordings ORDER BY id DESC').fetchall()
    return render_template_string(RECORDINGS,rows=rows)

@app.get('/recordings/<int:i>')
def recording_download(i):
    with closing(db()) as c:
        row=c.execute('SELECT name,media FROM recordings WHERE id=?',(i,)).fetchone()
    if not row: abort(404)
    response=send_file(io.BytesIO(row[1]),mimetype='application/octet-stream',as_attachment=True,download_name=row[0],max_age=0)
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['Cache-Control']='no-store'
    return response

def current_brand(c):
    return c.execute('SELECT id,organization,portal,primary_color FROM brands ORDER BY id DESC LIMIT 1').fetchone()

BRANDING = """<!doctype html><html lang="en"><meta charset="utf-8"><title>Branding Studio</title><h1>Branding Studio</h1><p><a href="/">Back to dashboard</a></p><p>Brand revision {{brand[0]}}. Existing approved exports retain their original brand.</p><form method="post"><input type="hidden" name="csrf" value="{{csrf()}}"><p><label>Organization <input name="organization" maxlength="100" required value="{{brand[1]}}"></label></p><p><label>Portal name <input name="portal" maxlength="100" required value="{{brand[2]}}"></label></p><p><label>Primary color <input type="color" name="primary_color" value="{{brand[3]}}"></label></p><button>Save brand revision</button></form><h2 style="color:{{brand[3]}}">{{brand[2]}}</h2><p>{{brand[1]}}</p></html>"""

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
        with closing(db()) as c, c:
            c.execute('INSERT INTO brands(organization,portal,primary_color) VALUES (?,?,?)',(org,portal,color))
        return redirect('/branding')
    return render_template_string(BRANDING)


@app.route('/recordings/<int:i>/transcript', methods=['GET','POST'])
def recording_transcript(i):
    with closing(db()) as c:
        row=c.execute('SELECT name FROM recordings WHERE id=?',(i,)).fetchone()
        saved=c.execute('SELECT body FROM transcripts WHERE recording=?',(i,)).fetchone()
    if not row: abort(404)
    if request.method=='POST' and not saved:
        with closing(db()) as c, c:
            c.execute("INSERT INTO transcription_jobs(recording,status) VALUES (?, 'queued') ON CONFLICT(recording) DO UPDATE SET status='queued',error=NULL,token=NULL,lease_until=NULL WHERE status='failed'",(i,))
        return redirect(request.path)
    with closing(db()) as c:
        job=c.execute('SELECT status,error FROM transcription_jobs WHERE recording=?',(i,)).fetchone()
    return render_template_string("""<!doctype html><html lang="en"><meta charset="utf-8"><title>Transcript</title>{% if job and job[0] in ('queued','running') and not saved %}<meta http-equiv="refresh" content="5">{% endif %}<h1>{{brand[1]}} — {{name}}</h1><a href="/recordings">Recordings</a>{% if saved %}<p>Complete · <a href="/recordings/{{i}}/draft">Create procedure from transcript</a></p><pre style="white-space:pre-wrap">{{saved[0]}}</pre>{% else %}{% if job %}<p role="status">{{job[0]|capitalize}}</p>{% if job[1] %}<p role="alert">{{job[1]}}</p>{% endif %}{% endif %}{% if not job or job[0]=='failed' %}<form method="post"><input type="hidden" name="csrf" value="{{csrf()}}"><button>{{'Retry transcription' if job else 'Transcribe locally'}}</button></form>{% else %}<p>You can leave this page. Processing requires the local worker.</p>{% endif %}{% endif %}</html>""",name=row[0],saved=saved,job=job,i=i)


@app.route('/recordings/<int:i>/draft', methods=['GET','POST'])
def source_draft(i):
    with closing(db()) as c:
        row=c.execute('SELECT recordings.name,transcripts.body FROM recordings JOIN transcripts ON recordings.id=transcripts.recording WHERE recordings.id=?',(i,)).fetchone()
    if not row: abort(404)
    cues=cues_from_srt(row[1])
    if not cues: return 'No valid timestamped cues. Review the transcript.',422
    suggestions={}
    error=None
    with closing(db()) as c:
        config=c.execute('SELECT model FROM ai_settings WHERE id=1').fetchone()
    if request.method=='POST' and request.form.get('action')=='suggest':
        if not config or not config[0]: abort(400,'Configure a local model first.')
        try:
            suggestions=suggest(cues,config[0],ai_endpoint())
        except ValueError as exc:
            error=str(exc)
    elif request.method=='POST':
        title=request.form.get('title','').strip()
        selections=request.form.getlist('cue')
        if not 1<=len(title)<=120 or not 1<=len(selections)<=15 or len(set(selections))!=len(selections): abort(400)
        steps=[]; sources=[]
        for selection in selections:
            if not selection.isascii() or not selection.isdigit() or len(selection)>6: abort(400)
            n=int(selection)
            if str(n)!=selection or not 0<=n<len(cues): abort(400)
            step=request.form.get('step_'+selection,'').strip()
            if not 1<=len(step)<=500: abort(400)
            steps.append(step); sources.append(cues[n])
        with closing(db()) as c,c:
            revision=c.execute('INSERT INTO revisions(title,steps) VALUES (?,?)',(title,json.dumps(steps))).lastrowid
            c.execute('INSERT INTO revision_sources VALUES (?,?,?)',(revision,i,json.dumps(sources)))
        return redirect('/')
    return render_template_string("""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Source-linked draft</title><style>body{font:16px system-ui;max-width:850px;margin:2rem auto;padding:1rem}textarea{display:block;width:100%;margin:.5rem 0 1rem}fieldset{margin:1rem 0}</style><h1>Create procedure</h1><p><a href="/recordings/{{i}}/transcript">Back to transcript</a></p><p>Select up to 15 source cues and rewrite them as actionable instructions. Review all relevant cues before saving. AI suggestions, when requested, are unverified and must be checked against the source.</p>{% if error %}<p role="alert">{{error}}</p>{% endif %}{% if enabled %}<form method="post"><input type="hidden" name="csrf" value="{{csrf()}}"><button name="action" value="suggest">Generate local AI suggestions</button></form>{% endif %}<form method="post"><input type="hidden" name="csrf" value="{{csrf()}}"><label>Title <input name="title" required maxlength="120" value="{{name[:120]}}"></label>{% for start,end,content in cues %}<fieldset><legend>{{start}} – {{end}}</legend><p>{{content}}</p><label><input type="checkbox" name="cue" value="{{loop.index0}}" {% if loop.index0 in suggestions %}checked{% endif %}> Include as step</label><label>Instruction<textarea name="step_{{loop.index0}}" maxlength="500">{{suggestions.get(loop.index0,content[:500])}}</textarea></label></fieldset>{% endfor %}<button>Save unapproved draft</button></form></html>""",i=i,name=row[0],cues=cues,suggestions=suggestions,error=error,enabled=bool(config and config[0]))


@app.route('/revisions/<int:i>/edit', methods=['GET','POST'])
def edit_revision(i):
    with closing(db()) as c,c:
        if request.method=='POST': c.execute('BEGIN IMMEDIATE')
        row=c.execute('SELECT r.title,r.steps,h.procedure_id FROM revisions r JOIN revision_history h ON h.revision=r.id WHERE r.id=?',(i,)).fetchone()
        if not row: abort(404)
        title,raw,procedure=row
        steps=json.loads(raw)
        source=c.execute('SELECT recording,cues FROM revision_sources WHERE revision=?',(i,)).fetchone()
        exceptions=load_exceptions(c,i)
        latest=c.execute('SELECT MAX(revision) FROM revision_history WHERE procedure_id=?',(procedure,)).fetchone()[0]
        if latest!=i: abort(409,'A newer revision exists. Return to the dashboard.')
        if request.method=='POST':
            new_title=request.form.get('title','').strip()
            new_steps=[v.strip() for v in request.form.getlist('step')]
            if not 1<=len(new_title)<=120 or len(new_steps)!=len(steps) or any(not 1<=len(v)<=500 for v in new_steps): abort(400)
            try:
                rules=parse_exceptions(request.form,len(steps)) if 'exceptions_present' in request.form else exceptions
            except ValueError as exc: abort(400,str(exc))
            new_id=c.execute('INSERT INTO revisions(title,steps) VALUES (?,?)',(new_title,json.dumps(new_steps))).lastrowid
            if rules: c.execute('INSERT INTO revision_exceptions VALUES (?,?)',(new_id,json.dumps(rules)))
            c.execute('INSERT INTO revision_history VALUES (?,?,?)',(new_id,procedure,i))
            if source: c.execute('INSERT INTO revision_sources VALUES (?,?,?)',(new_id,*source))
            return redirect('/')
    return render_template_string("""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Edit procedure</title><style>body{font:16px system-ui;max-width:800px;margin:2rem auto;padding:1rem}textarea{display:block;width:100%;margin:.5rem 0 1rem}input{max-width:100%}</style><h1>Correct procedure</h1><p><a href="/">Back to dashboard</a></p><p>Based on revision {{i}}. Saving creates a new unapproved revision. Existing approved exports remain unchanged. Step order and source references are preserved.</p><form method="post"><input type="hidden" name="csrf" value="{{csrf()}}"><label>Title <input name="title" required maxlength="120" value="{{title}}"></label>{% for step in steps %}<p><label>Step {{loop.index}}<textarea name="step" required maxlength="500" rows="3">{{step}}</textarea></label>{% if cues %}<small>Source: {{cues[loop.index0][0]}} – {{cues[loop.index0][1]}} · {{cues[loop.index0][2]}}</small>{% endif %}</p>{% endfor %}<h2>Exceptions and decisions</h2><p>Up to three exceptions. Check the condition before the selected step. If true, follow the exception action and stop the normal procedure. Leave unused rows blank.</p><input type="hidden" name="exceptions_present" value="1">{% for rule in rules %}<fieldset><legend>Exception {{loop.index}}</legend><label>Before step <select name="exception_step"><option value="">Unused</option>{% for step in steps %}<option value="{{loop.index0}}" {% if rule and rule[0]==loop.index0 %}selected{% endif %}>{{loop.index}}: {{step[:80]}}</option>{% endfor %}</select></label><label>Condition<textarea name="exception_condition" maxlength="200" rows="2">{{rule[1] if rule else ''}}</textarea></label><label>Action<textarea name="exception_action" maxlength="500" rows="3">{{rule[2] if rule else ''}}</textarea></label></fieldset>{% endfor %}<button>Save corrected draft</button></form></html>""",i=i,title=title,steps=steps,cues=json.loads(source[1]) if source else None,rules=exceptions+[None]*(3-len(exceptions)))


# The deployment operator controls the network destination, not browser input.
def ai_endpoint():
    return os.getenv('OLLAMA_URL','http://127.0.0.1:11434').rstrip('/')

@app.route('/settings/ai', methods=['GET','POST'])
def ai_settings():
    with closing(db()) as c,c:
        if request.method=='POST':
            model=request.form.get('model','').strip()
            if model and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}',model): abort(400)
            c.execute('INSERT INTO ai_settings VALUES (1,?) ON CONFLICT(id) DO UPDATE SET model=excluded.model',(model,))
            return redirect('/settings/ai')
        row=c.execute('SELECT model FROM ai_settings WHERE id=1').fetchone()
    return render_template_string("""<!doctype html><html lang="en"><meta charset="utf-8"><title>AI settings</title><h1>Local AI drafting</h1><p><a href="/">Back to dashboard</a></p><p>Optional Ollama provider. Transcript text is sent to the deployment-configured endpoint only when you request AI suggestions. Use a trusted local model. Leave blank to disable.</p><form method="post"><input type="hidden" name="csrf" value="{{csrf()}}"><label>Installed model <input name="model" maxlength="128" value="{{model}}"></label><button>Save settings</button></form></html>""",model=row[0] if row else '')



def load_exceptions(c, revision):
    row=c.execute('SELECT rules FROM revision_exceptions WHERE revision=?',(revision,)).fetchone()
    return json.loads(row[0]) if row else []


def parse_exceptions(form, step_count):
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
        if raw not in {str(n) for n in range(step_count)} or not 1<=len(condition)<=200 or not 1<=len(action)<=500 or not condition.isprintable() or not action.isprintable():
            raise ValueError('Each exception requires a valid step, condition and action.')
        key=(int(raw),condition.casefold())
        if key in seen: raise ValueError('Duplicate exception condition.')
        seen.add(key); rules.append([int(raw),condition,action])
    return sorted(rules,key=lambda r:r[0])
