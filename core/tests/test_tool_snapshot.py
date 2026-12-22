# X35 快照：拆 builtin_tools.py 之前，把全部工具的「名字 + 参数 schema + 描述 + 各项属性（含 M56 的 read_only / volatile_read / proactive_ask_first）」
# 和注册顺序、各受众实际下发的 schema 记下来（中文、英文各一份）；拆分的每个提交都要让它逐字相等。纯搬家，行为零变化。
# 只存「值」，不存处理函数的路径（搬家会变）；可调用的字段只记「有没有」，desc_fn / params_fn 现取。
# 重新生成（只有工具本身有意改动时才做）：建一个空文件 tests/data/.update_tool_snapshot 再在 daheng 上跑本文件（别提交这个文件），把 tests/data/tool_snapshot_{zh,en}.json 拿回来提交。
# 用法：cd core && uv run pytest tests/test_tool_snapshot.py
from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from pam.base.tool_api import AUDIENCES, Action, Tool

DATA = Path(__file__).parent / "data"
SKIP_DEFAULT = {"handler", "actions"}


def _value(v):
    if isinstance(v, (frozenset, set)):
        return sorted(v)
    if isinstance(v, tuple):
        return [_value(x) for x in v]
    if isinstance(v, dict):
        return {k: _value(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_value(x) for x in v]
    if callable(v):
        return "<callable>"
    return v


def _fields(obj) -> dict:
    out = {}
    for f in dataclasses.fields(obj):
        if f.name in SKIP_DEFAULT:
            continue
        v = getattr(obj, f.name)
        if f.name in ("desc_fn", "params_fn") and v is not None:
            out[f.name] = _value(v())
        else:
            out[f.name] = _value(v)
    return out


def _action(a: Action) -> dict:
    return _fields(a)


def _tool(t: Tool) -> dict:
    d = _fields(t)
    if t.actions:
        d["actions"] = {n: _action(a) for n, a in t.actions.items()}
    d["common"] = _value(getattr(t, "_common", {}))
    return d


def snapshot(app) -> dict:
    reg = app.tools
    schemas = {a: reg.openai_schemas(audience=a) for a in AUDIENCES}
    return {
        "order": list(reg._tools),
        "aliases": {k: list(v) for k, v in sorted(reg.aliases().items())},
        "tools": {t.name: _tool(t) for t in reg.all()},
        "schemas": schemas,
    }


def _check(app, lang: str):
    got = json.loads(json.dumps(snapshot(app), ensure_ascii=False, default=str, sort_keys=False))
    path = DATA / f"tool_snapshot_{lang}.json"
    if (DATA / ".update_tool_snapshot").exists():
        path.write_text(json.dumps(got, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        return
    want = json.loads(path.read_text(encoding="utf-8"))
    assert got["order"] == want["order"], "工具注册顺序变了"
    assert got["aliases"] == want["aliases"]
    assert set(got["tools"]) == set(want["tools"])
    for name in want["tools"]:
        assert got["tools"][name] == want["tools"][name], name
    for aud in AUDIENCES:
        assert got["schemas"][aud] == want["schemas"][aud], aud


def test_tool_snapshot_zh(app):
    assert app.cfg.language == "zh"
    _check(app, "zh")


@pytest.mark.cfg(language="en")
def test_tool_snapshot_en(app):
    assert app.cfg.language == "en"
    _check(app, "en")
