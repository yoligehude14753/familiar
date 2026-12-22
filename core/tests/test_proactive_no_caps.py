# 去掉条数 / 调用上限（用户 11-11：「走本地的模型或者算力共享的模型，使用的时候都应该是无限的」）之后的克制：
# 测试注入的事件（adb 用 com.android.shell 发的通知）从来源认得出来，不算他的——不进「被忽略的这类少做」、不挡他真实的同一件事、
# 点了「不要」不记成他的边界；旧管线一批要说几件就合成一条；安静时段只推迟，做完的不丢。假模型。
# 用户 11-12：两条之间的最小间隔、同一件事几天内不重复都删了；「什么算值得说」三档只差给判断那一步的一段说明，代码不按档位切。
from __future__ import annotations

import json
import re
import time

import pytest

from test_proactive_dedup import phone  # noqa: F401
from test_proactive_event_chain import phone as _phone  # noqa: F401
from test_proactive_exits import daytime, main_msgs, post, proactive_policy, row  # noqa: F401

from pam.initiative import proactive_dont
from pam.initiative import proactive_settings as ps
from pam.initiative.proactive_events import event_fields, is_test_event


def test_test_event_is_recognised_by_source():
    shell = {"package": "com.android.shell", "app": "", "conversation": "LL", "body": "周末去杭州"}
    assert is_test_event(shell) and is_test_event({"app": "Shell", "conversation": "LL"})
    assert not is_test_event({"package": "com.tencent.mm", "app": "微信", "conversation": "LL"})
    assert not is_test_event({"package": "com.tencent.mm", "app": "Shell"})  # 有包名就只看包名


def test_test_event_payload_carries_flag():
    ev = {"package": "com.android.shell", "app": "", "conversation": "LL", "actor": "LL", "body": "周末去杭州", "cls": "message", "source": "android.notifications", "obs_id": "o1"}
    assert event_fields(ev)["payload"].get("test") is True
    assert "test" not in event_fields({**ev, "package": "com.tencent.mm", "app": "微信"})["payload"]


def test_test_items_do_not_count_toward_restraint(app):
    # 同一主题：测试注入的那条不挡他真实的
    t = post(app, topic="周末去杭州", kind="event:message", payload={"test": True})
    real = post(app, topic="周末去杭州", kind="event:message")
    assert real["item_id"] != t["item_id"]
    # 真实的那条还开着：同主题的下一条改这一张
    ask = dict(exit="one_step", button=("好", "confirm"))
    real = post(app, topic="周末去苏州", kind="event:message", **ask)
    assert post(app, topic="周末去苏州", kind="event:message", **ask)["item_id"] == real["item_id"]


async def test_declining_a_test_item_is_not_his_boundary(app):
    it = post(app, exit="one_step", topic="买桶装水", kind="event:message", seen="LL：水快喝完了", did="要我下单一桶吗？",
               button=("好，帮我下单", "confirm"), dismiss="这周不买", payload={"test": True, "body": "水快喝完了", "trigger_id": "trg_test"})
    await app.proactive_exits.act(it["item_id"], "mute")  # 测试注入的条目点了「这类事以后不用管」：卡收起，不记进他的清单
    assert row(app, it["item_id"])["status"] == "declined"
    assert proactive_dont.active(app.db) == []


def test_card_of_only_test_items_is_marked_test(app):
    it = post(app, topic="测试卡", kind="event:message", payload={"test": True})
    mid = row(app, it["item_id"])["message_id"]
    assert mid and json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (mid,))["meta"]).get("test") is True


def test_no_gap_between_messages_and_only_the_soft_budget_caps(app):
    """两条之间没有最小间隔（用户 11-12 删了、Q12 也不回到 120 分钟）：预算之内每件各发一条，紧跟着问他的那条也照发；
    唯一的量上限是滚动 24 小时的软预算（restraint.py，「多」档 12 条；超出的存着不丢见 test_proactive_budget）。
    旧覆盖文件里还留着 min_interval_minutes 不报错、不起作用。"""
    proactive_policy(app, "min_interval_minutes = 120\n")
    ps.update(app, {"budget": "many"})
    first = post(app, topic="第一件")
    mid = row(app, first["item_id"])["message_id"]
    assert mid
    done = [post(app, topic=f"第{i}件") for i in range(2, 9)]
    mids = [row(app, x["item_id"])["message_id"] for x in done]
    assert all(mids) and len({mid, *mids}) == 8  # 预算之内做完的七件各发一条，不并进第一张
    ask = post(app, exit="one_step", topic="要不要下单", button=("好", "confirm"), dismiss="不用")
    h = row(app, ask["item_id"])
    assert not h["held_reason"] and h["message_id"] and h["message_id"] not in (mid, *mids)
    assert app.proactive_exits._gate(False) is None


async def test_speak_up_only_changes_what_the_judge_is_told(app, fake_llm):
    """「什么算值得说」三档只差给判断那一步的一段说明（steps/proactive_bar）：选哪档，提示里就是哪一段；
    该不该说是模型按这段说明交的 exit，代码不再按它交的等级切一刀（只有 none 不说）。"""
    from test_proactive_triggers import claim, upload, worth_responder

    from pam.initiative import proactive_settings as ps

    claim(app, "clm_trip", "他在准备十月去西藏自驾")
    tr = app.proactive
    seen: dict = {}
    notes = {b: ps.speak_up_note(b) for b in ps.SPEAK_UP}
    assert all(notes.values()) and len(set(notes.values())) == 3
    assert all(ps.speak_up_note(b, en=True) and ps.speak_up_note(b, en=True) != notes[b] for b in ps.SPEAK_UP)
    cases = [("urgent", "useful", "enqueued"), ("urgent", "interesting", "enqueued"), ("worth", "interesting", "enqueued"), ("worth", "useful", "enqueued"),
             ("interesting", "interesting", "enqueued"), ("interesting", "none", "quiet"), ("urgent", "urgent", "enqueued")]
    for i, (bar, weight, want) in enumerate(cases):
        ps.update(app, {"speak_up": bar})
        upload(app, f"file_b{i}", f"西藏自驾路书第{i}版.pdf")
        fake_llm.responder = worth_responder(lambda task, ids, out, w=weight, n=i: {**out, "weight": w, "topic": f"路书{n}"}, seen=seen)
        r = (await tr.tick())["results"][0]
        assert r["outcome"] == want and r["weight"] == weight, (bar, weight, r)  # 模型给了出口就照出，不因为等级低于他选的档被代码压掉
        task = seen["judge"][-1]
        assert notes[bar] in task and f"「{ps.SPEAK_UP_LABELS[bar][0]}」" in task
        assert not any(n in task for b, n in notes.items() if b != bar)  # 只给他选的那一段
    # 模型按说明判成不说：照它的不说，原因是它写的那句
    ps.update(app, {"speak_up": "urgent"})
    upload(app, "file_bq", "西藏自驾路书终版.pdf")
    fake_llm.responder = worth_responder(lambda task, ids, out: {**out, "worth": False, "weight": "useful", "reason": "他只想听要紧的，这件只是有用", "topic": "路书终版"})
    r = (await tr.tick())["results"][0]
    assert r["outcome"] == "quiet" and "他只想听要紧的" in r["reason"]
    assert ps.settings(app)["speak_up"] == "urgent"
    with pytest.raises(ValueError):
        ps.update(app, {"speak_up": "loud"})


def test_no_tier_cut_left_in_code():
    """按档位切的那张表和函数都删了；三档的说明各一行，写在提示词文件里。"""
    from pam.base import design
    from pam.initiative import proactive_settings as ps
    from pam.initiative import proactive_triggers as pt

    assert not hasattr(pt, "over_bar") and not hasattr(pt, "BAR_MIN")
    for name in ("steps/proactive_bar.md", "steps/proactive_bar_en.md"):
        lines = [ln for ln in design.text(name).splitlines() if ln.strip()]
        assert [re.split("[：:]", ln, maxsplit=1)[0].strip() for ln in lines] == list(ps.SPEAK_UP)


# ---------- S-12：测试注入事件不算真事件 ----------
def _shell(text: str) -> dict:
    from test_proactive_dedup import say

    return say(text, package="com.android.shell", app_name="Shell")


async def test_test_injected_event_does_not_trigger_or_use_budget(phone, fake_llm):
    """adb 注入的测试通知（com.android.shell）：默认不记触发、不判、不出卡，预算计数不动；真实通知不受影响。"""
    from test_proactive_dedup import ASK, cards, main_count, model, run, say, water

    from pam.initiative import restraint

    seen = model(fake_llm, lambda sig, p: water())
    n = main_count(phone)
    out = await run(phone, _shell(ASK))
    assert out == [] and seen.get("judge") is None and cards(phone) == [] and main_count(phone) == n
    assert phone.db.one("SELECT COUNT(*) AS n FROM proactive_triggers WHERE kind='event'")["n"] == 0
    assert restraint.used(phone) == 0
    [r] = await run(phone, say(ASK))  # 真通知照常
    assert r["outcome"] == "enqueued" and len(cards(phone)) == 1


async def test_test_injected_event_can_be_enabled_for_bench_testing(phone, fake_llm):
    """联调时 proactive.toml [triggers] accept_test_events = true：照旧判、出卡，但卡带 test 标记，不进预算计数。"""
    import os

    from test_proactive_dedup import ASK, BASE, cards, model, run, water

    from pam.initiative import restraint

    f = phone.cfg.data_dir / "design" / "policies" / "proactive.toml"
    f.write_text(BASE.replace("[triggers]\n", "[triggers]\naccept_test_events = true\n"))
    os.utime(f, (f.stat().st_atime, f.stat().st_mtime + 7))
    model(fake_llm, lambda sig, p: water())
    [r] = await run(phone, _shell(ASK))
    assert r["outcome"] == "enqueued"
    [c] = cards(phone)
    assert '"test": true' in phone.db.one("SELECT payload FROM proactive_exits WHERE item_id=?", (c["item_id"],))["payload"]
    assert restraint.used(phone) == 0
