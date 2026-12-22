from conftest import *
from annual_report.test_rc6_review_r3_publish_share import install_offline_pipeline, rpc, artifact_rows
import sqlite3, threading, os
from contextlib import contextmanager

def files(app):
    return {p.name:p.stat().st_size for p in app.ws.path('artifacts').glob('*.html')}

@pytest.mark.parametrize('table', ['artifacts','events'])
@pytest.mark.parametrize('rebuilding', [False,True])
def test_insert(app, monkeypatch, table, rebuilding):
    install_offline_pipeline(monkeypatch)
    if rebuilding:
        app.artifacts.remove(rpc.generate(app)['artifact_id'])
    before=files(app)
    state=rpc.load_state(app)
    cond="WHEN NEW.type='artifacts.updated'" if table=='events' else ''
    with app.db.write() as db:
        db.execute(f"CREATE TEMP TRIGGER fail_test BEFORE INSERT ON {table} {cond} BEGIN SELECT RAISE(ABORT, 'test_error'); END")
    with pytest.raises(sqlite3.IntegrityError,match='test_error'):
        rpc.generate(app)
    new_files={k:v for k,v in files(app).items() if k not in before}
    print('FAIL_SQL',table,'rebuilding',rebuilding,'files=',new_files,'state_same=',state==rpc.load_state(app),'latest=',rpc.latest(app)['artifact_id'],'active=',sum(not r['deleted'] for r in artifact_rows(app)))
    with app.db.write() as db:
        db.execute('DROP TRIGGER fail_test')
    retry=rpc.generate(app)
    print('AFTER_RETRY',table,rebuilding, 'ok=',retry['ok'], 'new_files=',len(files(app))-len(before),'active=',sum(not r['deleted'] for r in artifact_rows(app)))
    assert not new_files

def test_year(app,monkeypatch):
    install_offline_pipeline(monkeypatch)
    monkeypatch.setenv('PAM_TEST_MODE','1')
    monkeypatch.setenv('PAM_TEST_NOW','2026-12-31T10:00:00+08:00')
    first=rpc.generate(app); aid=first['artifact_id']
    path=app.ws.path(app.artifacts._live(aid)['path']); before=path.read_bytes()
    monkeypatch.setenv('PAM_TEST_NOW','2027-01-01T10:00:00+08:00')
    second=rpc.generate(app); rows=artifact_rows(app)
    print('NEW_YEAR',first['ok'],first['title'],aid,second['ok'],second['title'],second['artifact_id'],len(rows),'old_bytes_changed',before!=path.read_bytes(),'old_row_title',app.artifacts._live(aid)['title'])
    assert second['artifact_id']!=aid

@pytest.mark.parametrize('kind',['permanent','trash_restore','trash_permanent','recreate'])
def test_double(app,monkeypatch,kind):
    install_offline_pipeline(monkeypatch)
    aid=rpc.generate(app)['artifact_id']
    before=rpc.load_state(app)
    orig=rpc._semantics_of
    waitA=threading.Event(); waitB=threading.Event(); release=threading.Event(); out={}; errors=[]
    def hold(*a,**k):
        if threading.current_thread().name=='A':
            waitA.set(); assert release.wait(15)
        return orig(*a,**k)
    origlock=rpc._report_lock
    allowB=threading.Event()
    @contextmanager
    def signal(*a,**k):
        if threading.current_thread().name=='B':
            waitB.set()
            if kind=='recreate': assert allowB.wait(15)
        with origlock(*a,**k):yield
    monkeypatch.setattr(rpc,'_report_lock',signal)
    monkeypatch.setattr(rpc,'_semantics_of',hold)
    def run():
        name=threading.current_thread().name
        try:out[name]=rpc.generate(app,force=True,language='en')
        except BaseException as e: errors.append(e)
    a=threading.Thread(target=run,name='A'); b=threading.Thread(target=run,name='B')
    try:
        a.start(); assert waitA.wait(10)
        if kind=='trash_permanent':app.artifacts.trash(aid)
        b.start(); assert waitB.wait(10)
        if kind=='trash_restore':
            app.artifacts.trash(aid);app.artifacts.restore(aid)
        else:app.artifacts.remove(aid)
        release.set();a.join(15)
        if kind=='recreate':
            fresh=rpc.generate(app,force=True,language='zh');print('fresh_new',fresh['artifact_id'],fresh['language']);allowB.set()
        b.join(15)
    finally:release.set();allowB.set()
    assert not errors,errors
    print('DOUBLE',kind,[(k,v.get('ok'),v.get('artifact_id'),v.get('reason'),v.get('language')) for k,v in out.items()],'latest',rpc.latest(app)['artifact_id'],'state_changed',rpc.load_state(app)!=before)
    if kind=='permanent':
        assert rpc.latest(app)['artifact_id'] is None
        assert rpc.generate(app)['ok']
    assert not out['A']['ok'] and not out['B']['ok']
