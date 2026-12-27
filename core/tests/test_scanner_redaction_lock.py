# 验证扫描器写入同一批观察时只发现一次密钥，权限与脱敏仍按本批生效。
# 在 core 下运行 pytest -n0 -q tests/test_scanner_redaction_lock.py。
# 使用临时 App 和 SQLite 数据库，不读取真实密钥。
import json

import pytest

from pam.agent_ingest.sources import BY_ID


@pytest.mark.parametrize('remote', [False, True])
def test_scanner_discovers_secrets_once_per_accepted_batch(app, monkeypatch, tmp_path, remote):
    scan = app.agent_ingest.remote.scanner('mac1') if remote else app.agent_ingest.scanner
    path = '/work/proj/session.jsonl'
    key = tmp_path / 'imap.pw'
    short = tmp_path / 'smtp.pw'
    short.write_text('Xy7!q')
    app.connectors.config_path.write_text(f'[mail]\npassword_file = "{key}"\nsmtp_password_file = "{short}"\n')
    calls = []
    discover = app.redactor._files

    def counted():
        if app.agent_db.in_write() or app.db.in_write():
            calls.append(1)
        return discover()

    monkeypatch.setattr(app.redactor, '_files', counted)
    for i, secret in enumerate(('test-observation-A', 'test-observation-BB'), 1):
        key.write_text(secret)
        cp = scan.checkpoint(path)
        rows = [{'source': 'agent:claude', 'kind': 'agent.transcript', 'observed_at': 1.0,
                 'text': f'记录 {secret} Xy7!q，密码是 12345678', 'content_hash': f'{i}.{j}',
                 'raw_ref': f'{path}#seg{i}.{j}/{secret}',
                 'entities': [{'type': 'tool', 'value': [secret, 'Xy7!q', 'aXy7!qb', 'sk-proj-FAKEFAKEFAKEFAKE0000']}]}
                for j in range(3)]
        nxt = {**cp, 'offset': i, 'state': {'sid': 's'}}
        result = scan.commit_chunk(BY_ID['claude'], path, cp, rows, nxt)
        assert result.committed and result.added == 3
        assert len(calls) == i
        stored = app.agent_db.all('SELECT o.raw_ref,o.entities,b.text FROM agent_observations o JOIN agent_observation_bodies b ON b.obs_id=o.id')
        assert len(stored) == 3 * i
        for row in stored:
            assert secret not in str(row) and '12345678' not in row['text'] and 'Xy7!q' not in row['text']
            assert json.loads(row['entities'])[0]['value'] == ['[已隐藏]', '[已隐藏]', 'aXy7!qb', '[已隐藏]']
    app.ingest.set_switches('agent.claude_code', read_enabled=False)
    cp = scan.checkpoint(path)
    before = len(calls)
    assert scan.commit_chunk(BY_ID['claude'], path, cp, rows, {**cp, 'offset': 3}).status == 'deferred'
    assert len(calls) == before and scan.checkpoint(path) == cp


@pytest.mark.parametrize('case', ['late_file', 'cwd', 'session_file'])
def test_session_path_mask_never_restored_or_sent_to_model(app, monkeypatch, case):
    from pam.agent_ingest import obs
    from pam.mem.privacy_scope import PrivacyScope

    secret = 'fake-path-password-12345'
    monkeypatch.setattr(app.redactor, 'values', lambda: [secret])
    scan = app.agent_ingest.scanner
    path = f'/work/{secret}/s.jsonl' if case == 'session_file' else '/work/s.jsonl'
    state = {'sid': 's', 'cwd': f'/work/{secret}' if case == 'cwd' else '/work', 'privacy_files': ['/safe/a']}
    scope = PrivacyScope((f'/work/{secret}',), (), ())

    def commit(part):
        cp = scan.checkpoint(path)
        st = {**cp['state'], **state}
        rows = [] if not part else [obs._row('agent:claude', 'agent.intent', 'example', 1.0,
                                             f'{path}#seg{part}.0', 's', [], part, None,
                                             obs._session_meta('claude', st, path, None))]
        result = scan.commit_chunk(BY_ID['claude'], path, cp, rows, {**cp, 'offset': cp['offset'] + 1, 'state': st})
        assert result.committed and result.added == len(rows)
        return app.agent_db.all("SELECT entities,raw_ref FROM agent_observations WHERE source='agent.claude_code'")

    rows = commit(1)
    if case == 'late_file':
        assert scope.sanitize_observation(rows[0]) is not None
        state['privacy_files'].append(f'/work/{secret}/document')
        rows = commit(0)  # 晚到文件只推进水位，没有新观察可供复用。
    assert secret not in str(rows) and scope.sanitize_observation(rows[0]) is None
    monkeypatch.setattr(app.redactor, 'values', lambda: [])
    rows = commit(2)
    assert len(rows) == 2 and rows[0]['entities'] == rows[1]['entities']
    assert secret not in str(rows) and all(scope.sanitize_observation(r) is None for r in rows)
