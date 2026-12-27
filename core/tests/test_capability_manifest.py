# 运行时能力清单（CORE-ARCH-1）：能力分裂假拒答的回归测试。
# 病灶：静态提示词写着「某能力没开放 / 打不开」，而这一轮 phone.use / context.notifications / phone.sms 其实挂着。
# 这里验收三件事：
#   ① feishu.native=false + phone.use=true -> device_ui_fallback，渲染文本里没有「未开放 / 无法查看」这类静态禁用话；
#   ② 两条通道都没有 -> unavailable，并且允许说明原因（说清缺的是账号没连还是手机那边没开）；
#   ③ 生产模式（没有 PAM_TEST_MODE）的结论与改前一致：没连的账号 + 没配对的手机，六个领域全是 unavailable（基线快照比对），
#      且 tools.md 里那条「换工具、换查询、换写法都不会变好，这件事到此为止」的静态禁用文案已经不在提示词里。
# 另加：LAYOUT_AUDIENCE 与 turn/agent.AUDIENCE 不许漂移；PAM_TEST_MODE=1 时 manifest 与沙箱真挂上的工具逐条一致。
# 跑：core/.venv/bin/python -m pytest core/tests/test_capability_manifest.py -q
from __future__ import annotations

import json
from pathlib import Path

import pytest

from pam.runtime import capabilities as cap

BASELINE = Path(__file__).with_name("baselines") / "capability_manifest_prod.json"

# 改前 tools.md 里那几句静态禁用话（这一轮起不许再出现：能力状态一律由 manifest 现算）
_STATIC_BAN = ("换工具、换查询、换写法都不会变好", "这件事到此为止", "这一版还没开放", "设置里也打不开", "未开放", "无法查看")


def _pair_phone(app) -> None:
    """配对过一台安卓手机（离线也算配对：能力表按配置给出手机通道，此时是否在线看运行态快照 / 环境事实）。"""
    app.nodes.register("phone1", "他的安卓手机", "android", [])


def _chat(app):
    return cap.for_app(app, audience="chat")


# ---------- 结构与漂移 ----------
def test_layout_audience_matches_turn_agent():
    """能力表按「这一轮的工具受众」取挂载；这张表必须是 turn/agent.py 的那一张，不能各写一份。"""
    from pam.turn import agent

    assert cap.LAYOUT_AUDIENCE == agent.AUDIENCE


def test_domains_cover_the_spec_list():
    ids = set(cap.domains())
    assert {"mail", "calendar", "feishu", "orders", "health", "notes"} <= ids
    assert all(d.channel in cap.CHANNELS for d in cap.CapabilityManifest.build(cap.Facts()).capabilities)


# ---------- ① 原生没连、但手机通道在 -> device_ui_fallback ----------
def test_feishu_native_off_phone_use_on_renders_device_fallback(app):
    app.modules.set("phone", True)
    app.modules.set("phone_control", True)  # phone.use 归它（modules/sensitive.toml）
    _pair_phone(app)
    assert "phone.use" in app.tools.display_names("chat", 0)  # 前提：这一轮真挂上了
    assert not (app.cfg.data_dir / "lark_auth.json").exists()  # 前提：飞书没登录

    m = _chat(app)
    assert m.get("feishu").connected is False  # 工具挂着，但账号没连：直连这一条用不了
    assert m.channel("feishu") == cap.DEVICE_UI_FALLBACK
    assert "feishu" in m.fallbacks()

    text = m.text()
    feishu_line = next(line for line in text.splitlines() if line.startswith("- 飞书："))
    assert "手机通道" in feishu_line
    for banned in ("未开放", "无法查看", "打不开", "没连上"):
        assert banned not in text, banned
    # 清单里其余领域也走手机通道（原生都没连），笔记这类本来只有手机通道的也照实说手机通道
    assert "- 订单和快递：手机通道" in text


def test_offline_paired_phone_is_not_declared_usable(app):
    """配对了但离线的手机：按配置仍列出手机通道，但绝不说「这一轮能用」；设备事实在运行态快照里是 offline。"""
    app.modules.set("phone", True)
    app.modules.set("phone_control", True)
    _pair_phone(app)
    assert not app.nodes.online("phone1") or app.nodes.describe("phone1").get("online") is not True
    m = _chat(app)
    assert m.channel("feishu") == cap.DEVICE_UI_FALLBACK  # 配置存在（不是权限 / 在线授予）
    text = m.text()
    assert "这一轮能用" not in text and "works this turn" not in text
    assert "手机通道（按配置；此刻在线看运行态快照）" in text and "运行态快照" in text
    facts = cap.facts_from_app(app, audience="chat")
    phone = next(d for d in facts.devices if d["id"] == "phone1")
    assert phone["state"] == "offline"
    snap = cap.supervisor_snapshot(app, session_id="main")
    assert next(d for d in snap["devices"] if d["id"] == "phone1")["state"] == "offline"
    # 在线后运行态快照才变成 online；manifest 文本仍不声称“这一轮能用”，避免破前缀缓存
    original = app.nodes.list
    try:
        app.nodes.list = lambda: [{**n, "online": True} for n in original()]
        assert next(d for d in cap.facts_from_app(app, audience="chat").devices if d["id"] == "phone1")["state"] == "online"
    finally:
        app.nodes.list = original


def test_manifest_renders_into_shipped_prompt(app, monkeypatch):
    """注入点：shared/tools.md 的 {{capability_manifest}} 被换成真清单，主聊天和子 agent 都拼到。"""
    monkeypatch.delenv(cap.TEST_MODE_ENV, raising=False)
    system = app.agent.prompt.build_system("main", "", None)
    assert "{{capability_manifest}}" not in system
    assert "这一轮每个领域走哪条通道" in system
    sub = app.agent.prompt.build_system("main", "", None, layout="subagent")
    assert "这一轮每个领域走哪条通道" in sub
    for banned in _STATIC_BAN:
        assert banned not in system, banned


# ---------- ② 两条通道都没有 -> unavailable，并说明原因 ----------
def test_unavailable_when_native_and_device_both_off(app):
    app.modules.set("phone", False)  # phone_* 都依赖它：phone.use / phone.sms / phone.health 一起停
    mounted = set(app.tools.display_names("chat", 0))
    assert not {"phone.use", "phone.sms", "phone.health"} & mounted
    assert app.modules.sensitive_closed("tool", "context.notifications")  # 通知口也被高敏模块关着

    m = _chat(app)
    assert m.channel("feishu") == cap.UNAVAILABLE
    assert m.channel("orders") == cap.UNAVAILABLE
    assert set(m.blocked()) == set(cap.domains())

    text = m.text()
    feishu_line = next(line for line in text.splitlines() if line.startswith("- 飞书："))
    assert "这一轮没有通道" in feishu_line
    assert "账号没连" in feishu_line and "手机那边也没开" in feishu_line  # 允许说明原因：缺什么说什么
    orders_line = next(line for line in text.splitlines() if line.startswith("- 订单和快递："))
    assert "手机那边也没开" in orders_line  # 本来就没有原生接口的领域，只说手机通道没开
    assert "账号没连" not in orders_line


# ---------- ③ 生产模式：与改前一致（快照 + 关键字符串）----------
def test_production_manifest_matches_baseline(app, monkeypatch):
    """没连任何账号、没配对手机的生产实例：六个领域都不可用——和改前静态文案给出的结论一致。
    基线存的是「通道 -> 领域」的结论，不是文案；文案以后改，结论漂了这里就红。"""
    monkeypatch.delenv(cap.TEST_MODE_ENV, raising=False)
    monkeypatch.delenv(cap.PROFILE_ENV, raising=False)
    facts = cap.facts_from_app(app, audience="chat")
    assert facts.test_mode is False
    m = cap.CapabilityManifest.build(facts)

    got = {c.domain: c.channel for c in m.capabilities}
    want = json.loads(BASELINE.read_text(encoding="utf-8"))
    assert got == want, got
    assert m.verify(facts) == []  # 清单说的每一态，运行时都对得上
    assert m.clamped == ()  # 没有 profile，也就没有降级


def test_production_refuses_to_invent_channels(app, monkeypatch):
    """生产模式不许凭空给通道：没有 profile 时 channel 只由挂载与配置决定。"""
    monkeypatch.delenv(cap.TEST_MODE_ENV, raising=False)
    # 就算环境里塞了一份「全 native」的 profile，生产也不认（profile 只在测试模式随挂载注入）
    monkeypatch.setenv(cap.PROFILE_ENV, json.dumps({d: cap.NATIVE_API for d in cap.domains()}))
    m = _chat(app)
    assert set(m.blocked()) == set(cap.domains())
    text = m.text()
    for banned in _STATIC_BAN:
        assert banned not in text, banned


# ---------- ④ 评测沙箱：profile 按实际挂载注入，manifest 与工具表 100% 一致 ----------
def test_test_mode_profile_follows_mounted_tools(app, monkeypatch):
    monkeypatch.setenv(cap.TEST_MODE_ENV, "1")
    app.modules.set("phone", True)
    app.modules.set("phone_control", True)
    _pair_phone(app)

    facts = cap.facts_from_app(app, audience="chat")
    assert facts.test_mode is True
    m = cap.CapabilityManifest.build(facts)
    assert m.clamped == ()  # profile 由挂载推出，和运行时一致，不会被夹紧
    assert m.verify(facts) == []
    # 逐条对账：说手机通道的领域，至少有一个设备入口真挂着；说不可用的领域，一个入口都不许挂着
    mounted = set(app.tools.display_names("chat", 0))
    for c in m.capabilities:
        if c.channel == cap.DEVICE_UI_FALLBACK:
            assert [n for n in c.device_via if n in mounted], c.domain
        if c.channel == cap.UNAVAILABLE:
            assert not [n for n in c.device_via if n in mounted], c.domain
    assert m.channel("feishu") == cap.DEVICE_UI_FALLBACK


def test_explicit_profile_cannot_override_runtime(app, monkeypatch):
    """显式注入的 profile 只能往下压：要 native 但飞书没登录 -> 降级成手机通道（或不可用），并记进 clamped。"""
    monkeypatch.setenv(cap.TEST_MODE_ENV, "1")
    app.modules.set("phone", True)
    app.modules.set("phone_control", True)
    _pair_phone(app)
    monkeypatch.setenv(cap.PROFILE_ENV, json.dumps({"feishu": cap.NATIVE_API, "notes": cap.NATIVE_API}))

    m = _chat(app)
    assert m.channel("feishu") == cap.DEVICE_UI_FALLBACK
    assert m.channel("notes") == cap.DEVICE_UI_FALLBACK  # 笔记本来没有原生接口：要 native 也压不下来
    assert set(m.clamped) == {"feishu", "notes"}


def test_native_channel_when_account_really_connected(app, monkeypatch):
    """真的连上一个账号：那一项才升到 native_api（连接器配置齐 + 工具挂着）。"""
    monkeypatch.delenv(cap.TEST_MODE_ENV, raising=False)
    cfg_path = app.connectors.config_path
    pw = app.cfg.data_dir / "imap.secret"
    pw.write_text("hunter2")
    cfg_path.write_text(f'[imap_mail]\nhost = "imap.example.com"\nusername = "me@example.com"\npassword_file = "{pw}"\n')
    assert app.connectors.configured("imap_mail", ["host", "username", "password_file"])

    app.modules.set("accounts", True)  # 邮件 / 日历 / 联系人这一组默认关着（F38），要测直连得先挂上
    assert "mail.use" in app.tools.display_names("chat", 0)
    app.tools.load_groups(app, "main", ["mail"])  # 懒加载组：这一轮加载后实际 schema 才含 mail.use
    m = _chat(app)
    assert m.channel("mail") == cap.NATIVE_API
    text = m.text()
    line = next(x for x in text.splitlines() if x.startswith("- 邮件："))
    assert "直连" in line


def test_manifest_uses_actual_lazy_schemas_not_display_names(app):
    """mounted 与模型请求同一条 openai_schemas(lazy=True) 路径：懒加载组没加载就不算挂上，加载后才算。"""
    app.modules.set("accounts", True)
    cfg_path = app.connectors.config_path
    pw = app.cfg.data_dir / "imap.secret"
    pw.write_text("hunter2")
    cfg_path.write_text(f'[imap_mail]\nhost = "imap.example.com"\nusername = "me@example.com"\npassword_file = "{pw}"\n')
    assert "mail.use" in app.tools.display_names("chat", 0)
    before = cap.facts_from_app(app, audience="chat")
    assert "mail.use" not in before.mounted  # display_names 有，但这一轮懒加载 schema 里没有
    assert cap.CapabilityManifest.build(before).channel("mail") == cap.UNAVAILABLE
    app.tools.load_groups(app, "main", ["mail"])
    after = cap.facts_from_app(app, audience="chat")
    assert "mail.use" in after.mounted
    assert cap.CapabilityManifest.build(after).channel("mail") == cap.NATIVE_API


def test_verify_catches_a_lying_manifest():
    """verify 真的会抓谎：手搓一份「说手机通道、但设备入口一个没挂」的清单，必须报出来。"""
    lying = cap.CapabilityManifest((cap.Capability("feishu", "飞书", cap.DEVICE_UI_FALLBACK, (), ("phone.use",), True, False),))
    problems = lying.verify(cap.Facts(frozenset({"feishu.search"})))
    assert problems and "device_ui_fallback" in problems[0]
