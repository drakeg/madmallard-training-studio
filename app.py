import os, json, html, secrets, hmac, io, re, time
from pathlib import PurePath
from drafting import cues_from_srt
from ai_drafting import suggest, list_models, scan_local, PROVIDERS
from contextlib import closing
import database
from werkzeug.security import generate_password_hash, check_password_hash
from flask import Flask, request, redirect, abort, render_template, Response, session, send_file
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
    return database.connect(DB)

def csrf():
    if 'csrf' not in session:
        session['csrf'] = secrets.token_urlsafe(32)
    return session['csrf']

@app.context_processor
def security_context():
    with closing(db()) as c:
        brand = current_brand(c)
        assets = {k for (k,) in c.execute('SELECT kind FROM brand_assets WHERE brand=?',(brand[0],))}
    return {'csrf': csrf, 'brand': brand, 'brand_assets': assets}

@app.before_request
def protect():
    if request.endpoint in ('recordings', 'recording_download', 'recording_delete', 'branding', 'recording_transcript', 'source_draft', 'ai_settings', 'admin', 'admin_account', 'admin_revoke_sessions') and not session.get('owner'):
        return redirect('/login')
    if request.endpoint == 'recordings' and request.method == 'POST':
        request.max_content_length = 51 * 1024 * 1024
    if request.method == 'POST' and (not session.get('csrf') or not hmac.compare_digest(session['csrf'].encode(), request.form.get('csrf', '').encode())):
        abort(403)
    if request.endpoint in ('health', 'login', 'setup', 'static', 'brand_asset'):
        return
    if not session.get('owner'):
        return redirect('/login')
    with closing(db()) as c:
        if session.get('sv') != session_version(c):
            session.clear()
            return redirect('/login')

def session_version(c):
    row = c.execute('SELECT version FROM owner_sessions WHERE id=1').fetchone()
    return row[0] if row else 1

def revoke_sessions(c):
    c.execute('INSERT INTO owner_sessions VALUES (1,2) ON CONFLICT(id) DO UPDATE SET version=owner_sessions.version+1')

LOCKOUT_SECONDS = 15 * 60

def client_ip():
    if os.getenv('VERCEL') == '1':
        return request.headers.get('x-real-ip') or request.remote_addr or 'unknown'
    return request.remote_addr or 'unknown'

def login_keys():
    return [('ip:' + client_ip(), 5), ('account', 20)]

def login_locked(c, now):
    for key, limit in login_keys():
        row = c.execute('SELECT failures,locked_until FROM login_attempts WHERE key=?', (key,)).fetchone()
        if row and row[0] >= limit and row[1] > now: return True
    return False

def record_failure(c, now):
    """Count failures in a rolling 15-minute window; reaching the limit locks the key for the rest of it."""
    for key, limit in login_keys():
        row = c.execute('SELECT failures,locked_until FROM login_attempts WHERE key=?', (key,)).fetchone()
        failures = row[0] + 1 if row and row[1] > now else 1
        c.execute('INSERT INTO login_attempts VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET failures=excluded.failures,locked_until=excluded.locked_until', (key, failures, now + LOCKOUT_SECONDS))

@app.route('/setup', methods=['GET','POST'])
def setup():
    with closing(db()) as c, c:
        if c.execute('SELECT 1 FROM owner').fetchone(): return redirect('/login')
    if request.method == 'POST':
        username = request.form.get('username','').strip().lower()
        password = request.form.get('password','')
        if not 3 <= len(username) <= 80 or '@' not in username or not 12 <= len(password) <= 256: abort(400)
        try:
            with closing(db()) as c, c:
                c.execute('INSERT INTO owner VALUES (1,?,?)',(username,generate_password_hash(password)))
        except database.IntegrityError:
            return redirect('/login')
        return redirect('/login')
    return render_template("auth.html", heading='Create owner account', message='No admin exists yet. Enter your email and a password of at least 12 characters to create the admin account.', setup=True)

@app.route('/login', methods=['GET','POST'])
def login():
    with closing(db()) as c, c:
        owner = c.execute('SELECT username,password_hash FROM owner WHERE id=1').fetchone()
    if not owner: return redirect('/setup')
    if request.method == 'POST':
        now = int(time.time())
        with closing(db()) as c, c:
            database.begin_write(c)
            locked = login_locked(c, now)
            ok = not locked and request.form.get('username','').strip().lower() == owner[0].lower() and check_password_hash(owner[1],request.form.get('password',''))
            if ok:
                for key, _ in login_keys(): c.execute('DELETE FROM login_attempts WHERE key=?',(key,))
                version = session_version(c)
            elif not locked:
                record_failure(c, now)
        if locked:
            return render_template("auth.html",heading='Owner login',message='Too many failed sign-ins. Try again in 15 minutes.',setup=False),429
        if ok:
            session.clear()
            session['owner'] = True
            session['sv'] = version
            return redirect('/')
        return render_template("auth.html",heading='Owner login',message='Invalid credentials.',setup=False),401
    return render_template("auth.html",heading='Owner login',message='',setup=False)

@app.post('/logout')
def logout():
    session.clear()
    return redirect('/login')

@app.get('/')
def index():
    with closing(db()) as c, c:
        rows = [(i,t,json.loads(s),a,p,l,k) for i,t,s,a,p,l,k in c.execute("""SELECT r.id,r.title,r.steps,r.approved,h.procedure_id,
          (SELECT MAX(revision) FROM revision_history WHERE procedure_id=h.procedure_id),
          (SELECT MAX(x.id) FROM revisions x JOIN revision_history y ON y.revision=x.id WHERE y.procedure_id=h.procedure_id AND x.approved=1)
          FROM revisions r JOIN revision_history h ON h.revision=r.id ORDER BY h.procedure_id DESC,r.id DESC""")]
    return render_template("dashboard.html", rows=rows)
@app.post('/draft')
def draft():
    title = request.form.get('title','').strip()
    steps = [s.strip() for s in request.form.get('steps','').splitlines() if s.strip()]
    if not title or len(title)>120 or not 1<=len(steps)<=15 or any(len(s)>500 for s in steps): abort(400)
    with closing(db()) as c, c:
        revision=c.execute('INSERT INTO revisions(title,steps) VALUES (?,?) RETURNING id',(title,json.dumps(steps))).fetchone()[0]
        c.execute('INSERT INTO revision_history(revision,procedure_id) VALUES (?,?)',(revision,revision))
    return redirect('/')
@app.post('/approve/<int:i>')
def approve(i):
    with closing(db()) as c, c:
        database.begin_write(c)
        row=c.execute('SELECT r.approved,h.procedure_id FROM revisions r JOIN revision_history h ON h.revision=r.id WHERE r.id=?',(i,)).fetchone()
        if not row: abort(404)
        if row[0]: return redirect('/')
        latest=c.execute('SELECT MAX(revision) FROM revision_history WHERE procedure_id=?',(row[1],)).fetchone()[0]
        if i!=latest: abort(409,'A newer draft exists. Approve the latest revision instead.')
        c.execute('UPDATE revisions SET approved=1 WHERE id=?',(i,))
        c.execute('INSERT INTO approval_brands VALUES (?,?) ON CONFLICT DO NOTHING',(i,current_brand(c)[0]))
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
            database.begin_write(c)
            total = c.execute('SELECT COALESCE(SUM(length(media)),0) FROM recordings').fetchone()[0]
            if total+len(data)>MAX_LIBRARY: abort(413)
            c.execute('INSERT INTO recordings(name,media) VALUES (?,?)',(name,data))
        return redirect('/recordings')
    with closing(db()) as c:
        rows=c.execute('SELECT id,name,length(media),created_at FROM recordings ORDER BY id DESC').fetchall()
    return render_template("recordings.html",rows=rows)

@app.get('/recordings/<int:i>')
def recording_download(i):
    with closing(db()) as c:
        row=c.execute('SELECT name,media FROM recordings WHERE id=?',(i,)).fetchone()
    if not row: abort(404)
    response=send_file(io.BytesIO(row[1]),mimetype='application/octet-stream',as_attachment=True,download_name=row[0],max_age=0)
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['Cache-Control']='no-store'
    return response

@app.post('/recordings/<int:i>/delete')
def recording_delete(i):
    with closing(db()) as c, c:
        if not c.execute('DELETE FROM recordings WHERE id=? RETURNING id',(i,)).fetchone(): abort(404)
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


@app.route('/recordings/<int:i>/transcript', methods=['GET','POST'])
def recording_transcript(i):
    with closing(db()) as c:
        row=c.execute('SELECT name FROM recordings WHERE id=?',(i,)).fetchone()
        saved=c.execute('SELECT body FROM transcripts WHERE recording=?',(i,)).fetchone()
    if not row: abort(404)
    if request.method=='POST' and not saved:
        with closing(db()) as c, c:
            c.execute("INSERT INTO transcription_jobs(recording,status) VALUES (?, 'queued') ON CONFLICT(recording) DO UPDATE SET status='queued',error=NULL,token=NULL,lease_until=NULL WHERE transcription_jobs.status='failed'",(i,))
        return redirect(request.path)
    with closing(db()) as c:
        job=c.execute('SELECT status,error FROM transcription_jobs WHERE recording=?',(i,)).fetchone()
    return render_template("transcript.html",name=row[0],saved=saved,job=job,i=i)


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
            revision=c.execute('INSERT INTO revisions(title,steps) VALUES (?,?) RETURNING id',(title,json.dumps(steps))).fetchone()[0]
            c.execute('INSERT INTO revision_history(revision,procedure_id) VALUES (?,?)',(revision,revision))
            c.execute('INSERT INTO revision_sources VALUES (?,?,?)',(revision,i,json.dumps(sources)))
        return redirect('/')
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
            new_id=c.execute('INSERT INTO revisions(title,steps) VALUES (?,?) RETURNING id',(new_title,json.dumps(new_steps))).fetchone()[0]
            if rules: c.execute('INSERT INTO revision_exceptions VALUES (?,?)',(new_id,json.dumps(rules)))
            c.execute('INSERT INTO revision_history VALUES (?,?,?)',(new_id,procedure,i))
            if source: c.execute('INSERT INTO revision_sources VALUES (?,?,?)',(new_id,*source))
            return redirect('/')
    return render_template("edit_revision.html",i=i,title=title,steps=steps,cues=json.loads(source[1]) if source else None,rules=exceptions+[None]*(3-len(exceptions)))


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


@app.get('/admin')
def admin():
    with closing(db()) as c:
        username=c.execute('SELECT username FROM owner WHERE id=1').fetchone()
        config=load_ai_config(c)
        recordings=c.execute('SELECT COUNT(*) FROM recordings').fetchone()[0]
        jobs=dict(c.execute('SELECT status,COUNT(*) FROM transcription_jobs GROUP BY status'))
        procedures=c.execute('SELECT COUNT(DISTINCT procedure_id) FROM revision_history').fetchone()[0]
    return render_template('admin.html',username=username[0] if username else 'Not configured',model=(PROVIDERS[config['provider']][0]+' · '+config['model']) if config else 'Off',recordings=recordings,jobs=jobs,procedures=procedures)

@app.route('/admin/account',methods=['GET','POST'])
def admin_account():
    with closing(db()) as c,c:
        owner=c.execute('SELECT username,password_hash FROM owner WHERE id=1').fetchone()
        if not owner: return redirect('/setup')
        if request.method=='POST':
            username=request.form.get('username','').strip()
            current=request.form.get('current_password','')
            password=request.form.get('new_password','')
            if not check_password_hash(owner[1],current):
                return render_template('account.html',username=owner[0],error='Current password is incorrect.'),400
            if not 1<=len(username)<=80 or not username.isprintable() or (password and not 12<=len(password)<=256): abort(400)
            c.execute('UPDATE owner SET username=?,password_hash=? WHERE id=1',(username,generate_password_hash(password) if password else owner[1]))
            revoke_sessions(c)
            session.clear()
            return redirect('/login')
    return render_template('account.html',username=owner[0],error=None)

@app.post('/admin/sessions/revoke')
def admin_revoke_sessions():
    with closing(db()) as c, c:
        revoke_sessions(c)
    session.clear()
    return redirect('/login')
