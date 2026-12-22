# M51：KindCfg.fallback / require 与 kind_call.plan / switch_target。假模型 + 假来源配置，不调真模型。
from __future__ import annotations

from pam.base.respath import pkg_file
import ast
import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace

from pam.model import kind_call
from pam.model import llm_kinds as lk
from pam.model.llm_kinds import KindCfg

SRC = Path(pkg_file("llm_kinds")).parent


class FakeCfg:
    def __init__(self, chain, *, schema=(), sourced=None, role_fallback=None, fallback=()):
        self._chain, self._schema = list(chain), set(schema)
        self._sourced = set(chain) if sourced is None else set(sourced)
        self.role_fallback = role_fallback or {}
        self.fallback = list(fallback)

    def is_disabled(self, model):
        return False

    def chain_for(self, role):
        return list(self._chain)

    def model_for(self, role):
        return self._chain[0]

    def structured_mode(self, model):
        return "json_schema" if model in self._schema else "tool"

    def providers_for(self, model):
        return [object()] if model in self._sourced else []


def mkapp(cfg, sources=None, images=None):
    kv = {"models.sources": json.dumps({"items": sources})} if sources else {}
    return SimpleNamespace(cfg=cfg, db=SimpleNamespace(kv_get=lambda k: kv.get(k)), llm=SimpleNamespace(sources=SimpleNamespace(managed=images is not None, images=images)))


def run(coro):
    return asyncio.run(coro)


SCHEMA = {"type": "object"}


# ---------- 1. fallback：管线换模型的实际目标 ----------
def test_switch_target_kind_fallback_with_source():
    app = mkapp(FakeCfg(["a", "b", "c"], sourced={"a", "b", "c", "x"}))
    assert kind_call.switch_target(app, KindCfg(role="r", fallback=("x", "b")), "r", "a") == "x"


def test_switch_target_falls_to_role_chain_when_not_configured():
    app = mkapp(FakeCfg(["a", "b", "c"]))
    assert kind_call.switch_target(app, KindCfg(role="r"), "r", "a") == "b"
    assert kind_call.switch_target(app, None, "r", "b") == "c"


def test_switch_target_skips_model_without_source():
    app = mkapp(FakeCfg(["a", "b", "c"], sourced={"a", "c"}))
    assert kind_call.switch_target(app, KindCfg(role="r", fallback=("nosrc",)), "r", "a") == "c"  # 配的没有来源：跳过它，用角色链
    assert kind_call.switch_target(app, KindCfg(role="r"), "r", "a") == "c"  # b 没来源


def test_switch_target_none_when_nothing_has_source(caplog):
    app = mkapp(FakeCfg(["a", "b"], sourced=set(), fallback=["z"]))
    with caplog.at_level(logging.INFO, logger="pam.kind_call"):
        assert kind_call.switch_target(app, KindCfg(role="r", kind="demo.k", fallback=("q",)), "r", "a") is None
    assert "不换模型" in caplog.text


def test_switch_target_default_global_fallback_same_model_still_works():
    app = mkapp(FakeCfg(["q"], fallback=["q"]))  # 默认配置：回退 = 同一个模型，换温度从头再来
    assert kind_call.switch_target(app, KindCfg(role="r"), "r", "q") == "q"


# ---------- 2/3. require ----------
def test_json_schema_jumps_to_next_supporting_model():
    app = mkapp(FakeCfg(["a", "b", "c"], schema={"c"}))
    p = run(kind_call.plan(app, KindCfg(role="r", require=("json_schema",)), role="r", schema=SCHEMA))
    assert (p.model, p.json_mode, p.response_format) == ("c", True, SCHEMA)


def test_json_schema_default_model_not_pinned():
    app = mkapp(FakeCfg(["a", "b"], schema={"a"}))
    p = run(kind_call.plan(app, KindCfg(role="r", require=("json_schema",)), role="r", schema=SCHEMA))
    assert (p.model, p.json_mode) == (None, True)  # 默认模型不显式传（不把朋友分享的来源钉掉）


def test_json_schema_none_supports_degrades_without_raising(caplog):
    app = mkapp(FakeCfg(["a", "b"]))
    with caplog.at_level(logging.INFO, logger="pam.kind_call"):
        p = run(kind_call.plan(app, KindCfg(role="r", kind="demo.k", require=("json_schema",)), role="r", schema=SCHEMA))
    assert (p.model, p.json_mode, p.response_format) == (None, False, None) and "json_schema" in caplog.text


def test_no_require_never_changes_model_or_forces_schema():
    app = mkapp(FakeCfg(["a", "b"], schema={"b"}))
    p = run(kind_call.plan(app, KindCfg(role="r"), role="r", schema=SCHEMA))
    assert (p.model, p.json_mode, p.response_format) == (None, False, None)


def test_explicit_model_goes_first_and_is_kept_when_it_qualifies():
    app = mkapp(FakeCfg(["a", "b"], schema={"a", "b"}))
    assert run(kind_call.plan(app, KindCfg(role="r", require=("json_schema",)), role="r", model="b")).model == "b"
    tool = mkapp(FakeCfg(["a", "b"], schema={"a"}))  # 固定的模型不支持 schema：保留它，改提示词方式，不跳走
    p = run(kind_call.plan(tool, KindCfg(role="r", model="b", require=("json_schema",)), role="r", schema=SCHEMA))
    assert (p.model, p.json_mode, p.response_format) == ("b", False, None)
    assert run(kind_call.plan(app, KindCfg(role="r", model="b", require=("json_schema",)), role="r")).model == "b"


def test_vision_skips_model_that_cannot_see():
    class Imgs:
        async def sees(self, m):
            return {"a": False, "b": None, "c": True}[m]

    app = mkapp(FakeCfg(["a", "b", "c"]), images=Imgs())
    assert run(kind_call.plan(app, KindCfg(role="r", require=("vision",)), role="r")).model == "b"  # 不知道照常送图；False 不选
    only_no = mkapp(FakeCfg(["a"]), images=Imgs())
    assert run(kind_call.plan(only_no, KindCfg(role="r", require=("vision",)), role="r")).model is None  # 没有能看图的：照用，不抛


def test_tools_reads_source_test_result_and_untested_counts_as_ok():
    items = [{"id": "s1", "checks": [{"id": "tools", "ok": False}]}, {"id": "s2", "checks": [{"id": "tools", "ok": True}]}, {"id": "s3", "checks": []}]
    app = mkapp(FakeCfg(["src:s1", "src:s2", "src:s3"]), sources=items)
    cfg = KindCfg(role="r", require=("tools",))
    assert run(kind_call.plan(app, cfg, role="r")).model == "src:s2"
    assert run(kind_call.plan(mkapp(FakeCfg(["src:s3", "plat"]), sources=items), cfg, role="r")).model is None  # 没测过按支持


def test_illegal_require_value_drops_only_that_item():
    try:
        c = lk.register("demo.req", {"require": ["json_schema", "telepathy"], "params": {"max_tokens": 77}, "fallback": ["m1", "m2"]})
        assert c.require == ("json_schema",) and c.params.max_tokens == 77 and c.fallback == ("m1", "m2")
        d = lk.register("demo.req2", {"require": "json_schema", "params": {"max_tokens": 5}})  # 类型不对：整个字段忽略，其余照常
        assert d.require == () and d.params.max_tokens == 5
        assert c.to_dict()["require"] == ["json_schema"] and c.to_dict()["fallback"] == ["m1", "m2"]
    finally:  # 登记表是进程级的：不退掉的话同一个 worker 后面按「内置表」逐项比对的用例会多出这两个演示类别
        for k in ("demo.req", "demo.req2"):
            lk._defaults.pop(k, None)
            lk._notes.pop(k, None)


def test_builtin_call_sites_register_json_schema():
    for k in ("option.supply", "goal.title"):
        assert lk.BUILTIN[k]["require"] == ["json_schema"], k


# ---------- 6. AST ----------
def _calls(path: Path, attr: str) -> list[int]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr == attr]


def test_structured_mode_only_in_config_kind_call_llm():
    # model_config.py 是模型属性的统一入口（docs/design/model-config.md），kind_call.py 经它取 structured_mode
    allowed = {"conf/config.py", "model/kind_call.py", "model/llm.py", "model/model_config.py"}
    bad = [str(p.relative_to(SRC)) for p in SRC.rglob("*.py") if str(p.relative_to(SRC)) not in allowed if _calls(p, "structured_mode")]
    assert bad == [], f"structured_mode 只许 config.py / kind_call.py / llm.py / model_config.py 调用：{bad}"


def test_pipeline_does_not_read_cfg_fallback():
    tree = ast.parse((SRC / "jobs/pipeline.py").read_text(encoding="utf-8"))
    hits = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr == "fallback"
            and isinstance(n.value, ast.Attribute) and n.value.attr == "cfg"]
    assert hits == []
