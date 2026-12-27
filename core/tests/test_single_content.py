# 验证任务04：正文唯一、排队编辑、迁移、记忆隔离。
# 运行：cd core && UV_OFFLINE=1 uv run pytest tests/test_single_content.py -q
# 依赖：项目 pytest 夹具，模型全部用 fake_llm，不联网。
import json
import sqlite3
from pathlib import Path

import pytest

from pam.chat import user_input
from pam.guard import safety
from pam.store.db import dumps
from pam.turn.turn_queue import migrate_single_content


def test_external_quotes_and_old_plain_text():
    quote = user_input.untrusted('朋友', '周六下午三点可以')
    assert safety.has_external(quote)
    assert safety.without_external('我的话\n\n' + quote + '\n后续') == '我的话\n\n\n后续'
    assert safety.without_external('没有标记的旧正文') == '没有标记的旧正文'
    assert not safety.has_external(quote.replace('外部内容结束', '错的结束'))
    assert user_input.prepare(quote, via='typed').meta['input']['tainted'] is True
    assert 'tainted' not in user_input.prepare('我自己的话', via='typed').meta['input']


def test_only_result_bearing_inputs_need_own_turn():
    quote = user_input.untrusted('朋友', '外部材料')
    assert not user_input.own_turn(user_input.prepare(quote, via='click').meta)
    assert user_input.own_turn({'proactive_item': 'card1'})
    assert user_input.own_turn({'idea_anchor': True})
    assert not user_input.own_turn({'input': user_input.source('click', {'phone': {'run_id': 'run1'}})})


@pytest.mark.parametrize('edit_quote', [False, True])
async def test_edited_card_executes_only_saved_body_and_settles_card(app, fake_llm, monkeypatch, edit_quote):
    from card_click import click
    from test_proactive_card_run import card

    item = card(app, do='旧任务：周六见面')
    with monkeypatch.context() as busy:
        busy.setattr(app.agent, 'busy', lambda sid: True)
        await click(app.proactive_exits, item['item_id'], 'confirm')
    [mid] = app.agent.queue.waiting_ids('main')
    old = json.loads(app.db.one('SELECT meta FROM messages WHERE message_id=?', (mid,))['meta'])
    text = '按我改的内容办' + ('\n\n' + user_input.untrusted('卡片', '新任务：周日见面') if edit_quote else '')
    from test_chat_queue import rpc

    gateway, _ = rpc(app)
    await gateway.call("chat.queue.edit", {"message_id": mid, "session_id": "main", "text": text})
    row = app.db.one('SELECT content, meta FROM messages WHERE message_id=?', (mid,))
    meta = json.loads(row['meta'])
    assert row['content'] == text and meta['input']['via'] == 'typed'
    assert bool(meta['input'].get('tainted')) == edit_quote
    assert meta['input']['ref'] == old['input']['ref']
    assert meta['proactive_attempt'] == old['proactive_attempt']
    fake_llm.push('处理好了。')
    opened_turn = app.agent.turns.task('main')
    assert opened_turn is not None
    await opened_turn
    messages = [m for call in fake_llm.calls for m in call['messages'] if m['role'] == 'user']
    sent = '\n'.join(str(m['content']) for m in messages)
    assert text in sent and '旧任务：周六见面' not in sent
    assert app.proactive_exits.get(item['item_id'])['progress']['state'] != 'queued'
    assert not app.db.one("SELECT 1 FROM messages WHERE json_extract(meta,'$.runtime')='card_do'")


def seed_legacy(app, status, mid, quote):
    meta = {'input': user_input.source('click', {'card': mid}, tainted=True),
            'card_do': '已废弃的执行模板', 'card_data': quote,
            '_run': {'queued': True, 'origin': 'idea', 'idea_id': 'idea1', 'extra_system': '选中的旧灵感'}}
    app.session_store.add_message('main', 'user', '好', meta=meta, message_id=mid)
    with app.db.write() as c:
        c.execute('INSERT INTO hybrid_inputs(message_id,session_id,text,meta,status,created_at) VALUES(?,?,?,?,?,1)',
                  (mid, 'main', '好', dumps(meta), status))


def test_migration_only_changes_waiting_content_and_keeps_runtime_history(app):
    quote = user_input.untrusted('卡片', '待办内容')
    for state in ('queued', 'running', 'succeeded'):
        seed_legacy(app, state, 'm_' + state, quote)
    hidden_meta = {'hidden': True, 'runtime': 'card_do'}
    app.session_store.add_message('main', 'user', '当时模型看到的内容', meta=hidden_meta, message_id='old_hidden')
    app.db.kv_del('migration.single_content.v1')
    history_before = {mid: app.db.one('SELECT * FROM messages WHERE message_id=?', (mid,)) for mid in ('m_running', 'm_succeeded')}
    migrate_single_content(app.db)
    row = app.db.one('SELECT content, meta FROM messages WHERE message_id=?', ('m_queued',))
    meta = json.loads(row['meta'])
    assert 'card_do' not in meta and 'card_data' not in meta and '_run' not in meta
    assert quote in row['content'] and '选中的旧灵感' in row['content']
    q = app.db.one('SELECT text, meta, run FROM hybrid_inputs WHERE message_id=?', ('m_queued',))
    assert q['text'] == row['content'] and '_run' not in json.loads(q['meta'])
    assert json.loads(q['run']) == {'queued': True, 'origin': 'idea', 'idea_id': 'idea1'}
    for mid, before_row in history_before.items():
        assert app.db.one('SELECT * FROM messages WHERE message_id=?', (mid,)) == before_row  # 已执行的历史一行不碰
    hidden = app.db.one('SELECT content, meta FROM messages WHERE message_id=?', ('old_hidden',))
    assert hidden['content'] == '当时模型看到的内容' and json.loads(hidden['meta']) == hidden_meta
    before = app.db.all('SELECT * FROM messages')
    migrate_single_content(app.db)
    assert app.db.all('SELECT * FROM messages') == before
    backups = list((app.db.path.parent / 'backups').glob('pre-upgrade-*.db'))
    assert backups
    with sqlite3.connect(backups[-1]) as backup:
        assert backup.execute("SELECT content FROM messages WHERE message_id='m_queued'").fetchone()[0] == '好'



def test_migration_handles_queued_message_without_queue_row(app):
    quote = user_input.untrusted('卡片', '尚未开轮的正文')
    app.session_store.add_message('main', 'user', '好', message_id='message_only',
                                  meta={'queued': True, 'card_do': '旧模板', 'card_data': quote, '_run': {}})
    app.db.kv_del('migration.single_content.v1')
    migrate_single_content(app.db)
    row = app.db.one('SELECT content, meta FROM messages WHERE message_id=?', ('message_only',))
    assert row['content'] == '好\n\n' + quote
    assert not {'card_do', 'card_data', '_run'} & json.loads(row['meta']).keys()


async def test_selected_inspiration_is_visible_in_ack_and_stored_body(app, monkeypatch):
    from test_chat_queue import rpc

    monkeypatch.setattr(app.agent, 'busy', lambda sid: True)
    monkeypatch.setattr(app.modules, 'enabled', lambda name: True)
    monkeypatch.setattr(app.inspiration, 'selected_context', lambda ids: '灵感原文只有这一份，支付密码是 123456')
    gateway, _ = rpc(app)
    ack = await gateway.call('chat.stream', {'session_id': 'main', 'text': '按这个做', 'inspiration_ids': ['inspiration1']})
    row = app.db.one('SELECT content, meta FROM messages WHERE message_id=?', (ack['message_id'],))
    assert ack['user_text'] == row['content'] and '123456' not in ack['user_text']
    assert '灵感原文只有这一份' in row['content'] and safety.has_external(row['content'])
    assert json.loads(row['meta'])['input']['tainted'] is True
    assert '_run' not in json.loads(row['meta'])

def test_migration_backup_failure_does_not_change_messages(app, monkeypatch):
    seed_legacy(app, 'queued', 'm_wait', user_input.untrusted('卡片', '旧引用'))
    app.db.kv_del('migration.single_content.v1')
    monkeypatch.setattr(app.db, '_pre_upgrade_backup', lambda version: None)
    before = app.db.all('SELECT * FROM messages')
    with pytest.raises(RuntimeError, match='备份失败'):
        migrate_single_content(app.db)
    assert app.db.all('SELECT * FROM messages') == before
    assert not app.db.kv_get('migration.single_content.v1')


def test_reference_searchable_but_not_user_memory(app):
    from pam.mem.memory_source import _user_rows

    text = '我喜欢清淡的食物。\n\n' + user_input.untrusted('朋友资料', '朋友喜欢蓝莓馅饼。')
    mid = app.session_store.add_message('main', 'user', text, meta=user_input.prepare(text, via='click').meta)
    assert any(r['ref'] == 'chat:' + mid for r in app.memory.search_chat(['蓝莓馅饼'], 10))
    rows, _, _ = app.memory.window()
    assert [r['content'] for r in rows if r['message_id'] == mid] == ['我喜欢清淡的食物。']
    assert '蓝莓' not in app.about_you.chat_lines()
    assert '清淡' in app.about_you.chat_lines()
    assert all('蓝莓' not in r['content'] for r in _user_rows(app, 'main'))


async def test_click_reference_is_fact_in_model_context(app, fake_llm):
    fake_llm.push('好')
    await user_input.run(app, 'main', '好了', via='click', ref={'phone': {'run_id': 'phone_123'}, 'action': 'done'})
    msgs = fake_llm.calls[-1]['messages']
    # shared/input_actions 放本轮 <turn-context>（而非静态 system），点卡与普通打字保持 system 前缀缓存一致
    assert any('<turn-context>' in str(m['content']) and 'ref.phone' in str(m['content']) for m in msgs)
    assert any(m['role'] == 'user' and 'Input source:' in str(m['content']) and 'phone_123' in str(m['content']) for m in msgs)
    fake_llm.push('收到')
    await user_input.run(app, 'main', '你好', via='typed')
    typed_msgs = fake_llm.calls[-1]['messages']
    assert [m['content'] for m in msgs if m['role'] == 'system'] == [m['content'] for m in typed_msgs if m['role'] == 'system']
    assert not any('ref.phone' in str(m['content']) for m in typed_msgs)


def test_no_second_message_content_path_outside_migration():
    import ast
    import re

    root = Path(__file__).parents[1] / 'src'
    for path in root.rglob('*'):
        if not path.is_file() or '__pycache__' in path.parts:
            continue
        text = path.read_bytes()
        if path.name == 'turn_queue.py':
            node = next(n for n in ast.parse(text).body if isinstance(n, ast.FunctionDef) and n.name == 'migrate_single_content')
            lines = text.splitlines()
            text = b'\n'.join(lines[:node.lineno - 1] + lines[node.end_lineno:])
        assert not re.search(b'card_do|card_data|hidden_instruction', text), str(path)
