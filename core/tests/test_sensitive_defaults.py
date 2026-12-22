# 验证敏感字段漏传报错、未知窗口仍裁剪和已选 provider 决定思考协议。
# 运行：UV_OFFLINE=1 uv run pytest tests/test_sensitive_defaults.py -q。
# 只用临时数据库和 httpx.MockTransport，不访问外部服务。
from __future__ import annotations

import dataclasses
import json
from pathlib import Path
import sys

import httpx
import pytest

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, Tool, ToolContext, action_tool
from pam.conf.config import Provider, load_config
from pam.jobs import registry as R
from pam.model import thinking
from pam.model.llm import CtxLimit, LLMClient
from pam.phone.phone_knowledge import NO_CONSTRAINTS, Use
from pam.phone.phone_use import Run


@pytest.mark.parametrize('factory,values,required', [
    (ToolContext, dict(session_id='s', origin=Origin.SYSTEM, allow=ALLOW_ALL, turn_id=NO_TURN), ('origin', 'allow', 'turn_id')),
    (Tool, dict(name='t', description='t', parameters={}, handler=lambda a, c, p: None, approval='never'), ('approval',)),
    (Use, dict(constraints=list(NO_CONSTRAINTS)), ('constraints',)),
    (Run, dict(token='t', run_id='r', node_id='n', goal='g', ctx=None, message_id=None, params={'readonly': True}), ('params',)),
    (R.Job, dict(kind='loop_round', key='g', owner=R.OWNER_FAMILIAR, origin=R.SYSTEM_ORIGIN, via=R.MIRRORED,
                 parent=R.NO_PARENT, session_id=R.NO_SESSION, delegation_id=R.NO_DELEGATION),
     ('owner', 'origin', 'via', 'parent', 'session_id', 'delegation_id')),
])
def test_sensitive_fields_cannot_be_omitted(factory, values, required):
    factory(**values)
    for name in required:
        missing = {k: v for k, v in values.items() if k != name}
        with pytest.raises(TypeError, match=name):
            factory(**missing)
        f = factory.__dataclass_fields__[name]
        assert f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING


def test_action_tool_cannot_hide_missing_approval():
    with pytest.raises(TypeError, match='approval'):
        action_tool('t', 't', {})


def test_use_start_requires_constraints():
    with pytest.raises(TypeError, match='constraints'):
        Use.start('g', None)


def test_registry_migrates_only_missing_v1_owner(app):
    job = R.Job('loop_round', 'old', owner='user', origin='schedule', via='gate', parent='p', session_id='s', delegation_id='d',
                state=R.RUNNING, boot_id='previous')
    d = job.dump()
    del d['owner']
    app.db.kv_set(R.KV, json.dumps({'v': 1, 'jobs': {job.job_id: d}}))
    restored = R.Registry(app, boot_id='new').prev[job.job_id]
    assert restored.owner == R.OWNER_UNKNOWN
    assert (restored.origin, restored.parent, restored.session_id, restored.delegation_id) == ('schedule', 'p', 's', 'd')
    migrated = app.db.kv_get(R.KV)
    assert json.loads(migrated)['v'] == 2
    R.Registry(app, boot_id='new')
    assert app.db.kv_get(R.KV) == migrated
    with pytest.raises(TypeError, match='owner'):
        R.Job.load(d)


async def test_unknown_context_is_checked_against_tier_window(tmp_path, monkeypatch):
    # 未测出窗口时不跳过检查：发送前按档位窗口（budget_for）量一次，放得下就原样发出
    from pam.model import context_budget, context_fit
    cfg = load_config(tmp_path)
    cfg.providers = [Provider('p', 'http://localhost/v1', models=['m'])]
    cfg.fallback = []
    cfg.probe_ttl_s = 0
    seen = []
    limits = []
    real = context_fit.fit

    def fit(messages, limit, **kw):
        limits.append(limit)
        return real(messages, limit, **kw)

    def handle(req):
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={'choices': [{'message': {'content': 'ok'}, 'finish_reason': 'stop'}]})

    monkeypatch.setattr(context_fit, 'fit', fit)
    client = LLMClient(cfg, transport=httpx.MockTransport(handle))
    try:
        assert client.ctx_limit('m') is CtxLimit.UNKNOWN
        budget = context_budget.budget_for(cfg, 'm', client.learned_ctx('m'))
        old = [{'role': 'user', 'content': 'old ' * 12000}, {'role': 'assistant', 'content': 'old answer'}]
        result = await client.chat(old + [{'role': 'user', 'content': 'latest'}], model='m', fallback=False)
        assert result.text == 'ok'
        assert len(limits) == 1 and 0 < limits[0] <= budget.hard
        assert seen[0]['messages'][-1]['content'] == 'latest'
        assert any(m['content'] == old[0]['content'] for m in seen[0]['messages'])
    finally:
        await client.aclose()


def test_selected_provider_controls_host_and_upstream(tmp_path):
    cfg = load_config(tmp_path)
    first = Provider('first', 'https://api.openai.com/v1', models=['alias'], upstream={'alias': 'gpt-5'})
    selected = Provider('selected', 'https://api.deepseek.com/v1', models=['alias'], upstream={'alias': 'deepseek-chat'})
    cfg.providers = [first, selected]
    assert thinking.off(cfg, 'alias', provider=selected) == {'thinking': {'type': 'disabled'}}
    assert thinking.off(cfg, 'alias', provider=first) == {'reasoning_effort': 'minimal'}


def test_ratchet_write_paths_fields_and_read_exemptions(tmp_path):
    ci = Path(__file__).resolve().parents[2] / 'ops/ci'
    sys.path.insert(0, str(ci))
    from ratchet_sensitive_default import scan_python, main
    code = '''from dataclasses import dataclass, field
@dataclass
class Run:
    params: dict = field(default_factory=dict)
    origin: str = None
    safe: bool = False
def write(session_id=None, constraints=(), approval="never"): pass
def get_rows(session_id=None, limit=20): pass
def read_ok(origin=None): pass
def explicit(origin=None): pass # default-ok: only denies when absent
def bad_comment(owner=None): pass # default-ok:
'''
    hits = scan_python(code, 'a.py')
    assert len(hits) == 6
    assert not any('get_rows' in k or 'explicit' in k or 'read_ok' in k for k in hits)
    src = tmp_path / 'core/src/pam'
    src.mkdir(parents=True)
    (src / 'a.py').write_text(code)
    base = tmp_path / 'baseline.json'
    args = ['--root', str(tmp_path), '--baseline', str(base)]
    assert main([*args, '--init']) == 0
    (src / 'a.py').write_text(code + '\ndef send_new(cmid=None): pass\n')
    saved = base.read_text()
    assert main([*args, '--update']) == 1
    assert base.read_text() == saved
    (src / 'a.py').write_text('def write(session_id): pass\n')
    assert main([*args, '--update']) == 0
    assert json.loads(base.read_text()) == {}


async def test_llm_fallback_uses_selected_provider_thinking(tmp_path):
    cfg = load_config(tmp_path)
    cfg.providers = [
        Provider('first', 'https://api.openai.com/v1', models=['alias'], upstream={'alias': 'gpt-5'}),
        Provider('second', 'https://api.deepseek.com/v1', models=['alias'], upstream={'alias': 'deepseek-chat'}),
    ]
    cfg.fallback = []
    cfg.max_retries = 0
    cfg.probe_ttl_s = 0
    seen = []

    def handle(req):
        body = json.loads(req.content)
        seen.append((req.url.host, body))
        if req.url.host == 'api.openai.com':
            return httpx.Response(503, json={'error': {'message': 'unavailable'}})
        return httpx.Response(200, json={'choices': [{'message': {'content': 'ok'}, 'finish_reason': 'stop'}]})

    client = LLMClient(cfg, transport=httpx.MockTransport(handle))
    try:
        assert (await client.chat([{'role': 'user', 'content': 'hi'}], model='alias', think_off=True)).text == 'ok'
        assert seen[0][1]['reasoning_effort'] == 'minimal'
        assert seen[-1][1]['model'] == 'deepseek-chat'
        assert seen[-1][1]['thinking'] == {'type': 'disabled'}
        assert seen[-1][1].get('reasoning_effort') != 'minimal'  # 通用角色 effort 可仍为 high，不继承前一家关法
    finally:
        await client.aclose()


def test_android_sensitive_parameters_have_no_defaults():
    import re
    root = Path(__file__).resolve().parents[2] / 'android/app/src/main/java/dev/yoli/pam'
    vm = (root / 'ui/ChatViewModel.kt').read_text()
    signature = vm.split('private fun sendRaw(', 1)[1].split(') {', 1)[0]
    assert re.search(r'cmid:\s*String\s*$', signature)
    request = (root / 'hands/PhoneEngines.kt').read_text().split('data class PhoneTaskRequest(', 1)[1].split(')\n', 1)[0]
    assert re.search(r'val constraints:\s*List<String>,', request)
    assert re.search(r'val sessionId:\s*String\?,', request)


def test_client_ratchet_catches_multiline_defaults_not_named_arguments():
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'ops/ci'))
    from ratchet_sensitive_default import scan_client
    assert len(scan_client('private async enqueue(\n text: string,\n cmid = newCmid()\n) {}', 'chat.ts')) == 1
    assert len(scan_client('private fun sendRaw(\n cmid: String = ChatLogic.newCmid()\n) {}', 'Chat.kt')) == 1
    assert not scan_client('sendRaw(text, cmid = ChatLogic.newCmid())', 'Chat.kt')


def test_allow_all_and_empty_allowlist_are_distinct():
    from pam.tools import ToolRegistry
    registry = ToolRegistry()
    registry.register(Tool('sample', 'sample', {'type': 'object', 'properties': {}}, lambda a, c, p: None, approval='never'))
    ctx = ToolContext('s', origin=Origin.SYSTEM, turn_id=NO_TURN, allow=frozenset())
    assert registry.openai_schemas(ctx=ctx) == []
    ctx.allow = ALLOW_ALL
    assert len(registry.openai_schemas(ctx=ctx)) == 1
