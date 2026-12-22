#!/usr/bin/env python3
"""主动消息链路自检（只读）：给一个时间段，逐条列出进来的消息类观察最后落到了哪。

  python3 ops/proactive_trace.py --since 2026-11-12 --until 2026-11-13
  python3 ops/proactive_trace.py --since "2026-11-12 20:00" --problems     只列有问题的
  python3 ops/proactive_trace.py --since 2026-11-12 --json                 机器读的一份

只读打开库（file:...?mode=ro），不写任何东西、不调模型、不连 Core。只用标准库，Core 的 venv 或系统 python3 都能跑。
输出只有时间、编号、状态和计数：不输出消息正文、联系人名、判断理由的原文（覆盖率之类的比较在本地算完只留结论）。

一条观察（observations，event_class 是消息 / 订单）沿着这条链找落点：
  观察 → 触发（proactive_triggers，refs 里有 obs:<id>）→ 判断（proactive_log + workflow_steps 的 judge 输出）
       → 不出声 / 改卡 / 直接出卡 / 工单（proactive_work）→ 卡（proactive_exits）→ 主聊天里那条消息还在不在、在第几条
状态分「正常」和「有问题」两组，见 STATUS；另有两个附加标记：判完用时过长、工单开工慢（阈值 --slow-min）。
最后两节回答两个常被问到的问题：status=queued 的触发在等什么；这段时间出的卡现在他还看不看得见。

环境变量：PAM_HOME（默认 ~/.pam），库是 $PAM_HOME/pam.db；--db 可直接给路径。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime

OK, BAD, NEUTRAL = "正常", "有问题", "不判"
STATUS = {
    "new_card": (OK, "出了新卡，消息还在对话里"),
    "new_card_gone": (OK, "出了新卡，后来他自己删了或清空了"),
    "merged_visible": (OK, "并进了一张还看得见的卡"),
    "merged_work": (OK, "并进了正在办的那一单"),
    "suggest_only": (OK, "建议，只进了「主动发现」"),
    "quiet_reason": (OK, "不出声，有记录的理由"),
    "judging": (OK, "刚到，还在判（未超时）"),
    "working": (OK, "工单在做（未超时）"),
    "backfill": (NEUTRAL, "回填的旧消息，按规则不判"),
    "outgoing": (NEUTRAL, "他自己发出的，不判"),
    "contentless": (NEUTRAL, "不带内容的通知，不判"),
    "no_trigger": (BAD, "没进判断（找不到触发）"),
    "stuck_new": (BAD, "排着没判"),
    "judge_failed": (BAD, "判断失败"),
    "quiet_noreason": (BAD, "不出声，没有理由"),
    "merged_gone": (BAD, "并进了一张他看不见的卡"),
    "merged_buried": (BAD, "改了一张压在很上面的卡"),
    "quiet_gone": (BAD, "当成「那件还开着」不出声，但那张卡他看不见"),
    "partial": (BAD, "一批里这条没被处理到（疑似）"),
    "work_failed": (BAD, "工单失败"),
    "work_skipped": (BAD, "工单跳过"),
    "work_stuck": (BAD, "工单排着没开工 / 做了很久没完"),
    "work_no_card": (BAD, "工单做完了但没出卡"),
    "card_held": (BAD, "卡没发出去"),
}
FLAGS = {"slow_judge": "判完用时过长", "slow_work": "工单开工慢", "test": "测试注入"}
CARD_RE = re.compile(r"(pci_[0-9a-f]+)")
WORK_RE = re.compile(r"(pwk_[0-9a-f]+)")


def _j(s, default):
    try:
        v = json.loads(s) if isinstance(s, str) and s else s
    except ValueError:
        return default
    return v if isinstance(v, type(default)) else default


def _tri(s: str) -> set[str]:
    s = re.sub(r"[\s，。！？、,.!?~～…:：]+", "", (s or "").lower())
    return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) > 1 else ({s} if s else set())


def overlap(a: str, b: str) -> float:
    """两句话的二元组重合度（按短的那句算；同 proactive_events.overlap）。"""
    x, y = _tri(a), _tri(b)
    return len(x & y) / min(len(x), len(y)) if x and y else 0.0


def parse_time(s: str) -> float:
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%m-%d %H:%M", "%m-%d"):
        try:
            d = datetime.strptime(s, fmt)
        except ValueError:
            continue
        if not fmt.startswith("%Y"):
            d = d.replace(year=datetime.now().year)
        return d.timestamp()
    raise SystemExit(f"认不出时间：{s}（用 2026-11-12 或 2026-11-12 20:00）")


def hm(ts: float | None) -> str:
    return datetime.fromtimestamp(ts).strftime("%m-%d %H:%M:%S") if ts else "-"


class Trace:
    def __init__(self, db: str, since: float, until: float, classes: list[str], slow_min: float, buried: int, now: float):
        self.c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)
        self.c.row_factory = sqlite3.Row
        self.since, self.until, self.classes, self.slow, self.buried, self.now = since, until, classes, slow_min * 60, buried, now
        self._tables = {r[0] for r in self.c.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def q(self, sql: str, a=()) -> list[dict]:
        return [dict(r) for r in self.c.execute(sql, a)]

    def one(self, sql: str, a=()) -> dict | None:
        r = self.c.execute(sql, a).fetchone()
        return dict(r) if r else None

    # ---------- 载入 ----------
    def load(self) -> None:
        lo = self.since - 86400  # 触发可能在这段时间之前就建了（同一会话前几句并进来）
        self.triggers = self.q("SELECT * FROM proactive_triggers WHERE kind='event' AND created_at>=?", (lo,))
        self.by_obs: dict[str, list[dict]] = defaultdict(list)
        for t in self.triggers:
            t["_p"] = _j(t["payload"], {})
            ids = {r[4:] for r in _j(t["refs"], []) if isinstance(r, str) and r.startswith("obs:")}
            if t["_p"].get("obs_id"):
                ids.add(str(t["_p"]["obs_id"]))
            t["_obs"] = ids
            for o in ids:
                self.by_obs[o].append(t)
        keys = [f"trg:{t['key']}" for t in self.triggers]
        self.log: dict[str, list[dict]] = defaultdict(list)
        for i in range(0, len(keys), 500):
            part = keys[i:i + 500]
            for r in self.q(f"SELECT item_key, outcome, run_id, created_at FROM proactive_log WHERE item_key IN ({','.join('?' * len(part))}) ORDER BY created_at", part):
                self.log[r["item_key"]].append(r)
        self.exits = self.q("SELECT * FROM proactive_exits WHERE created_at>=?", (lo - 6 * 86400,)) if "proactive_exits" in self._tables else []
        self.exit_by_id = {e["item_id"]: e for e in self.exits}
        self.exit_by_work: dict[str, list[dict]] = defaultdict(list)
        self.exit_by_trigger: dict[str, list[dict]] = defaultdict(list)
        for e in self.exits:
            e["_p"] = _j(e["payload"], {})
            if e["work_id"]:
                self.exit_by_work[e["work_id"]].append(e)
            if e["_p"].get("trigger_id"):
                self.exit_by_trigger[str(e["_p"]["trigger_id"])].append(e)
        self.work = {w["work_id"]: w for w in self.q("SELECT * FROM proactive_work WHERE created_at>=?", (lo,))}
        self.runs = {r["work_id"]: r for r in self.q("SELECT * FROM proactive_work_runs WHERE created_at>=?", (lo,))} \
            if "proactive_work_runs" in self._tables else {}
        # 删除：events 里的 message.deleted / presentation.deleted（只取 id 和时间）
        self.del_msg, self.del_pres = {}, {}
        for r in self.q("SELECT type, payload, ts FROM events WHERE type IN ('message.deleted','presentation.deleted') AND ts>=?", (lo - 6 * 86400,)):
            p = _j(r["payload"], {})
            if r["type"] == "message.deleted" and p.get("message_id"):
                self.del_msg.setdefault(str(p["message_id"]), r["ts"])
            elif p.get("presentation_id"):
                self.del_pres.setdefault(str(p["presentation_id"]), r["ts"])
        self._msg_cache: dict[str, dict | None] = {}
        self._clear_cache: dict[str, list[dict]] = {}

    # ---------- 卡在对话里的位置 ----------
    def msg(self, mid: str) -> dict | None:
        if mid not in self._msg_cache:
            self._msg_cache[mid] = self.one("SELECT message_id, session_id, created_at FROM messages WHERE message_id=?", (mid,))
        return self._msg_cache[mid]

    def clears(self, sid: str) -> list[dict]:
        """这个会话清空过的分界点（现在这次和它带着的上一次 prev），[{at, t}]。"""
        if sid not in self._clear_cache:
            r = self.one("SELECT context FROM sessions WHERE session_id=?", (sid,))
            out, s = [], _j(_j(r["context"], {}).get("clear") if r else None, {})
            while isinstance(s, dict) and isinstance(s.get("at"), (int, float)):
                out.append({"at": float(s["at"]), "t": float(s.get("t") or s["at"])})
                s = s.get("prev")
            self._clear_cache[sid] = out
        return self._clear_cache[sid]

    def kept(self, e: dict) -> bool:
        """清空时留在最上面的卡（同 chat_clear._open_card 的主动卡那一支）：差一步的还没定，或确认了还在做。"""
        return (e["exit"] == "one_step" and e["status"] == "new") or (e["status"] == "acted" and (e.get("run_state") or "") in ("queued", "running"))

    def gone_at(self, e: dict) -> tuple[str, float | None]:
        """卡什么时候、怎么从他的对话里没的：("", None) 还在；("undelivered", None) 没发进聊天；
        ("deleted", ts|None) 消息或卡被删（ts 不明为 None）；("cleared", ts) 留在清空掉的那段里。"""
        mid, pid = e.get("message_id"), e.get("presentation_id")
        if not mid:
            return "undelivered", None
        m = self.msg(mid)
        has_pres = bool(pid) and bool(self.one("SELECT 1 AS x FROM presentations WHERE presentation_id=?", (pid,)))
        if not m or (pid and not has_pres):
            ts = [x for x in (self.del_msg.get(mid), self.del_pres.get(pid or "")) if x]
            return "deleted", (min(ts) if ts else None)
        for cl in self.clears(m["session_id"]):
            if m["created_at"] <= cl["at"] and not self.kept(e):
                return "cleared", cl["t"]
        return "", None

    def after(self, e: dict, at: float) -> int:
        """at 那一刻，这张卡所在的消息下面还有几条对话（他和 Familiar 说的话）：越多越看不见。"""
        m = self.msg(e.get("message_id") or "")
        if not m:
            return 0
        r = self.one("SELECT COUNT(*) AS n FROM messages WHERE session_id=? AND role IN ('user','assistant') AND created_at>? AND created_at<=?",
                     (m["session_id"], m["created_at"], at))
        return int(r["n"]) if r else 0

    def card_now(self, e: dict) -> str:
        how, _ = self.gone_at(e)
        if how:
            return how
        return "buried" if self.after(e, self.now) > self.buried else "visible"

    # ---------- 判断输出 ----------
    def judged(self, t: dict) -> dict | None:
        rows = self.log.get(f"trg:{t['key']}") or []
        rid = next((r["run_id"] for r in reversed(rows) if r["run_id"] and r["outcome"] not in ("yielded",)), None)
        if not rid:
            return None
        s = self.one("SELECT output FROM workflow_steps WHERE run_id=? AND step='judge' ORDER BY id DESC LIMIT 1", (rid,))
        return _j(s["output"], {}) if s else None

    def covered(self, out: dict, body: str) -> float:
        items = [out] + [x for x in out.get("more") or [] if isinstance(x, dict)]
        text = " ".join(str(x.get(k) or "") for x in items if str(x.get("exit") or "quiet") != "quiet" for k in ("seen", "say", "topic", "plan"))
        return overlap(body, text) if text else -1.0

    # ---------- 一条观察 ----------
    def trace_one(self, o: dict) -> dict:
        ev = _j(o.get("event"), {})
        res = {"at": o["created_at"], "obs": o["id"], "cls": o.get("event_class"), "flags": []}
        trs = sorted(self.by_obs.get(o["id"]) or [], key=lambda t: t["created_at"])
        if any(t["_p"].get("test") for t in trs):
            res["flags"].append("test")
        if ev.get("direction") == "out":
            return {**res, "st": "outgoing"}
        if ev.get("contentless"):
            return {**res, "st": "contentless"}
        if not trs:
            stale = float(o["created_at"]) - float(o["observed_at"] or 0) > 3600
            return {**res, "st": "backfill" if stale else "no_trigger"}
        # 同一条观察可能挂在几条触发上（另起一条带着前文、或判断拆成几件事）：以最后建的那条为准
        t = trs[-1]
        res["trigger"] = t["trigger_id"]
        reason = t.get("reason") or ""
        done_at = t.get("handled_at")
        if done_at:
            res["judge_s"] = int(done_at - o["created_at"])
            if done_at - o["created_at"] > self.slow:
                res["flags"].append("slow_judge")
        st = t["status"]
        if st == "new":
            waited = self.now - o["created_at"]
            return {**res, "st": "stuck_new" if waited > self.slow else "judging", "wait_s": int(waited)}
        if st == "quiet":
            if reason.startswith("[quiet] 判断连续") or "判断连续" in reason[:20]:
                return {**res, "st": "judge_failed"}
            if not reason.replace("[quiet]", "").strip():
                return {**res, "st": "quiet_noreason"}
            # 判成「之前那件还开着 / 提过了」而不出声：指的那张卡当时他已经看不见，等于这条消息被吞了
            same = str((self.judged(t) or {}).get("same_as") or "").strip("[] ")
            e = self.exit_by_id.get(same) or next(iter(sorted(self.exit_by_work.get(same) or [], key=lambda x: -x["created_at"])), None)
            if e and (e["status"] == "new" or (e["status"] == "acted" and (e.get("run_state") or "") in ("queued", "running"))):  # 他点过不要 / 办过的不算
                how, ts = self.gone_at(e)
                if how and how != "undelivered" and (ts is None or ts <= (done_at or self.now)):
                    return {**res, "st": "quiet_gone", "card": e["item_id"], "why": how}
            return {**res, "st": "quiet_reason"}
        if st == "done" and reason.startswith("update："):
            m = CARD_RE.search(reason)
            if not m:
                return {**res, "st": "merged_work"}
            e = self.exit_by_id.get(m.group(1))
            res["card"] = m.group(1)
            if not e:
                return {**res, "st": "merged_gone", "why": "卡不在表里"}
            how, ts = self.gone_at(e)
            at = done_at or self.now
            if how and (ts is None or ts <= at):
                return {**res, "st": "merged_gone", "why": how}
            n = self.after(e, at)
            res["after"] = n
            return {**res, "st": "merged_buried" if n > self.buried else "merged_visible"}
        if st == "done" and ("并进了还在办的那一单" in reason[:20]):
            return {**res, "st": "merged_work"}
        st2 = self._partial(res, t, o, ev)
        if t.get("work_id") and st in ("done", "failed", "cancelled"):  # 转成过工单的：工单到头后触发跟着记到头的状态（以前一直写 queued），照工单那一支看
            st = "queued"
        if st == "done":
            cards = self.exit_by_trigger.get(t["trigger_id"]) or []
            return st2 or self._card_status(res, cards)
        if st == "queued":
            w = self.work.get(t.get("work_id") or "")
            r = self.runs.get(t.get("work_id") or "")
            if not w:
                return {**res, "st": "work_stuck", "why": "工单不在表里"}
            res["work"] = w["work_id"]
            started = (r or {}).get("started_at")
            if started and done_at and started - done_at > self.slow:
                res["flags"].append("slow_work")
            rst = (r or {}).get("status")
            if w["status"] == "failed" or rst == "failed":
                return {**res, "st": "work_failed"}
            if rst == "skipped":
                err = str((r or {}).get("error") or "")
                why = "超时没做完" if re.search(r"超过\s*\d+\s*秒|没做完", err) else "研究后判断不值得做" if "不值得" in err else "做不出来 / 没交东西"
                return {**res, "st": "work_skipped", "why": why}
            if w["status"] in ("queued", "running"):
                age = self.now - (done_at or o["created_at"])
                return {**res, "st": "work_stuck" if age > max(self.slow, 3600 if w["status"] == "running" else 0) else "working"}
            if w["status"] == "cancelled":
                return {**res, "st": "merged_work", "why": "别处已办成"}
            cards = self.exit_by_work.get(w["work_id"]) or []
            if not cards:
                return st2 or {**res, "st": "work_no_card"}
            return st2 or self._card_status(res, cards)
        return {**res, "st": "no_trigger", "why": f"触发状态 {st}"}

    def _partial(self, res: dict, t: dict, o: dict, ev: dict) -> dict | None:
        """一批几句并成一个触发、判断出了东西：这一句和出的东西毫不相干、而同批别的句子对得上 → 疑似这一句那件事没被处理。"""
        if len(t["_obs"]) < 2:
            return None
        out = self.judged(t)
        body = str(ev.get("body") or "")
        if not out or not body:
            return None
        mine = self.covered(out, body)
        if mine < 0 or mine >= 0.3:
            return None
        sib = []
        for oid in t["_obs"] - {o["id"]}:
            r = self.one("SELECT event FROM observations WHERE id=?", (oid,))
            b = str(_j(r["event"], {}).get("body") or "") if r else ""
            if b:
                sib.append(self.covered(out, b))
        return {**res, "st": "partial", "cover": round(mine, 2)} if sib and max(sib) >= 0.5 else None

    def _card_status(self, res: dict, cards: list[dict]) -> dict:
        if not cards:
            return {**res, "st": "work_no_card", "why": "触发记成出卡但找不到卡"}
        e = sorted(cards, key=lambda x: x["created_at"])[-1]
        res["card"] = e["item_id"]
        if e["exit"] == "suggest" and not e.get("message_id"):
            return {**res, "st": "suggest_only"}
        how, _ = self.gone_at(e)
        if how == "undelivered":
            return {**res, "st": "card_held"}
        return {**res, "st": "new_card_gone" if how else "new_card"}

    def run(self) -> list[dict]:
        self.load()
        q = ",".join("?" * len(self.classes))
        obs = self.q(f"SELECT id, source, kind, observed_at, created_at, event_class, event FROM observations WHERE created_at>=? AND created_at<? "
                     f"AND event_class IN ({q}) ORDER BY created_at", (self.since, self.until, *self.classes))
        return [self.trace_one(o) for o in obs]

    # ---------- 两个附加问题 ----------
    def queued_triggers(self) -> dict:
        rows = self.q("SELECT t.kind, t.created_at, t.handled_at, w.status ws, w.updated_at wu, r.status rs FROM proactive_triggers t "
                      "LEFT JOIN proactive_work w ON w.work_id=t.work_id LEFT JOIN proactive_work_runs r ON r.work_id=t.work_id WHERE t.status='queued'"
                      if "proactive_work_runs" in self._tables else
                      "SELECT t.kind, t.created_at, t.handled_at, w.status ws, w.updated_at wu, NULL rs FROM proactive_triggers t "
                      "LEFT JOIN proactive_work w ON w.work_id=t.work_id WHERE t.status='queued'")
        return {"total": len(rows), "earliest": hm(min((r["created_at"] for r in rows), default=None)),
                "by_kind": dict(Counter(r["kind"] for r in rows)),
                "work_status": dict(Counter(str(r["ws"]) for r in rows)), "run_status": dict(Counter(str(r["rs"]) for r in rows)),
                "still_open": sum(1 for r in rows if r["ws"] in ("queued", "running") or r["ws"] is None)}

    def cards_now(self) -> dict:
        rows = [e for e in self.exits if self.since <= e["created_at"] < self.until]
        by = defaultdict(Counter)
        ids = defaultdict(list)
        for e in rows:
            v = self.card_now(e)
            by[e["status"]][v] += 1
            if e["status"] == "new":
                ids[v].append(e["item_id"])
        return {"total": len(rows), "by_status": {k: dict(v) for k, v in by.items()}, "new_ids": dict(ids)}


VIEW = {"visible": "看得见（在最近几条里）", "buried": "还在，但压在很上面", "deleted": "消息 / 卡已被删", "cleared": "留在清空掉的那段里",
        "undelivered": "没发进聊天（只在主动发现或还压着）"}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default=os.path.join(os.environ.get("PAM_HOME") or os.path.expanduser("~/.pam"), "pam.db"))
    ap.add_argument("--since", required=True, help="起（本机时区），如 2026-11-12 或 '2026-11-12 20:00'")
    ap.add_argument("--until", help="止（不含），默认现在")
    ap.add_argument("--classes", default="message,order", help="算消息类的 event_class，逗号分隔（同 policies/proactive.toml [triggers] event_classes）")
    ap.add_argument("--slow-min", type=float, default=5.0, help="从到达到判完、从入队到开工超过这么多分钟算慢（默认 5）")
    ap.add_argument("--buried", type=int, default=6, help="卡下面多于这么多条对话就算压在上面、看不见（默认 6）")
    ap.add_argument("--problems", action="store_true", help="只逐条列有问题的")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    since = parse_time(a.since)
    until = parse_time(a.until) if a.until else time.time()
    tr = Trace(a.db, since, until, [x.strip() for x in a.classes.split(",") if x.strip()], a.slow_min, a.buried, time.time())
    rows = tr.run()
    queued, cards = tr.queued_triggers(), tr.cards_now()
    count = Counter(r["st"] for r in rows)
    flags = Counter(f for r in rows for f in r["flags"])
    if a.json:
        print(json.dumps({"since": hm(since), "until": hm(until), "rows": rows, "count": dict(count), "flags": dict(flags),
                          "queued_triggers": queued, "cards": cards}, ensure_ascii=False, indent=1))
        return 0
    print(f"主动消息链路自检 {hm(since)} — {hm(until)}，消息类观察 {len(rows)} 条（{a.classes}），慢 = 超过 {a.slow_min:g} 分钟，"
          f"压在上面 = 卡下面多于 {a.buried} 条对话")
    print("\n时间            观察编号              状态                              触发 / 工单 / 卡  标记")
    for r in rows:
        grp, label = STATUS[r["st"]]
        if grp == NEUTRAL or (a.problems and grp != BAD and not set(r["flags"]) - {"test"}):
            continue
        ref = " ".join(x for x in (r.get("trigger"), r.get("work"), r.get("card")) if x)
        extra = [FLAGS[f] + (f" {r['judge_s'] // 60} 分" if f == "slow_judge" else "") for f in r["flags"]] + ([f"卡下面 {r['after']} 条"] if r.get("after") is not None and r["st"] == "merged_buried" else []) \
            + ([r["why"]] if r.get("why") else [])
        print(f"{hm(r['at'])}  {r['obs']:<20}  {('[' + grp + '] ' + label):<32}  {ref}  {'；'.join(extra)}")
    for grp in (OK, BAD, NEUTRAL):
        print(f"\n【{grp}】{sum(n for k, n in count.items() if STATUS[k][0] == grp)} 条")
        for k, (g, label) in STATUS.items():
            if g == grp and count.get(k):
                print(f"  {label}：{count[k]}")
    print(f"\n【附加标记】" + ("；".join(f"{FLAGS[k]} {n}" for k, n in flags.items()) or "无"))
    lat = sorted(r["judge_s"] for r in rows if r.get("judge_s") is not None)
    if lat:
        pick = lambda f: lat[min(len(lat) - 1, int(len(lat) * f))]  # noqa: E731
        print(f"  到达 → 判完：{len(lat)} 条，中位 {pick(0.5)} 秒，九成 {pick(0.9)} 秒以内，最长 {lat[-1] // 60} 分")
    print(f"\n【status=queued 的触发（不限时间段）】共 {queued['total']} 条，最早 {queued['earliest']}；按类 {queued['by_kind']}")
    print(f"  对应工单状态 {queued['work_status']}；执行记录 {queued['run_status']}；工单还没结束的 {queued['still_open']} 条")
    print("  说明：触发转成工单后就停在 queued，工单做完 / 失败 / 跳过都不回写触发，判断循环只取 status=new 的；工单还没结束的为 0 时，这些不是在排队")
    print(f"\n【这段时间出的卡，现在在他对话里的样子】共 {cards['total']} 张")
    for st, v in cards["by_status"].items():
        print(f"  status={st}：" + "，".join(f"{VIEW.get(k, k)} {n}" for k, n in v.items()))
    for k, ids in cards["new_ids"].items():
        if k != "visible":
            print(f"  status=new 且{VIEW.get(k, k)}：{' '.join(ids)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
