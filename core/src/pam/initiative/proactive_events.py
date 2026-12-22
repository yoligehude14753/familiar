# 事件入口（主动性设计 §3「信号」的一类）：订阅 inbox 的 event.in，有人给他发了消息 / App 告诉他订单状态变了 → 记成 kind=event 的触发
# （同一会话没判的并进去，重放另起一条），去抖后和其他几类一起走 Triggers.judge。这里还管「他说了不要」（D3）：按正文 / 主题相似度先挡，
# 不靠模型记得。之前办过 / 提过什么、后来怎样在 Triggers.priors（不分会话）。
from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING

from ..store.db import now
from ..base.jsonx import loads_obj

if TYPE_CHECKING:
    from .proactive_triggers import Triggers

log = logging.getLogger("pam.proactive.events")


def _tri(s: str) -> set[str]:
    s = re.sub(r"[\s，。！？、,.!?~～…:：]+", "", (s or "").lower())
    return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) > 1 else ({s} if s else set())


def overlap(a: str, b: str) -> float:
    """两句话的二元组重合度（按短的那句算）：「是不是要买水了」和「家里水快喝完了，是不是要买水了」算同一件事。"""
    x, y = _tri(a), _tri(b)
    return len(x & y) / min(len(x), len(y)) if x and y else 0.0


# 短信有两路上来：通知栏的通知（包名是短信 App）和短信库的读取（source = android.sms）。同一条验证码短信两路各记一条触发、各判一次（11-20 付款验证码占了 15–22 秒的判断名额），
# 所以两路用同一个 origin（event:android.sms:<会话>，和短信库那一路原来的写法一致），并在 on_event 里把「另一路刚报过的同一句」当重复丢掉
SMS_PACKAGES = ("com.android.mms", "com.google.android.apps.messaging", "com.xiaomi.mms", "com.samsung.android.messaging")
SMS_SOURCE = "android.sms"
DUP_WINDOW_S = 120.0


def is_sms(ev: dict) -> bool:
    return str(ev.get("source") or "") == SMS_SOURCE or str(ev.get("package") or "") in SMS_PACKAGES


def event_fields(ev: dict) -> dict:
    """event.in 的 payload → kind=event 触发的字段（origin / title / detail / refs / subtype / payload，line = 最新一句）。
    on_event 和按观察重放（Triggers.replay_source）共用：origin 一致，同一会话没判的才并得到一起。"""
    conv = str(ev.get("conversation") or ev.get("actor") or "")
    who = str(ev.get("actor") or ("" if ev.get("side") == "unknown" else conv))  # 读屏看不出谁发的：不替它安一个发言人
    line = (f"{who}：{ev['body']}" if who else str(ev["body"])) if ev.get("body") else str(ev.get("text") or "")
    ctx = [str(x) for x in ev.get("context") or [] if x][-4:]  # 同一条通知里带的前几句：最新一句在前，前文跟在后面
    # 标题：「App · 会话：话」。单聊里会话就是发言人，不再写一遍（原来是「微信 · LL：LL：…」）；群聊保留「发言人：话」；
    # App 名是空串（adb 发的测试通知，inbox.DEBUG_PACKAGES）时只写会话；没有 app 字段的源（短信等）照旧写源名
    said = line if ev.get("body") and (ev.get("actor") or conv) != conv else str(ev.get("body") or ev.get("text") or "")
    head = " · ".join(x for x in (str(ev.get("source") or "") if ev.get("app") is None else str(ev["app"]), conv) if x)
    return {"origin": f"event:{SMS_SOURCE if is_sms(ev) else ev.get('package') or ev.get('source')}:{conv}"[:120], "line": line,
            "title": f"{head}：{said[:80]}", "detail": "\n".join(f"- {x}" for x in [line] + ctx[::-1])[:2000],
            "refs": [f"obs:{ev['obs_id']}"], "subtype": str(ev.get("cls") or ""),
            "payload": {**{k: ev.get(k) for k in ("obs_id", "source", "cls", "app", "package", "conversation", "actor", "body", "group", "can_reply", "replay", "patrol")},
                        # 原观察的发生时间：重放时没有它，提示词只有「现在」，模型把「下周末」按现在换算（V2 11-16）；on_event 随后会用同一个值（或并句后的最新值）覆盖
                        **({"at": float(ev["observed_at"])} if isinstance(ev.get("observed_at"), (int, float)) and ev.get("observed_at") else {}),
                        **({"test": True} if is_test_event(ev) else {})}}


def split_lines(detail: str, count: int) -> tuple[list[str], list[str]]:
    """事件触发的正文 → (新到的几句, 同一会话之前的话)。前 count 句是这次新到的（payload.count），其余是通知自带的前文、
    或上一条判着时另起的这条带过来的上文：之前已经看过，只用来理解新到的。"""
    lines = [x[2:] for x in str(detail or "").split("\n") if x.startswith("- ")]
    n = max(1, int(count or 1))
    return lines[:n], lines[n:]


def is_test_event(ev: dict) -> bool:
    """测试注入的事件（adb 发的通知挂在 inbox.DEBUG_PACKAGES 名下）：默认不算真事件，on_event 直接丢（S-12，不触发主动、不进预算计数）；
    [triggers] accept_test_events = true 时联调用，照常判、照常出卡，但不算他的——不进「不理的同类少做」、「办过 / 提过的事」、「说了不要」这些记录（主动性设计 §4）。"""
    from ..ingest.inbox import DEBUG_APP_NAMES, DEBUG_PACKAGES

    return str(ev.get("package") or "") in DEBUG_PACKAGES or (not ev.get("package") and str(ev.get("app") or "") in DEBUG_APP_NAMES)


class EventTriggers:
    def __init__(self, tr: "Triggers"):
        self.tr, self.app, self.db = tr, tr.app, tr.db
        ib = getattr(self.app, "inbox", None)
        if ib is not None:
            ib.on(self.on_event)

    def classes(self) -> list[str]:
        return [str(x) for x in self.tr.tpol("event_classes", ["message", "order", "notice"])]

    # ---------- 记触发 ----------
    def _other_channel_said(self, origin: str, line: str, payload: dict) -> bool:
        """同一会话、DUP_WINDOW_S 秒内、另一路（包名 / 来源不同）已经记过同一句：重复。同一路连着发两句一样的话不算（那是他真的发了两次）。"""
        me = (payload.get("package"), payload.get("source"))
        for r in self.db.all("SELECT payload, detail FROM proactive_triggers WHERE kind='event' AND origin=? AND created_at>=? ORDER BY created_at DESC LIMIT 20",
                             (origin, now() - DUP_WINDOW_S)):
            p = loads_obj(r["payload"], {})
            if (p.get("package"), p.get("source")) != me and line in [x[2:] for x in str(r["detail"] or "").split("\n") if x.startswith("- ")]:
                return True
        return False

    def on_event(self, ev: dict) -> None:
        """event.in → kind=event 的触发。新鲜度：入库时间减发生时间不超过 material_fresh_minutes（回填的旧通知不触发）；重放和巡检补看（im_patrol）不看新鲜度。"""
        tr = self.tr
        if not tr.enabled() or not tr.kind_on("event") or ev.get("cls") not in self.classes() or ev.get("direction") == "out":
            return
        if is_test_event(ev) and not ev.get("replay") and not bool(tr.tpol("accept_test_events", False)):
            # 测试注入（adb 的 com.android.shell 通知）不算真事件：不记触发、不判、不出卡，也就不进预算计数（S-12）。要用它联调时在 proactive.toml [triggers] 写 accept_test_events = true；重放不受影响
            log.info("测试注入的事件不算真事件，不触发主动：%s", str(ev.get("body") or ev.get("text") or "")[:30])
            return
        if ev.get("contentless"):  # 「你收到了一条消息」：看不出谁说了什么，没有可判断的内容（im_patrol 只提示一次去打开详情）
            return
        if not ev.get("replay") and not ev.get("patrol") and not tr.fresh_event(ev):
            # 新鲜度的尺子在 Triggers.fresh_event：base.clock.window_now()（冻结时钟下 = 冻结时间），不再拿入库时间减发生时间
            log.info("旧事件（不在 material_fresh_minutes 窗内），不触发主动：%s", str(ev.get("body") or ev.get("text") or "")[:30])
            return
        f = event_fields(ev)
        origin, line, payload = f["origin"], f["line"], f["payload"]
        if not ev.get("replay") and is_sms(ev) and self._other_channel_said(origin, line, payload):
            log.info("短信另一路刚报过同一句，不再记一条触发：%s", f["title"][:40])
            return
        old = None if ev.get("replay") else self.db.one(
            "SELECT * FROM proactive_triggers WHERE kind='event' AND status='queued' AND work_id IS NULL AND origin=? ORDER BY created_at DESC LIMIT 1", (origin,))
        at = float(ev.get("observed_at") or now())
        if old and old["trigger_id"] in tr.judging:
            # 那条正在判：判断用的是开始时那份内容，并进去会被一起记成判完（「算了不用了」被吞）。另起一条，带上前面几句当上下文，判完再判它
            olds = [x[2:] for x in old["detail"].split("\n") if x.startswith("- ")]
            detail = "\n".join(f"- {x}" for x in ([line] + [x for x in olds if x != line])[:8])[:2000]
            tr._insert_trigger("event", f"ev:{ev['obs_id']}", origin, f["title"], detail, f["refs"], None, f["subtype"], {**payload, "at": at, "ats": [at], "count": 1})
            tr.kick(float(tr.tpol("event_debounce_seconds", 15)))
            return
        if old:  # 同一会话连着几句：并成一个触发，按发生时间最新一句在前（同一批上报的到达先后不一定是发生先后）
            p = loads_obj(old["payload"], {})
            olds = [x[2:] for x in old["detail"].split("\n") if x.startswith("- ")]
            ats = [float(x) for x in p.get("ats") or []][:len(olds)]
            ats += [float(p.get("at") or old["created_at"])] * (len(olds) - len(ats))
            fresh = max(1, min(int(p.get("count") or 1), len(olds)))  # 前 fresh 句是新到的，后面是通知自带的前文：新的一句只排进新到的那段
            i = min(next((k for k, a in enumerate(ats) if at >= a), len(olds)), fresh)
            lines, ats = olds[:i] + [line] + olds[i:], ats[:i] + [at] + ats[i:]
            refs = list(dict.fromkeys(f["refs"] + loads_obj(old["refs"], [])))[:20]
            newest = {**payload} if i == 0 else {k: v for k, v in payload.items() if k not in ("obs_id", "body", "actor")}
            with self.db.write() as c:
                c.execute("UPDATE proactive_triggers SET title=?, detail=?, refs=?, payload=? WHERE trigger_id=?",
                          ((f["title"] if i == 0 else old["title"])[:200], "\n".join(f"- {x}" for x in lines[:8])[:2000], json.dumps(refs),
                           json.dumps({**p, **newest, "at": max(at, float(p.get("at") or 0)), "ats": ats[:8], "count": int(p.get("count") or 1) + 1},
                                      ensure_ascii=False), old["trigger_id"]))
        else:
            key = f"ev:{ev['obs_id']}" + (f":replay:{int(now() * 1000)}" if ev.get("replay") else "")
            tr._insert_trigger("event", key, origin, f["title"], f["detail"], f["refs"], None, f["subtype"], {**payload, "at": at, "ats": [at], "count": 1})
        tr.kick(float(tr.tpol("event_debounce_seconds", 15)))
