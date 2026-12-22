# 所有下发给模型的工具 schema 都要严格合法：严格校验的网关 / 模型会因为一个属性缺 type 拒掉整个工具定义（phone.alarm / health / sms 一起失效）。
# 逐受众检查：工具名合 wire 规则、顶层 object、每个属性有 type（或 anyOf / oneOf / enum / $ref）、array 有 items、required 都在 properties 里、有 description。
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import re

import pytest

from pam.base.tool_api import AUDIENCES, ToolContext

TYPED = ("type", "anyOf", "oneOf", "allOf", "enum", "$ref", "const")


def lint(schemas, aud):
    bad = []

    def walk(n, k, v):
        if not isinstance(v, dict) or not any(x in v for x in TYPED):
            bad.append(f"{aud} {n}: 属性 {k} 没有 type")
            return
        if v.get("type") == "array" and "items" not in v:
            bad.append(f"{aud} {n}: 属性 {k} 是 array 但没有 items")
        if isinstance(v.get("items"), dict) and v["items"].get("type") == "object":
            for kk, vv in (v["items"].get("properties") or {}).items():
                walk(n, f"{k}[].{kk}", vv)
        if v.get("type") == "object":
            for kk, vv in (v.get("properties") or {}).items():
                walk(n, f"{k}.{kk}", vv)

    for s in schemas:
        f = s.get("function", s)
        n, p = f["name"], f.get("parameters") or {}
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", n):
            bad.append(f"{aud} {n}: 名字不合 wire 规则")
        if p.get("type") != "object":
            bad.append(f"{aud} {n}: 顶层 type 不是 object")
        if not (f.get("description") or "").strip():
            bad.append(f"{aud} {n}: 没有 description")
        props = p.get("properties") or {}
        for k, v in props.items():
            walk(n, k, v)
        for r in p.get("required") or []:
            if r not in props:
                bad.append(f"{aud} {n}: required {r} 不在 properties 里")
    return bad


@pytest.mark.parametrize("aud", sorted(AUDIENCES))
def test_every_tool_schema_is_strictly_valid(app, aud):
    for lazy in (False, True):
        assert lint(app.tools.openai_schemas(audience=aud, app=app, ctx=ToolContext("main", audience=aud, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), lazy=lazy), aud) == []


def test_every_registered_tool_and_action_params_are_valid(app):
    """不经受众过滤：注册表里每个动作自己的 properties 都有 type、required 都在 properties 里（关着的模块的工具也查，开了再坏不得）。"""
    bad = []
    for t in app.tools.all():
        for n, a in (t.actions or {}).items():
            pr = a.params_fn() if a.params_fn else {"properties": a.params, "required": a.required}
            props = pr.get("properties") or {}
            for k, v in props.items():
                if not isinstance(v, dict) or not any(x in v for x in TYPED):
                    bad.append(f"{t.name}.{n}: 属性 {k} 没有 type")
            bad += [f"{t.name}.{n}: required {r} 不在 properties 里" for r in pr.get("required", []) if r not in props]
    assert bad == []
