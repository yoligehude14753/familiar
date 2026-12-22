# W4 工具失败分类（R4）：工具不可用时编造配置原因并静默替换任务。
# 以前工具层把「模块关着 / 功能没做完 / 受众不放行 / 真没配置」压成两种不带原因的形状：
#   get() 返回 None → 一句「未知工具 calendar.use，可用的组：…」；连接器搜索为空 → 一句「没有匹配的连接器」。
# 模型手上没有任何字段能说「这是功能没开放」，于是唯一的自洽解释是「用户没配置」，编一段配置教程，再换成 cron 把事「做掉」——
# 代码不拦（没有闸）、核对判一致（chat_vet.md:20）、提示词还教它换（tools.md:7）。
# 这里锁住四件事：
#   1. 四类错误各有自己的 kind，模块没做完（module_hidden）绝不出现「你还没配置」这类断言；只有 not_configured 才允许说「去设置里连一下」
#   2. 能力类失败之后换另一个工具做同一件事 → 执行前被拦下（blocked + not_run + 两条备选），任务数不变
#   3. 连接器空搜索带原因（模块关着 ≠ 真没有 ≠ 查询不匹配），不再同形
#   4. normalize 对全量工具名和所有旧形状都不抛异常、幂等、成功结果不动
# 跑：cd core && .venv/bin/python -m pytest tests/test_toolfail.py -x -q
from __future__ import annotations

import json

from pam.base import toolfail
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.base.toolfail import Kind
from pam.guard import substitution
from pam.store.db import new_id

ACCOUNTS = "accounts"  # 邮件、日历和联系人：REGISTRY.toml 里 default = false + hidden = true（F38 没做完）


def ctx(audience: str = "chat", **kw) -> ToolContext:
    return ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL, audience=audience, **kw)


def body_of(out: dict) -> dict:
    """工具结果的正文：外部来源的结果会被 <<<外部内容 …>>> 包起来（安全标记），拆开再解析。"""
    text = str(out.get("content") or "")
    if "<<<外部内容" in text:
        lines = [ln for ln in text.splitlines() if not ln.startswith("<<<外部内容") and not ln.startswith("来源：")]
        text = "\n".join(lines)
    return json.loads(text)


async def call(app, name: str, args: dict, c: ToolContext | None = None) -> tuple[dict, dict]:
    """调一次工具，返回 (外壳, 正文)。"""
    out = await app.tool_executor.exec_tool(new_id("call"), name, args, c or ctx(), "m1")
    return out, body_of(out)


def task_count(app) -> int:
    return int(app.db.one("SELECT COUNT(*) AS n FROM tasks")["n"])


# ---------- 1. 一类：功能没做完（module_hidden）绝不许说成「你还没配置」----------

async def test_capability_error_module_hidden_is_not_a_config_claim(app):
    """accounts 默认关着且 hidden：calendar.use 的结果要说清是「这版没开放」，不是「你没配置」。"""
    spec = app.modules.specs[ACCOUNTS]
    assert spec.hidden and spec.default is False and not app.modules.enabled(ACCOUNTS)
    out, body = await call(app, "calendar.use", {"action": "search", "source": "caldav"})
    assert out["status"] == "error"
    assert body["fail"]["kind"] == Kind.MODULE_HIDDEN
    assert app.modules.specs[ACCOUNTS].name_zh in body["fail"]["subject"]
    assert body["fail"]["user_action"] == toolfail.TELL_USER and body["fail"]["retryable"] is False
    text = json.dumps(body, ensure_ascii=False)
    for wrong in ("你还没配置", "还没设置好", "设置 > 服务", "去设置里连一下", "未知工具"):
        assert wrong not in text, wrong
    f = toolfail.normalize("calendar.use", body)
    assert f.kind is Kind.MODULE_HIDDEN and f.capability
    assert "你还没配置" not in toolfail.guidance(f) and "设置里连一下" not in toolfail.guidance(f)
    assert body["hint"] and "打不开" in body["hint"]  # 模型这一侧：这版没开放，不要说他没配置


# ---------- 2. 二类：受众不放行（audience_denied）和工具层同一个 kind ----------

async def test_capability_error_audience_denied(app):
    """同一个工具，两处判定（执行前的 _scope_error、注册表的 resolve_fail）必须给同一个 kind，别再各写一句措辞。"""
    app.modules.set(ACCOUNTS, True)
    sub = ctx(audience="subagent")
    scope = app.tool_executor._scope_error(app.tools.get("calendar.use", {"action": "search"}), sub, "calendar.use")
    _, resolved = app.tools.resolve_fail("calendar.use", sub, {"action": "search"}, modules=app.modules)
    assert scope.kind is Kind.AUDIENCE_DENIED and resolved.kind is Kind.AUDIENCE_DENIED
    out, body = await call(app, "calendar.use", {"action": "search", "source": "caldav"}, sub)
    assert out["status"] == "error" and body["fail"]["kind"] == Kind.AUDIENCE_DENIED
    assert body["fail"]["subject"] == "subagent" and body["fail"]["retryable"] is False
    assert "配置" not in body["user_wording"] and "没设置" not in body["user_wording"]
    assert body["hint"]


# ---------- 3. 三类：真没配置（not_configured）——代码查过才允许说「去设置里连一下」----------

async def test_capability_error_not_configured_is_the_only_connect_claim(app):
    """accounts 打开、connectors.toml 里没有 [caldav_calendar]：这才是真没连上，允许请用户去连。"""
    app.modules.set(ACCOUNTS, True)
    out, body = await call(app, "calendar.use", {"action": "search", "source": "caldav"})
    assert out["status"] == "error" and body["fail"]["kind"] == Kind.NOT_CONFIGURED
    assert body["fail"]["user_action"] == toolfail.CONNECT
    assert "还没设置好" in body["error"]
    assert "去设置里连一下" in body["user_wording"]


# ---------- 4. 能力缺口之后的静默替换：执行前拦下，等用户选 ----------

async def test_no_silent_substitution_after_capability_gap(app):
    """先 calendar.use 因 module_hidden 失败，再 cron.add 做「同一件事」：拦住、不建任务、给两条备选。"""
    c = ctx()
    _, first = await call(app, "calendar.use", {"action": "search", "source": "caldav"}, c)
    assert first["fail"]["kind"] == Kind.MODULE_HIDDEN
    gaps = substitution.gaps(c)
    assert [g.kind for g in gaps] == [Kind.MODULE_HIDDEN]  # 本轮登记成能力缺口
    before = task_count(app)
    out, body = await call(app, "cron.add", {"title": "每天提醒看日历", "prompt": "提醒他看日历", "schedule_key": "daily@08:00"}, c)
    assert out["status"] == "error"
    assert body["blocked"] is True and body["not_run"] is True
    assert body["fail"]["kind"] == Kind.DENIED and body["fail"]["retryable"] is False
    assert body["because"]["kind"] == Kind.MODULE_HIDDEN  # 说清原来那条为什么没做成
    assert len(body["options"]) == 2 and {o["id"] for o in body["options"]} == {"wait_user", "drop"}
    assert task_count(app) == before  # 没有偷偷建任务
    # 用户选了一个替代做法之后才放行
    substitution.chosen(c, "换成每天提醒也行")
    assert substitution.gaps(c) == []


# ---------- 5. 连接器空搜索：三种空因不再是同一个形状 ----------

async def test_connector_search_empty_carries_reason(app):
    """accounts 关着：空搜索的原因是 module_hidden（不是「没有匹配的连接器」）；打开后换个查不到的词：failed。"""
    out, body = await call(app, "connector_search", {"query": "日历"})
    assert body["connectors"] == [] and body["fail"]["kind"] == Kind.MODULE_HIDDEN
    assert "没有匹配的连接器" not in body["note"]
    assert "没开放" in body["note"] and "不要" in body["note"]  # 明说是功能没开放，不是他少配了什么
    app.modules.set(ACCOUNTS, True)
    _, other = await call(app, "connector_search", {"query": "zzqx-nonexistent-thing"})
    assert other["connectors"] == [] and other["fail"]["kind"] == Kind.FAILED and other["fail"]["retryable"] is True
    assert "没有匹配" in other["note"] and "zzqx" in other["error"]


# ---------- 6. 归一分母：全量工具名 + 所有旧形状都不抛、幂等、成功结果不动 ----------

SAMPLES = [None, "", [], {}, {"error": "boom"}, {"ok": False}, {"status": "not_configured"}, {"status": "unconfirmed"},
           {"status": "disconnected"}, {"status": "conflict"}, {"error": "未知工具 calendar.use，可用的组：mail"},
           {"fail": {"kind": "module_hidden", "subject": "邮件、日历和联系人"}}, {"fail": {"kind": "neither-known"}},
           {"not_run": True, "blocked": True}, {"ok": True, "x": 1}, {"exit_code": 0, "output": "done"}]


def test_normalize_holds_for_every_tool_name_and_old_shape(app):
    kinds = set(Kind)
    for name in app.tools.names():
        for raw in SAMPLES:
            f = toolfail.normalize(name, raw)
            assert f.kind in kinds, (name, raw)
            assert isinstance(f.retryable, bool) and f.user_action in toolfail.ACTIONS, (name, raw)
            assert toolfail.normalize(name, f) == f, (name, raw)  # 幂等
            if f.capability:  # 能力类必须说得出是哪一项（模块名 / 受众 / 工具）
                assert f.subject or f.tool, (name, raw)
    assert toolfail.normalize("file.read", {"ok": True, "content": "hi"}).ok  # 成功结果不动
    assert toolfail.normalize("file.read", {"error": "boom"}).kind is Kind.FAILED
    assert toolfail.normalize("file.read", {"status": "not_configured"}).kind is Kind.NOT_CONFIGURED
    assert toolfail.normalize("file.read", {"not_run": True}, status="error").kind is Kind.DENIED


def test_guidance_is_the_only_user_wording():
    """只有 not_configured 说「去设置里连一下」；module_hidden / audience_denied 一律不往配置上引。"""
    for kind in Kind:
        text = toolfail.guidance(toolfail.make(kind, tool="calendar.use", subject="邮件、日历和联系人", detail="x"))
        if kind is Kind.NOT_CONFIGURED:
            assert "去设置里连一下" in text and "还没连上" in text
        else:
            assert "去设置里连一下" not in text and "你还没配置" not in text, kind
        if kind is Kind.MODULE_HIDDEN:
            assert "打不开" in text and "没开放" in text
    assert toolfail.guidance(toolfail.make(Kind.OK)) == ""
    assert [o["id"] for o in toolfail.options(toolfail.make(Kind.MODULE_HIDDEN, subject="x"))] == ["wait_user", "drop"]
