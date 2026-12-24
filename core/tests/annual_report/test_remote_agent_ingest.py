"""远端水位、观察与年报的联合口径。仅使用临时 WAL 库。"""
import json
import sqlite3
from datetime import datetime, timezone

import pytest

from pam.agent_ingest import source_id
from pam.agent_ingest.sources import BY_ID, NAMES
from pam.annual_report import census, rpc
from pam.annual_report.familiar_context import FamiliarContext
from pam.annual_report.parsers import familiar

TS = 1793520000


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv('PAM_AGENT_HOME', str(tmp_path))
    monkeypatch.setattr(census.clock, 'now_local', lambda zone: datetime.fromtimestamp(TS, zone))
    monkeypatch.setattr(census, '_cache_target', lambda *args: tmp_path / 'cache.db')
    path = tmp_path / '.pam/pam.db'
    path.parent.mkdir()
    conn = sqlite3.connect(path, isolation_level=None)
    conn.executescript('''PRAGMA journal_mode=WAL;
        CREATE TABLE agent_ingest_files(path TEXT PRIMARY KEY, source_id, agent, state, observations, updated_at);
        CREATE TABLE observations(id INTEGER PRIMARY KEY, source, device_id, kind, observed_at, entities);
        CREATE TABLE observation_bodies(obs_id INTEGER PRIMARY KEY, text);
        CREATE TABLE ingest_sources(source,read_enabled);
        CREATE TABLE kv(key,value);''')
    yield conn
    conn.close()


def add(db, sid='wb', device='win-a', parser='workbuddy', *, updated=1, observations=1,
        cwd=r'd:\project\sub', first=TS-1, last=TS+20, kind='intent', local=False, state=None):
    agent = BY_ID[parser].agent
    path = f'C:/logs/{parser}/{sid}.jsonl'
    meta = dict(type='privacy_session', sid=sid, cwd=cwd, session_file=path, device_id=device)
    data = dict(sid=sid, first_ts=first, last_ts=last, cwd=cwd, model='old', turns=400, title='不得使用')
    data.update(state or {})
    db.execute('INSERT INTO agent_ingest_files VALUES(?,?,?,?,?,?)',
               (path if local else f'node:{device}:{path}', parser, agent, json.dumps(data), observations, updated))

    def event(kind, ts, body):
        oid = db.execute('INSERT INTO observations(source,device_id,kind,observed_at,entities) VALUES(?,?,?,?,?)',
                         (source_id(f'agent:{agent}'), device, f'agent.{kind}', ts, json.dumps([meta]))).lastrowid
        db.execute('INSERT INTO observation_bodies VALUES(?,?)', (oid, body))
    event(kind, TS, f'{NAMES[agent]} · {cwd} · 会话 {sid}\n\n请检查年度预算。删除机密短语。')
    return event


def load(home):
    return familiar.load_remote_sessions(home / '.pam/pam.db', year=2026, tz=timezone.utc,
                                         disabled=frozenset(), device_off=frozenset(), local=set())


def scan(home, **kwargs):
    return census.scan(home=home, year=2026, tz='UTC', workers=1, **kwargs)


def test_legacy_and_wal(db, tmp_path):
    event = add(db)
    event('project', TS+20, '模型：new\n用户回合：99')
    event('project', TS+2, '模型：old\n用户回合：88')
    event('transcript', TS+1, '不要收录助手回答')
    add(db, 'local', local=True)
    add(db, 'empty', observations=0)
    add(db, 'tool', kind='toolchain')
    s, = load(tmp_path)
    assert (s.source, s.agent, s.model, s.turns) == ('workbuddy', 'workbuddy', 'new', 1)
    assert (s.started_at, s.ended_at, s.user_times) == (TS-1, TS+20, (TS,))
    assert s.cwd == r'd:\project\sub' and s.user_texts == ['请检查年度预算。删除机密短语。']
    assert s.usage.total == 0 and not s.estimated and not s.slices and not s.zero_usage_evidence
    data = scan(tmp_path)
    assert data['sessions']['total'] == 1 and data['tokens']['total'] == 0
    usage = census.scan_usage(FamiliarContext())
    assert usage['sessions'] == usage['unmetered_sessions'] == 1 and usage['tokens_total'] is None
    event('intent', TS+3, '追加一轮新的用户问题')
    assert scan(tmp_path)['activity']['human_activity']['messages'] == 2


def test_mirror_and_local_priority(db, tmp_path):
    add(db, updated=2)
    add(db, device='win-b')
    add(db, parser='cursor_db', device='win-b')
    add(db, parser='cursor', updated=3)
    add(db, parser='claude')
    add(db, parser='codex')
    add(db, parser='dsh')
    sessions = load(tmp_path)
    assert {s.source for s in sessions} == {'workbuddy', 'cursor', 'claude', 'codex', 'dsh'}
    assert len(sessions) == 5 and all(s.path.startswith('node:win-a:') for s in sessions)
    log = tmp_path / '.workbuddy-ai/projects/demo/wb.jsonl'
    log.parent.mkdir(parents=True)
    log.write_text(json.dumps(dict(type='message', timestamp=TS*1000, sessionId='wb', role='user',
                                   content=[dict(type='input_text', text='只保留本机版本的用户请求')])))
    data = scan(tmp_path)
    assert data['sessions']['total'] == 5 and '只保留本机版本' in str(data)


def test_year_and_latest_fallback(db, tmp_path):
    event = add(db, first=1736000000, last=1800000000)
    event('intent', 1736000000, '上年内容')
    event('project', 1800000000, '模型：new\n用户回合：8')
    other = add(db, 'other', kind='transcript')
    other('project', TS+1, '用户回合：7')
    other('project', TS+2, '用户回合：9')
    sessions = {s.session_id: s for s in load(tmp_path)}
    s = sessions['wb']
    assert s.started_at == s.ended_at == TS and s.turns == 1 and s.model == 'new'
    assert '上年' not in str(s.user_texts) and sessions['other'].turns == 9


@pytest.mark.parametrize('root', ['D:/project', 'C:/logs', 'node:win-a:c:/logs'])
def test_blocked_remote_paths(db, tmp_path, root):
    add(db)
    ctx = FamiliarContext(blocked_dirs=(root,))
    data = scan(tmp_path, ctx=ctx)
    assert data['sessions']['total'] == 0 and data['scan']['blocked_sessions'] == 1
    assert census.scan_usage(ctx)['sessions'] == 0


def test_project_scope_and_forget(db, tmp_path, monkeypatch):
    add(db)
    add(db, 'second', 'win-b')
    add(db, 'posix', 'mac', cwd='/Users/shared/project')
    def forbidden(*args):
        assert not any(str(arg).lower().startswith(('d:', 'c:', '/users/shared/', 'node:')) for arg in args)
    monkeypatch.setattr(census, '_git_root', forbidden)
    monkeypatch.setattr(census._IdentityRegistry, '_file_project', forbidden)
    ctx = FamiliarContext(confirmed_projects=({'project_id': 'pam.project:test', 'name': '预算',
                                               'root': 'node:win-a:d:/project'},), forgotten=('机密短语',))
    data = scan(tmp_path, ctx=ctx)
    assert data['projects']['top'][0]['sessions'] == 1 and data['projects']['excluded'] == 2
    assert '机密短语' not in str(data) and '检查年度预算' in str(data)
    assert not rpc._registry_changed(data, ctx)


def test_policy_and_rpc_rescan(db, tmp_path):
    add(db)
    add(db, 'second', 'win-b')
    ctx = FamiliarContext()
    data, _ = rpc._census_of(None, {}, force=False, year=2026, ctx=ctx, lang='zh')
    assert data['sessions']['total'] == 2
    off = FamiliarContext(sources_disabled_devices=(('workbuddy', 'win-a'),))
    new, meta = rpc._census_of(None, dict(year=2026, census=data), force=False, year=2026, ctx=off, lang='zh')
    assert meta['rescanned'] and meta['reason'] == 'privacy_scope'
    assert new['sessions']['total'] == census.scan_usage(off)['sessions'] == 1
    for ctx in (FamiliarContext(sources_disabled=('workbuddy',)), FamiliarContext(ingest_all_off=True)):
        assert scan(tmp_path, ctx=ctx)['sessions']['total'] == 0
    db.execute('INSERT INTO kv VALUES(?,?)', ('ingest.device_off', json.dumps({'agent.workbuddy': ['win-a']})))
    assert scan(tmp_path)['sessions']['total'] == 1
    db.execute("INSERT INTO ingest_sources VALUES('agent.workbuddy',0)")
    assert scan(tmp_path)['sessions']['total'] == 0


def test_cursor_mirrors_on_one_device(db, tmp_path):
    add(db, parser='cursor_db')
    add(db, parser='cursor', updated=2)
    s, = load(tmp_path)
    assert s.source == 'cursor' and s.turns == 1


def test_usage_year_zero_and_summary(db, tmp_path):
    def receipt(ts, n):
        return [ts, str(ts), 'sample', [n, 0, 0, 0, 0, ['input', 'output'], [], n]]
    add(db, state={'usage_rounds': [receipt(1736000000, 500), receipt(TS, 12), receipt(TS+1, 0)]})
    add(db, 'summary', state={'usage_summary': {'input': 400000, 'output': 10}})
    add(db, 'cross', first=1736000000, state={'usage_summary': {'input': 900}})
    sessions = {s.session_id: s for s in load(tmp_path)}
    assert sessions['wb'].usage.total == 12 and len(sessions['wb'].zero_usage_evidence) == 1
    assert sessions['summary'].usage.total == 400010 and not sessions['summary'].long_context
    assert not sessions['cross'].usage.total
    assert census.scan_usage(FamiliarContext())['tokens_total'] == scan(tmp_path)['tokens']['total'] == 400022


def test_old_node_without_privacy_session_uses_ingest_file_state(db, tmp_path):
    receipt = [TS, 'old-key', 'model-a', [10, 2, 0, 5, 0, ['input', 'cached_input', 'output'], [], None]]
    add(db, state={'usage_rounds': [receipt]})
    db.execute("UPDATE observations SET entities=? WHERE kind='agent.intent'",
               (json.dumps([{'type': 'agent_turn', 'value': 'wb', 'user_texts': ['老节点问题']}]),))
    s, = load(tmp_path)
    assert s.session_id == 'wb' and s.agent == 'workbuddy'
    assert s.usage.total == 17 and len(s.slices) == 1 and s.slices[0].model == 'model-a'
    assert s.turns == 1 and s.user_texts == ['老节点问题']


def test_old_node_without_privacy_session_state_only_fallback(db, tmp_path):
    add(db)
    db.execute("UPDATE observations SET entities=? WHERE kind='agent.intent'",
               (json.dumps(['C:/logs/workbuddy']),))
    s, = load(tmp_path)
    assert s.session_id == 'wb' and s.turns == 0 and not s.slices and s.usage.total == 0
    assert s.started_at == TS - 1 and s.ended_at == TS + 20


def test_usage_only_node_row_without_observations_is_accounted(db, tmp_path):
    receipt = [TS, 'only-key', 'model-b', [7, 1, 0, 3, 0, ['input', 'cached_input', 'output'], [], None]]
    state = {'sid': 'only', 'first_ts': TS - 1, 'last_ts': TS + 10, 'usage_rounds': [receipt]}
    db.execute('INSERT INTO agent_ingest_files VALUES(?,?,?,?,?,?)',
               ('node:win-a:C:/logs/codex/only.jsonl', 'codex', 'codex', json.dumps(state), 0, 1))
    s, = load(tmp_path)
    assert s.session_id == 'only' and s.usage.total == 11 and len(s.slices) == 1


def test_old_node_fallback_respects_disabled_local_and_year_window(db, tmp_path):
    receipt = [TS, 'old-key', 'model-a', [10, 2, 0, 5, 0, ['input', 'cached_input', 'output'], [], None]]
    add(db, state={'usage_rounds': [receipt]})
    db.execute("UPDATE observations SET entities='[]'")
    path = tmp_path / '.pam/pam.db'
    assert familiar.load_remote_sessions(path, year=2026, tz=timezone.utc,
                                         disabled=frozenset({'workbuddy'}), device_off=frozenset(),
                                         local=set()) == []
    assert familiar.load_remote_sessions(path, year=2026, tz=timezone.utc,
                                         disabled=frozenset(), device_off=frozenset({('workbuddy', 'win-a')}),
                                         local=set()) == []
    assert familiar.load_remote_sessions(path, year=2026, tz=timezone.utc,
                                         disabled=frozenset(), device_off=frozenset(),
                                         local={('workbuddy', 'wb')}) == []
    db.execute("UPDATE agent_ingest_files SET state=? WHERE agent='workbuddy'", (json.dumps({
        'sid': 'wb', 'first_ts': 1736000000, 'last_ts': 1736000100, 'cwd': r'd:\project\sub',
        'usage_rounds': [[1736000000, 'old-key', 'model-a', [10, 2, 0, 5, 0, ['input'], [], None]]]}),))
    assert load(tmp_path) == []
