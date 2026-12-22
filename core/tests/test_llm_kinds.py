# LLM 任务配置层（pam.llm_kinds，docs/design/llm-kinds.md）：只做确定性的——解析、默认回退、热更新、register 冲突、包内 toml 与登记一致、rpc 形状。不调模型。
# 跑：uv run pytest tests/test_llm_kinds.py（测试只在 daheng 上跑：ops/release/tools/remote_test.sh core）
from __future__ import annotations

from pam.base.respath import pkg_file
import dataclasses
import os
import tomllib
from pathlib import Path

import pytest

from pam.base import design
from pam.model import llm_kinds as lk


@pytest.fixture(autouse=True)
def isolated(tmp_path):
    """登记表、缓存、计数和 design 的覆盖目录都是进程级的：每个用例前存下来、后还原，用例里 register 的 kind 不串。"""
    saved = (dict(lk._defaults), dict(lk._notes), lk._version, None, {k: list(v) for k, v in lk._unknown.items()},
             set(lk._warned), dict(design._state))
    dd = tmp_path / "design"
    design.configure(dd)
    lk._cache.update(pol=None, version=-1, cfgs={})
    lk._last_good.update(pol=None, raw={})
    design._errors.clear()
    yield dd
    lk._defaults.clear(); lk._defaults.update(saved[0])
    lk._notes.clear(); lk._notes.update(saved[1])
    lk._version = saved[2] + 1
    lk._unknown.clear(); lk._unknown.update(saved[4])
    lk._warned.clear(); lk._warned.update(saved[5])
    design._state.update(saved[6])
    lk._cache.update(pol=None, version=-1, cfgs={})


def write_override(dd: Path, text: str) -> Path:
    o = dd / "policies" / "llm_kinds.toml"
    o.parent.mkdir(parents=True, exist_ok=True)
    o.write_text(text, encoding="utf-8")
    st = o.stat()
    os.utime(o, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))  # mtime 保证往前走，不靠两次写入的时间差
    return o


# ---------- 登记与默认值 ----------
REQUIRED = ["proactive.judge", "proactive.research", "proactive.offer", "proactive.card_gen", "proactive.exit", "option.supply", "chat.main", "chat.handoff", "chat.todo", "chat.vet", "comm.reply", "hybrid.turn", "proactive.exit_turn", "workflow.done",
            "workflow.agent_step", "workflow.structure", "source.probe", "share.forward",
            "phone.operator", "phone.vision", "phone.pay_facts", "memory.digest", "ingest.summarize"]


def test_builtin_kinds_registered_with_current_defaults():
    names = set(lk.registered())
    assert set(REQUIRED) <= names and names == set(lk.BUILTIN)
    assert all(lk.KIND_RE.match(k) for k in names)
    # 每个 kind 都有现状的 role（它决定默认模型与档位猜法）和一句用途
    rows = {r["kind"]: r for r in lk.list_kinds()["kinds"]}
    assert all(r["role"] and r["note"] for r in rows.values())
    # 默认值只写代码里本来就有的常量：option_agent 20 秒 / 300 字，phone_pay 30 秒 / 900 字
    c = lk.kind_cfg(None, "option.supply")
    assert (c.params.temperature, c.params.max_tokens, c.params.timeout_s, c.allowed_tools, c.output.mode, c.retry.max, c.call_retry.max) == (0.1, 300, 20.0, (), "json", None, 0)
    c = lk.kind_cfg(None, "phone.pay_facts")
    assert (c.params.max_tokens, c.params.timeout_s) == (900, 30.0)
    # 没写的一律是「沿用调用点现状」：model 空、数是 None、工具不限、重试不管
    c = lk.kind_cfg(None, "chat.main")
    assert c.model == "" and c.params == lk.Params() and c.allowed_tools is None and c.retry == lk.Retry() and c.call_retry == lk.CallRetry() and c.role == "chat" and c.kind == "chat.main"
    assert c.chat_kwargs() == {}  # 现在没人覆盖：调用点原来的参数一个都不变


def test_packaged_toml_matches_registered_defaults():
    """包内 llm_kinds.toml 逐个 kind 写出现状默认：每个登记的 kind 都有一节，每一节都登记过，且按文件解析出来的值 == 登记的默认（谁改了一边没改另一边这里报错）。"""
    raw = tomllib.loads((Path(pkg_file("llm_kinds")).parent / "prompts" / "policies" / "llm_kinds.toml").read_text(encoding="utf-8"))["kinds"]
    assert set(raw) == set(lk.BUILTIN)
    for kind, spec in lk.BUILTIN.items():
        want = lk._defaults[kind]
        got = lk._merge_cfg(kind, lk.KindCfg(kind=kind, role=spec["role"]), raw[kind])
        assert got == dataclasses.replace(want, locked=False), kind
        assert raw[kind]["model"] == "", f"{kind}：包内默认不指定模型（空 = 沿用现状的选择）"
    assert all(r["overridden"] == [] for r in lk.list_kinds()["kinds"])  # 包内文件 == 默认，没有「被改过」的字段


def test_kind_count_is_60_plus_11_minus_2():
    """M37：60 + 新登记 11 − 删 chat.confirm 1 + N12 approval.options 1 − M46 删 phone.steer 1 − M34 删旧主动管线 6 + 11-19 phone.tap_effect 1 + 11-20 memory.about_you 1 = 66；
    年度报告 v4.2 起再 +3（annual_report.semantics / .themes / .angles）= 69（前序 / 后序包增删类别时同步改这个数）。"""
    assert len(lk.BUILTIN) == 69 and "chat.confirm" not in lk.BUILTIN and "phone.steer" not in lk.BUILTIN
    for k in ("chat.vet", "chat.handoff", "chat.todo", "comm.reply", "hybrid.turn", "proactive.exit_turn", "workflow.done", "workflow.agent_step",
              "workflow.structure", "source.probe", "share.forward"):
        assert k in lk.BUILTIN


def test_share_forward_is_locked_and_overrides_do_not_apply(isolated):
    """share.forward 只登记用于记账：覆盖文件里写了参数也不生效；llm.kinds.list 带出只读标记。"""
    write_override(isolated, '[kinds."share.forward"]\nmodel = "x"\nparams = { temperature = 1.5, max_tokens = 5, timeout_s = 1 }\nallowed_tools = ["file.read"]\n')
    c = lk.kind_cfg(None, "share.forward")
    assert c.locked and c.model == "" and c.params == lk.Params() and c.allowed_tools is None and c.chat_kwargs() == {}
    rows = {r["kind"]: r for r in lk.list_kinds()["kinds"]}
    assert rows["share.forward"]["locked"] is True and rows["share.forward"]["overridden"] == [] and rows["chat.main"]["locked"] is False


def test_origin_kind_table():
    assert lk.kind_for_origin("handoff") == "chat.handoff" and lk.kind_for_origin("comm") == "comm.reply" and lk.kind_for_origin(None) == "chat.main"
    assert lk.kind_for_origin("没见过的来源") == "chat.main"


def test_register_parses_and_validates():
    c = lk.register("demo.parse", {"role": "subagent", "note": "测试", "model": " src:abc ", "params": {"temperature": 0.3, "max_tokens": 64, "timeout_s": 5},
                                    "allowed_tools": ["file.read", "file.read", " memory.search "], "output": {"mode": "schema", "schema_name": "X"},
                                    "retry": {"max": 2, "backoff_s": 1.5, "on": ["timeout"]},
                                    "call_retry": {"max": 1, "backoff_s": 0.5, "on": ["timeout", "rate", "nope"]}})
    assert c == lk.KindCfg("src:abc", lk.Params(0.3, 64, 5.0), ("file.read", "memory.search"), lk.Output("schema", "X"), lk.Retry(2, 1.5), lk.CallRetry(1, ("timeout", "rate"), 0.5), "demo.parse", "subagent")
    assert c.chat_kwargs() == {"model": "src:abc", "temperature": 0.3, "max_tokens": 64}
    assert lk.kind_cfg(None, "demo.parse") == c
    d = c.to_dict()
    assert d["allowed_tools"] == ["file.read", "memory.search"] and d["retry"] == {"max": 2, "backoff_s": 1.5} and d["call_retry"] == {"max": 1, "on": ["timeout", "rate"], "backoff_s": 0.5} and d["output"]["mode"] == "schema"
    # 空工具表和没写不一样：[] = 一个都不给，缺省 = 不限
    assert lk.register("demo.notools", {"allowed_tools": []}).allowed_tools == () and lk.register("demo.anytools", {}).allowed_tools is None
    for bad in ("nodot", "Demo.x", "demo.", ".x", "demo x.y", "demo.1x", "", None, 3):
        with pytest.raises(ValueError):
            lk.register(bad, {})  # type: ignore[arg-type]


def test_invalid_fields_ignored_one_by_one():
    """字段不合法只忽略那个字段，同一个 kind 里别的字段照常生效。"""
    c = lk.register("demo.bad", {"model": 5, "params": {"temperature": 9, "max_tokens": 0, "timeout_s": "快"}, "allowed_tools": "file.read",
                                  "output": {"mode": "xml", "schema_name": 3}, "retry": {"max": -1, "backoff_s": True}, "call_retry": {"max": -1, "on": [1]}})
    assert c == lk.KindCfg(kind="demo.bad")
    c = lk.register("demo.half", {"params": {"temperature": 0.5, "max_tokens": 1.5}, "retry": {"max": 3, "on": ["timeout"]}, "call_retry": {"max": 2, "on": ["x", ""]}})
    assert (c.params.temperature, c.params.max_tokens, c.retry.max, c.call_retry.max, c.call_retry.on) == (0.5, None, 3, 2, ())  # 旧的 retry.on 不识别；call_retry.on 整个不合法就忽略
    assert lk.register("demo.int", {"params": {"max_tokens": 10.0, "temperature": 1}}).params == lk.Params(1.0, 10, None)  # 10.0 / 1 这类整数值照收


# ---------- register 冲突 ----------
def test_register_conflict_and_idempotent():
    a = lk.register("demo.dup", {"role": "chat", "params": {"temperature": 0.2}})
    v = lk._version
    assert lk.register("demo.dup", {"role": "chat", "params": {"temperature": 0.2}, "note": "补一句用途"}) is a and lk._version == v  # 同值再登记：空操作（补用途）
    assert lk.list_kinds()["kinds"][[r["kind"] for r in lk.list_kinds()["kinds"]].index("demo.dup")]["note"] == "补一句用途"
    with pytest.raises(lk.KindConflict, match="demo.dup"):
        lk.register("demo.dup", {"role": "chat", "params": {"temperature": 0.9}})
    with pytest.raises(lk.KindConflict):
        lk.register("demo.dup", {"role": "subagent", "params": {"temperature": 0.2}})  # role 不同也是冲突
    assert lk.kind_cfg(None, "demo.dup").params.temperature == 0.2  # 冲突不改已登记的
    # 内置的 kind 也一样：重登同值没事，改值抛错
    lk.register("chat.main", lk.BUILTIN["chat.main"])
    with pytest.raises(lk.KindConflict):
        lk.register("chat.main", {"role": "chat", "params": {"max_tokens": 1}})
    # KindCfg 也能当 defaults 传
    cfg = lk.KindCfg(params=lk.Params(0.1), role="tasks")
    assert lk.register("demo.obj", cfg).params.temperature == 0.1 and lk.register("demo.obj", cfg).role == "tasks"
    assert issubclass(lk.KindConflict, ValueError)


# ---------- 未知 kind ----------
def test_unknown_kind_falls_back_to_default_and_logs(caplog, monkeypatch):
    monkeypatch.setattr(lk, "strict_unknown_kinds", False)  # 线上的行为：回退默认；测试环境抛（见 test_llm_kinds_check）
    with caplog.at_level("WARNING", logger="pam.llm_kinds"):
        c1 = lk.kind_cfg(None, "no.such_kind")
        c2 = lk.kind_cfg(None, "no.such_kind")
    assert c1 == c2 == lk.KindCfg(kind="no.such_kind") and c1.chat_kwargs() == {}
    assert sum("no.such_kind" in r.getMessage() for r in caplog.records) == 1  # 同一个名字只记一次，不刷屏
    got = lk.list_kinds()["unknown_asked"]
    assert [(u["kind"], u["count"]) for u in got] == [("no.such_kind", 2)] and isinstance(got[0]["last_ms"], int)
    for weird in ("", "x", "A.b", None):
        assert lk.kind_cfg(None, weird) == lk.KindCfg(kind=str(weird))  # type: ignore[arg-type]  # 随便传什么都不抛，名字按字符串记


def test_kind_only_in_file_is_honored_with_warning(isolated, caplog):
    write_override(isolated, '[kinds."demo.fileonly"]\nmodel = "m1"\nparams = { max_tokens = 99 }\n')
    with caplog.at_level("WARNING", logger="pam.llm_kinds"):
        c = lk.kind_cfg(None, "demo.fileonly")
    assert (c.model, c.params.max_tokens, c.role) == ("m1", 99, "") and any("没登记" in r.getMessage() and "配置里有" in r.getMessage() for r in caplog.records)
    assert "demo.fileonly" in lk.list_kinds()["unregistered_in_file"]


# ---------- 热更新 ----------
def test_hot_reload_without_restart(isolated):
    o = write_override(isolated, '[kinds."proactive.judge"]\nmodel = "claude-x"\nparams = { temperature = 0.4 }\n')
    c = lk.kind_cfg(None, "proactive.judge")
    assert c.model == "claude-x" and c.params.temperature == 0.4 and c.output == lk.Output("schema", "JUDGE")  # 没写的字段沿用登记的默认
    assert lk.kind_cfg(None, "proactive.judge") is c  # 文件没变：用缓存
    assert lk.kind_cfg(None, "proactive.offer").model == ""  # 别的 kind 不受影响
    row = next(r for r in lk.list_kinds()["kinds"] if r["kind"] == "proactive.judge")
    assert row["overridden"] == ["model", "params.temperature"] and row["in_file"] and row["effective"]["model"] == "claude-x" and row["defaults"]["model"] == ""
    # 再改一次：下一次取就是新值，旧字段跟着消失
    write_override(isolated, '[kinds."proactive.judge"]\nparams = { max_tokens = 123 }\n[kinds."proactive.judge".call_retry]\nmax = 2\non = ["timeout"]\n')
    c2 = lk.kind_cfg(None, "proactive.judge")
    assert c2.model == "" and c2.params == lk.Params(None, 123, None) and c2.call_retry == lk.CallRetry(2, ("timeout",)) and c2.retry == lk.Retry()
    # 文件删了：回到登记的默认
    o.unlink()
    assert lk.kind_cfg(None, "proactive.judge") == lk._defaults["proactive.judge"]
    # 运行中新登记的 kind 马上能取，配置也马上能盖
    lk.register("demo.late", {"role": "chat"})
    write_override(isolated, '[kinds."demo.late"]\nmodel = "m2"\n')
    assert lk.kind_cfg(None, "demo.late").model == "m2"


def test_broken_override_falls_back_to_defaults(isolated, caplog):
    write_override(isolated, '[kinds."proactive.judge"\nmodel = ')  # 语法错：整份忽略
    assert lk.kind_cfg(None, "proactive.judge") == lk._defaults["proactive.judge"]
    write_override(isolated, '[kinds."proactive.judge"]\nmodel = "ok"\n')
    assert lk.kind_cfg(None, "proactive.judge").model == "ok"  # 改好了马上恢复
    write_override(isolated, '[kinds]\n"proactive.judge" = 3\n[kinds."proactive.offer"]\nparams = { temperature = "热" }\nmodel = "m"\n')
    assert lk.kind_cfg(None, "proactive.judge") == lk._defaults["proactive.judge"]  # 这一节不是表：忽略
    c = lk.kind_cfg(None, "proactive.offer")
    assert c.model == "m" and c.params.temperature is None  # 坏字段只丢它自己


def test_override_cannot_change_role_or_note(isolated):
    """role 决定档位 / 朋友算力能不能用，不开放给配置文件改；写了也忽略。"""
    write_override(isolated, '[kinds."chat.main"]\nrole = "proactive_writer"\nnote = "x"\nmodel = "m"\n')
    c = lk.kind_cfg(None, "chat.main")
    assert c.role == "chat" and c.model == "m"


# ---------- llm.kinds.list ----------
def test_list_kinds_shape_without_hits(isolated):
    before = lk.list_kinds()
    assert set(before) == {"kinds", "unregistered_in_file", "unknown_asked", "sources", "file_error", "field_errors"} and before["file_error"] is None
    assert [r["kind"] for r in before["kinds"]] == sorted(lk.BUILTIN) and before["sources"] and before["unregistered_in_file"] == []
    row = {r["kind"]: r for r in before["kinds"]}["option.supply"]
    assert set(row) == {"kind", "role", "note", "locked", "defaults", "effective", "overridden", "in_file"}
    assert set(row["effective"]) == {"model", "params", "allowed_tools", "output", "retry", "call_retry", "fallback", "require"}
    assert row["effective"]["params"] == {"temperature": 0.1, "max_tokens": 300, "timeout_s": 20.0}
    write_override(isolated, "not toml at all [[[")
    assert lk.list_kinds()["file_error"]["code"] == "unreadable"  # M53：覆盖文件读坏要报出来（沿用上一次读好的 / 无覆盖，包内默认照用）
    import json

    json.dumps(lk.list_kinds())  # rpc 要能序列化


async def test_rpc_llm_kinds_list_registered(app):
    from pam.entry.rpc import Rpc

    rpc = Rpc(app, lambda c: None)
    assert rpc.has("llm.kinds.list")
    out = await rpc.handler("llm.kinds.list")({}, None)
    assert {r["kind"] for r in out["kinds"]} >= set(REQUIRED)


def test_unknown_names_tracking_is_capped(monkeypatch):
    monkeypatch.setattr(lk, "strict_unknown_kinds", False)  # 线上行为：未登记回默认
    monkeypatch.setattr(lk, "UNKNOWN_CAP", 2)
    for i in range(5):
        assert lk.kind_cfg(None, f"typo.n{i}").chat_kwargs() == {}  # 乱拼名字照样回默认，只是只记前 2 个
    assert [u["kind"] for u in lk.list_kinds()["unknown_asked"]] == ["typo.n0", "typo.n1"]
