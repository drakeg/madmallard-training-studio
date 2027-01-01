import hashlib, io, json, os, re, shutil, tempfile, threading, unittest, zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree
from contextlib import closing
from unittest.mock import patch
from pathlib import Path
import app
import changes
import database
import mailer
import media
import renderers
import storage
import twofactor
import worker
AUDIO=b'fLaC-stand-in'  # recognized as a recording; nothing in the tests plays it
class FakeMail:
    """Stands in for a signed-in SMTP connection."""
    def __init__(self): self.sent=[]; self.connections=0; self.down=False
    def connect(self,config):
        self.connections+=1
        if self.down: raise OSError('down')
        return self
    def send_message(self,message):
        if message['To'].startswith('bad@'): raise mailer.smtplib.SMTPRecipientsRefused({})
        self.sent.append(message)
    def quit(self): pass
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
                query=parse_qs(url.query)
                if 'list-type' in query:
                    rows=''.join(f'<Contents><Key>{k}</Key><Size>{len(v)}</Size></Contents>' for k,v in sorted(fake.objects.items()) if k.startswith(query['prefix'][0]))
                    return self.reply(200,f'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><IsTruncated>false</IsTruncated>{rows}</ListBucketResult>'.encode())
                found=fake.cors if cors else fake.objects.get(key)
                if found is not None and self.headers.get('Range'): return self.reply(206,found[:int(self.headers['Range'].split('-')[1])+1])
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
        self.assertEqual(self.post('/recordings',{'recording':(io.BytesIO(AUDIO),'../sample.wav')}).status_code,302)
        self.assertIn(b'sample.wav',self.client.get('/recordings').data)
        response=self.client.get('/recordings/1')
        self.assertEqual(response.data,AUDIO)
        self.assertIn('attachment',response.headers['Content-Disposition'])
        self.assertEqual(self.post('/recordings',{'recording':(io.BytesIO(b'bad'),'bad.html')}).status_code,415)
        self.assertEqual(self.post('/recordings',{'recording':(io.BytesIO(b''),'empty.wav')}).status_code,400)
        with patch.object(app,'MAX_RECORDING',2):
            self.assertEqual(self.post('/recordings',{'recording':(io.BytesIO(b'abc'),'large.wav')}).status_code,413)
        with patch.object(app,'MAX_LIBRARY',7):
            self.assertEqual(self.post('/recordings',{'recording':(io.BytesIO(AUDIO),'extra.wav')}).status_code,413)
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
        self.post('/recordings',{'recording':(io.BytesIO(AUDIO),'sample.wav')})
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
        self.post('/recordings',{'recording':(io.BytesIO(AUDIO),'sample.wav')})
        self.assertEqual(self.post('/recordings/1/transcript').status_code,302)
        self.assertIn(b'Queued',self.client.get('/recordings/1/transcript').data)
        self.post('/recordings/1/transcript')
        self.assertTrue(worker.run_one(lambda media: 'Check reservation'))
        self.assertFalse(worker.run_one())
        self.assertIn(b'Check reservation',self.client.get('/recordings/1/transcript').data)
        with patch.dict('os.environ',{'VERCEL':'1'}):
            self.assertEqual(self.client.get('/recordings/1/transcript').status_code,200)
    def test_transcription_retry_and_expired_lease(self):
        self.post('/recordings',{'recording':(io.BytesIO(AUDIO),'sample.wav')})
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
        self.post('/recordings',{'recording':(io.BytesIO(AUDIO),'sample.wav')})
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
        self.post('/recordings',{'recording':(io.BytesIO(AUDIO),'sample.wav')})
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
        self.post('/recordings',{'recording':(io.BytesIO(AUDIO),'sample.wav')})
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
            url=re.sub(r'<int:\w+>','1',rule.rule).replace('<kind>','pdf').replace('<slug>','staff-guide').replace('<token>','x')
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
        self.assertEqual([[cue[2] for cue in x] for x in snap['sources']],[['Leave packet'],[],['Check booking']])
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
        self.post('/recordings',{'recording':(io.BytesIO(AUDIO),'a.wav')})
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
            self.assertEqual(bytes(c.execute('SELECT media FROM recordings').fetchone()[0]),AUDIO)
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
        def start(name='walk.m4a',size=len(AUDIO),client=None): return (client or self.client).post('/recordings/uploads',data={'csrf':'test-token','name':name,'size':size},headers={'Accept':'application/json'})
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
            self.assertIn('content-length',first['url']); storage.urllib.request.urlopen(storage.urllib.request.Request(first['url'],data=AUDIO,method='PUT')).close()
            self.assertEqual(finish(first['key'],self.member('editor')).status_code,404)
            self.assertEqual(finish(first['key']).status_code,200); self.assertEqual(finish(first['key']).status_code,404)
            with patch.object(app,'MAX_LIBRARY',9): self.assertEqual(start().status_code,413)
            download=self.client.get('/recordings/1'); self.assertEqual(download.status_code,302); self.assertIn('X-Amz-Expires=300',download.headers['Location'])
            self.assertNotIn('test-secret-key',download.headers['Location'])
            self.assertEqual(app.app.test_client().get('/recordings/1').headers['Location'],'/login')
            # The worker reads from storage, and a full backup carries the audio itself.
            self.post('/recordings/1/transcript'); heard=[]
            worker.run_one(lambda media: heard.append(media) or 'Check booking'); self.assertEqual(heard,[AUDIO])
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
        self.assertEqual(restored(full),(AUDIO,0)); self.assertEqual(restored(light),(b'',0))
        with patch.dict('os.environ',fake.env): self.assertEqual(restored(light),(b'',1))
    def test_stored_backups(self):
        self.approved(); self.post('/recordings',{'recording':(io.BytesIO(AUDIO),'a.wav')})
        ask=lambda url,**data: self.client.post(url,data={'csrf':'test-token',**data},headers={'Accept':'application/json'})
        names=lambda: re.findall(r'<option value="([^"]+\.zip)"',self.client.get('/admin/backup').data.decode())
        self.assertEqual(ask('/admin/backups/uploads',size=5).status_code,409)
        with FakeStorage() as fake, patch.dict('os.environ',fake.env):
            fake.objects['backups/notes.txt']=b'x'; self.assertEqual(names(),[])
            self.assertEqual(self.post('/admin/backup',{'media':'1','to':'storage'}).status_code,302)
            name,=names(); self.assertIn('-full-',name); saved=fake.objects['backups/'+name]
            link=self.client.get('/admin/backups/'+name); self.assertEqual(link.status_code,302); self.assertIn('X-Amz-Expires=300',link.headers['Location'])
            for bad in ('notes.txt','..%2Frecordings%2Fx','x'): self.assertEqual(self.client.get('/admin/backups/'+bad).status_code,404); self.assertEqual(self.post(f'/admin/backups/{bad}/delete').status_code,404)
            # A file from another server goes straight to the bucket; anything that isn't a ZIP is removed again.
            self.assertEqual(ask('/admin/backups/uploads',size=app.backup.MAX_UNPACKED+1).status_code,413); self.assertEqual(ask('/admin/backups/uploads',size=0).status_code,400)
            start=ask('/admin/backups/uploads',size=len(saved)).json; self.assertEqual(ask('/admin/backups/uploads/finish',key=start['key']).status_code,422)
            fake.objects['backups/'+start['key']]=b'junk'; self.assertEqual(ask('/admin/backups/uploads/finish',key=start['key']).status_code,415); self.assertNotIn('backups/'+start['key'],fake.objects)
            fake.objects['backups/'+start['key']]=saved; self.assertEqual(ask('/admin/backups/uploads/finish',key=start['key']).status_code,200); self.assertEqual(len(names()),2)
            self.post(f"/admin/backups/{start['key']}/delete"); self.assertEqual(names(),[name])
            self.post('/draft',{'title':'Later','steps':'x'})
            restore=lambda which,word='REPLACE': self.post('/admin/restore',{'stored':which,'confirm':word})
            self.assertEqual(restore(name,'no').status_code,400); self.assertEqual(restore('../x').status_code,404)
            broken=app.backup.new_name('full'); fake.objects['backups/'+broken]=b'PK junk'; self.assertEqual(restore(broken).status_code,400)
            fake.down=True; page=self.client.get('/admin/backup'); self.assertEqual(page.status_code,200); self.assertIn(b'role="alert"',page.data); self.assertIn(b'type="file" name="backup"',page.data)
            self.assertEqual(restore(name).status_code,502); fake.down=False
            self.assertIn(b'Later',self.client.get('/').data)
            self.assertEqual(restore(name).headers['Location'],'/login')
            with closing(app.db()) as c:
                self.assertEqual(c.execute('SELECT COUNT(*) FROM revisions').fetchone()[0],1)
                self.assertEqual(bytes(c.execute('SELECT media FROM recordings').fetchone()[0]),AUDIO)
    def test_scheduled_backups(self):
        self.approved(); anyone=app.app.test_client(); clock=[(int(app.time.time())//86400+1)*86400+9*3600]  # tomorrow, 09:00 UTC
        state=lambda: app.backup_state(self.connection())
        settings=lambda **data: self.post('/admin/backup/schedule',{'every':'day','keep':'2','media':'1',**data}).status_code
        self.assertEqual(settings(),409); self.assertEqual(anyone.get('/tasks/backup').json,{'status':'ok'})
        self.assertEqual(self.member('editor').post('/admin/backup/schedule',data={'csrf':'test-token','every':'off'}).status_code,403)
        with FakeStorage() as fake, patch.dict('os.environ',fake.env), patch.object(app.time,'time',lambda: clock[0]):
            autos=lambda: sorted(k for k in fake.objects if '-auto-' in k)
            tick=lambda days=0,seconds=0: (clock.__setitem__(0,clock[0]+days*86400+seconds),stamps.__setitem__(0,stamps[0]+1),anyone.get('/tasks/backup'))[-1]
            stamps=[0]; self.enterContext(patch.object(app.backup.time,'gmtime',lambda now=None,real=app.time.gmtime: real(clock[0] if now is None else now)))
            for bad in ({'every':'hourly'},{'keep':'0'},{'keep':'61'},{'keep':'x'}): self.assertEqual(settings(**bad),400)
            tick(); self.assertEqual(autos(),[]); self.assertEqual(settings(),302)
            self.post('/admin/backup',{'to':'storage'}); other=f"backups/{app.backup.new_name('auto-full','0'*8)}"; fake.objects[other]=b'another site'
            mine=lambda: [k for k in autos() if k!=other]
            response=tick(); self.assertEqual((response.status_code,response.json),(200,{'status':'ok'})); self.assertNotIn('Set-Cookie',response.headers); self.assertEqual(len(mine()),1)
            tick(seconds=7200); self.assertEqual(len(mine()),1)  # already done today
            tick(seconds=-10800+86400); self.assertEqual(len(mine()),2)  # an hour earlier the next day still counts
            first=mine()[0]; tick(1); self.assertEqual(len(mine()),2); self.assertNotIn(first,fake.objects)
            self.assertIn(other,fake.objects); self.assertTrue(any('-light-' in k and '-auto-' not in k for k in fake.objects))  # other sites' and manual backups stay
            page=self.client.get('/admin/backup').data; self.assertIn(b'Last saved',page); self.assertIn(b'Automatic, with recordings',page)
            # A failure deletes nothing, is shown to admins, and is retried no sooner than an hour later.
            kept=mine(); fake.down=True; self.assertEqual(tick(1).status_code,500); self.assertIn('503',state()['problem']); fake.down=False
            self.assertEqual(mine(),kept); self.assertIn(b'need attention',self.client.get('/admin').data)
            tick(seconds=600); self.assertEqual(mine(),kept); tick(seconds=3600); self.assertNotEqual(mine(),kept); self.assertIsNone(state()['problem'])
            with patch.object(storage,'delete',side_effect=storage.StorageError('No.')): self.assertEqual(tick(1).status_code,200)
            self.assertIn('could not be deleted',state()['problem']); self.assertEqual(len(mine()),3); tick(1); self.assertEqual(len(mine()),2)
            # Killed part way: nothing recorded, so say so once it can no longer be running.
            with patch.object(app.backup,'create',side_effect=SystemExit), self.assertRaises(SystemExit): clock[0]+=86400; app.run_scheduled_backup()
            self.assertTrue(state()['running']); clock[0]+=3601; self.assertIn("didn't finish",state()['problem']); worker.back_up(); self.assertIsNone(state()['problem'])
            settings(every='week',media=''); kept=mine(); tick(6); self.assertEqual(mine(),kept); self.assertIsNone(state()['problem']); tick(1); self.assertIn('-auto-light-',mine()[-1])
            clock[0]+=10*86400; self.assertIn('lately',state()['problem'])
            with patch.dict('os.environ',{'CRON_SECRET':'s3cret'}):
                kept=mine(); self.assertEqual(anyone.get('/tasks/backup').status_code,401); self.assertEqual(mine(),kept)
                self.assertEqual(anyone.get('/tasks/backup',headers={'Authorization':'Bearer s3cret'}).status_code,200); self.assertNotEqual(mine(),kept)
            # The schedule belongs to the site: a restore neither changes it nor carries it elsewhere.
            newest=mine()[-1]; self.assertNotIn(b'backup_schedule',zipfile.ZipFile(io.BytesIO(fake.objects[newest])).read('backup.json'))
            self.assertEqual(self.post('/admin/restore',{'stored':newest.removeprefix('backups/'),'confirm':'REPLACE'}).status_code,302); self.assertTrue(state()['on'])
            self.client=self.member('admin','second'); settings(every='off'); kept=mine(); tick(9); self.assertEqual(mine(),kept)
    def test_backup_alerts(self):
        self.approved(); self.member('admin','second'); self.member('editor'); clock=[(int(app.time.time())//86400+1)*86400+14*3600]; mail=FakeMail()
        with closing(app.db()) as c, c: c.execute("INSERT INTO users(username,name,password_hash,role,active) VALUES ('gone@example.com','Gone','x','admin',0)")
        with FakeStorage() as fake, patch.dict('os.environ',fake.env), patch.object(mailer,'connect',mail.connect), patch.object(app.time,'time',lambda: clock[0]):
            def run(days=1): clock[0]+=int(days*86400); return app.run_scheduled_backup()
            def sent(): found=[(m['To'],m['Subject'],m.get_content()) for m in mail.sent]; mail.sent.clear(); return found
            self.post('/admin/backup/schedule',{'every':'day','keep':'5'}); self.assertIn(b'Connect email',self.client.get('/admin/backup').data)
            fake.down=True; self.assertFalse(run()); self.assertEqual(sent(),[])  # no mail account: nothing to send with, and no error
            self.mail_setup(); self.assertIn(b'every admin gets an email',self.client.get('/admin/backup').data)
            mail.down=True; self.assertFalse(run()); mail.down=False  # mail was down too, so the next run tries again
            self.assertFalse(run()); messages=sent(); self.assertEqual({m[0] for m in messages},{'admin@example.com','second@example.com'})
            self.assertIn('backup failed',messages[0][1]); self.assertIn('503',messages[0][2]); self.assertIn('none yet',messages[0][2]); self.assertIn('https://park.example.com/admin/backup',messages[0][2]); self.assertNotIn('test-secret-key',messages[0][2])
            for _ in range(6): self.assertFalse(run())
            self.assertFalse(run(1/12)); self.assertEqual(sent(),[]); self.assertFalse(run()); self.assertEqual(len(sent()),2)  # once a week while it lasts
            fake.down=False; self.assertTrue(run()); self.assertEqual(sent(),[]); fake.down=True; self.assertFalse(run()); self.assertEqual(len(sent()),2)  # a new problem is news
            fake.down=False; self.assertTrue(run())
            with patch.object(storage,'delete',side_effect=storage.StorageError('No.')), patch.object(app.backup,'stored',return_value=[(app.backup.new_name('auto-light',self.connection().execute('SELECT site FROM backup_schedule').fetchone()[0]),'auto-light','',1)]*9): self.assertTrue(run())
            self.assertIn('need attention',sent()[0][1]); self.assertTrue(run())
            # A run that was cut off can't report itself, so the next one does, before it risks the same.
            with patch.object(app.backup,'create',side_effect=SystemExit):
                for _ in range(2):
                    with self.assertRaises(SystemExit): run()
            self.assertIn("didn't finish",sent()[0][2]); self.assertTrue(run()); self.assertEqual(sent(),[])
            # Turning it off after a failure and on again isn't an unfinished run.
            fake.down=True; run(); sent(); self.post('/admin/backup/schedule',{'every':'off'}); self.post('/admin/backup/schedule',{'every':'day','keep':'5'})
            self.assertIsNone(app.backup_state(self.connection())['problem']); fake.down=False; self.assertTrue(run()); self.assertEqual(sent(),[])
    def test_daily_reminders(self):
        self.approved(); self.member('staff','sam'); self.post('/training/1/complete'); self.post('/procedures/1/due',{'days':'2'})
        anyone=app.app.test_client(); mail=FakeMail(); clock=[int(app.time.time())]; url='/tasks/daily'
        with patch.object(mailer,'connect',mail.connect), patch.object(app.time,'time',lambda: clock[0]):
            self.assertEqual(anyone.get(url).json,{'status':'ok'}); self.mail_setup(); anyone.get(url); self.assertEqual(mail.connections,0)  # off until an admin ticks the box
            self.mail_setup(auto='1'); mail.down=True; response=anyone.get(url); self.assertEqual((response.status_code,response.json),(500,{'status':'failed'}))
            self.assertIn(b"reminders weren't sent",self.client.get('/admin/email').data); self.assertIn(b'reminders need attention',self.client.get('/admin').data)
            for _ in range(5): anyone.get(url)
            self.assertEqual(mail.connections,1)  # strangers can't hammer the mail server
            mail.down=False; clock[0]+=3600
            with patch.dict('os.environ',{'CRON_SECRET':'s3cret'}): self.assertEqual(anyone.get(url).status_code,401); self.assertEqual(mail.sent,[])
            with patch.object(app,'run_scheduled_backup',return_value=False): self.assertEqual(anyone.get(url).status_code,500)  # one failing doesn't stop the other
            self.assertEqual([m['To'] for m in mail.sent],['sam@example.com']); self.assertNotIn(b'need attention',self.client.get('/admin').data)
            clock[0]+=86400; self.assertEqual(anyone.get('/tasks/backup').status_code,200); self.assertEqual(len(mail.sent),1)  # every three days at most
            clock[0]+=2*86400; anyone.get('/tasks/backup'); self.assertEqual(len(mail.sent),2)
            clock[0]+=4*86400
            with patch.object(app,'send_reminders',side_effect=RuntimeError('x')), self.assertLogs(app.app.logger,'ERROR'): self.assertEqual(anyone.get(url).status_code,500)
    def test_require_two_factor(self):
        second,editor=self.member('admin','second'),self.member('editor'); rule='/admin/people/two-factor'
        send=lambda client,url,**data: client.post(url,data={'csrf':'test-token',**data})
        self.assertEqual(send(self.client,rule,require='1').status_code,409); self.assertEqual(second.get('/admin').status_code,200)
        with closing(app.db()) as c, c: c.execute('INSERT INTO two_factor VALUES (?,?,1,0)',(self.user_id('admin'),twofactor.new_secret()))
        self.assertIn(b"1 admin doesn&#39;t have it yet",self.client.get('/admin/people').data); self.assertEqual(send(self.client,rule,require='x').status_code,400); self.assertEqual(send(self.client,rule,require='1').status_code,302)
        self.assertIn(b'not set up',self.client.get('/admin/people').data); self.assertEqual(self.client.get('/admin').status_code,200); self.assertEqual(editor.get('/').status_code,200)
        # Someone already signed in is held at the setup page, for reading and for changing things.
        setup='/account/two-factor'
        for url in ('/','/admin','/training','/admin/people','/help'): self.assertEqual(second.get(url).headers['Location'],setup,url)
        self.assertEqual(send(second,rule,require='0').headers['Location'],setup); self.assertEqual(send(second,'/draft',title='x',steps='y').headers['Location'],setup)
        self.assertEqual(self.connection().execute('SELECT (SELECT COUNT(*) FROM revisions)+(SELECT admin_two_factor FROM sign_in_rules)').fetchone()[0],1)
        page=second.get(setup).data; self.assertIn(b'Set it up to continue',page); self.assertNotIn(b'Admin console',page); self.assertEqual(second.get('/account').status_code,200)
        with closing(app.db()) as c, c: c.execute('UPDATE users SET password_hash=? WHERE username=?',(app.generate_password_hash('long-password-123'),'second@example.com'))
        send(second,setup,action='start',password='long-password-123'); steps=[60_000_000]
        self.enterContext(patch.object(twofactor.time,'time',lambda: steps[0]*30))
        def code():
            steps[0]+=1
            with closing(app.db()) as c: return twofactor.code_at(c.execute('SELECT secret FROM two_factor WHERE user_id=?',(self.user_id('second'),)).fetchone()[0],steps[0])
        page=send(second,setup,action='confirm',code=code()); self.assertIn(b'recovery codes',page.data); self.assertIn(b'Admin console',page.data); self.assertEqual(second.get('/admin').status_code,200)
        # A new phone means disconnecting and setting up again, with nothing else open in between.
        self.assertIn(b'Move to a new phone',second.get(setup).data); self.assertEqual(send(second,setup,action='off',password='long-password-123',code=code()).headers['Location'],setup); self.assertEqual(second.get('/admin').headers['Location'],setup)
        # New admins and promoted people are covered; a temporary password still comes first.
        with closing(app.db()) as c, c: c.execute("UPDATE users SET role='admin',must_change=1 WHERE username='editor@example.com'")
        self.assertEqual(editor.get('/').headers['Location'],'/account')
        with closing(app.db()) as c, c: c.execute("UPDATE users SET must_change=0 WHERE username='editor@example.com'")
        self.assertEqual(editor.get('/').headers['Location'],setup)
        # Restoring a backup from before the rule doesn't lift it.
        with self.post('/admin/backup') as response: data=response.data
        self.assertNotIn(b'sign_in_rules',zipfile.ZipFile(io.BytesIO(data)).read('backup.json'))
        with closing(app.db()) as c, c: database.begin_write(c); app.backup.restore(c,io.BytesIO(data))
        with closing(app.db()) as c: self.assertTrue(app.two_factor_required(c)); version=c.execute('SELECT version FROM users WHERE id=?',(self.user_id('admin'),)).fetchone()[0]
        with self.client.session_transaction() as s: s['sv']=version
        send(self.client,rule,require='0')
        with second.session_transaction() as s: s['sv']=version
        self.assertEqual(second.get('/admin').status_code,200)
    def test_schedule_runs_once(self):
        with FakeStorage() as fake, patch.dict('os.environ',fake.env):
            self.post('/admin/backup/schedule',{'every':'day','keep':'5'}); results=[]
            threads=[threading.Thread(target=lambda: results.append(app.run_scheduled_backup())) for _ in range(5)]
            for t in threads: t.start()
            for t in threads: t.join()
            self.assertEqual(sorted(map(str,results)),['None']*4+['True']); self.assertEqual(len(fake.objects),1)
    def test_vercel_schedule(self):
        cron,=json.loads(Path('vercel.json').read_text())['crons']; self.assertEqual(app.app.test_client().get(cron['path']).status_code,200)
        self.assertRegex(cron['schedule'],r'^\d+ \d+ \* \* \*$')  # Vercel's free plan refuses anything more frequent than daily
    def connection(self):
        c=app.db(); self.addCleanup(c.close); return c
    def test_two_factor_codes(self):
        import base64
        secret=base64.b32encode(b'12345678901234567890').decode()  # RFC 6238, appendix B
        for now,code in ((59,'287082'),(1111111109,'081804'),(1234567890,'005924'),(20000000000,'353130')):
            self.assertEqual(twofactor.match(secret,code[:3]+' '+code[3:],now=now),now//30)
            self.assertIsNone(twofactor.match(secret,code,after=now//30,now=now)); self.assertIsNone(twofactor.match(secret,code,now=now+90))
        for bad in ('','28708','\u0662\u0668\u0667\u0660\u0668\u0662'): self.assertIsNone(twofactor.match(secret,bad,now=59))
        uri=twofactor.setup_uri(secret,'Juniper: Academy & Co','a+b@example.com'); self.assertTrue(uri.startswith('otpauth://totp/Juniper%20%20Academy%20%26%20Co%3Aa%2Bb%40example.com?secret=')); self.assertIn('<svg',twofactor.qr_svg(uri))
    def test_two_factor(self):
        token=self.setup_owner(); owner=self.client; password='long-password-123'; steps=[60_000_000]
        self.enterContext(patch.object(twofactor.time,'time',lambda: steps[0]*30))
        def row(sql='SELECT secret FROM two_factor'):
            with closing(app.db()) as c: return c.execute(sql).fetchone()
        def code(): steps[0]+=1; return twofactor.code_at(row()[0],steps[0])
        def send(client,url,**data):
            client.get('/login'); client.get('/account')
            with client.session_transaction() as s: t=s['csrf']
            return client.post(url,data={'csrf':t,**data})
        def sign_in(client): return send(client,'/login',username='owner@example.com',password=password)
        self.login(owner,token); laptop=app.app.test_client(); self.assertEqual(sign_in(laptop).headers['Location'],'/')
        url='/account/two-factor'; self.assertEqual(self.member('editor').get(url).status_code,403)
        self.assertIn(b'Off.',owner.get('/account').data); self.assertEqual(send(owner,url,action='start',password='nope').status_code,400); self.assertEqual(send(owner,url,action='confirm',code='1').status_code,409)
        page=send(owner,url,action='start',password=password); self.assertIn(b'class="qr"',page.data); self.assertEqual(page.headers['Cache-Control'],'no-store')
        self.assertEqual(send(app.app.test_client(),'/login',username='owner@example.com',password=password).headers['Location'],'/')  # not on until a code is accepted
        self.assertEqual(send(owner,url,action='confirm',code='000000x').status_code,400)
        page=send(owner,url,action='confirm',code=code()); recovery=re.findall(r'<code>([\w-]{14})</code>',page.data.decode()); self.assertEqual(len(set(recovery)),10)
        self.assertEqual(owner.get('/').status_code,200); self.assertEqual(laptop.get('/').status_code,302)  # other devices are signed out
        stored=[h for (h,) in self.connection().execute('SELECT code FROM recovery_codes').fetchall()]; self.assertFalse(set(recovery)&set(stored))
        # The password alone opens nothing.
        phone=app.app.test_client(); self.assertEqual(sign_in(phone).headers['Location'],'/login/code'); self.assertEqual(phone.get('/').headers['Location'],'/login'); self.assertEqual(phone.get('/admin').status_code,302)
        self.assertEqual(phone.get('/login/code').status_code,200); self.assertEqual(send(phone,'/login/code',code='abc').status_code,401)
        used=code(); self.assertEqual(send(phone,'/login/code',code=used).headers['Location'],'/'); self.assertEqual(phone.get('/admin').status_code,200)
        other=app.app.test_client(); sign_in(other); self.assertEqual(send(other,'/login/code',code=used).status_code,401)  # a code works once
        self.assertEqual(send(other,'/login/code',code=recovery[0].upper().replace('-',' ')).headers['Location'],'/')
        other=app.app.test_client(); sign_in(other); self.assertEqual(send(other,'/login/code',code=recovery[0]).status_code,401)
        # Wrong codes lock, and signing in with the password again doesn't lift that.
        for _ in range(4): send(other,'/login/code',code='1')
        sign_in(other); self.assertEqual(send(other,'/login/code',code=code()).status_code,429)
        with closing(app.db()) as c, c: c.execute('DELETE FROM login_attempts')
        self.assertEqual(send(other,'/login/code',code=code()).status_code,302)
        # Waiting too long, or an account change in between, means starting over.
        late=app.app.test_client(); sign_in(late)
        with late.session_transaction() as s: s['pending_at']-=601
        self.assertEqual(late.get('/login/code').headers['Location'],'/login'); self.assertEqual(app.app.test_client().get('/login/code').headers['Location'],'/login')
        self.assertEqual(send(owner,url,action='codes',password=password,code='bad').status_code,400)
        self.assertEqual(len(re.findall(r'<code>[\w-]{14}</code>',send(owner,url,action='codes',password=password,code=code()).data.decode())),10); self.assertIn(b'<strong>10</strong>',owner.get(url).data)
        # Backups leave secrets out; restoring keeps it on for the same email, even if the account's number changed.
        with send(owner,'/admin/backup') as response: data=response.data
        body=zipfile.ZipFile(io.BytesIO(data)).read('backup.json'); self.assertNotIn(row()[0].encode(),body); self.assertNotIn(b'recovery_codes',body)
        with closing(app.db()) as c, c: c.execute('UPDATE two_factor SET user_id=999'); c.execute('UPDATE recovery_codes SET user_id=999'); c.execute("UPDATE users SET id=999 WHERE username='owner@example.com'")
        with closing(app.db()) as c, c: database.begin_write(c); app.backup.restore(c,io.BytesIO(data))
        self.assertNotEqual(row('SELECT user_id FROM two_factor')[0],999); self.assertEqual(row('SELECT COUNT(*) FROM recovery_codes r JOIN two_factor t ON t.user_id=r.user_id')[0],10)
        fresh=app.app.test_client(); sign_in(fresh); self.assertEqual(send(fresh,'/login/code',code=code()).status_code,302)
        self.assertEqual(send(fresh,url,action='off',password=password,code=code()).headers['Location'],'/account'); self.assertEqual(fresh.get('/account').status_code,200); self.assertIsNone(row())
    def test_two_factor_lost_phone(self):
        import manage
        with closing(app.db()) as c, c:
            other=c.execute("INSERT INTO users(username,name,password_hash,role) VALUES ('lost@example.com','Lost',?,'admin') RETURNING id",(app.generate_password_hash('long-password-123'),)).fetchone()[0]
        def turn_on():
            with closing(app.db()) as c, c: c.execute('INSERT INTO two_factor VALUES (?,?,1,0)',(other,twofactor.new_secret())); twofactor.replace_recovery_codes(c,other)
        left=lambda: self.connection().execute('SELECT (SELECT COUNT(*) FROM two_factor)+(SELECT COUNT(*) FROM recovery_codes)').fetchone()[0]
        turn_on(); page=self.client.get('/admin/people').data; self.assertIn(b'Two-factor sign-in on',page); self.assertIn(b'1 of 2',self.client.get('/admin').data)
        self.post('/admin/people',{'action':'reset','user':other}); self.assertEqual(left(),11)  # a new password doesn't remove it
        self.assertTrue(manage.reset_password('lost@example.com')[1])
        self.assertEqual(self.member('editor').post('/admin/people',data={'csrf':'test-token','action':'two_factor_off','user':other}).status_code,403)
        self.assertEqual(self.post('/admin/people',{'action':'two_factor_off','user':other}).status_code,302); self.assertEqual(left(),0)
        turn_on(); manage.turn_off_two_factor('Lost@example.com'); self.assertEqual(left(),0)
        for email in ('lost@example.com','nobody@example.com'):
            with self.assertRaises(SystemExit): manage.turn_off_two_factor(email)
    def test_move_recordings(self):
        for n in range(3): self.post('/recordings',{'recording':(io.BytesIO(AUDIO+bytes([n])),f'{n}.wav')})
        self.post('/transcripts',{'name':'Words only','transcript':'Check booking'})
        self.assertEqual(self.post('/admin/storage/move').status_code,409)
        with FakeStorage() as fake, patch.dict('os.environ',fake.env):
            self.assertIn(b'3 recordings (',self.client.get('/admin/storage').data)
            fake.down=True; self.assertEqual(self.post('/admin/storage/move').status_code,502); self.assertEqual(app.load_media(1),AUDIO+b'\0'); fake.down=False
            with patch.object(storage,'size',return_value=1): self.assertEqual(self.post('/admin/storage/move').status_code,502)
            self.assertEqual(app.load_media(1),AUDIO+b'\0'); fake.objects.clear()
            # A recording deleted while its copy is being sent leaves nothing behind in the bucket.
            real=storage.put
            def racing(key,data):
                real(key,data)
                if data.endswith(b'\2'): self.post('/recordings/3/delete')
            with patch.object(storage,'put',racing): self.assertEqual(self.post('/admin/storage/move').headers['Location'],'/admin/storage?moved=2')
            self.assertEqual(sorted(fake.objects.values()),[AUDIO+b'\0',AUDIO+b'\1'])
            self.assertIn(b'Every recording is now in your bucket',self.client.get('/admin/storage?moved=2').data)
            self.assertEqual(app.load_media(2),AUDIO+b'\1'); self.assertEqual(self.client.get('/recordings/1').status_code,302)
            with closing(app.db()) as c: self.assertEqual(c.execute('SELECT COUNT(*) FROM recording_objects').fetchone()[0],2)
    def test_validation_tool(self):
        import validate
        self.assertEqual(validate.word_error_rate('lock the gate now','lock a gate'),.5)
        lines=validate.TRANSCRIPT.splitlines(); self.assertEqual(validate.score(lines)[0],[])
        self.assertEqual(len(validate.score(lines)[1]),3)
        self.assertIn('range 1 to 3',validate.score(['Test the water'])[0])
    def test_media_checks(self):
        kind=media.recording_type
        for head,want in ((b'RIFF\0\0\0\0WAVEfmt ','wav'),(b'OggS\0','ogg'),(b'\x1aE\xdf\xa3','webm'),(b'\0\0\0\x20ftypM4A ','mp4'),(b'ID3\x04','mp3'),(b'\0\0\xff\xfb\x90\x64','mp3'),
                          (b'\0\0\0\x20ftypheic',None),(b'\xff\xd8\xff\xe0',None),(b'%PDF-1.7',None),(b'<!doctype html>',None),(b'RIFF\0\0\0\0WEBP',None),(b'',None)): self.assertEqual(kind(head),want,head)
        response=self.post('/recordings',{'recording':(io.BytesIO(b'<script>'),'song.mp3')})
        self.assertEqual(response.status_code,415); self.assertIn(b'whatever its name says',response.data)
        with FakeStorage() as fake, patch.dict('os.environ',fake.env):
            send=lambda url,**data: self.client.post(url,data={'csrf':'test-token',**data},headers={'Accept':'application/json'})
            key=send('/recordings/uploads',name='x.mp3',size=8).json['key']; fake.objects[key]=b'<script>'
            self.assertEqual(send('/recordings/uploads/finish',key=key).status_code,415); self.assertFalse(fake.objects)
            self.assertEqual(send('/recordings/uploads/finish',key=key).status_code,404)
        self.assertIn(b'No recordings yet',self.client.get('/recordings').data)
    @unittest.skipUnless(shutil.which('ffmpeg'),'FFmpeg not installed')
    def test_damaged_recording_message(self):
        import transcription
        model=Path(self.tmp.name)/'model.bin'; model.write_bytes(b'x')
        with patch.dict('os.environ',{'WHISPER_MODEL':str(model)}), self.assertRaisesRegex(ValueError,'no sound'): transcription.transcribe(AUDIO)
    def jpeg(self,color='red',size=(2000,1000)):
        from PIL import Image
        image=Image.new('RGB',size,color); exif=Image.Exif(); exif[0x0112]=6; exif[0x010F]='SecretCamera'
        out=io.BytesIO(); image.save(out,'JPEG',exif=exif); return out.getvalue()
    def test_step_photos(self):
        from PIL import Image
        self.approved(); before=self.client.get('/export/1/package').data
        edit=lambda i,**d: self.client.post(f'/revisions/{i}/edit',data={'csrf':'test-token','title':'Arrival','step_key':['0','1'],'step':['Check booking','Leave packet'],**d})
        self.assertEqual(edit(1,photo_0=(io.BytesIO(b'<svg/>'),'x.jpg')).status_code,415)
        self.assertEqual(edit(1,photo_0=(io.BytesIO(self.jpeg()),'x.jpg')).status_code,302)
        shown=self.client.get('/revisions/2/photos/1'); self.assertEqual(shown.mimetype,'image/jpeg'); self.assertNotIn(b'SecretCamera',shown.data)
        self.assertEqual(Image.open(io.BytesIO(shown.data)).size,(640,1280))  # upright and shrunk
        for n in ('0','2','9'): self.assertEqual(self.client.get('/revisions/2/photos/'+n).status_code,404)
        staff=self.member('staff'); self.assertEqual(staff.get('/revisions/2/photos/1').status_code,404)
        self.post('/approve/2'); self.assertEqual(staff.get('/revisions/2/photos/1').status_code,200); self.assertIn(b'/revisions/2/photos/1',staff.get('/procedures/1').data)
        self.assertIn(b'DCTDecode',self.client.get('/export/2/pdf').data); self.assertEqual(self.client.get('/handbook.pdf').status_code,200)
        z=zipfile.ZipFile(io.BytesIO(self.client.get('/export/2/package').data)); self.assertEqual(z.read('photos/step-01.jpg'),shown.data); self.assertIn(b'photos/step-01.jpg',z.read('index.html'))
        self.assertEqual(self.client.get('/export/1/package').data,before)
        import video
        with closing(app.db()) as c: self.assertEqual(len(list(video.slides(app.load_snapshot(c,2)))),4)
        # The photo follows its step, can be replaced and removed, and old revisions keep theirs.
        self.assertEqual(edit(2,step_key=['1','0'],step=['Leave packet','Check booking']).status_code,302)
        self.assertEqual(self.client.get('/revisions/3/photos/2').data,shown.data)
        self.assertIn(b'Photo removed',self.client.get('/procedures/1?revision=4&compare=3').data if edit(3,remove_photo_1='1').status_code==302 else b'')
        self.assertEqual(self.client.get('/revisions/4/photos/2').status_code,404); self.assertEqual(self.client.get('/revisions/2/photos/1').data,shown.data)
        for media_too in (True,False):
            with self.post('/admin/backup',{'media':'1'} if media_too else {}) as response: data=response.data
            with closing(app.db()) as c, c: database.begin_write(c); app.backup.restore(c,io.BytesIO(data)); snap=app.load_snapshot(c,2)
            self.assertEqual(snap['photos'],[[shown.data],[]] if media_too else []); renderers.pdf(snap)
            self.client=self.member('admin',f'boss{media_too}')  # restoring signed everyone out
        with patch.object(app,'MAX_LIBRARY',10): self.assertEqual(edit(4,photo_0=(io.BytesIO(self.jpeg()),'x.jpg')).status_code,413)
    def test_edit_transcript_and_joined_lines(self):
        self.post('/transcripts',{'name':'Walk','transcript':self.srt()+'\n\n3\n00:00:07,000 --> 00:00:08,000\nIn the bocks'})
        self.assertEqual(self.post('/recordings/1/transcript').status_code,302)  # a stray request changes nothing
        self.assertEqual(self.post('/recordings/1/transcript',{'transcript':' '}).status_code,400)
        fixed=self.srt()+'\n\n3\n00:00:07,000 --> 00:00:08,000\nIn the box'
        self.assertEqual(self.post('/recordings/1/transcript',{'transcript':fixed}).status_code,302); self.assertNotIn(b'bocks',self.client.get('/recordings/1/transcript').data)
        self.assertEqual(self.post('/recordings/1/draft',{'title':'A','cue':'1','join':'0','step_1':'x'}).status_code,400)
        self.assertEqual(self.post('/recordings/1/draft',{'title':'Arrival','cue':['0','1'],'join':'2','step_0':'Check','step_1':'Leave the packet in the box'}).status_code,302)
        self.post('/approve/1'); body=self.client.get('/export/1/checklist').data.decode()
        self.assertIn('Step 2: 00:00:04,000 - 00:00:06,000; 00:00:07,000 - 00:00:08,000',body)
        for url in ('/procedures/1','/revisions/1/edit'): self.assertIn(b'In the box',self.client.get(url).data)
        self.assertEqual(self.client.get('/export/1/pdf').status_code,200)
        with closing(app.db()) as c, c: c.execute('UPDATE revision_sources SET cues=?',(json.dumps([['00:00:01,000','00:00:03,000','Old form'],None]),))  # as saved before this release
        self.assertIn(b'Old form',self.client.get('/procedures/1').data); self.assertIn(b'Step 1: 00:00:01,000 - 00:00:03,000',self.client.get('/export/1/checklist').data)
        self.post('/revisions/1/edit',{'title':'Arrival','step':['Check','Leave']}); self.assertIn(b'Old form',self.client.get('/revisions/2/edit').data)
    def test_compare(self):
        snap=lambda steps,rules=(),photos=None: {'title':'T','steps':steps,'exceptions':[list(r) for r in rules],'photo_ids':photos or [[] for _ in steps]}
        diff=lambda a,b: changes.compare(a,b)
        old=snap(['Unlock the door','Read the night log','Turn the sign'],[(1,'log missing','Call')])
        self.assertFalse(diff(old,old)['any'])
        result=diff(old,snap(['Check the gate','Unlock the front door','Read the night log'],[(2,'log missing','Call')]))
        self.assertEqual([(r['kind'],r['number']) for r in result['steps']],[('added',1),('changed',2),('same',3),('removed',None)])
        self.assertEqual(result['steps'][1]['words'],[('same','Unlock the'),('added','front'),('same','door')]); self.assertEqual(result['exceptions'],[])  # it stayed with its step
        self.assertEqual([k for k,_ in diff(old,snap(old['steps'],[(0,'log missing','Call')]))['exceptions']],['removed','added'])
        moved=diff(old,snap(['Turn the sign','Unlock the door','Read the night log'],[(2,'log missing','Call')])); self.assertEqual([r['notes'] for r in moved['steps']],[['Was step 3'],[],[]])
        self.assertEqual(diff(old,snap(old['steps'],old['exceptions'],[[7],[],[]]))['steps'][0]['notes'],['Photo added'])
        for a,b,note in (([1],[2],'Photo changed'),([1,2],[2],'Photo removed'),([1],[1,2,3],'2 photos added'),([1,2],[1,3],'Photos changed'),([1,2],[2,1],'Photos reordered'),([1],[1],None)): self.assertEqual(changes.photo_note(a,b),note)
        # Staff compare with what they signed, never with drafts.
        self.approved(); staff=self.member('staff'); self.assertNotIn(b'What changed',staff.get('/procedures/1').data)
        staff.post('/training/1/complete',data={'csrf':'test-token'})
        self.post('/revisions/1/edit',{'title':'Arrival','step':['Secret wording','Leave packet']}); self.post('/revisions/2/edit',{'title':'Arrival','step':['Check <i>booking','Leave packet']}); self.post('/approve/3')
        page=staff.get('/procedures/1?compare=2').data
        self.assertIn(b'since you signed it off',page); self.assertIn(b'&lt;i&gt;',page); self.assertNotIn(b'Secret',page)
        self.assertIn(b'Secret',self.client.get('/procedures/1?compare=2').data)
    def test_several_photos(self):
        """Up to four per step, in every output, and sites saved with one photo per step still work."""
        import video
        colors=('red','green','blue','yellow','black'); files=lambda *names: [(io.BytesIO(self.jpeg(n,(60,40))),n+'.jpg') for n in names]
        self.approved(); base={'title':'Arrival','step_key':['0','1'],'step':['Check booking','Leave packet']}
        self.assertEqual(self.post('/revisions/1/edit',{**base,'photo_0':files(*colors)}).status_code,400)
        self.assertEqual(self.post('/revisions/1/edit',{**base,'photo_0':files('red','green','blue')}).status_code,302); self.post('/approve/2')
        photo=lambda i,n,k: self.client.get(f'/revisions/{i}/photos/{n}/{k}')
        red,green,blue=(photo(2,1,k).data for k in (1,2,3)); self.assertEqual(len({red,green,blue}),3)
        for n,k in ((1,0),(1,4),(2,1)): self.assertEqual(photo(2,n,k).status_code,404)
        self.assertEqual(self.client.get('/revisions/2/photos/1').data,red)  # the address used before
        staff=self.member('staff'); page=staff.get('/procedures/1').data; self.assertIn(b'Photo 3 of 3 for step 1',page); self.assertEqual(staff.get('/revisions/2/photos/1/3').status_code,200)
        z=zipfile.ZipFile(io.BytesIO(self.client.get('/export/2/package').data)); self.assertEqual([z.read(f'photos/step-01{s}.jpg') for s in ('','-2','-3')],[red,green,blue]); self.assertIn('photos/step-01-3.jpg',json.loads(z.read('manifest.json'))['files'])
        self.assertEqual(self.client.get('/export/2/pdf').data.count(b'DCTDecode'),3)
        with closing(app.db()) as c: snap=app.load_snapshot(c,2)
        self.assertEqual(len(list(video.slides(snap))),6)
        # New photos join the kept ones; removing counts toward the limit; other revisions keep theirs.
        self.assertEqual(self.post('/revisions/2/edit',{**base,'photo_0':files('yellow','black')}).status_code,400)
        self.assertEqual(self.post('/revisions/2/edit',{**base,'step_key':['1','0'],'step':['Leave packet','Check booking'],'remove_photo_0':['1','3'],'photo_0':files('yellow')}).status_code,302)
        self.assertEqual(photo(3,2,1).data,green); self.assertEqual(photo(3,2,3).status_code,404); self.assertEqual(photo(2,1,3).data,blue)
        self.assertIn(b'Photos changed',self.client.get('/procedures/1?revision=3&compare=2').data)
        self.assertEqual(self.post('/revisions/3/edit',{**base,'photo_7':files('red')}).status_code,302)  # a photo for no step is ignored
        with closing(app.db()) as c, c: self.assertEqual(c.execute('SELECT COUNT(*) FROM photos').fetchone()[0],4); c.execute('UPDATE revision_photos SET photos=? WHERE revision=2',('[2, null]',))  # as saved before this release
        self.assertEqual(self.client.get('/revisions/2/photos/1').data,green); self.assertEqual(photo(2,2,1).status_code,404)
        for url in ('/procedures/1?revision=2','/export/2/pdf','/export/2/package','/handbook.pdf'): self.assertEqual(self.client.get(url).status_code,200,url)
    def test_photos_from_transcript(self):
        self.post('/transcripts',{'name':'Walk','transcript':self.srt()+'\n\n3\n00:00:07,000 --> 00:00:08,000\nChatter'})
        file=lambda color='red': (io.BytesIO(self.jpeg(color,(60,40))),'x.jpg')
        draft=lambda **d: self.post('/recordings/1/draft',{'title':'Arrival','cue':['0','1'],'step_0':'Check','step_1':'Leave it',**d})
        self.assertEqual(draft(photo_1=(io.BytesIO(b'nope'),'x.jpg')).status_code,415); self.assertEqual(draft(photo_1=[file()]*1+[file() for _ in range(4)]).status_code,400)
        with patch.object(app,'MAX_LIBRARY',10): self.assertEqual(draft(photo_1=file()).status_code,413)
        self.assertEqual(self.client.get('/procedures/1').status_code,404)  # nothing is half saved
        self.assertEqual(draft(photo_1=[file(),file('blue')],photo_2=file()).status_code,302)  # line 3 isn't ticked
        with closing(app.db()) as c: self.assertEqual(c.execute('SELECT COUNT(*) FROM photos').fetchone()[0],2); self.assertEqual(app.photo_ids(c,1,2),[[],[1,2]])
        self.assertEqual(self.client.get('/revisions/1/photos/2/2').status_code,200); self.assertEqual(self.member('staff').get('/revisions/1/photos/2/2').status_code,404)
        self.post('/transcripts',{'name':'Long','transcript':'\n'.join(f'{n} é line of the walk with quite a few more words in it to read' for n in range(2500))})
        fields={f'step_{n}':'é'*200 for n in range(2500)}
        self.assertEqual(self.post('/recordings/2/draft',{'title':'Long','cue':'2499',**fields,'photo_2499':file()}).status_code,302)  # without JavaScript every line is sent
        with patch.dict('os.environ',{'VERCEL':'1'}): self.assertEqual(app.photo_limit(),4_000_000)
    def test_exceptions_that_continue(self):
        import video
        self.post('/draft',{'title':'Arrival','steps':'One\nTwo\nThree\nFour'})
        data={'title':'Arrival','step_key':['0','1','2','3'],'step':['One','Two','Three','Four'],'exceptions_present':'1','exception_step':['1','1','2'],'exception_condition':['late','wet','dark'],
              'exception_action':['Call Ana','Dry it.','Get a <lamp>'],'exception_next':['3','1','0']}
        for bad in (['9','1','0'],['','1','0'],['3','1']): self.assertEqual(self.post('/revisions/1/edit',{**data,'exception_next':bad}).status_code,400)
        self.assertEqual(self.post('/revisions/1/edit',data).status_code,302); self.post('/approve/2')
        with closing(app.db()) as c: snap=app.load_snapshot(c,2)
        self.assertEqual(snap['exceptions'],[[1,'late','Call Ana',3],[1,'wet','Dry it.',1],[2,'dark','Get a <lamp>',0]])
        text=self.client.get('/export/2/checklist').data.decode()
        for line in ('Step 2: If late, then Call Ana. Then skip to step 4.','Step 2: If wet, then Dry it. Then carry on with step 2.','Step 3: If dark, then Get a <lamp>. Then go back to step 1.'): self.assertIn(line,text)
        self.assertNotIn('stop',text)
        graph=self.client.get('/export/2/diagram').data.decode().splitlines()
        for edge in ('E1_0 --> S3','E1_1 --> S1','E2_0 --> S0','D1_0 -->|No| D1_1'): self.assertIn('  '+edge,graph)
        self.assertNotIn('STOP','\n'.join(graph))
        svg=renderers.svg(snap); ElementTree.fromstring(svg); self.assertEqual(svg.count('url(#back)'),3); self.assertIn('Then skip to step 4.',svg); self.assertNotIn('Stop the normal',svg)
        self.assertTrue(renderers.pdf(snap).startswith(b'%PDF')); self.assertEqual(len(list(video.slides(snap))),9)
        z=zipfile.ZipFile(io.BytesIO(self.client.get('/export/2/package').data)); page=self.member('staff').get('/procedures/1').data.decode()
        for body in (page,z.read('index.html').decode()): self.assertIn('Then go back to step 1.',body); self.assertNotIn('Then stop here',body)
        # Both ends follow their steps; the same rule at new numbers isn't a change.
        moved={**data,'step_key':['3','0','1','2'],'step':['Four','One','Two','Three']}
        self.assertEqual(self.post('/revisions/2/edit',moved).status_code,302)
        with closing(app.db()) as c: later=app.load_snapshot(c,3,approved_only=False)
        self.assertEqual(later['exceptions'],[[2,'late','Call Ana',0],[2,'wet','Dry it.',2],[3,'dark','Get a <lamp>',1]]); self.assertEqual(changes.compare(snap,later)['exceptions'],[])
        plain={k:v for k,v in data.items() if not k.startswith('exception')}
        self.assertEqual(self.post('/revisions/3/edit',plain).status_code,302)  # a form without exception fields keeps them
        self.assertEqual(self.post('/revisions/4/edit',{**plain,'step_key':['0','1','2'],'step':['One','Two','Three']}).status_code,302)
        self.assertEqual(self.post('/revisions/5/edit',{**plain,'step_key':['1','2'],'step':['Two','Three']}).status_code,400)  # step 1 is where "late" continues
        # Stopping instead of continuing is a change, and is worded as one.
        stops={**later,'exceptions':[r[:3] for r in later['exceptions']]}; notes=changes.compare(later,stops)['exceptions']
        self.assertEqual(len(notes),6); self.assertTrue(notes[0][1].endswith('Then go back to step 1.')); self.assertTrue(notes[-1][1].endswith('Then stop here.'))
        self.assertIn('Stop the normal procedure',renderers.svg(stops)); self.assertNotIn('url(#back)',renderers.svg(stops))
    def test_register_filter(self):
        for title,steps in (('Pool closing','Lock the gate'),('Office','Read log'),('Bathhouse','Mop')): self.post('/draft',{'title':title,'steps':steps})
        self.post('/approve/1'); self.post('/admin/jobs',{'action':'add','name':'Desk & more'})
        with closing(app.db()) as c, c: c.execute('INSERT INTO procedure_jobs VALUES (2,1)')
        def titles(query): return re.findall(r'<h3><a[^>]+>([^<]+)',self.client.get('/?'+query).data.decode())
        self.assertEqual(titles('q=GATE+pool'),['Pool closing']); self.assertEqual(titles('state=pending'),['Bathhouse','Office']); self.assertEqual(titles('state=approved'),['Pool closing'])
        self.assertEqual(titles('job=Desk+%26+more'),['Office']); self.assertEqual(titles('job=-&q=mop'),['Bathhouse']); self.assertEqual(len(titles('state=odd')),3)
        self.assertIn(b'Nothing matches',self.client.get('/?q=%25zzz').data)
    def test_due_dates(self):
        self.approved(); staff=self.member('staff','Sam'); day=86400; now=app.time.time()
        due=lambda days,**d: self.post('/procedures/1/due',{'days':days,**d}).status_code
        for bad in ('0','-1','x','999'): self.assertEqual(due(bad),400)
        self.assertEqual(due('3'),302); self.assertEqual(self.post('/procedures/9/due',{'days':'3'}).status_code,404)
        self.assertIn(b'Due 20',staff.get('/training').data); self.assertIn(b'Nothing is overdue',self.client.get('/training/records').data)
        def state(name='Sam',p=1,ahead=0):
            with closing(app.db()) as c, patch.object(app.time,'time',return_value=now+ahead*day): return app.training_status(c)[1](self.user_id(name),p)
        self.assertFalse(state(ahead=3)[3]); self.assertTrue(state(ahead=5)[3])
        with patch.object(app.time,'time',return_value=now+5*day):
            self.assertIn(b'Overdue since',staff.get('/training').data); self.assertIn(b'2 people have',self.client.get('/training/records').data)
            self.assertIn(',Yes',self.client.get('/training/records.csv').data.decode())
        # Someone given an old procedure through a new job starts from that day, and so does a returning person.
        old,boss='2020-01-01 00:00:00',self.user_id('admin')
        with closing(app.db()) as c, c:
            c.execute("INSERT INTO jobs(name) VALUES ('Desk')"); c.execute('INSERT INTO procedure_jobs VALUES (1,1)')
            for sql in ('UPDATE users SET created_at=?','UPDATE approvals SET approved_at=?','UPDATE training_due SET since=?'): c.execute(sql,(old,))
            c.execute("INSERT INTO job_dates VALUES ('procedure',1,1,?)",(old,)); c.execute("INSERT INTO user_jobs VALUES (?,1)",(boss,))
        self.assertTrue(state('admin')[3])
        sam=str(self.user_id('Sam')); save=lambda **d: self.post('/admin/jobs',{'action':'save','job':'1','name':'Desk','listed_user':sam,'listed_procedure':'1',**d})
        save(user=sam,procedure='1'); self.assertFalse(state()[3])
        save(procedure='1'); save(); self.assertFalse(state('admin')[3])  # now for everyone, counted from today
        with closing(app.db()) as c, c: c.execute('UPDATE job_dates SET since=?',(old,))
        self.assertTrue(state()[3]); self.post('/admin/people',{'action':'deactivate','user':sam}); self.post('/admin/people',{'action':'activate','user':sam}); self.assertFalse(state()[3])
        self.post('/draft',{'title':'Second','steps':'x'}); self.assertEqual(due('',all='1'),302); self.assertIsNone(state()[2])
        due('5',all='1')
        with closing(app.db()) as c: self.assertEqual(c.execute('SELECT COUNT(*) FROM training_due').fetchone()[0],2)
    def mail_setup(self,**extra): return self.post('/admin/email',{'action':'save','host':'smtp.example.com','port':'587','username':'u','password':'hunter 2x','sender':'training@example.com','site_url':'https://park.example.com/',**extra})
    def test_email_settings(self):
        for bad in ({'host':'a b'},{'port':'0'},{'sender':'x'},{'sender':'a@b.com\nBcc: c@d.com'},{'site_url':'https://x.com/path'},{'site_url':'javascript:x'},{'password':''}): self.assertEqual(self.mail_setup(**bad).status_code,400,bad)
        self.assertEqual(self.mail_setup().status_code,302); page=self.client.get('/admin/email').data; self.assertNotIn(b'hunter 2x',page); self.assertIn(b'https://park.example.com"',page)
        self.assertEqual(self.mail_setup(password='').status_code,302)
        self.assertEqual(self.mail_setup(password='',host='evil.example.com').status_code,400)  # never send a saved password to another server
        with closing(app.db()) as c: self.assertEqual(mailer.load(c)['password'],'hunter 2x')
        with self.post('/admin/backup') as response: self.assertNotIn(b'hunter 2x',zipfile.ZipFile(io.BytesIO(response.data)).read('backup.json'))
        fake=FakeMail()
        with patch.object(mailer,'connect',fake.connect):
            self.assertIn(b'Test sent',self.post('/admin/email',{'action':'test'}).data); self.assertEqual(fake.sent[0]['To'],'admin@example.com')
            fake.down=True; self.assertIn(b'could not be reached',self.post('/admin/email',{'action':'test'}).data)
        class Plain:
            def __init__(self,*_,**__): self.closed=False
            def ehlo(self): pass
            def has_extn(self,_): return False
            def close(self): self.closed=True
            def login(self,*_): raise AssertionError('password sent without encryption')
        with patch.object(mailer.smtplib,'SMTP',Plain), closing(app.db()) as c, self.assertRaisesRegex(mailer.MailError,'encryption'): mailer.connect(mailer.load(c))
        self.post('/admin/email',{'action':'off'}); self.assertIn(b'Connect a mail server',self.client.get('/admin/email').data)
    def test_invitation_and_reset(self):
        self.assertEqual(app.app.test_client().get('/forgot').headers['Location'],'/login')
        self.assertEqual(self.post('/admin/people',{'action':'invite','user':'1'}).status_code,400)
        self.mail_setup(); fake=FakeMail()
        link=lambda: re.search(r'https://park\.example\.com(/password/\S+)',fake.sent[-1].get_content())[1]
        def visitor():
            client=app.app.test_client(); client.get('/login')
            with client.session_transaction() as s: return client,s['csrf']
        with patch.object(mailer,'connect',fake.connect):
            add=lambda name: self.post('/admin/people',{'action':'add','name':name,'username':name+'@example.com','role':'staff','invite':'1'})
            response=add('sam'); self.assertEqual(response.status_code,302); self.assertIn(b'Invitation sent to sam@example.com',self.client.get(response.headers['Location']).data)
            self.assertIn('Your organization',fake.sent[-1]['From']); first=link()
            self.post('/admin/people',{'action':'invite','user':self.user_id('sam')}); second=link(); self.assertNotEqual(first,second)
            client,token=visitor(); self.assertEqual(client.get(first).status_code,404)
            page=client.get(second); self.assertEqual((page.status_code,page.headers['Referrer-Policy']),(200,'no-referrer')); self.assertIn(b'sam@example.com',page.data)
            choose=lambda url,password: client.post(url,data={'csrf':token,'new_password':password}).status_code
            self.assertEqual(choose(second,'short'),400); self.assertEqual(choose(second,'sams-own-password'),302)
            client,token=visitor(); self.assertEqual(choose(second,'another-password'),404)
            sign=lambda password: client.post('/login',data={'csrf':token,'username':'sam@example.com','password':password}).status_code
            self.assertEqual(sign('sams-own-password'),302); self.assertEqual(client.get('/training').status_code,200)
            # Reset: same answer for known and unknown addresses, and the link ignores a forged Host header.
            evil='http://evil.example.com'; asker=app.app.test_client(); asker.get('/forgot',base_url=evil)
            with asker.session_transaction(base_url=evil) as s: at=s['csrf']
            ask=lambda name: asker.post('/forgot',data={'csrf':at,'username':name},base_url=evil)
            count,opened=len(fake.sent),fake.connections; unknown=ask('nobody@example.com'); self.assertEqual((len(fake.sent),fake.connections),(count,opened+1))
            known=ask('sam@example.com'); self.assertEqual(known.data,unknown.data); reset=link()
            with patch.object(app.time,'time',return_value=app.time.time()+3601): self.assertEqual(client.get(reset).status_code,404)
            self.assertEqual(client.get(reset).status_code,200)
            for n in range(3): ask(f'other{n}@example.com')
            self.assertEqual(ask('sam@example.com').status_code,400)  # five requests from one network
            with self.post('/admin/backup') as response: data=response.data
            with closing(app.db()) as c, c: database.begin_write(c); app.backup.restore(c,io.BytesIO(data))
            self.assertEqual(app.app.test_client().get(reset).status_code,404)  # a restore cancels links
            self.client=self.member('admin','boss')
            self.post('/admin/people',{'action':'invite','user':self.user_id('sam')}); last=link()
            self.post('/admin/people',{'action':'deactivate','user':self.user_id('sam')}); self.assertEqual(app.app.test_client().get(last).status_code,404)
            fake.down=True; page=add('kim'); self.assertEqual(page.status_code,400); self.assertIn(b'class="secret"',page.data); self.assertIn(b'was not sent',page.data)
    def test_reminders(self):
        self.approved(); self.member('staff','sam'); self.member('staff','bad'); done=self.member('staff','ann'); done.post('/training/1/complete',data={'csrf':'test-token'})
        self.post('/training/1/complete'); editor=self.member('editor','ed'); fake=FakeMail()
        self.assertEqual(self.post('/training/remind').status_code,409); self.mail_setup()
        with patch.object(mailer,'connect',fake.connect):
            fake.down=True; self.assertEqual(self.post('/training/remind').status_code,409); fake.down=False
            response=editor.post('/training/remind',data={'csrf':'test-token'}); self.assertEqual(response.headers['Location'],'/training/records?sent=2&recent=0&refused=1')
            self.assertEqual({m['To'] for m in fake.sent},{'sam@example.com','ed@example.com'}); self.assertIn('Arrival <b>',fake.sent[0].get_content()); self.assertIn('https://park.example.com/training',fake.sent[0].get_content())
            self.assertIn(b'Sent 2 reminders',self.client.get(response.headers['Location']).data)
            self.assertEqual(app.send_reminders(),(0,3,0)); self.assertEqual(app.send_reminders(auto=True),(0,0,0))
            self.mail_setup(auto='1'); self.assertEqual(app.send_reminders(auto=True),(0,0,0))  # nothing has a due date
            self.post('/procedures/1/due',{'days':'2'}); self.assertEqual(app.send_reminders(auto=True),(0,3,0))
            self.post('/procedures/1/due',{'days':'3'})  # not late yet three days on, whatever the time of day
            with patch.object(app.time,'time',return_value=app.time.time()+3*86400+60): worker.remind()
            self.assertEqual(len(fake.sent),4); self.assertIn('due 20',fake.sent[-1].get_content())
    def test_upgrade_from_previous_release(self):
        """Data written before this release, without its tables, still works everywhere."""
        self.approved(); self.post('/revisions/1/edit',{'title':'Arrival','step':['A','B']}); self.post('/approve/2')
        with closing(app.db()) as c, c:
            for table in ('photos','revision_photos','training_due','job_dates','reminder_log','mail_config','password_links','two_factor','recovery_codes','backup_schedule','backup_alerts','task_runs','sign_in_rules'): c.execute(f'DROP TABLE {table}')
        with patch.object(app.backup,'TABLES',[t for t in app.backup.TABLES if t not in ('photos','revision_photos','training_due','job_dates')]), closing(database.PostgresConnection(database.database_url()) if database.database_url() else database.sqlite3.connect(app.DB)) as c:
            with app.backup.create(c) as old: data=old.read()
        database._pg_ready.clear()
        for url in ('/','/training','/training/records','/procedures/1','/revisions/2/edit','/admin','/admin/people','/export/2/package','/handbook.pdf'): self.assertEqual(self.client.get(url).status_code,200,url)
        self.assertEqual(self.client.post('/admin/restore',data={'csrf':'test-token','confirm':'REPLACE','backup':(io.BytesIO(data),'b.zip')}).status_code,302)
    def test_white_label(self):
        """A complete fictional brand reaches every page and output, and ours reaches no export."""
        from PIL import Image
        import video
        logo=io.BytesIO(); Image.new('RGB',(300,120),'#7a2f12').save(logo,'PNG'); logo.seek(0); marks=re.compile('Mad ?Mallard|Training Studio',re.I)
        brand={'organization':'Juniper Bend RV Resort','portal':'Juniper Academy','primary_color':'#5b2a4e'}
        self.assertEqual(self.client.post('/branding',data={**brand,'csrf':'test-token','logo':(logo,'logo.png'),'favicon':(io.BytesIO(logo.getvalue()),'f.png')}).status_code,302)
        self.post('/samples'); self.post('/approve/1'); staff=self.member('staff')
        body=lambda page: re.sub(r'<footer>.*?</footer>','',page.get_data(as_text=True))
        pages=[app.app.test_client().get('/login')]+[staff.get(u) for u in ('/','/procedures/1','/account','/help','/missing')]+[staff.get('/help/'+s) for s in ('getting-started','staff-guide','troubleshooting')]
        pages+=[self.client.get(u) for u in ('/','/recordings','/training/records','/admin','/admin/people','/admin/jobs','/admin/email','/admin/backup','/admin/storage','/settings/ai','/branding','/revisions/2/edit','/account/two-factor')]
        for page in pages:
            text=body(page); self.assertIn('Juniper Academy',text); self.assertIn('--accent:#5b2a4e',text); self.assertIn('/brand/2/logo',text); self.assertIsNone(marks.search(text),page.request.path)
        with closing(app.db()) as c: snap=app.load_snapshot(c,1)
        self.assertEqual(next(video.slides(snap))[0].getpixel((5,5)),(0x5b,0x2a,0x4e))
        z=zipfile.ZipFile(io.BytesIO(staff.get('/export/1/package').data)); self.assertIn('logo.png',z.namelist())
        outputs={n:z.read(n) for n in z.namelist() if n!='NOTICES.txt'}|{'handbook.pdf':self.client.get('/handbook.pdf').data,'diagram.txt':self.client.get('/export/1/diagram').data}
        for name,data in outputs.items():
            self.assertIsNone(marks.search(data.decode('latin-1')),name)
            if name.endswith(('.txt','.svg','.html','.json')): self.assertIn(b'Juniper',data,name)
        self.assertIn(b'DejaVu',z.read('NOTICES.txt'))
if __name__=='__main__': unittest.main()
