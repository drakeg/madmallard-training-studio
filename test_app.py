import hashlib, io, json, os, re, shutil, tempfile, threading, unittest, zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree
from contextlib import closing
from unittest.mock import patch
from pathlib import Path
import app
import database
import renderers
import storage
import worker
class FakeStorage:
    """A tiny S3 stand-in. It does not check signatures; test_signed_links covers those."""
    @staticmethod
    def settings(endpoint,region=''): return {'S3_ENDPOINT':endpoint,'S3_BUCKET':'park','S3_ACCESS_KEY_ID':'test-id','S3_SECRET_ACCESS_KEY':'test-secret-key','S3_REGION':region,'NO_PROXY':'127.0.0.1','no_proxy':'127.0.0.1'}
    def __enter__(self):
        fake,self.objects,self.cors,self.down=self,{},None,False
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*_): pass
            def reply(self,code,body=b''):
                self.send_response(code); self.send_header('Content-Length',str(len(body))); self.end_headers()
                if self.command!='HEAD': self.wfile.write(body)
            def handle_any(self):
                url=urlsplit(self.path); key=url.path.removeprefix('/park').lstrip('/'); cors='cors' in parse_qs(url.query,keep_blank_values=True)
                body=self.rfile.read(int(self.headers.get('Content-Length') or 0))
                if fake.down: return self.reply(503)
                if self.command=='PUT':
                    if cors: fake.cors=body
                    else: fake.objects[key]=body
                    return self.reply(200)
                if self.command=='DELETE': fake.objects.pop(key,None); return self.reply(204)
                found=fake.cors if cors else fake.objects.get(key)
                self.reply(404) if found is None else self.reply(200,found)
            do_GET=do_HEAD=do_PUT=do_DELETE=handle_any
        self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler); threading.Thread(target=self.server.serve_forever,daemon=True).start()
        self.env=self.settings(f'http://127.0.0.1:{self.server.server_port}'); return self
    def __exit__(self,*_): self.server.shutdown(); self.server.server_close()
class Workflow(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        app.DB=str(Path(self.tmp.name)/'test.db')
        if database.database_url():  # Postgres run: start each test from an empty schema
            with closing(database.PostgresConnection(database.database_url())) as c, c:
                c.execute('DROP SCHEMA public CASCADE'); c.execute('CREATE SCHEMA public')
            database._pg_ready.clear()
        app.app.secret_key='test-secret'
        self.client=self.member('admin')
    def member(self,role,name=None):
        name=name or role
        with closing(app.db()) as c, c:
            i=c.execute('INSERT INTO users(username,name,password_hash,role) VALUES (?,?,?,?) RETURNING id',(f'{name}@example.com',name,'unusable',role)).fetchone()[0]
        client=app.app.test_client()
        with client.session_transaction() as s: s.update(uid=i,csrf='test-token',sv=1)
        return client
    def no_users(self):
        with closing(app.db()) as c, c: c.execute('DELETE FROM users')
    def post(self,url,data=None):
        return self.client.post(url,data={**(data or {}),'csrf':'test-token'})
    def test_approval_and_exports(self):
        self.assertEqual(self.post('/draft',data={'title':'Late arrival','steps':'Check reservation\nLeave welcome packet'}).status_code,302)
        self.assertEqual(self.client.get('/export/1/checklist').status_code,404)
        self.assertEqual(self.post('/approve/1').status_code,302)
        self.assertIn(b'Leave welcome packet',self.client.get('/export/1/checklist').data)
        self.assertIn(b'S0 --> S1',self.client.get('/export/1/diagram').data)
        self.post('/draft',data={'title':'Late arrival','steps':'New procedure'})
        self.assertEqual(self.client.get('/export/2/checklist').status_code,404)
        self.assertIn(b'Leave welcome packet',self.client.get('/export/1/checklist').data)
    def test_validation(self):
        self.assertEqual(self.post('/draft',data={'title':'','steps':''}).status_code,400)
        self.assertEqual(self.post('/approve/999').status_code,404)
        self.assertEqual(self.client.get('/health').status_code,200)
    def test_owner_access(self):
        self.no_users()
        self.client=app.app.test_client()
        self.assertEqual(self.client.get('/').status_code,302)
        self.assertEqual(self.client.post('/draft',data={}).status_code,403)
        keep={k:os.environ[k] for k in ('DATABASE_URL','POSTGRES_URL') if k in os.environ}
        with patch.dict('os.environ', keep, clear=True):
            self.assertEqual(self.client.get('/setup').status_code,200)
            with self.client.session_transaction() as s: token=s['csrf']
            data={'csrf':token,'username':'not-an-email','password':'long-password-123'}
            self.assertEqual(self.client.post('/setup',data=data).status_code,400)
            data['username']='Owner@Example.com'
            self.assertEqual(self.client.post('/setup',data=data).status_code,302)
            self.assertEqual(self.client.get('/setup').status_code,302)
            self.assertEqual(self.client.post('/login',data=data).status_code,302)
            self.assertEqual(self.client.get('/').status_code,200)
            with self.client.session_transaction() as s: token=s['csrf']
            self.assertEqual(self.client.post('/logout',data={'csrf':token}).status_code,302)
            self.assertEqual(self.client.get('/').status_code,302)
    def test_recordings(self):
        self.assertEqual(self.post('/recordings',{'recording':(io.BytesIO(b'example'),'../sample.wav')}).status_code,302)
        self.assertIn(b'sample.wav',self.client.get('/recordings').data)
        response=self.client.get('/recordings/1')
        self.assertEqual(response.data,b'example')
        self.assertIn('attachment',response.headers['Content-Disposition'])
        self.assertEqual(self.post('/recordings',{'recording':(io.BytesIO(b'bad'),'bad.html')}).status_code,415)
        self.assertEqual(self.post('/recordings',{'recording':(io.BytesIO(b''),'empty.wav')}).status_code,400)
        with patch.object(app,'MAX_RECORDING',2):
            self.assertEqual(self.post('/recordings',{'recording':(io.BytesIO(b'abc'),'large.wav')}).status_code,413)
        with patch.object(app,'MAX_LIBRARY',7):
            self.assertEqual(self.post('/recordings',{'recording':(io.BytesIO(b'a'),'extra.wav')}).status_code,413)
        with patch.dict('os.environ',{'VERCEL':'1'}):
            self.assertEqual(self.client.get('/recordings').status_code,200)
        self.client=app.app.test_client()
        self.assertEqual(self.client.get('/recordings/1').status_code,302)
        self.assertEqual(self.client.get('/recordings').status_code,302)
    def setup_owner(self):
        self.no_users()
        self.client=app.app.test_client()
        self.client.get('/setup')
        with self.client.session_transaction() as s: token=s['csrf']
        self.client.post('/setup',data={'csrf':token,'username':'owner@example.com','password':'long-password-123'})
        return token
    def login(self,client,token,password='long-password-123'):
        return client.post('/login',data={'csrf':token,'username':'owner@example.com','password':password})
    def test_login_throttling(self):
        token=self.setup_owner()
        for _ in range(5):
            self.assertEqual(self.login(self.client,token,'wrong-password-000').status_code,401)
        self.assertEqual(self.login(self.client,token).status_code,429)
        with patch.object(app.time,'time',return_value=app.time.time()+app.LOCKOUT_SECONDS+1):
            self.assertEqual(self.login(self.client,token).status_code,302)
            self.assertEqual(self.client.get('/').status_code,200)
    def test_session_revocation(self):
        token=self.setup_owner()
        self.assertEqual(self.login(self.client,token).status_code,302)
        other=app.app.test_client()
        other.get('/login')
        with other.session_transaction() as s: other_token=s['csrf']
        self.assertEqual(self.login(other,other_token).status_code,302)
        self.assertEqual(other.get('/').status_code,200)
        self.client.get('/account')
        with self.client.session_transaction() as s: token=s['csrf']
        self.assertEqual(self.client.post('/account/sessions/revoke',data={'csrf':token}).status_code,302)
        self.assertEqual(other.get('/').status_code,302)
        self.assertEqual(self.client.get('/').status_code,302)
    def test_brand_assets(self):
        png=b'\x89PNG\r\n\x1a\n'+b'x'*20
        base={'organization':'Pine Ridge','portal':'Staff Academy','primary_color':'#234d42'}
        self.assertEqual(self.client.post('/branding',data={**base,'csrf':'test-token','logo':(io.BytesIO(png),'logo.png'),'favicon':(io.BytesIO(png),'f.png')}).status_code,302)
        page=self.client.get('/').data
        self.assertIn(b'/brand/2/logo',page); self.assertIn(b'/brand/2/favicon',page)
        anonymous=app.app.test_client()
        response=anonymous.get('/brand/2/logo')
        self.assertEqual((response.status_code,response.mimetype,response.data),(200,'image/png',png))
        self.assertEqual(anonymous.get('/brand/2/other').status_code,404)
        self.assertEqual(self.post('/branding',base).status_code,302)
        self.assertEqual(anonymous.get('/brand/3/logo').status_code,200)
        self.assertEqual(self.post('/branding',{**base,'remove_logo':'1'}).status_code,302)
        self.assertEqual(anonymous.get('/brand/4/logo').status_code,404)
        self.assertEqual(anonymous.get('/brand/4/favicon').status_code,200)
        self.assertEqual(self.client.post('/branding',data={**base,'csrf':'test-token','logo':(io.BytesIO(b'<svg/>'),'x.svg')}).status_code,415)
        with patch.dict(app.BRAND_ASSET_LIMITS,{'logo':4}):
            self.assertEqual(self.client.post('/branding',data={**base,'csrf':'test-token','logo':(io.BytesIO(png),'logo.png')}).status_code,413)
    def test_recording_delete(self):
        self.post('/recordings',{'recording':(io.BytesIO(b'example'),'sample.wav')})
        self.post('/recordings/1/transcript')
        self.assertEqual(self.post('/recordings/1/delete').status_code,302)
        self.assertEqual(self.client.get('/recordings/1').status_code,404)
        self.assertEqual(self.post('/recordings/1/delete').status_code,404)
        with app.closing(app.db()) as c:
            self.assertIsNone(c.execute('SELECT 1 FROM transcription_jobs WHERE recording=1').fetchone())
        self.client=app.app.test_client()
        self.assertEqual(self.client.post('/recordings/2/delete').status_code,403)
    def test_brand_snapshots(self):
        self.assertEqual(self.post('/branding',{'organization':'Pine Ridge','portal':'Staff Academy','primary_color':'#234d42'}).status_code,302)
        self.assertIn(b'Staff Academy',self.client.get('/').data)
        self.assertEqual(self.post('/draft',{'title':'Arrival','steps':'Check reservation'}).status_code,302)
        self.assertEqual(self.post('/approve/1').status_code,302)
        before=self.client.get('/export/1/checklist').data
        self.assertIn(b'Pine Ridge',before)
        self.assertIn(b'#234d42',self.client.get('/export/1/diagram').data)
        self.assertEqual(self.post('/branding',{'organization':'New Name','portal':'New Portal','primary_color':'#123456'}).status_code,302)
        self.post('/approve/1')
        self.assertEqual(self.client.get('/export/1/checklist').data,before)
        self.assertEqual(self.post('/branding',{'organization':'Bad','portal':'Bad','primary_color':'#ffffff'}).status_code,400)
        with patch.dict('os.environ',{'VERCEL':'1'}):
            self.assertEqual(self.client.get('/branding').status_code,200)
        self.client=app.app.test_client()
        self.assertEqual(self.client.get('/branding').status_code,302)
    def test_transcription(self):
        self.post('/recordings',{'recording':(io.BytesIO(b'example'),'sample.wav')})
        self.assertEqual(self.post('/recordings/1/transcript').status_code,302)
        self.assertIn(b'Queued',self.client.get('/recordings/1/transcript').data)
        self.post('/recordings/1/transcript')
        self.assertTrue(worker.run_one(lambda media: 'Check reservation'))
        self.assertFalse(worker.run_one())
        self.assertIn(b'Check reservation',self.client.get('/recordings/1/transcript').data)
        with patch.dict('os.environ',{'VERCEL':'1'}):
            self.assertEqual(self.client.get('/recordings/1/transcript').status_code,200)
    def test_transcription_retry_and_expired_lease(self):
        self.post('/recordings',{'recording':(io.BytesIO(b'example'),'sample.wav')})
        self.post('/recordings/1/transcript')
        def fail(media):
            raise ValueError('Missing model')
        self.assertTrue(worker.run_one(fail))
        self.assertIn(b'Missing model',self.client.get('/recordings/1/transcript').data)
        self.post('/recordings/1/transcript')
        with app.closing(app.db()) as c, c:
            c.execute("UPDATE transcription_jobs SET status='running',lease_until=0 WHERE recording=1")
        self.assertFalse(worker.run_one())
        self.assertIn(b'Worker interrupted',self.client.get('/recordings/1/transcript').data)
        self.post('/recordings/1/transcript')
        self.assertTrue(worker.run_one(lambda media: 'Recovered transcript'))
        self.assertIn(b'Recovered transcript',self.client.get('/recordings/1/transcript').data)
    def test_source_draft(self):
        self.post('/recordings',{'recording':(io.BytesIO(b'example'),'sample.wav')})
        self.assertEqual(self.client.get('/recordings/1/draft').status_code,404)
        self.post('/recordings/1/transcript')
        srt='1\n00:00:01,000 --> 00:00:03,000\nCheck booking\n\n2\n00:00:04,000 --> 00:00:06,000\nLeave packet'
        worker.run_one(lambda media:srt)
        self.assertIn(b'Check booking',self.client.get('/recordings/1/draft').data)
        self.assertEqual(self.post('/recordings/1/draft',{'title':'Arrival','cue':'999','step_999':'Invalid'}).status_code,400)
        self.assertEqual(self.post('/recordings/1/draft',{'title':'Arrival','cue':['0','1'],'step_0':'Verify reservation','step_1':'Prepare packet'}).status_code,302)
        self.assertEqual(self.client.get('/export/1/checklist').status_code,404)
        self.assertEqual(self.post('/approve/1').status_code,302)
        body=self.client.get('/export/1/checklist').data
        self.assertIn(b'Verify reservation',body)
        self.assertIn(b'00:00:01,000 - 00:00:03,000',body)
        with patch.dict('os.environ',{'VERCEL':'1'}):
            self.assertEqual(self.client.get('/recordings/1/draft').status_code,200)
    def test_revision_history(self):
        self.post('/draft',{'title':'Arrival','steps':'Check reservation'})
        self.post('/approve/1')
        original=self.client.get('/export/1/checklist').data
        self.assertEqual(self.client.get('/revisions/1/edit').status_code,200)
        self.assertEqual(self.post('/revisions/1/edit',{'title':'Arrival','step':'Check booking'}).status_code,302)
        self.assertEqual(self.client.get('/export/2/checklist').status_code,404)
        self.assertEqual(self.post('/revisions/1/edit',{'title':'Arrival','step':'Stale change'}).status_code,409)
        self.assertEqual(self.post('/revisions/2/edit',{'title':'Arrival','step':'Verify booking'}).status_code,302)
        self.assertEqual(self.post('/approve/2').status_code,409)
        self.assertEqual(self.post('/approve/3').status_code,302)
        page=self.client.get('/').data
        self.assertIn(b'Historical approved',page); self.assertIn(b'Current approved',page)
        self.assertEqual(self.client.get('/export/1/checklist').data,original)
        self.assertIn(b'Verify booking',self.client.get('/export/3/checklist').data)
        self.assertEqual(self.post('/revisions/3/edit',{'title':'Arrival','step':['One','Two']}).status_code,400)
    def test_source_revision_history(self):
        self.post('/recordings',{'recording':(io.BytesIO(b'example'),'sample.wav')})
        self.post('/recordings/1/transcript')
        worker.run_one(lambda media:'1\n00:00:01,000 --> 00:00:03,000\nCheck booking')
        self.post('/recordings/1/draft',{'title':'Arrival','cue':'0','step_0':'Check booking'})
        self.assertIn(b'00:00:01,000',self.client.get('/revisions/1/edit').data)
        self.assertEqual(self.post('/revisions/1/edit',{'title':'Arrival','step':'Verify reservation'}).status_code,302)
        self.post('/approve/2')
        self.assertIn(b'00:00:01,000 - 00:00:03,000',self.client.get('/export/2/checklist').data)
    def test_ai_drafting_review(self):
        from ai_drafting import validate
        for invalid in [{'steps':[{'cue':True,'instruction':'Bad'}]}, {'steps':[{'cue':9,'instruction':'Bad'}]}, {'steps':[{'cue':0,'instruction':'A'},{'cue':0,'instruction':'B'}]}, {'steps':[]}]:
            with self.assertRaises(ValueError): validate(invalid,1)
        self.assertEqual(validate({'steps':[{'cue':0,'instruction':' Verify booking '}]},1),{0:'Verify booking'})
        self.post('/recordings',{'recording':(io.BytesIO(b'example'),'sample.wav')})
        self.post('/recordings/1/transcript')
        worker.run_one(lambda media:'1\n00:00:01,000 --> 00:00:03,000\nCheck booking')
        self.assertEqual(self.post('/settings/ai',{'action':'save','provider':'ollama','model':'local-model:latest'}).status_code,302)
        self.assertIn(b'local-model:latest',self.client.get('/settings/ai').data)
        self.assertIn(b'Ollama',self.client.get('/admin').data)
        with patch.object(app,'suggest',return_value={0:'Verify booking'}) as provider:
            response=self.post('/recordings/1/draft',{'action':'suggest'})
            self.assertIn(b'Verify booking',response.data)
            provider.assert_called_once()
        with app.closing(app.db()) as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM revisions').fetchone()[0],0)
        self.post('/recordings/1/draft',{'title':'Arrival','cue':'0','step_0':'Verify booking manually'})
        self.assertEqual(self.client.get('/export/1/checklist').status_code,404)
        with patch.object(app,'suggest',side_effect=ValueError('Provider unavailable')):
            self.assertIn(b'Provider unavailable',self.post('/recordings/1/draft',{'action':'suggest'}).data)
        with patch.dict('os.environ',{'VERCEL':'1'}):
            self.assertEqual(self.client.get('/settings/ai').status_code,200)
    def test_ai_providers(self):
        import ai_drafting
        def fake(url, payload=None, headers=None, timeout=0):
            calls.append((url,payload,headers))
            if ':1234/' in url and payload is None: raise OSError('nothing on LM Studio port')
            if url.endswith('/api/tags'): return {'models':[{'name':'llama3.2:latest'}]}
            if url.endswith('/models?limit=1000'): return {'data':[{'id':'claude-sonnet-4-5'}]}
            if 'generativelanguage' in url and url.endswith('pageSize=1000'): return {'models':[{'name':'models/gemini-2.5-flash','supportedGenerationMethods':['generateContent']},{'name':'models/embed','supportedGenerationMethods':['embedContent']}]}
            if url.endswith('/models'): return {'data':[{'id':'gpt-4.1-mini'},{'id':'whisper-1'},{'id':'gpt-4o-realtime'}]}
            if url.endswith('/messages'): return {'content':[{'type':'text','text':'Here: {"steps":[{"cue":0,"instruction":"Verify booking"}]}'}]}
            if ':generateContent' in url: return {'candidates':[{'content':{'parts':[{'text':'{"steps":[{"cue":0,"instruction":"Verify booking"}]}'}]}}]}
            if url.endswith('/chat/completions'): return {'choices':[{'message':{'content':'{"steps":[{"cue":0,"instruction":"Verify booking"}]}'}}]}
            if url.endswith('/api/chat'): return {'message':{'content':'{"steps":[{"cue":0,"instruction":"Verify booking"}]}'}}
            raise OSError('unreachable')
        calls=[]
        cues=[('00:00:01,000','00:00:02,000','Check booking')]
        with patch.object(ai_drafting,'_request',side_effect=fake):
            self.assertEqual(ai_drafting.list_models({'provider':'openai','api_key':'sk-test'}),['gpt-4.1-mini'])
            self.assertEqual(ai_drafting.list_models({'provider':'gemini','api_key':'g'}),['gemini-2.5-flash'])
            self.assertEqual(ai_drafting.list_models({'provider':'anthropic','api_key':'a'}),['claude-sonnet-4-5'])
            self.assertEqual(ai_drafting.scan_local(),{'ollama':['llama3.2:latest']})
            for p in ai_drafting.PROVIDERS:
                self.assertEqual(ai_drafting.suggest(cues,{'provider':p,'model':'m','api_key':'k'}),{0:'Verify booking'})
            self.assertFalse({'temperature','top_p','top_k'} & set(calls[-2][1]))  # current Claude models answer these with a 400
            self.assertEqual(calls[-2][2],{'x-api-key':'k','anthropic-version':'2023-06-01'})
            def old_server(url,payload=None,headers=None,timeout=0):
                if 'response_format' in payload: raise ai_drafting.urllib.error.HTTPError(url,400,'unsupported',{},None)
                return fake(url,payload,headers)
            with patch.object(ai_drafting,'_request',side_effect=old_server):
                self.assertEqual(ai_drafting.suggest(cues,{'provider':'openai_compatible','model':'m'}),{0:'Verify booking'})
            with patch.dict('os.environ',{},clear=True), self.assertRaises(ValueError):
                ai_drafting.list_models({'provider':'openai'})
            # Settings page: key is stored per provider, never echoed back.
            self.assertEqual(self.post('/settings/ai',{'action':'models','provider':'openai','api_key':'sk-secret-1234'}).status_code,200)
            page=self.client.get('/settings/ai').data
            self.assertNotIn(b'sk-secret-1234',page); self.assertIn(b'1234',page)
            self.assertIn(b'gpt-4.1-mini',self.post('/settings/ai',{'action':'models','provider':'openai'}).data)
            self.assertEqual(self.post('/settings/ai',{'action':'save','provider':'openai','model':'gpt-4.1-mini'}).status_code,302)
            self.assertIn(b'ChatGPT',self.client.get('/settings/ai').data)
            self.assertIn(b'llama3.2:latest',self.post('/settings/ai',{'action':'scan'}).data)
            self.assertEqual(self.post('/settings/ai',{'action':'save','provider':'bogus','model':'x'}).status_code,400)
            self.post('/settings/ai',{'action':'off'})
            self.assertIn(b'Off.',self.client.get('/settings/ai').data)
    def test_exception_revision(self):
        self.post('/draft',{'title':'Arrival','steps':'Check booking\nPrepare packet'})
        self.post('/approve/1')
        original=self.client.get('/export/1/checklist').data
        data={'title':'Arrival','step':['Check booking','Prepare packet'],'exceptions_present':'1','exception_step':['0','1'],'exception_condition':['No booking','Packet missing'],'exception_action':['Contact manager','Prepare replacement']}
        self.assertEqual(self.post('/revisions/1/edit',data).status_code,302)
        self.assertEqual(self.client.get('/export/2/diagram').status_code,404)
        self.assertEqual(self.post('/approve/2').status_code,302)
        self.assertIn(b'If No booking, then Contact manager',self.client.get('/export/2/checklist').data)
        graph=self.client.get('/export/2/diagram').data
        for edge in [b'Brand --> D0_0',b'D0_0 -->|No| S0',b'S0 --> D1_0',b'E0_0 --> STOP']:
            self.assertIn(edge,graph)
        self.assertEqual(self.client.get('/export/1/checklist').data,original)
        self.assertIn(b'Packet missing',self.client.get('/revisions/2/edit').data)
        data['exception_step']=['99','1']
        self.assertEqual(self.post('/revisions/2/edit',data).status_code,400)
        data['exception_step']=['0','0'];data['exception_condition']=['No booking','no booking']
        self.assertEqual(self.post('/revisions/2/edit',data).status_code,400)
    def test_shared_interface(self):
        for route in ['/', '/recordings', '/branding', '/settings/ai']:
            body=self.client.get(route).data
            self.assertIn(b'studio.css',body)
            self.assertIn(b'aria-label="Workspace"',body)
            self.assertIn(b'Powered by Mad Mallard Solutions',body)
        self.client=app.app.test_client()
        with self.client.get('/static/studio.css') as response:
            self.assertEqual(response.status_code,200)
        with patch.dict('os.environ',{}):
            self.assertIn(b'studio.css',self.client.get('/login',follow_redirects=True).data)
    def test_admin_console(self):
        self.assertIn(b'Manage branding',self.client.get('/admin').data)
        self.assertIn(b'Configure AI',self.client.get('/admin').data)
        self.assertIn(b'Admin console',self.client.get('/').data)
        anonymous=app.app.test_client()
        self.assertEqual(anonymous.get('/admin').status_code,302)
        self.assertEqual(anonymous.get('/account').status_code,302)
        with patch.dict('os.environ',{'VERCEL':'1'}):
            self.assertEqual(self.client.get('/admin').status_code,200)
            self.assertEqual(app.app.test_client().get('/admin').status_code,302)
    def test_vercel_database_path(self):
        with patch.dict('os.environ', {'VERCEL':'1','TRAINING_DB':'/data/training.sqlite3'}, clear=True):
            self.assertEqual(app.database_path(), '/tmp/training.sqlite3')
            anonymous=app.app.test_client()
            self.assertEqual(anonymous.get('/').status_code, 302)
            self.assertNotIn(b'demo', anonymous.get('/login',follow_redirects=True).data.lower())
        with patch.dict('os.environ', {'TRAINING_DB':'/data/training.sqlite3'}, clear=True):
            self.assertEqual(app.database_path(), '/data/training.sqlite3')
        with patch.dict('os.environ', {}, clear=True):
            self.assertEqual(app.database_path(), 'training.sqlite3')
    def test_postgres_url_selection(self):
        with patch.dict('os.environ', {}, clear=True):
            self.assertIsNone(database.database_url())
        with patch.dict('os.environ', {'POSTGRES_URL':'postgres://b'}, clear=True):
            self.assertEqual(database.database_url(), 'postgres://b')
        with patch.dict('os.environ', {'DATABASE_URL':'postgres://a','POSTGRES_URL':'postgres://b'}, clear=True):
            self.assertEqual(database.database_url(), 'postgres://a')
    def srt(self):
        return '1\n00:00:01,000 --> 00:00:03,000\nCheck booking\n\n2\n00:00:04,000 --> 00:00:06,000\nLeave packet'
    def approved(self,steps='Check booking\nLeave packet'):
        self.post('/draft',{'title':'Arrival <b>','steps':steps}); self.post('/approve/1')
    def test_every_route_needs_the_right_role(self):
        self.approved()
        self.post('/draft',{'title':'Secret draft','steps':'One'})
        staff,editor,anonymous=self.member('staff'),self.member('editor'),app.app.test_client()
        for rule in app.app.url_map.iter_rules():
            if rule.endpoint in app.PUBLIC: continue
            url=re.sub(r'<int:\w+>','1',rule.rule).replace('<kind>','pdf').replace('<slug>','staff-guide')
            for method in rule.methods&{'GET','POST'}:
                self.assertIn(anonymous.open(url,method=method).status_code,(302,403),url)
                need=app.ACCESS.get(rule.endpoint,2)
                for client,level in ((staff,0),(editor,1)):
                    if level<need: self.assertEqual(client.open(url,method=method,data={'csrf':'test-token'}).status_code,403,(url,method,level))
        self.assertNotIn(b'Secret draft',staff.get('/').data)
        self.assertEqual(staff.get('/procedures/2').status_code,404)
        self.assertEqual(staff.get('/procedures/1?revision=2').status_code,200)
        self.assertEqual(staff.get('/export/2/svg?inline=1').status_code,404)
        self.assertEqual(staff.get('/help/deployment').status_code,404)
        self.assertEqual(editor.get('/procedures/2').status_code,200)
        self.assertEqual(editor.get('/').status_code,200)
    def test_people(self):
        token=self.setup_owner(); self.login(self.client,token); self.client.get('/admin/people')
        with self.client.session_transaction() as s: token=s['csrf']
        send=lambda **d: self.client.post('/admin/people',data={'csrf':token,**d})
        page=send(action='add',name='Sam',username='Sam@Example.com',role='staff').data.decode()
        password=re.search(r'class="secret">([^<]+)<',page)[1]
        self.assertEqual(send(action='add',name='Sam',username='sam@example.com',role='staff').status_code,400)
        sam=app.app.test_client(); sam.get('/login')
        with sam.session_transaction() as s: st=s['csrf']
        sign=lambda p: sam.post('/login',data={'csrf':st,'username':'sam@example.com','password':p}).status_code
        self.assertEqual(sign(password),302)
        self.assertEqual(sam.get('/training').headers['Location'],'/account')
        sam.get('/account')
        with sam.session_transaction() as s: st=s['csrf']
        change=lambda new: sam.post('/account',data={'csrf':st,'name':'Sam','username':'sam@example.com','current_password':password,'new_password':new}).status_code
        self.assertEqual(change(password),400); self.assertEqual(change(''),400)
        self.assertEqual(change('my-own-password-1'),302)
        sam.get('/login')
        with sam.session_transaction() as s: st=s['csrf']
        self.assertEqual(sign('my-own-password-1'),302); self.assertEqual(sam.get('/training').status_code,200)
        with closing(app.db()) as c: ids=dict(c.execute('SELECT name,id FROM users').fetchall())
        self.assertEqual(send(action='deactivate',user=ids['owner']).status_code,400)
        self.assertEqual(send(action='deactivate',user=ids['Sam']).status_code,302)
        self.assertEqual(sam.get('/training').status_code,302)
        self.assertEqual(send(action='role',user='9999',role='staff').status_code,404)
    def test_owner_migration(self):
        self.no_users()
        with closing(app.db()) as c, c: c.execute("INSERT INTO owner VALUES (1,'Old@Example.com','hash')")
        database._pg_ready.clear()
        with closing(app.db()) as c: self.assertEqual(tuple(c.execute('SELECT username,role,active FROM users').fetchone()),('old@example.com','admin',1))
        self.assertEqual(app.app.test_client().get('/setup').headers['Location'],'/login')
    def test_training_signoff(self):
        self.approved()
        staff=self.member('staff','=cmd')
        self.assertIn(b'To do',staff.get('/').data)
        self.assertEqual(staff.post('/training/1/complete',data={'csrf':'test-token'}).status_code,302)
        self.assertIn(b'1 of 1 signed off',staff.get('/training').data)
        self.post('/revisions/1/edit',{'title':'Arrival','step':['A','B']})
        self.assertIn(b'1 of 1 signed off',staff.get('/training').data)
        self.post('/approve/2')
        self.assertIn(b'Please read it again',staff.get('/training').data)
        self.assertEqual(staff.post('/training/1/complete',data={'csrf':'test-token'}).status_code,409)
        self.assertIn(b'Updated',self.client.get('/training/records').data)
        body=self.client.get('/training/records.csv').data.decode()
        self.assertIn("'=cmd",body); self.assertIn('Needs review of new revision',body)
        self.post('/procedures/1/archive')
        self.assertEqual(staff.get('/procedures/1').status_code,404)
        self.post('/procedures/1/archive',{'restore':'1'})
        self.assertEqual(staff.get('/procedures/1').status_code,200)
    def test_flexible_editing(self):
        self.post('/transcripts',{'name':'Walk','transcript':self.srt()})
        self.assertEqual(self.client.get('/recordings/1').status_code,404)
        self.post('/recordings/1/draft',{'title':'Arrival','cue':['0','1'],'step_0':'Check','step_1':'Leave'})
        rules={'exceptions_present':'1','exception_step':'1','exception_condition':'No packet','exception_action':'Make one'}
        self.assertEqual(self.post('/revisions/1/edit',{'title':'Arrival','step_key':['1','n1','0'],'step':['Leave','New','Check'],**rules}).status_code,302)
        with closing(app.db()) as c: snap=app.load_snapshot(c,2,False)
        self.assertEqual(snap['steps'],['Leave','New','Check']); self.assertEqual(snap['exceptions'],[[0,'No packet','Make one']])
        self.assertEqual([x and x[2] for x in snap['sources']],['Leave packet',None,'Check booking'])
        self.post('/approve/2')
        for kind in ('checklist','pdf','svg','diagram','package'): self.assertEqual(self.client.get(f'/export/2/{kind}').status_code,200,kind)
        self.assertEqual(self.post('/revisions/2/edit',{'title':'A','step_key':['1'],'step':['x'],**rules,'exception_step':'0'}).status_code,400)
        self.assertEqual(self.post('/revisions/2/edit',{'title':'A','step_key':['1','1'],'step':['x','y']}).status_code,400)
    def test_transcript_formats(self):
        from drafting import cues_from_transcript as cues
        self.assertEqual(cues('WEBVTT\n\nintro\n00:01.000 --> 00:02.500 align:start\n<v Sam>Open the gate</v>'),[('00:00:01,000','00:00:02,500','Open the gate')])
        self.assertEqual([c[2] for c in cues('Open the gate. Check the log.')],['Open the gate.','Check the log.'])
        self.assertEqual(cues('Open\n\nClose')[1],('Line 2','Line 2','Close'))
        self.assertEqual(self.post('/transcripts',{'name':'x','transcript':' '}).status_code,400)
    def test_outputs(self):
        self.approved('Check <booking> & "gate"\n'+'Long '*90)
        with closing(app.db()) as c: snap=app.load_snapshot(c,1)
        snap['exceptions']=[[0,'x < y & z','Call "Ana"']]
        ElementTree.fromstring(renderers.svg(snap))
        self.assertTrue(renderers.pdf(snap).startswith(b'%PDF'))
        self.assertEqual(renderers.package(snap,b'v'),renderers.package(snap,b'v'))
        z=zipfile.ZipFile(io.BytesIO(renderers.package(snap,b'v')))
        manifest=json.loads(z.read('manifest.json'))
        for name,digest in manifest['files'].items(): self.assertEqual(hashlib.sha256(z.read(name)).hexdigest(),digest)
        page=z.read('index.html').decode()
        self.assertNotIn('<booking>',page); self.assertNotIn('Mad Mallard',page); self.assertNotIn('http',page)
        self.assertIsNone(renderers.logo_image({'logo':b'\x89PNG\r\n\x1a\nbroken'}))
        renderers.pdf({**snap,'logo':b'broken'})
    def test_video_queue(self):
        self.approved()
        self.assertEqual(self.client.get('/export/1/video').status_code,404)
        self.assertEqual(self.post('/export/1/video').status_code,302)
        self.assertTrue(worker.run_video(lambda snap: (_ for _ in ()).throw(OSError('x'))))
        self.assertIn(b'Video rendering failed',self.client.get('/procedures/1').data)
        self.post('/export/1/video')
        self.assertTrue(worker.run_video(lambda snap: b'mp4:'+snap['title'].encode())); self.assertFalse(worker.run_video())
        self.assertEqual(self.client.get('/export/1/video').data,b'mp4:Arrival <b>')
        self.assertEqual(self.client.get('/export/1/video?inline=1',headers={'Range':'bytes=0-2'}).status_code,206)  # Safari needs ranges
        self.assertIn(b'Not running',self.client.get('/admin').data); worker.heartbeat(); self.assertNotIn(b'Not running',self.client.get('/admin').data)
    @unittest.skipUnless(shutil.which('ffmpeg'),'FFmpeg not installed')
    def test_video_render(self):
        import video
        self.approved()
        with closing(app.db()) as c: snap=app.load_snapshot(c,1)
        self.assertIn(b'ftyp',video.render({**snap,'exceptions':[[0,'late','Call']]})[:12])
    def test_backup_restore(self):
        self.approved()
        self.post('/recordings',{'recording':(io.BytesIO(b'audio'),'a.wav')})
        self.post('/training/1/complete')
        with closing(app.db()) as c, c: c.execute("INSERT INTO ai_keys VALUES ('openai','sk-private')")
        with self.post('/admin/backup',{'media':'1'}) as response: data=response.data
        self.assertNotIn(b'sk-private',zipfile.ZipFile(io.BytesIO(data)).read('backup.json'))
        send=lambda blob,word='REPLACE': self.client.post('/admin/restore',data={'csrf':'test-token','confirm':word,'backup':(io.BytesIO(blob),'b.zip')})
        self.post('/draft',{'title':'Later','steps':'x'})
        self.assertEqual(send(data,'no').status_code,400); self.assertEqual(send(b'junk').status_code,400)
        broken=io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(data)) as z, zipfile.ZipFile(broken,'w') as out:
            body=json.loads(z.read('backup.json')); body['tables']['revisions']['rows'][0][1]=None; out.writestr('backup.json',json.dumps(body))
        self.assertEqual(send(broken.getvalue()).status_code,400)
        self.assertIn(b'Later',self.client.get('/').data)
        self.assertEqual(send(data).status_code,302)
        self.assertEqual(self.client.get('/').headers['Location'],'/login')
        with closing(app.db()) as c, c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM revisions').fetchone()[0],1)
            self.assertEqual(bytes(c.execute('SELECT media FROM recordings').fetchone()[0]),b'audio')
            self.assertEqual(c.execute('SELECT COUNT(*) FROM completions').fetchone()[0],1)
            self.assertEqual(app.insert_revision(c,'Next',['x']),2)
    def test_help(self):
        from help_center import TOPICS, HELP_FOR
        slugs={t[0] for t in TOPICS}
        self.assertLessEqual(set(HELP_FOR.values()),slugs)
        self.assertEqual({p.stem for p in Path('docs').glob('*.md')},slugs)
        pages={s:self.client.get('/help/'+s).data.decode() for s in slugs}
        for slug,page in pages.items():
            self.assertNotIn('.md"',page)
            for target,anchor in re.findall(r'href="/help/([a-z-]+)(?:#([^"]+))?"',page):
                self.assertIn(target,slugs)
                if anchor: self.assertIn(f'id="{anchor}"',pages[target],(slug,anchor))
        for endpoint,slug in HELP_FOR.items():
            self.assertLessEqual(next(t[2] for t in TOPICS if t[0]==slug),app.ACCESS.get(endpoint,2),endpoint)
        self.assertEqual(self.client.get('/help').status_code,200)
    def test_samples_and_secret(self):
        self.assertEqual(self.post('/samples').status_code,302); self.assertEqual(self.post('/samples').status_code,409)
        self.assertIn(b'Late arrival',self.client.get('/').data)
        app.app.secret_key=None
        app.app.test_client().get('/login'); first=app.app.secret_key
        app.app.secret_key=None
        app.app.test_client().get('/login'); self.assertEqual(app.app.secret_key,first); self.assertGreater(len(first),40)
    def user_id(self,name):
        with closing(app.db()) as c: return c.execute('SELECT id FROM users WHERE name=?',(name,)).fetchone()[0]
    def test_jobs(self):
        for title in ('Everyone reads this','Desk only','Mower only'): self.post('/draft',{'title':title,'steps':'x'})
        for i in (1,2,3): self.post(f'/approve/{i}')
        desk=self.member('staff','Desk'); newbie=self.member('staff','Newbie')
        self.assertEqual(desk.get('/training').data.count(b'<article'),3)  # nothing changes until a job is used
        self.post('/admin/jobs',{'action':'add','name':'Front desk'}); self.post('/admin/jobs',{'action':'add','name':'Maintenance'})
        self.assertEqual(self.post('/admin/jobs',{'action':'add','name':'front DESK'}).status_code,409)
        self.assertEqual(self.post('/admin/jobs',{'action':'add','name':' '}).status_code,400)
        self.assertEqual(self.post('/admin/jobs',{'action':'save','job':'99','name':'x'}).status_code,404)
        everyone=[str(self.user_id(n)) for n in ('admin','Desk','Newbie')]
        save=lambda job,name,procedures,users,listed=('1','2','3'): self.client.post('/admin/jobs',data={'csrf':'test-token','action':'save','job':job,'name':name,'listed_procedure':list(listed),'procedure':procedures,'listed_user':everyone,'user':users})
        self.assertEqual(save('1','Front desk',['2'],[everyone[1]]).status_code,302); save('2','Maintenance',['3'],[])
        page=desk.get('/training').data
        self.assertIn(b'Desk only',page); self.assertIn(b'Everyone reads this',page); self.assertNotIn(b'Mower only',page)
        self.assertNotIn(b'Desk only',newbie.get('/training').data)
        self.assertEqual(desk.get('/procedures/3').status_code,403); self.assertEqual(desk.get('/export/3/pdf').status_code,404)
        self.assertEqual(desk.post('/training/3/complete',data={'csrf':'test-token'}).status_code,403)
        self.assertEqual(desk.post('/training/2/complete',data={'csrf':'test-token'}).status_code,302)
        self.assertIn(b"isn't part of your job",self.client.get('/procedures/3').data)  # admins can read it without signing
        rows=self.client.get('/training/records.csv').data.decode().splitlines()
        self.assertEqual([r.split(',')[4] for r in rows if r.startswith('Desk,')],['Desk only','Everyone reads this'])
        self.assertEqual(sum(r.startswith('Newbie,') for r in rows),1); self.assertIn(b'Not assigned',self.client.get('/training/records').data)
        save('1','Office',[],[everyone[1]],listed=('1','3'))  # a row missing from the form, such as an archived procedure, keeps its job
        self.assertIn(b'Desk only',desk.get('/training').data); self.assertIn(b'For Office',self.client.get('/').data)
        self.post('/admin/people',{'action':'add','name':'Hire','username':'hire@example.com','role':'staff','job':'1'})
        with closing(app.db()) as c: self.assertEqual(app.job_names(c,'user')[self.user_id('Hire')],['Office'])
        self.assertIn(b'These will go to everyone: Desk only',self.client.get('/admin/jobs').data)
        self.post('/admin/jobs',{'action':'delete','job':'1'}); self.assertIn(b'Desk only',newbie.get('/training').data)
        with self.post('/admin/backup') as response: data=response.data
        self.post('/admin/jobs',{'action':'delete','job':'2'})
        self.client.post('/admin/restore',data={'csrf':'test-token','confirm':'REPLACE','backup':(io.BytesIO(data),'b.zip')})
        with closing(app.db()) as c, c:
            self.assertEqual(app.job_names(c,'procedure'),{3:['Maintenance']})
            self.assertEqual(c.execute("INSERT INTO jobs(name) VALUES ('Next') RETURNING id").fetchone()[0],3)
    def test_handbook(self):
        self.assertEqual(self.client.get('/handbook.pdf').status_code,404)
        for n in range(1,31):
            self.post('/draft',{'title':f'Routine {n:02d} <b>','steps':'Do it\nCheck it'}); self.post(f'/approve/{n}')
        self.post('/draft',{'title':'Unapproved','steps':'x'}); self.post('/procedures/30/archive')
        response=self.client.get('/handbook.pdf'); self.assertEqual(response.mimetype,'application/pdf')
        self.assertEqual(response.headers['Cache-Control'],'no-store')
        pages=lambda data: max(int(n) for n in re.findall(rb'/Count (\d+)',data))
        self.assertGreaterEqual(pages(response.data),30); self.assertNotIn(b'Unapproved',response.data)
        with closing(app.db()) as c, c:
            c.execute("INSERT INTO jobs(name) VALUES ('Desk')"); c.execute('INSERT INTO procedure_jobs SELECT id,1 FROM revisions WHERE id>2')
        staff=self.member('staff')
        self.assertEqual(pages(staff.get('/handbook.pdf?job=1').data),3)  # staff can't widen their own handbook
        self.assertGreaterEqual(pages(self.client.get('/handbook.pdf?job=1').data),30)
        self.assertEqual(self.client.get('/handbook.pdf?job=9').status_code,404)
        self.assertEqual(pages(self.client.get('/handbook.pdf?mine=1').data),3)
    def test_password_reset_command(self):
        import manage
        from contextlib import redirect_stdout
        self.setup_owner()
        with self.assertRaises(SystemExit) as missing: manage.main(['reset-password','nobody@example.com'])
        self.assertIn('owner@example.com',str(missing.exception))
        old=app.app.test_client()
        def sign_in(client,password):
            client.get('/login')
            with client.session_transaction() as s: token=s['csrf']
            return client.post('/login',data={'csrf':token,'username':'owner@example.com','password':password}).status_code
        self.assertEqual(sign_in(old,'long-password-123'),302)
        locked=app.app.test_client()
        for _ in range(5): sign_in(locked,'wrong')
        self.assertEqual(sign_in(locked,'long-password-123'),429)
        out=io.StringIO()
        with redirect_stdout(out): manage.main(['reset-password','Owner@Example.com'])
        password=re.search(r'Temporary password for .*: (\S+)',out.getvalue())[1]
        self.assertEqual(old.get('/').headers['Location'],'/login')
        self.assertEqual(sign_in(locked,'long-password-123'),401); self.assertEqual(sign_in(locked,password),302)
        self.assertEqual(locked.get('/').headers['Location'],'/account')
        with patch.dict('os.environ',{'DATABASE_URL':'postgresql://u:hunter2@db.example.com/x'}): self.assertNotIn('hunter2',manage.where())
    def test_signed_links(self):
        # Expected signature produced independently with boto3 for the same inputs.
        with patch.dict('os.environ',FakeStorage.settings('https://s3.example.com','eu-west-1')):
            url=storage.sign('PUT','recordings/a b~é.wav',expires=3600,headers={'content-length':5},now=1767225600)
            self.assertTrue(url.endswith('X-Amz-Signature=088ef9b6cdf268a647d983051f1669e87427b98b27bb1d0bd8d0f94cf5e8426d'),url)
    def test_direct_upload(self):
        def start(name='walk.m4a',size=5,client=None): return (client or self.client).post('/recordings/uploads',data={'csrf':'test-token','name':name,'size':size},headers={'Accept':'application/json'})
        finish=lambda key,client=None: (client or self.client).post('/recordings/uploads/finish',data={'csrf':'test-token','key':key},headers={'Accept':'application/json'})
        self.assertEqual(start().status_code,409); self.assertIn(b'Not connected',self.client.get('/admin/storage').data)
        with FakeStorage() as fake, patch.dict('os.environ',fake.env):
            self.assertIn(b'data-direct-upload',self.client.get('/recordings').data)
            self.assertIn(b'Everything works',self.post('/admin/storage').data); self.assertFalse(fake.objects)
            self.assertIn(b'<AllowedOrigin>http://localhost</AllowedOrigin>',fake.cors)
            fake.cors=b'<C><CORSRule><AllowedOrigin>https://other</AllowedOrigin><AllowedMethod>PUT</AllowedMethod></CORSRule></C>'
            self.assertIn(b'AllowedOrigins',self.post('/admin/storage').data); self.assertIn(b'https://other',fake.cors)  # existing rules are never replaced
            self.assertEqual(start('bad.html').status_code,415); self.assertEqual(start(size=0).status_code,400)
            too_big=start(size=app.MAX_RECORDING+1); self.assertEqual(too_big.status_code,413); self.assertIn('50 MiB',too_big.json['error'])
            self.assertEqual(start(client=self.member('staff')).status_code,403)
            first=start().json
            self.assertEqual(finish(first['key']).status_code,422)
            self.assertIn('content-length',first['url']); storage.urllib.request.urlopen(storage.urllib.request.Request(first['url'],data=b'audio',method='PUT')).close()
            self.assertEqual(finish(first['key'],self.member('editor')).status_code,404)
            self.assertEqual(finish(first['key']).status_code,200); self.assertEqual(finish(first['key']).status_code,404)
            with patch.object(app,'MAX_LIBRARY',9): self.assertEqual(start().status_code,413)
            download=self.client.get('/recordings/1'); self.assertEqual(download.status_code,302); self.assertIn('X-Amz-Expires=300',download.headers['Location'])
            self.assertNotIn('test-secret-key',download.headers['Location'])
            self.assertEqual(app.app.test_client().get('/recordings/1').headers['Location'],'/login')
            # The worker reads from storage, and a full backup carries the audio itself.
            self.post('/recordings/1/transcript'); heard=[]
            worker.run_one(lambda media: heard.append(media) or 'Check booking'); self.assertEqual(heard,[b'audio'])
            with self.post('/admin/backup',{'media':'1'}) as response: full=response.data
            with self.post('/admin/backup') as response: light=response.data
            # An abandoned upload is cleared a day later.
            stale=start().json['key']; fake.objects[stale]=b'x'
            with closing(app.db()) as c, c: c.execute('UPDATE pending_uploads SET created_at=0')
            start(); self.assertNotIn(stale,fake.objects)
            fake.down=True; self.assertEqual(self.post('/recordings/1/delete').status_code,502); self.assertIn(b'walk.m4a',self.client.get('/recordings').data)
            fake.down=False; self.assertEqual(self.post('/recordings/1/delete').status_code,302); self.assertNotIn(first['key'],fake.objects)
        def restored(data):
            with closing(app.db()) as c, c:
                database.begin_write(c); app.backup.restore(c,io.BytesIO(data))
                return bytes(c.execute('SELECT media FROM recordings').fetchone()[0]), c.execute('SELECT COUNT(*) FROM recording_objects').fetchone()[0]
        self.assertEqual(restored(full),(b'audio',0)); self.assertEqual(restored(light),(b'',0))
        with patch.dict('os.environ',fake.env): self.assertEqual(restored(light),(b'',1))
    def test_validation_tool(self):
        import validate
        self.assertEqual(validate.word_error_rate('lock the gate now','lock a gate'),.5)
        lines=validate.TRANSCRIPT.splitlines(); self.assertEqual(validate.score(lines)[0],[])
        self.assertEqual(len(validate.score(lines)[1]),3)
        self.assertIn('range 1 to 3',validate.score(['Test the water'])[0])
if __name__=='__main__': unittest.main()
