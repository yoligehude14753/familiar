# 不执行 json_schema 的来源（用户手动开 schema_degrade 后）也能做结构化任务：plan 不再把它跳掉；ask_json 把结构写进提示词、本地校验、
# 不合格带错误重问再换回退模型；后台候选里用户点名 / 排第一的付费来源不被本机来源挤到后面。假模型 / 假来源，不调真模型。
from __future__ import annotations

import pytest

from pam.conf.config import SRC_PREFIX
from pam.model import kind_call
from pam.tasking.bg_paid import AppUsage
from pam.model.llm import LLMResult
from pam.model.llm_kinds import KindCfg

from test_kind_require import FakeCfg, mkapp, run
from test_model_sources import KEY_A, _rpc, add, mapp  # noqa: F401
from test_model_sources import server as msrv  # noqa: F401
from test_paid_fallback import server, set_sources, use_real_llm  # noqa: F401

SCHEMA = {"type": "object", "properties": {"title": {"type": "string"}, "n": {"type": "integer"}}, "required": ["title", "n"]}
RF = {"type": "json_schema", "json_schema": {"name": "x", "strict": True, "schema": SCHEMA}}


class DegCfg(FakeCfg):
    def __init__(self, chain, *, schema=(), degrade=()):
        super().__init__(chain, schema=schema)
        self.schema_degrade_pref = {m: True for m in degrade}


def kcfg(**kw):
    return KindCfg(role="r", kind="demo.k", require=("json_schema",), **kw)


def test_plan_skips_non_schema_model_by_default_but_keeps_it_when_degrade_on():
    app = mkapp(DegCfg(["src:a", "src:b"], schema={"src:b"}))
    pl = run(kind_call.plan(app, kcfg(), role="r", schema=RF))
    assert pl.model == "src:b" and pl.response_format == RF  # 默认：跳到能执行 json_schema 的 b
    app = mkapp(DegCfg(["src:a", "src:b"], schema={"src:b"}, degrade={"src:a"}))
    pl = run(kind_call.plan(app, kcfg(), role="r", schema=RF))
    assert pl.response_format is None and pl.json_mode is False  # 手动放行：留在 a，改工具 / 提示词方式
    assert pl.model is None  # a 就是角色默认，不显式钉


class ScriptedLLM:
    """chat(messages, role=, **kw)：按脚本依次回复，并记下每次的 model / response_format / 最后一条用户消息。"""

    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    async def chat(self, messages, *, role="chat", **kw):
        self.calls.append({"model": kw.get("model"), "rf": kw.get("response_format"), "msgs": messages})
        return LLMResult(text=self.replies.pop(0), tool_calls=[], model=kw.get("model") or "src:a")


def mk(cfg, replies):
    app = mkapp(cfg)
    app.llm = ScriptedLLM(replies)
    return app


def test_ask_json_degraded_writes_shape_validates_retries_then_switches():
    app = mk(DegCfg(["src:a", "src:b"], schema={"src:b"}, degrade={"src:a"}), ["不是 JSON", '{"title": 3}', '{"title": "好", "n": 2}'])
    out = run(kind_call.ask_json(app, kcfg(), [{"role": "system", "content": "S"}, {"role": "user", "content": "输出 JSON。"}], role="r", schema=RF))
    assert out == {"title": "好", "n": 2}
    c = app.llm.calls
    assert len(c) == 3
    assert c[0]["rf"] is None and "结构如下" in c[0]["msgs"][-1]["content"] and '"title"' in c[0]["msgs"][-1]["content"]  # 降级：没有 response_format，结构写进最后一条用户消息
    assert "输出 JSON。" in c[0]["msgs"][-1]["content"] and c[0]["msgs"][-1]["content"].count("结构如下") == 1
    assert c[1]["model"] is None and c[1]["msgs"][-2]["content"] == "不是 JSON" and "schema" in c[1]["msgs"][-1]["content"]  # 同模型带错误重问一次
    assert c[2]["model"] == "src:b" and c[2]["rf"] == RF  # 同模型修不好：换回退模型（能执行 json_schema 的），改带 schema


def test_ask_json_degraded_gives_up_to_none_when_never_valid():
    app = mk(DegCfg(["src:a"], degrade={"src:a"}), ["x", "y", "z", "w"])
    out = run(kind_call.ask_json(app, kcfg(), [{"role": "user", "content": "q"}], role="r", schema=RF))
    assert out is None and len(app.llm.calls) == 4  # 初问 + 同模型重问；换回退（只有 a 自己）再来一轮：初问 + 重问


def test_ask_json_schema_path_unchanged_single_call_no_hint():
    app = mk(DegCfg(["src:b"], schema={"src:b"}), ['{"title": "只有标题"}'])
    out = run(kind_call.ask_json(app, kcfg(), [{"role": "user", "content": "q"}], role="r", schema=RF))
    assert out == {"title": "只有标题"}  # 形状不全也照旧交给调用点（默认不重问）
    c = app.llm.calls
    assert len(c) == 1 and c[0]["rf"] == RF and c[0]["msgs"] == [{"role": "user", "content": "q"}]


def test_ask_json_honours_kind_retry_max_zero_on_degraded_path():
    from pam.model.llm_kinds import Retry

    app = mk(DegCfg(["src:a", "src:b"], schema={"src:b"}, degrade={"src:a"}), ["坏"])
    out = run(kind_call.ask_json(app, kcfg(retry=Retry(max=0)), [{"role": "user", "content": "q"}], role="r", schema=RF))
    assert out is None and len(app.llm.calls) == 1  # chat.vet 这类配了 retry.max=0 的：降级也不重问


async def test_background_paid_primary_needs_bg_first_to_stay_first(app, server, monkeypatch):
    llm = use_real_llm(app, usage=AppUsage(app))
    set_sources(app, server, ["b", "a"], {"b"}, monkeypatch)  # 用户排序：付费 b 在前，本机 a 在后
    app.bg_paid.set(on=True)
    cand = lambda *a, **kw: llm.candidates(*a, **kw)  # noqa: E731
    assert cand("memory", bg=True)[0] == "src:a"  # 默认不变：后台 自己的 > 付费的（proactive.judge 钉了付费来源仍落本机来源的根因）
    assert cand("memory", model="src:b", bg=True)[0] == "src:a"
    app.cfg.bg_first_pref["src:b"] = True  # 设置 › 模型 手动开「后台也优先用它」
    assert cand("memory", bg=True)[0] == "src:b" and cand("memory", model="src:b", bg=True)[0] == "src:b"
    assert cand("memory", model="src:a", bg=True)[0] == "src:a"  # 点名别的来源照旧排第一
    assert cand("chat", bg=False)[0] == "src:b"  # 前台不变
    app.bg_paid.set(on=False)
    assert "src:b" not in cand("memory", bg=True)  # 开了优先也不绕过「后台可用付费」开关
    await llm.aclose()


async def test_schema_degrade_pref_roundtrip_and_off_by_default(mapp, msrv):  # noqa: F811
    r = await add(mapp, msrv, "a", KEY_A)
    sid = next(s["id"] for s in r["sources"] if s["kind"] == "user")
    assert next(s for s in r["sources"] if s["id"] == sid)["schema_degrade"] is False
    v = await mapp.rpc_call("models.prefs.set", {"id": sid, "schema_degrade": True})
    assert next(s for s in v["sources"] if s["id"] == sid)["schema_degrade"] is True
    assert mapp.cfg.schema_degrade_pref[SRC_PREFIX + sid] is True
    v = await mapp.rpc_call("models.prefs.set", {"id": sid, "schema_degrade": None})
    assert next(s for s in v["sources"] if s["id"] == sid)["schema_degrade"] is False
    assert next(s for s in r["sources"] if s["id"] == sid)["bg_first"] is False
    v = await mapp.rpc_call("models.prefs.set", {"id": sid, "bg_first": True})
    assert next(s for s in v["sources"] if s["id"] == sid)["bg_first"] is True and mapp.cfg.bg_first_pref[SRC_PREFIX + sid] is True
    await mapp.rpc_call("models.prefs.set", {"id": sid, "bg_first": None})
    assert SRC_PREFIX + sid not in mapp.cfg.bg_first_pref
    with pytest.raises(Exception):
        await mapp.rpc_call("models.prefs.set", {"id": sid, "schema_degrade": "yes"})
