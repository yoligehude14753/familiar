import pytest, json, asyncio
import test_rc6_review_r3_privacy as f
from pam.agent_ingest.scanner import Scanner
from pam.agent_ingest import sources as agent_sources
from pam.ingest.summarize import Summarizer
from pam.mem import history_loop
from pam.ingest.agent_recent import _collect as recent
from pam.store.db import now
from conftest import finish

def reg(app): app.ingest.register_source('agent.claude_code', platform='macos', origin_kind='agent_runtime')

def put(app,dev,sid,ask,t): return f._put_device_session(app,device=dev,sid=sid,cwd='/p/shared',ask=ask,tail=ask+'TAIL',ts=t)

@pytest.mark.parametrize('case',['posix','reopen','win'])
async def test_split(app,fake_llm,tmp_path,case):
    reg(app); block=(tmp_path/'offlimits').resolve(); block.mkdir(); cwd=(tmp_path/'ok').resolve();cwd.mkdir();f._write_blocked(app,[str(block)])
    t=now()-2*86400; src=agent_sources.BY_ID['claude']; path='/h/.claude/projects/test.jsonl' if case!='win' else r'C:\Users\A\.claude\projects\test.jsonl'; sid='test'
    def sc(): return Scanner(app.db,app.agent_ingest.accept,**({'device_id':'win','plat':'win','prefix':'node:win:'} if case=='win' else {}),now=lambda:t+4000,enabled=lambda _a:True)
    def line(msg,sec): return (json.dumps({'type':msg['role'],'timestamp':t+sec,'sessionId':sid,'cwd':str(cwd),'isSidechain':False,'message':msg})+'\n').encode()
    first=line({'role':'user','content':'SECRETALPHA first request'},1)+line({'role':'user','content':'SECRETALPHA next request'},2)
    second=line(f._tool('Read',{'file_path':'../offlimits/private.txt'},t+10),10)
    s=sc(); r=s.consume_lines(src,path,first,len(first),len(first),t,s.checkpoint(path),at_end=case=='reopen');assert r.status=='committed'
    s=sc(); n=len(first)+len(second);r=s.consume_lines(src,path,second,n,n,t+20,s.checkpoint(path),at_end=True);assert r.status=='committed'
    put(app,'mac','normal','PUBLICCLEAN',t+40)
    rows=app.db.all('select o.raw_ref, o.kind, o.entities from observations o join observation_bodies b on b.obs_id=o.id where b.text like ?',('%SECRETALPHA%',));print(case,[(i['kind'],i['raw_ref'],[a['files'] for a in json.loads(i['entities']) if a.get('type')=='privacy_session']) for i in rows]);
    app.ingest._summarizer("agent.claude_code").__self__.last_update=0;fake_llm.responder=lambda *a:finish(rows=[{"text":"整理工作清单。","refs":["o1"]}])
    result=await app.ingest.observations_to_items(limit=100); print('processed',result); calls=[json.dumps(c['messages'],ensure_ascii=False) for c in fake_llm.calls]; print('model',[(('SECRETALPHA' in m),('PUBLICCLEAN' in m)) for m in calls]); assert 'PUBLICCLEAN' in ''.join(calls); assert 'SECRETALPHA' not in ''.join(calls)

async def test_legacy(app,fake_llm):
    reg(app); t=now()-2*86400
    old=put(app,'oldmac','same','LOCALBETA',t+70); new=put(app,'newmac','same','REMOTEGAMMA',t)
    with app.db.write() as c:
        c.execute('UPDATE observations SET device_id=NULL, entities=? WHERE device_id=?',('[]','oldmac'))
        c.execute("UPDATE agent_ingest_files SET path=substr(path,13) where path like 'node:oldmac:%'")
    print('refs',app.db.all('select device_id,raw_ref from observations where kind=\'agent.transcript\'')); print('sessions',[(s['key'],s['device']) for s in history_loop.sessions(app,limit=20)])
    print('remote',history_loop.session_text(app,new)); print('recent',recent(app,{'since_hours':24*400,'limit':10})['sessions']);fake_llm.responder=lambda *a:json.dumps({'project':{'name':'shared'},'todos':[]})
    await history_loop._one_project(app,type('Rnd',(),{'stop':None})(),('newmac','/p/shared'),[new],history_loop.Pull()); m=json.dumps(fake_llm.calls,ensure_ascii=False);print('model', 'LOCALBETA' in m, 'REMOTEGAMMA' in m);assert 'LOCALBETA' not in m

async def test_dev_off_during_group(app,fake_llm,monkeypatch):
    reg(app); t=now()-2*86400; put(app,'oldmac','restricted','CLOSEDDELTA',t);put(app,'newmac','normal','PUBLICCLEAN',t+1)
    started=asyncio.Event();run=asyncio.Event(); original=Summarizer.yield_to_user
    async def delay(self,*a,**kw):
        started.set();await run.wait();return await original(self,*a,**kw)
    monkeypatch.setattr(Summarizer,'yield_to_user',delay);app.ingest._summarizer("agent.claude_code").__self__.last_update=0;fake_llm.responder=lambda *a:finish(rows=[{"text":"整理工作清单。","refs":["o1"]}])
    job=asyncio.create_task(app.ingest.observations_to_items(limit=100)); await asyncio.wait_for(started.wait(),3);assert not fake_llm.calls;app.ingest.set_device_switch('agent.claude_code','oldmac',False);run.set(); print('processed',await job);m=json.dumps(fake_llm.calls,ensure_ascii=False);print('model', 'CLOSEDDELTA' in m, 'PUBLICCLEAN' in m);print('pending',app.db.all("select device_id,kind,summarized_at is null as pending from observations"));assert 'CLOSEDDELTA' not in m
