# 定时任务确认卡：读过外来内容后建 / 改定时任务先问，卡上要写成人话（标题 + 为什么 / 什么时候 / 怎么取消），不贴工具参数。
# 怎么跑：cd core && uv run python -m pytest tests/test_schedule_card.py -q --basetemp=<目录>
from __future__ import annotations

import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from pam.tasking import schedule_card as sc
from pam.tasking.sentinel import outside_card

TZ = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 11, 20, 13, 0, tzinfo=TZ)
# 用户不该在卡上看到的东西：调度写法、内部 id、内部字段名、JSON
LEAK = re.compile(r"interval@|runonce@|daily@|schedule_key|goal_[0-9a-f]{6}|job_[0-9a-f]{6}|object_key|reminder|\"action\"|prompt|\{|\}|cron")


def _text(card: dict) -> str:
    return "\n".join([card["headline"], card["category"], *(f"{f['label']} {f['value']}" for f in card["fields"]), card["body"]])


def test_when_text_zh_en():
    assert sc.when_text("interval@4h", "zh") == "每隔 4 小时一次"
    assert sc.when_text("interval@4h", "en") == "Every 4 hours"
    assert sc.when_text("daily@08:30", "zh") == "每天 08:30"
    assert sc.when_text("weekly@mon,wed-09:00", "zh") == "每周一、周三 09:00"
    assert sc.when_text("runonce@2026-11-30T20:00+08:00", "zh", TZ, NOW) == "只一次，11月30日 周一 20:00"
    assert sc.when_text("runonce@2026-11-21T20:00+08:00", "zh", TZ, NOW) == "只一次，明天 20:00"
    assert sc.when_text("runonce@2026-11-30T20:00+08:00", "en", TZ, NOW) == "Once, at Mon, Nov 30 20:00"
    assert sc.when_text("乱写", "zh") == ""


def test_followup_card_readable_zh():
    a = {"title": "盯 G1063 的订单状态", "prompt": "看一下 G1063 订单有没有出票，出了就告诉他。", "schedule_key": "interval@4h", "goal_id": "goal_cb235e790245",
         "object_key": "train:G1063", "reminder": "check", "done_when": "出票成功", "until": "2026-11-27"}
    c = sc.build("cron.add", a, "zh", TZ, goal_title="北京到三亚", now=NOW)
    assert c["headline"] == "设一个定时任务「盯 G1063 的订单状态」：每隔 4 小时一次"
    f = {x["label"]: x["value"] for x in c["fields"]}
    assert f["为什么设"] == "为了帮你盯着目标「北京到三亚」。"
    assert f["什么时候运行"] == "每隔 4 小时一次" and f["下一次"] == "今天 17:00"
    assert "达成「出票成功」就自动停止" in f["什么时候停"] and "11 月 27 日之后不再运行" in f["什么时候停"]
    assert set(f) == {"要做什么", "为什么设", "什么时候运行", "下一次", "什么时候停", "到点后"}
    assert not LEAK.search("\n".join([c["headline"], *f.values()]))


def test_followup_card_en():
    a = {"title": "Watch G1063", "prompt": "Check whether the G1063 ticket is issued.", "schedule_key": "interval@4h"}
    c = sc.build("cron.add", a, "en", TZ, now=NOW)
    assert c["category"] == "Scheduled task" and c["headline"].startswith("Set up a scheduled task “Watch G1063”: every 4 hours")
    labels = [x["label"] for x in c["fields"]]
    assert set(labels) == {"What it does", "Why", "When", "Next run", "When it stops"}
    assert not re.search(r"[\u4e00-\u9fff]", _text({**c, "body": ""}))


def test_runonce_says_it_stops_itself():
    c = sc.build("cron.add", {"title": "提醒", "prompt": "到点提醒他", "schedule_key": "runonce@2026-11-30T20:00+08:00"}, "zh", TZ, now=NOW)
    f = {x["label"]: x["value"] for x in c["fields"]}
    assert f["什么时候停"] == "只运行这一次，做完就结束。" and "下一次" not in f


def test_update_pause_card():
    c = sc.build("cron.update", {"job_id": "job_0248026aa845", "enabled": False}, "zh", TZ,
                 job={"title": "三亚行提醒", "schedule_key": "daily@09:00", "prompt": "提醒他订票"}, now=NOW)
    assert c["headline"] == "暂停定时任务「三亚行提醒」"
    assert not LEAK.search(c["headline"] + "".join(x["value"] for x in c["fields"]))


def test_legacy_worker_prompt_is_cleaned_for_display():
    import json
    from pathlib import Path
    old = json.loads((Path(__file__).resolve().parents[1] / "src/pam/data/pre_rename_identity.json").read_text(encoding="utf-8"))["product_names"][0]
    prompt = (f"这是 {old} 自己建的跟进：只去看「服务」现在有没有变化，没有他需要知道的就调用 nothing_to_do，不发消息。"
              "不写提醒、问候、汇总。\n\n"
              "在 device_id=mac-a 上检查服务。\n"
              "执行 tail -n 100 /tmp/service.log。\n"
              f"让 {old} 确认服务是否恢复。")
    c = sc.build("cron.add", {"title": f"{old} 服务检查", "prompt": prompt, "schedule_key": "daily@09:00",
                              "done_when": f"{old} 确认服务恢复"}, "zh", TZ, goal_title=f"{old} 服务", now=NOW)
    f = {x["label"]: x["value"] for x in c["fields"]}
    text = "\n".join([c["headline"], *f.values()])
    assert c["headline"].startswith("设一个定时任务「Familiar 服务检查」")
    assert f["要做什么"] == "检查服务。 让 Familiar 确认服务是否恢复。"
    assert f["为什么设"] == "为了帮你盯着目标「Familiar 服务」。"
    assert "Familiar 确认服务恢复" in f["什么时候停"]
    assert not re.search(rf"{re.escape(old)}|nothing_to_do|device_id\s*=|\btail\s", text, re.I)
    assert "为什么先问你" not in f and "取消或修改" not in f
    assert sc._display_text(f"/Applications/{old}.app CompuServe {old}", 100) == f"/Applications/{old}.app CompuServe Familiar"
    assert sc._display_text(f"Ask {old}. Then keep {old}.example.", 100) == f"Ask Familiar. Then keep {old}.example."

    en = sc.build("cron.add", {"title": "Check service", "prompt": "Check device_id=mac-a. Tell me when it recovers. Track tail latency.",
                                  "schedule_key": "daily@09:00"}, "en", TZ, now=NOW)
    what = {x["label"]: x["value"] for x in en["fields"]}["What it does"]
    assert what == "Tell me when it recovers. Track tail latency."


def test_outside_card_real_args_no_leak():
    """线上 12:57 那张卡的原始参数：以前 body 是「建定时任务 + JSON」，现在是人话，且按钮前的 body 也不含内部写法。"""
    args = {"action": "add", "goal_id": "goal_cb235e790245", "prompt": "提醒他明天从北京去太原。", "schedule_key": "runonce@2026-11-30T20:00+08:00", "title": "12月1日去太原的提醒"}
    card = outside_card("cron.add", args, "zh", TZ)
    assert card["headline"].startswith("设一个定时任务「12月1日去太原的提醒」") and card["fields"]
    assert not LEAK.search(card["body"]) and not LEAK.search(card["headline"])
    assert card["kind"] == "send" and card["channel"] == "connector" and card["editable"] is False


def test_other_tools_keep_detail():
    card = outside_card("hooks.add", {"event": "mail.new"}, "zh", TZ)
    assert "mail.new" in card["body"] and "headline" not in card


async def test_gate_card_through_sentinel(app):
    """走真实 sentinel：读过网页后建定时任务，出的卡有标题和字段，库里的目标名写进「为什么设」，卡的 body 里没有 JSON。"""
    import asyncio

    from test_outside_tighten import seen
    from test_sentinel import wait_pending

    g = app.goals.create("北京到三亚") if hasattr(app, "goals") and hasattr(app.goals, "create") else None
    a = {"title": "盯订单", "prompt": "看订单有没有出票", "schedule_key": "interval@4h", **({"goal_id": g["goal_id"]} if g else {})}
    t = asyncio.create_task(app.sentinel.gate(app.tools.get("cron.add"), a, seen("t9", "手机屏幕")))
    rows = await wait_pending(app)
    card = app.sentinel.view(rows[0])["card"]
    app.sentinel.decide(rows[0]["approval_id"], "deny")
    await asyncio.wait_for(t, 5)
    assert card["headline"] == "设一个定时任务「盯订单」：每隔 4 小时一次" and card["category"] == "定时任务"
    f = {x["label"]: x["value"] for x in card["fields"]}
    assert {"要做什么", "为什么设", "什么时候运行", "下一次", "什么时候停"} <= set(f)
    assert "取消或修改" not in f and "为什么先问你" not in f
    if g:
        assert "北京到三亚" in f["为什么设"]
    assert not LEAK.search(card["body"]) and "interval@" not in json.dumps(card["fields"], ensure_ascii=False)


def test_notification_uses_headline():
    from pam.initiative.push import approval_notify

    card = outside_card("cron.add", {"title": "盯订单", "prompt": "看订单有没有出票", "schedule_key": "interval@4h"}, "zh", TZ)
    n = approval_notify({"card": card, "payment": False, "tool": "cron.add"}, "zh")
    assert n["title"] == "需要你批准：定时任务" and "每隔 4 小时一次" in n["body"] and "Familiar" not in n["body"] and n["open_only"]
