# M53：类别配置的校验与热更新——覆盖文件读坏沿用上一次、每个被丢弃的字段逐条报出、护栏下限、llm.kinds.check、未登记类别名。确定性，不调模型。
# 跑：REMOTE_HOST=daheng REMOTE_PYTEST_FILES="tests/test_llm_kinds_check.py" bash ops/release/tools/remote_test.sh core
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from pam.base import design
from pam.model import kind_call, llm_kinds as lk
from pam.model.llm import LLMError, LLMResult
from test_llm_kinds import isolated, write_override  # noqa: F401  （夹具 + 写覆盖文件）

GOOD = '[kinds."proactive.judge"]\nmodel = "claude-x"\nparams = { temperature = 0.4 }\n'
BAD = '[kinds."proactive.judge"\nmodel = '  # 语法错


def fake_app(models=("claude-x", "good"), tools=("file", "memory")):
    prov = SimpleNamespace(serves=lambda m: m in models)
    reg = SimpleNamespace(names=lambda: list(tools), resolve=lambda n, args=None: ((SimpleNamespace(), "") if n in tools else (None, "")))
    return SimpleNamespace(cfg=SimpleNamespace(providers=[prov]), tools=reg)


def errs_of(res, kind):
    return {(e["field"], e["code"]) for e in res["field_errors"] if e["kind"] == kind}


def row(res, kind):
    return next(r for r in res["kinds"] if r["kind"] == kind)


# ---------- 1. 好 → 坏 → 好 ----------
def test_bad_override_keeps_last_good_then_recovers(isolated):
    o = write_override(isolated, GOOD)
    c1 = lk.kind_cfg(None, "proactive.judge")
    assert c1.model == "claude-x" and lk.list_kinds()["file_error"] is None
    write_override(isolated, BAD)
    assert lk.kind_cfg(None, "proactive.judge") == c1  # 坏文件那一步等于上一步
    fe = lk.list_kinds()["file_error"]
    assert fe["code"] == "unreadable" and fe["file"] == str(o) and isinstance(fe["at"], int) and fe["at"] > 10**12
    assert row(lk.list_kinds(), "proactive.judge")["effective"]["model"] == "claude-x"
    write_override(isolated, '[kinds."proactive.judge"]\nmodel = "claude-y"\n')
    assert lk.kind_cfg(None, "proactive.judge").model == "claude-y"
    assert lk.list_kinds()["file_error"] is None  # 修好自动清空


def test_bad_override_at_startup_means_no_override(isolated):
    o = write_override(isolated, BAD)
    base = lk._defaults["proactive.judge"]
    assert lk.kind_cfg(None, "proactive.judge") == lk.KindCfg(**{**{f: getattr(base, f) for f in ("model", "params", "allowed_tools", "output", "retry", "call_retry", "role", "fallback", "require", "locked")}, "kind": "proactive.judge"})
    res = lk.list_kinds()
    assert res["file_error"]["code"] == "unreadable" and res["file_error"]["file"] == str(o) and res["field_errors"] == []


def test_kinds_not_a_table_keeps_last_good(isolated):
    write_override(isolated, GOOD)
    assert lk.kind_cfg(None, "proactive.judge").model == "claude-x"
    write_override(isolated, 'kinds = 3\n')
    assert lk.kind_cfg(None, "proactive.judge").model == "claude-x"
    assert lk.list_kinds()["file_error"]["code"] == "not_a_table"


# ---------- 2. 每种非法字段只丢自己 ----------
def test_each_invalid_field_dropped_alone_and_reported(isolated):
    write_override(isolated, '''[kinds."proactive.judge"]
model = "nope"
fallback = ["good", "nope2"]
allowed_tools = ["file", "no.such"]
require = ["vision", "telepathy"]
output = { mode = "json" }
params = { temperature = 0.3, timeout_s = 0.5, max_tokens = 4 }
call_retry = { max = 2, on = ["timeout", "bogus"] }
''')
    app = fake_app()
    res = lk.list_kinds(app)
    r = row(res, "proactive.judge")
    base = lk._defaults["proactive.judge"].to_dict()
    e = r["effective"]
    assert e["model"] == base["model"]  # 别名解析不了：丢 model
    assert e["fallback"] == ["good"] and e["require"] == ["vision"] and e["call_retry"]["on"] == ["timeout"]
    assert e["allowed_tools"] == base["allowed_tools"]  # 工具不存在：整个字段丢
    assert e["params"]["timeout_s"] == base["params"]["timeout_s"] and e["params"]["max_tokens"] == base["params"]["max_tokens"]
    assert e["params"]["temperature"] == 0.3 and e["call_retry"]["max"] == 2 and e["output"]["mode"] == "json"  # 其他字段照常
    assert errs_of(res, "proactive.judge") == {("model", "bad_value"), ("fallback", "bad_value"), ("allowed_tools", "bad_value"), ("require", "bad_value"),
                                               ("params.timeout_s", "out_of_range"), ("params.max_tokens", "out_of_range"), ("call_retry.on", "bad_value")}
    lim = {x["field"]: x for x in res["field_errors"]}
    assert lim["params.timeout_s"]["min"] == 1 and lim["params.max_tokens"]["min"] == 16 and lim["params.max_tokens"]["value"] == 4
    assert lk.kind_cfg(app, "proactive.judge").model == base["model"]  # 取用路径同一套校验


def test_unknown_kind_field_and_type_errors_reported(isolated):
    write_override(isolated, '''[kinds."demo.ghost"]
model = "x"
[kinds."proactive.judge"]
colour = "red"
params = { temperature = "hot", top_p = 1 }
retry = { on = ["timeout"] }
[kinds."proactive.offer"]
params = 3
''')
    res = lk.list_kinds()
    assert ("", "unknown_kind") in errs_of(res, "demo.ghost")
    assert errs_of(res, "proactive.judge") == {("colour", "unknown_field"), ("params.temperature", "bad_type"), ("params.top_p", "unknown_field"), ("retry.on", "unknown_field")}
    assert errs_of(res, "proactive.offer") == {("params", "not_a_table")}
    assert all(e["code"] in lk.CODES for e in res["field_errors"])


def test_turn_kind_empty_tools_means_unset(isolated):
    write_override(isolated, '[kinds."chat.main"]\nallowed_tools = []\n[kinds."memory.digest"]\nallowed_tools = []\n')
    res = lk.list_kinds()
    assert row(res, "chat.main")["effective"]["allowed_tools"] is None and errs_of(res, "chat.main") == {("allowed_tools", "empty_list")}
    assert row(res, "memory.digest")["effective"]["allowed_tools"] == [] and errs_of(res, "memory.digest") == set()  # 不是回合类别：照常


def test_floors_only_apply_to_override_and_defaults_are_above():
    for kind in lk.registered():
        p = lk._defaults[kind].params
        assert p.timeout_s is None or p.timeout_s >= lk.MIN_TIMEOUT_S, kind
        assert p.max_tokens is None or p.max_tokens >= lk.MIN_MAX_TOKENS, kind
    for k in set(lk.ORIGIN_KIND.values()) | set(lk.EXPLICIT_TURN_KINDS):
        assert k in lk._defaults, k


# ---------- 3. 坏配置下不抛 ----------
async def test_bad_config_never_breaks_calls(isolated):
    write_override(isolated, GOOD)
    lk.kind_cfg(None, "proactive.judge")
    write_override(isolated, BAD)
    for k in lk.registered():
        lk.kind_cfg(fake_app(), k)
    cfg = lk.kind_cfg(None, "proactive.judge")
    n = {"n": 0}

    async def call():
        n["n"] += 1
        return LLMResult(text="ok")

    assert (await kind_call.attempts(cfg, call)).text == "ok" and n["n"] == 1
    write_override(isolated, 'kinds = "x"')
    assert isinstance(lk.kind_cfg(None, "proactive.judge"), lk.KindCfg)


# ---------- 4. llm.kinds.check ----------
def test_check_matches_list_after_write_and_changes_nothing(isolated):
    text = '[kinds."proactive.judge"]\nmodel = "claude-x"\nparams = { max_tokens = 4, temperature = 0.2 }\n[kinds."demo.ghost"]\nmodel = "x"\n'
    app = fake_app()
    before = lk.list_kinds(app)
    files_before = sorted(p for p in isolated.rglob("*") if p.is_file()) if isolated.exists() else []
    chk = lk.check_text(text, app)
    assert lk.list_kinds(app) == before  # 不影响当前生效配置
    assert (sorted(p for p in isolated.rglob("*") if p.is_file()) if isolated.exists() else []) == files_before  # 不落盘
    write_override(isolated, text)
    after = lk.list_kinds(app)
    assert chk["kinds"] == after["kinds"] and chk["field_errors"] == after["field_errors"] and chk["unregistered_in_file"] == after["unregistered_in_file"]
    assert chk["file_error"] is None and errs_of(chk, "proactive.judge") == {("params.max_tokens", "out_of_range")}


def test_check_bad_toml_reports_file_error_and_no_override(isolated):
    chk = lk.check_text(BAD)
    assert chk["file_error"]["code"] == "unreadable" and chk["file_error"]["file"] == "(text)"
    assert all(r["overridden"] == [] for r in chk["kinds"])
    assert lk.check_text('kinds = 1')["file_error"]["code"] == "not_a_table"


async def test_rpc_check_method(app):
    from pam.entry.rpc import Rpc
    from pam.base.rpc_base import RpcError

    rpc = Rpc(app, lambda c: None)
    fn = rpc._table.handler("llm.kinds.check")
    out = await fn({"text": '[kinds."proactive.judge"]\nmodel = "zzz-not-a-model"\n'}, None)
    assert set(out) == {"kinds", "unregistered_in_file", "file_error", "field_errors"}
    with pytest.raises(RpcError):
        await fn({}, None)


# ---------- 5. 未登记的类别名 ----------
def test_unregistered_kind_raises_in_tests_and_defaults_online(monkeypatch, caplog):
    with pytest.raises(lk.UnknownKind):
        lk.kind_cfg(None, "no.such_kind")
    monkeypatch.setattr(lk, "strict_unknown_kinds", False)  # 模拟线上（产品默认值）
    with caplog.at_level("WARNING", logger="pam.llm_kinds"):
        c = lk.kind_cfg(None, "no.such_kind")
    assert c == lk.KindCfg(kind="no.such_kind") and any("没登记" in r.getMessage() for r in caplog.records)


# ---------- 6. design.py 的改动不外溢 ----------
def test_other_policy_bad_override_behaves_as_before(isolated):
    base = design.policy("comm").data
    o = isolated / "policies" / "comm.toml"
    o.parent.mkdir(parents=True, exist_ok=True)
    o.write_text("[[[ bad", encoding="utf-8")
    assert design.policy("comm").data == base  # 读坏照旧按没有覆盖
    assert design.policy_error("comm")["file"] == str(o)
    o.write_text("", encoding="utf-8")
    design.policy("comm")
    assert design.policy_error("comm") is None
    assert design.policy_error("goals") is None


def test_browser_tool_names_are_known(isolated):
    write_override(isolated, '[kinds."browser.agent"]\nallowed_tools = ["browser.observe", "browser.report"]\n')
    res = lk.list_kinds(fake_app())
    assert errs_of(res, "browser.agent") == set() and row(res, "browser.agent")["effective"]["allowed_tools"] == ["browser.observe", "browser.report"]
