# 「下周末」被算错的根因修复（V2 彩排 11-16）：确定性 date 工具、主动链路各阶段白名单、统一的「现在」、重放带消息时间。
# 全部确定性：不调模型，时钟用固定的 datetime。跑：uv run pytest tests/test_date_tool.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from conftest import finish, step_of  # noqa: F401
from test_fix0396_replay_event import HZ, OLD, hangzhou, rpc  # noqa: F401
from test_proactive_event_chain import chain, notif, phone, publish  # noqa: F401
from test_proactive_pipeline import _companion_defaults, _restore_design_state  # noqa: F401
from test_proactive_triggers import obs

from pam.tools import date as date_tool
from pam.initiative import proactive_settings as ps
from pam.initiative.proactive_events import event_fields
from pam.initiative.proactive_work import ACT_ALLOW, BASE_ALLOW, CHECK_ALLOW, RESEARCH_ALLOW
from pam.tools.subagent.subagents import allow_of, agent_types
from pam.base.tool_api import ToolContext
from pam.tools import allowed

SH = ZoneInfo("Asia/Shanghai")
MON = datetime(2026, 11, 16, 20, 53, tzinfo=SH)  # V2 彩排那天：周一晚上
SAT = datetime(2026, 11, 21, 9, 0, tzinfo=SH)
SUN = datetime(2026, 11, 22, 9, 0, tzinfo=SH)


def one(text: str, now: datetime = MON, lang: str = "zh") -> dict:
    r = date_tool.resolve_text(text, now, lang)["results"]
    assert len(r) == 1, r
    return r[0]


def span(r: dict) -> tuple[str, str]:
    return r["range"]["from"]["date"], r["range"]["to"]["date"]


# ---------- 换算：V2 那句 ----------
def test_next_weekend_from_monday_is_the_28th_and_29th():
    r = one("下周末")
    assert span(r) == ("2026-11-28", "2026-11-29") and (r["date"], r["weekday"]) == ("2026-11-28", "周六") and r["range"]["to"]["weekday"] == "周日"
    assert one("next weekend", lang="en")["range"]["from"]["weekday"] == "Sat"
    assert span(one("下个周末")) == span(one("下周末"))


def test_this_weekend_and_bare_weekend():
    assert span(one("这周末")) == span(one("本周末")) == span(one("this weekend")) == ("2026-11-21", "2026-11-22")
    assert span(one("周末")) == ("2026-11-21", "2026-11-22") and "本周" in one("周末")["note"]
    assert span(one("这周末", SAT)) == span(one("周末", SAT)) == ("2026-11-21", "2026-11-22")  # 周六说「这周末」是眼前这个
    assert span(one("这周末", SUN)) == ("2026-11-21", "2026-11-22")  # 周日：周六已过但还是同一个周末
    assert span(one("下周末", SUN)) == ("2026-11-28", "2026-11-29")
    assert span(one("上周末")) == ("2026-11-14", "2026-11-15")


def test_day_words_zh_and_en():
    got = {t: one(t)["date"] for t in ("今天", "明天", "后天", "大后天", "昨天", "前天", "大前天", "今晚", "明早")}
    assert got == {"今天": "2026-11-16", "明天": "2026-11-17", "后天": "2026-11-18", "大后天": "2026-11-19", "昨天": "2026-11-15",
                   "前天": "2026-11-14", "大前天": "2026-11-13", "今晚": "2026-11-16", "明早": "2026-11-17"}
    assert [one(t, lang="en")["date"] for t in ("today", "tomorrow", "yesterday", "day after tomorrow")] == ["2026-11-16", "2026-11-17", "2026-11-15", "2026-11-18"]
    assert one("明天")["weekday"] == "周二" and one("明天", lang="en")["weekday"] == "Tue"  # 星期名跟实例语言
    assert one("明天")["days_from_now"] == 1 and one("昨天")["days_from_now"] == -1


def test_weekdays_this_next_last_and_bare():
    assert one("本周五")["date"] == one("这周五")["date"] == one("这个周五")["date"] == "2026-11-20"
    assert one("下周五")["date"] == one("下个星期五")["date"] == one("下礼拜五")["date"] == one("next Friday")["date"] == "2026-11-27"
    assert one("下下周三")["date"] == "2026-12-02" and one("上周二")["date"] == "2026-11-10"
    assert one("下周日")["date"] == "2026-11-29" and one("周日")["date"] == "2026-11-22"  # 一周从周一算起
    bare = one("周五")
    assert bare["date"] == "2026-11-20" and "note" in bare  # 单说周几：往后最近的，并提示
    assert one("周一")["date"] == "2026-11-16"  # 今天就是周一：今天算
    assert one("本周一")["date"] == "2026-11-16" and "已经过去" in one("本周五", SAT)["note"]  # 周六说本周五：已过，写明
    assert one("friday", lang="en")["date"] == "2026-11-20"


def test_whole_week_and_month_ranges_and_month_days():
    assert span(one("下周")) == ("2026-11-23", "2026-11-29") and span(one("这周")) == ("2026-11-16", "2026-11-22")
    assert span(one("下个月")) == ("2026-12-01", "2026-12-31") and span(one("next month", lang="en")) == ("2026-12-01", "2026-12-31")
    assert one("下个月5号")["date"] == one("下月5日")["date"] == one("下个月五号")["date"] == "2026-12-05" and one("下个月5号")["weekday"] == "周六"
    assert one("本月20日")["date"] == one("这个月20号")["date"] == "2026-11-20"
    assert one("下月初")["date"] == "2026-12-01" and one("月底")["date"] == "2026-11-30" and one("下个月底")["date"] == "2026-12-31"
    assert one("5号")["date"] == "2026-11-05" and "已过" in one("5号")["note"]
    assert "没有" in one("本月31号")["error"] and "没有" in one("11月31日")["error"]
    assert one("下个月30号", datetime(2027, 1, 20, tzinfo=SH))["error"]  # 2 月没有 30 号：报错，不悄悄改成别的日子


def test_offsets():
    assert [one(t)["date"] for t in ("3天后", "三天以后", "两周后", "2个星期后", "三个月后", "一年后", "5天前", "两天前")] == [
        "2026-11-19", "2026-11-19", "2026-11-30", "2026-11-30", "2027-02-16", "2027-11-16", "2026-11-11", "2026-11-14"]
    assert [one(t, lang="en")["date"] for t in ("in 3 days", "in two weeks", "3 days from now", "2 weeks ago", "in a month", "1 day ago")] == [
        "2026-11-19", "2026-11-30", "2026-11-19", "2026-11-02", "2026-12-16", "2026-11-15"]
    h = one("5小时后")
    assert (h["date"], h["time"]) == ("2026-11-17", "01:53")  # 小时、分钟会跨天，时间一起给
    assert one("一个月后", datetime(2026, 1, 31, 8, tzinfo=SH))["date"] == "2026-02-28"  # 月底往后一个月：落在月底


def test_absolute_dates_get_weekday():
    assert (one("2026-11-21")["date"], one("2026-11-21")["weekday"]) == ("2026-11-21", "周六")
    assert one("2026年11月21日")["date"] == one("11月21日")["date"] == one("11/21")["date"] == one("11-21")["date"] == one("Nov 21")["date"] == "2026-11-21"
    assert one("21 November 2026", lang="en")["weekday"] == "Sat" and one("November 21st, 2026")["date"] == "2026-11-21"
    assert "没写年份" in one("11月21日")["note"] and "note" not in one("2026-11-21")
    assert one("2027-02-29")["error"] and one("2026-11-21")["days_from_now"] == 5


def test_times_and_multiple_phrases_and_nothing():
    assert one("明天下午3点")["time"] == "15:00" and one("周五晚上8点半")["time"] == "20:30" and one("明晚8点")["time"] == "20:00"
    assert one("下周三 15:30")["time"] == "15:30" and one("tomorrow 8pm", lang="en")["time"] == "20:00" and one("明早9点")["time"] == "09:00"
    assert "time" not in one("明天")
    rs = date_tool.resolve_text("下周末去杭州，周五回，2026-12-01 再说", MON)["results"]
    assert [(r["text"], r["date"]) for r in rs] == [("下周末", "2026-11-28"), ("周五", "2026-11-20"), ("2026-12-01", "2026-12-01")]
    assert date_tool.resolve_text("每周五开会，聊聊天气", MON)["results"] == []  # 重复说法、没有日期的话：不猜
    assert date_tool.resolve_text("", MON)["results"] == []


def test_base_decides_what_next_weekend_means():
    msg = datetime(2026, 11, 9, 17, 17, tzinfo=SH)  # 消息是上周一说的：下周末是 11-21/22，不是按现在算的 11-28/29
    assert span(one("下周末", msg)) == ("2026-11-21", "2026-11-22") != span(one("下周末", MON))
    assert one("明天", msg)["date"] == "2026-11-10"


def test_parse_base_accepts_what_the_prompt_prints():
    for raw in ("2026-11-16", "2026-11-16 17:17", "2026-11-16 17:17 周一", "2026-11-16T17:17+08:00", "2026-11-16T09:17:00Z", "2026年11月16日", 1794820620):
        b = date_tool.parse_base(raw, SH)
        assert b is not None and b.date().isoformat() == "2026-11-16", raw
    assert date_tool.parse_base("2026-11-16T09:17Z", SH).hour == 17 and date_tool.parse_base("乱写", SH) is None


# ---------- 注册与白名单 ----------
async def test_tool_registered_resident_for_every_audience(app):
    t = app.tools.get("date", {"action": "resolve"})
    assert t is not None and app.tools._tools["date"].resident and set(app.tools._tools["date"].actions) == {"now", "resolve"}
    for aud in ("chat", "side", "subagent", "worker", "delivery"):
        assert aud in app.tools._tools["date"].audiences
    now = await app.tools.get("date", {"action": "now"}).handler(app, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {})
    assert now["date"] and now["weekday"] and now["time"] and now["tz"]
    r = await app.tools.get("date", {"action": "resolve"}).handler(app, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"text": "下周末", "base": "2026-11-16 17:17 周一"})
    assert r["results"][0]["range"]["from"]["date"] == "2026-11-28" and r["base"]["date"] == "2026-11-16"
    bad = await app.tools.get("date", {"action": "resolve"}).handler(app, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"text": "下周末", "base": "乱写"})
    assert "error" in bad
    none = await app.tools.get("date", {"action": "resolve"}).handler(app, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"text": "随便聊聊"})
    assert none["results"] == [] and none["error"]
    assert "error" in await app.tools.get("date", {"action": "resolve"}).handler(app, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {})


def test_every_proactive_stage_can_use_the_base_tools():
    for name, allow in (("RESEARCH", RESEARCH_ALLOW), ("CHECK", CHECK_ALLOW), ("ACT", ACT_ALLOW)):
        a = frozenset(allow)
        for tool in ("date.now", "date.resolve", "web_search", "web_fetch.open", "memory.search", "memory.get"):
            assert allowed(a, tool), (name, tool)
    assert set(BASE_ALLOW) <= set(RESEARCH_ALLOW) <= set(CHECK_ALLOW) and "phone.use" in CHECK_ALLOW
    assert not {"exec.run", "file.write"} & set(CHECK_ALLOW)  # 核实、研究仍然只读
    for kind in ("researcher", "explorer"):
        assert allowed(allow_of(kind), "date.resolve"), kind
    assert "date" in agent_types()["researcher"]["allow"]


# ---------- 统一的「现在」 ----------
def test_one_clock_for_every_stage(app, monkeypatch):
    fixed = datetime(2026, 11, 16, 20, 53, tzinfo=ps.tz(app))
    monkeypatch.setattr("pam.initiative.quiet_hours.now_local", lambda app=None: fixed)
    judge, work = ps.today(app), app.proactive_work._now_text()
    assert judge == work == "2026-11-16 20:53 周一" == ps.clock_text(app, fixed)  # 同一个时区、同一种星期写法（以前判断是「周一」、work 是 Monday）
    monkeypatch.setattr(app.cfg, "language", "en")
    assert ps.today(app) == app.proactive_work._now_text() == "2026-11-16 20:53 Mon"
    ts = datetime(2026, 11, 9, 17, 17, tzinfo=SH).timestamp()
    assert ps.clock_text(app, ts) == ps.clock_text(app, datetime.fromtimestamp(ts, ps.tz(app)))


# ---------- 提示词 ----------
async def test_chat_executes_date_tool_with_message_time(app, fake_llm):
    import json
    from conftest import tool_call

    fake_llm.push(tool_call("date", action="resolve", text="下周末", base="2026-11-09 17:17"), "查到了。")
    result = await app.agent.run_turn("换算上周一消息里的下周末", session_id="main")
    call, = result["tool_calls"]
    assert call["status"] == "ok"
    resolved = json.loads(call["content"])
    assert resolved["base"]["date"] == "2026-11-09"
    assert span(resolved["results"][0]) == ("2026-11-21", "2026-11-22")


# ---------- 重放带消息时间 ----------
def test_event_fields_carry_observed_at_as_at():
    ev = {"obs_id": "o1", "source": "android.notifications", "cls": "message", "app": "微信", "conversation": "LL", "actor": "LL", "body": HZ}
    assert event_fields({**ev, "observed_at": 1794820620.5})["payload"]["at"] == 1794820620.5
    assert "at" not in event_fields(ev)["payload"]


async def test_replay_payload_and_prompt_have_message_time_and_now(phone, fake_llm):
    app, seen = phone, {}
    tr = app.proactive
    sent = time.time() - 5 * 86400  # 五天前的消息
    obs(app, "obs_old", "android.notifications", "notification", OLD, observed_at=sent)
    src = tr.replay_source(observation_id="obs_old", kind="event")
    assert src["payload"]["at"] == pytest.approx(sent)
    obs(app, "obs_mat", "android.photos", "photo", "一张照片", observed_at=sent)
    assert tr.replay_source(observation_id="obs_mat", kind="material")["payload"]["at"] == pytest.approx(sent)
    fake_llm.responder = hangzhou(seen)
    out = await rpc(app).call("proactive.replay", {"observation_id": "obs_old", "kind": "event", "dry_run": True})
    assert out["outcome"] == "worth", out
    prompt = seen["event"][0]
    lines = [x for x in prompt.splitlines() if x.startswith(("消息时间：", "现在："))]
    assert lines == [f"消息时间：{ps.clock_text(app, sent)}（这件事发生的时间）", f"现在：{ps.today(app)}"], lines  # 两行，不是同一个时间
    assert "现在是 " not in prompt.splitlines()[0]
    # 实际入队的重放：触发 payload 和工作单的 offer 都带原消息时间，核实阶段按它给「消息时间」
    done = await rpc(app).call("proactive.replay", {"observation_id": "obs_old", "kind": "event"})
    t = app.db.one("SELECT payload FROM proactive_triggers WHERE trigger_id=?", (done["replay_id"],))
    import json

    assert json.loads(t["payload"])["at"] == pytest.approx(sent)
    w = app.db.one("SELECT brief FROM proactive_work WHERE work_id=?", (done["work_id"],))
    brief = json.loads(w["brief"])
    assert float(brief["offer"]["at"]) == pytest.approx(sent)  # 入库后是字符串，也要认
    assert app.proactive_work._message_time({"brief": brief, "trigger": {}}) == ps.clock_text(app, sent)
    assert app.proactive_work._message_time({"brief": {}, "trigger": {}}) == "（不详）"
