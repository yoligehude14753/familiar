# 第一分钟（docs/design/portrait.md §B）：naming.get 带三个问题；naming.set 的 answers 按用户亲口说的记、当场改 USER.md（「什么事值得我主动告诉你」改主动消息的门槛 speak_up，不是条数）；
# device 里的时区 / 语言 / 设备 / 已装 App 直接记；跳过的题由每日两问补问。
from __future__ import annotations

import pytest

from pam.base import design
from pam.chat import intro
from pam.initiative import proactive_settings as ps
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError


@pytest.fixture(autouse=True)
def _restore_design_state():
    saved = dict(design._state)
    yield
    design._state.update(saved)


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def claims(app, origin: str) -> list[dict]:
    return app.db.all("SELECT text, quote, status, confidence, hypothesis, explicit, target FROM memory_claims WHERE origin=? ORDER BY created_at, rowid", (origin,))


async def test_questions_are_one_tap(app):
    g = await rpc(app).call("naming.get", {})
    qs = g["questions"]
    assert [q["id"] for q in qs] == ["focus", "proactive", "style"] and len(qs) <= 3
    assert all(3 <= len(q["options"]) <= 5 and q["answer"] == "" for q in qs)
    en = await rpc(app).call("naming.get", {"lang": "en"})
    assert en["questions"][0]["title"] == "What should I help you with most?" and en["questions"][2]["options"][0]["id"] == "brief"


async def test_answers_change_how_familiar_works(app):
    r = rpc(app)
    s = await r.call("naming.set", {"user_name": "阿宝", "answers": {"focus": "work", "proactive": "urgent", "style": "brief"}})
    assert s["asked"] and {q["id"]: q["answer"] for q in s["questions"]} == {"focus": "work", "proactive": "urgent", "style": "brief"}
    user = app.ws.read("USER.md")
    assert "称呼：阿宝" in user and "最想要帮忙的事：工作和项目" in user and "回复风格：简短直接，先说结论" in user and "主动找我" not in user
    assert ps.settings(app)["speak_up"] == "urgent" and "daily_cap" not in ps.settings(app)  # 门槛，不是条数（用户 11-11）
    got = claims(app, "user_said")
    assert [c["quote"] for c in got] == ["工作和项目", "只说要紧的", "简短直接，先说结论"]
    assert all(c["status"] == "kept" and c["confidence"] == 1 and c["hypothesis"] == 0 and c["explicit"] == 1 and c["target"] == "user" for c in got)
    # 改答案：旧的那条被取代，USER.md 那一行原地换；没带的题不动
    await r.call("naming.set", {"answers": {"style": "detail", "proactive": "more"}})
    user = app.ws.read("USER.md")
    assert "回复风格：讲清楚来龙去脉" in user and user.count("回复风格") == 1 and "最想要帮忙的事：工作和项目" in user
    assert ps.settings(app)["speak_up"] == "interesting"
    got = claims(app, "user_said")
    assert [(c["quote"], c["status"]) for c in got] == [("工作和项目", "kept"), ("只说要紧的", "superseded"), ("简短直接，先说结论", "superseded"),
                                                        ("讲清楚来龙去脉", "kept"), ("有意思的也说", "kept")]
    # 同一个答案再发一遍不重复记
    await r.call("naming.set", {"answers": {"style": "detail"}})
    assert len(claims(app, "user_said")) == 5
    # 空串 = 这题跳过：行删掉、那条被取代；「先随便聊聊」记下答过但不往画像里写
    s = await r.call("naming.set", {"answers": {"style": "", "focus": "chat"}})
    user = app.ws.read("USER.md")
    assert "回复风格" not in user and "最想要帮忙的事" not in user
    assert {q["id"]: q["answer"] for q in s["questions"]} == {"focus": "chat", "proactive": "more", "style": ""}
    assert [c["quote"] for c in claims(app, "user_said") if c["status"] == "kept"] == ["有意思的也说"]
    await r.call("naming.set", {"answers": {"proactive": ""}})  # 跳过 = 回到默认门槛
    assert ps.settings(app)["speak_up"] == "worth"


async def test_bad_answers_write_nothing(app):
    r = rpc(app)
    before = app.ws.read("USER.md")
    for bad in ({"focus": "nope"}, {"mood": "good"}, ["focus"]):
        with pytest.raises(RpcError) as e:
            await r.call("naming.set", {"user_name": "阿宝", "answers": bad})
        assert e.value.code == "bad_request"
    with pytest.raises(RpcError):
        await r.call("naming.set", {"user_name": "x" * 30, "answers": {"focus": "work"}})
    assert app.ws.read("USER.md") == before and not claims(app, "user_said") and (await r.call("naming.get", {}))["asked"] is False


async def test_device_facts_are_recorded_without_asking(app):
    r = rpc(app)
    dev = {"timezone": "Asia/Shanghai", "locale": "zh-CN", "platform": "android", "model": "Xiaomi 14", "apps": ["微信", "飞书", "高德地图", "微信", ""]}
    await r.call("naming.set", {"device": dev})
    user = app.ws.read("USER.md")
    assert "时区：Asia/Shanghai" in user and "语言：zh-CN" in user and "设备：Xiaomi 14（Android）" in user
    got = claims(app, intro.DEVICE_ORIGIN)
    assert [c["text"] for c in got] == ["时区是 UTC+8（Shanghai）", "设备语言是 zh-CN", "在用 Xiaomi 14（Android）"]  # 记忆页不显示 Asia/… 这种标识
    from pam.mem.memory_files import display_text

    assert display_text(got[0]["text"]) == "时区是 UTC+8（Shanghai）"
    assert all(c["status"] == "kept" and c["hypothesis"] == 0 and c["explicit"] == 0 for c in got)
    obs = app.db.all("SELECT kind, text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE source=?", (intro.APPS_SOURCE,))
    assert len(obs) == 1 and obs[0]["kind"] == "apps" and "共 3 个" in obs[0]["text"] and "高德地图" in obs[0]["text"]
    assert app.ingest.get_source(intro.APPS_SOURCE)["origin"] == "device:android.apps"
    # 同一台设备再报一遍不重复；第二台设备加进同一行；已有的时区不覆盖，看不懂的时区忽略
    await r.call("naming.set", {"device": dev})
    await r.call("naming.set", {"device": {"timezone": "America/New_York", "locale": "zh-CN", "platform": "macos", "model": ""}})
    await r.call("naming.set", {"device": {"timezone": "火星时间", "platform": "<b>", "apps": "x"}})
    user = app.ws.read("USER.md")
    assert "时区：Asia/Shanghai" in user and "设备：Xiaomi 14（Android）、Mac" in user and user.count("设备：") == 1
    assert len(claims(app, intro.DEVICE_ORIGIN)) == 5 and len(app.db.all("SELECT 1 FROM observations WHERE source=?", (intro.APPS_SOURCE,))) == 1


async def test_skipped_questions_come_back_in_daily_two(app):
    r = rpc(app)
    assert intro.followups(app) == [] and "进门那一屏他跳过没答的：\n（没有）" in app.coldstart.facts()  # 那一屏还没过：没有可补问的
    await r.call("naming.set", {"answers": {"proactive": "some"}})  # 只答了一题，另外两题跳过
    f = app.coldstart.facts()  # P-17：跳过的项当事实交给每日两问，问不问由模型定
    assert [i for i, _ in intro.followups(app)] == [-1, -2] and "- 最想让我帮你哪类事？" in f and "简短点还是讲细一点" in f
    await r.call("naming.set", {"answers": {"focus": "code", "style": "casual"}})  # 答过的不再列
    assert "进门那一屏他跳过没答的：\n（没有）" in app.coldstart.facts()


async def test_entry_picks_are_saved_and_checked(app):
    """进门一屏（T-320）：12 句 + 10 件事多选，存 intro.picks；每项记成一条他自己说的记忆（test_intro_know.py），不绕过整理直接写 USER.md。"""
    r = rpc(app)
    g = await r.call("naming.get", {})
    e = g["entry"]
    assert len(e["traits"]) == 12 and len(e["tasks"]) == 10 and e["picks"] == {"traits": [], "tasks": [], "self": ""}
    assert e["traits"][0]["label"] == "我每天要写很多东西" and e["tasks"][-1]["label"] == "陪我学一样东西"
    user_before = app.ws.read("USER.md")
    out = await r.call("naming.set", {"user_name": "", "picks": {"traits": ["coder", "writer"], "tasks": ["remind"], "self": " 做播客<b> "}})
    assert out["entry"]["picks"] == {"traits": ["writer", "coder"], "tasks": ["remind"], "self": "做播客b"}  # 按原顺序，去掉尖括号
    assert app.ws.read("USER.md") == user_before
    assert [c["text"] for c in claims(app, "user_said")] == ["他说：我每天要写很多东西", "他说：我写代码", "他想交办：到点提醒我", "他说：做播客b"]
    with pytest.raises(RpcError):
        await r.call("naming.set", {"picks": {"traits": ["nope"]}})
    with pytest.raises(RpcError):
        await r.call("naming.set", {"picks": {"self": "长" * 81}})
    assert intro.picks(app)["traits"] == ["writer", "coder"]  # 不对的整份不写
    en = await r.call("naming.get", {"lang": "en"})
    assert en["entry"]["tasks"][0]["label"] == "Research and write it up"
