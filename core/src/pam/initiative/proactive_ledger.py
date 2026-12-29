# 主动单元的记账：proactive_log 表的属主（读写都经这里；表结构见 db.py）+ 每日额度 / 👎 冷却 / 反馈受管块 + 留意清单（HEARTBEAT.md）+ 定时巡检入口。
# 从旧的 proactive.py 搬来（M34）：新管线（proactive_triggers / proactive_deliver / proactive_exits）靠它记账、查今天发了几条、读冷却。
# 用法：ledger.log_outcome(app, run_id, cand, "delivered", ...)；ledger.delivered_today(app)；ledger.cooldowns(app)；ledger.checklist(app)。
from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from typing import TYPE_CHECKING

from . import proactive_settings as ps
from ..store.db import now
from ..jobs.pipeline import Workflow
from .push_log import MINIMAL, feedback_state, log_outcome, signal  # noqa: F401  记账三件搬到 push_log，这里保留原名

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.proactive")

CATEGORY_NAMES = {"A": ("答应过你的提醒", "reminders I promised"), "B": ("事前提醒", "heads-ups before things"), "C": ("事后问候", "check-ins after things"),
                  "D": ("目标进展", "goal progress"), "E": ("后台结果", "background results"), "F": ("盯着的事有变化", "changes in things I watch"),
                  "G": ("晨间汇总", "morning summary"), "H": ("小分享", "small shares")}


# ---------- proactive_log：记账 ----------


def day_start(app: "App") -> float:
    return ps.now_local(app).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def delivered_today(app: "App", urgent: bool | None = None) -> int:
    """今天发出去的主动消息条数（打包的多件算 1）；urgent=True 只数 urgent，False 只数非 urgent。"""
    cond = "" if urgent is None else (" AND priority='urgent'" if urgent else " AND COALESCE(priority,'')!='urgent'")
    return app.db.one(f"SELECT COUNT(*) AS n FROM proactive_log WHERE outcome='delivered' AND item_key LIKE 'msg:%'{cond} AND created_at>=?", (day_start(app),))["n"]


def mark_feedback(app: "App", message_id: str, emoji: str | None) -> bool:
    """用户对一条主动消息点的表情：记进 proactive_log.feedback，feedback_state 数「连着没回」时读。冷却不在这里写（新管线 proactive_dont 管）。"""
    with app.db.write() as c:
        n = c.execute("UPDATE proactive_log SET feedback=? WHERE message_id=? AND item_key LIKE 'msg:%'", (emoji or None, message_id)).rowcount
    return n > 0


# ---------- 反馈闭环（design §4.5） ----------


def cooldowns(app: "App") -> dict:
    from . import proactive_dont

    return proactive_dont.cat_cooldowns(app.db)


def put_cooldowns(app: "App", cds: dict) -> None:
    from . import proactive_dont

    proactive_dont.set_cat_cooldowns(app.db, cds)


def clear_cooldown(app: "App", key: str) -> None:
    """设置页里打开 / 恢复一个类别：撤掉 👎 冷却（连同"冷却后第一条要更硬的理由"）。"""
    cds = cooldowns(app)
    if key in cds:
        cds.pop(key)
        put_cooldowns(app, cds)
        write_feedback_block(app)


def write_feedback_block(app: "App", fb: dict | None = None) -> None:
    """把 👎 冷却写进 PROACTIVE_PREFERENCES.md 的受管块（只改标记之间；没内容就删块）。"""
    en = app.cfg.language == "en"
    zone = ps.tz(app)
    day = lambda x: datetime.fromtimestamp(x, zone).strftime("%Y-%m-%d")  # noqa: E731
    lines = []
    for cat, cd in sorted(cooldowns(app).items()):
        if cd.get("until", 0) > now():
            name = (ps.CATEGORY_LABELS.get(cat) or CATEGORY_NAMES.get(cat) or (cat, cat))[1 if en else 0]
            lines.append(f"- 👎 on \"{name}\": paused until {day(cd['until'])} (can be turned back on in Settings)" if en
                         else f"- 点了 👎 的「{name}」：{day(cd['until'])} 前先不发（设置里可以恢复）")
    blk = (ps.FEEDBACK_BEGIN + "\n" + ("## Recent feedback" if en else "## 最近的反馈") + "\n" + "\n".join(lines) + "\n" + ps.FEEDBACK_END + "\n") if lines else ""
    cur = app.ws.read(ps.PREFS)
    if ps.FEEDBACK_RE.search(cur):
        new = ps.FEEDBACK_RE.sub(lambda _m: blk, cur, count=1)
    else:
        new = (cur.rstrip("\n") + "\n\n" if cur.strip() else "") + blk if blk else cur
    if new != cur:
        try:
            app.ws.write(ps.PREFS, new, commit_msg="proactive: feedback")
        except OSError as e:
            log.warning("PROACTIVE_PREFERENCES.md 反馈块没写上：%r", e)


# ---------- 留意清单（HEARTBEAT.md，一行一项只写要看什么） ----------
SEEDED = "heartbeat.default_seeded"
# 旧默认清单（companion P10：节点在线、降价、包裹）：原样没改过的换成新默认
OLD_DEFAULT_ITEMS = ({"云主机和本机节点是否在线；离线超过 10 分钟告诉我。", "我设了降价提醒的东西，价格是否到线。", "正在等的包裹，状态是否变了。"},
                     {"Are my cloud hosts and local nodes online; tell me if one has been offline for more than 10 minutes.",
                      "For things I set a price alert on, has the price reached my line.", "For packages I am waiting on, has the status changed."},
                     # #117 的三项（10-30）：第一项"近两天的日子和安排"10-31 起归承诺扫描，heyi 上原样留着、每 30 分钟多查一项
                     {"USER.md、MEMORY.md 和最近几天的日记里提到的、接下来两天内的日子和安排（出行、截止、预约、生日、要交的东西），看他是不是还需要提前准备点什么",
                      "进行中的目标里写明的截止或下一步，是不是快到了还没动", "USER.md 里写着他在意的事，有没有直接影响他的大变化（只看对他有影响的，不是每天的新闻）"},
                     {"Dates and plans in the next two days mentioned in USER.md, MEMORY.md or recent diary notes (trips, deadlines, appointments, birthdays, things to hand in): does he still need to prepare anything",
                      "Deadlines or next steps written on active goals that are coming up with nothing done yet",
                      "Things USER.md says he cares about: any big change that directly affects him (only what affects him, not the daily news)"})


def _checklist_items(text: str) -> list[str]:
    out = []
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    for ln in text.splitlines():
        m = re.match(r"^\s*(?:[-*]|\d+\.)\s+(?:\[[ x]\]\s*)?(.+)$", ln)
        if m and m.group(1).strip():
            out.append(m.group(1).strip())
    return out


def _watch_text(item: str) -> str:
    # 旧默认项可能和用户自写的条目共存。只改展示文字，不回写工作区。
    item = re.sub(r"(?ai)\x60?\bUSER\.md\x60?\s*里写着他在意的事，有没有直接影响他的大变化(?:（只看对他有影响的，不是每天的新闻）)?",
                  "留意你最近在意的事，只有发生直接影响你的重大变化时才提醒你", item)
    item = re.sub(r"(?:For things USER\.md says they care about|Things USER\.md says he cares about): [^(]+\((?:only what affects (?:them|him), not (?:the )?daily news)\)",
                  "Watch the things you care about and only flag major changes that affect you directly", item)
    if item.startswith("For their active goals:"):
        item = item.replace("For their active goals:", "For your active goals:", 1)
    if item.startswith(("USER.md、MEMORY.md 和最近几天的日记", "Dates and plans in the next two days mentioned in USER.md")):
        item = item.replace("看他是不是", "看你是不是").replace("does he still", "do you still")
    zh = bool(re.search(r"[\u4e00-\u9fff]", item))
    names = {"user": "你的资料" if zh else "your profile", "heartbeat": "留意清单" if zh else "your watch list", "memory": "记忆" if zh else "your memories"}
    return re.sub(r"(?ai)\x60?\b(USER|HEARTBEAT|MEMORY)\.md\b\x60?", lambda m: names[m[1].lower()], item)


def checklist(app: "App", text: str | None = None) -> list[str]:
    return [_watch_text(item) for item in _checklist_items(app.ws.read("HEARTBEAT.md") if text is None else text)]


def seed_default(app: "App") -> bool:
    """已有工作区的 HEARTBEAT.md 还是旧的空模板（只有标题和注释、没有清单项），或者原样是旧默认清单时，换成新默认模板。
    空模板只补一次（kv 记号）；用户自己写过、改过清单项的不动；换过之后用户再清空，也不再补回来。"""
    text, db = app.ws.read("HEARTBEAT.md"), app.db
    items = _checklist_items(text)
    if set(items) in OLD_DEFAULT_ITEMS:
        from ..store.workspace import core_files

        app.ws.write("HEARTBEAT.md", core_files(app.ws.lang)["HEARTBEAT.md"], commit_msg="HEARTBEAT.md：默认清单换成巡检查得了的两项")
        db.kv_set(SEEDED, "1")
        return True
    if db.kv_get(SEEDED):
        return False
    body = re.sub(r"<!--.*?-->", "", text, flags=re.S).strip()
    done = False
    if not items and body in ("", "# HEARTBEAT"):
        from ..store.workspace import core_files

        app.ws.write("HEARTBEAT.md", core_files(app.ws.lang)["HEARTBEAT.md"], commit_msg="HEARTBEAT.md：补上默认巡检清单")
        done = True
    db.kv_set(SEEDED, "1")
    return done


# ---------- 定时巡检入口（任务 kind=heartbeat） ----------
async def heartbeat(app: "App", trigger: str = "manual") -> dict:
    """定时的巡检一圈：主动消息关着 / 暂停中直接结束；否则把最近收到的私聊、群聊、短信补看一遍（im_patrol，安静时段照常，SCHED-IDLE 规则 9）。"""
    wf = Workflow(app, "heartbeat", trigger)
    ps.refresh_block(app)
    if not ps.enabled():
        return wf.end("disabled", "主动消息已关闭")
    if ps.snoozed_until(app):
        return wf.end("snoozed", "主动消息暂停中")
    ps.learn_quiet(app)
    if getattr(app, "im_patrol", None) is not None:
        try:
            wf.code("im_patrol", app.im_patrol.patrol())
        except Exception:  # 补看出错不挡这一圈
            log.exception("im_patrol.patrol")
    return wf.end("patrolled", "消息巡检一圈")


def services() -> list:
    from ..base.lifecycle import Service

    return [Service("proactive_ledger.seed_default", "U19-proactive", "recover", lambda app, ctx: seed_default(app), after=("workspace.init",))]
