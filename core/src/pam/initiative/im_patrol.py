# 消息巡检（im-patrol，docs/design/im-patrol.md）：消息是巡检的重点。整个功能挂在模块 im_patrol 下（默认开），policies/im_patrol.toml enabled=false 热关。
# 1. 每轮巡检（proactive_ledger.heartbeat，定时巡检）把最近收到的私聊、群聊、短信过一遍：到的时候没判过的（手机离线后补报的、晚到的、副屏读到的）
#    补成 kind=event 触发（payload.patrol），走和刚到的消息同一套判断与出口（proactive_events.EventTriggers.on_event → _judge）；
#    这个会话之后有更晚的判过、他之后自己回过的不补。银行营销、正常动账照 KIND_RULES["event"] 不出声。
# 2. 补漏：某个 App 一直只发「你收到了一条消息」（inbox.CONTENTLESS）→ 主聊天说一次去哪里打开「通知显示消息详情」，每个 App 只说一次，
#    数据源页常驻显示；副屏读到的常用会话设了免打扰 → 说一次。读不出免打扰的不管。
# 3. 主动读未读的安排（RPC im_patrol.plan，手机每轮先问）：间隔、安静时段、读哪些 App、微信只在主屏补读的条件。
# 4. 去重（drop_seen）：通知里见过的同一句，副屏在会话列表里、读屏在会话页上又读到时不再入库（几边互相都一样）。
from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ..base import design, locale as i18n
from ..conf import switches
from . import proactive_settings as ps
from ..store.db import now
from ..ingest.inbox import IM_PACKAGES, row_event
from .proactive_events import event_fields
from ..base.rpc_base import Route

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.im_patrol")

DOMAIN = MODULE = "im_patrol"
CURSOR = "im_patrol.cursor"  # kv：巡检看到哪一条（observations.created_at）
CONTENTLESS = "im_patrol.contentless"  # kv：{包: {app, count, first, last}}：连着几条不带内容的通知（中间来过一条带内容的就清掉）
MUTED = "im_patrol.muted"  # kv：{包\t会话: {app, conv, days[], last}}：副屏读到的、设了免打扰的会话最近哪几天有新消息
HINTED = "im_patrol.hinted"  # kv：{contentless:包 / muted:包\t会话: at}：说过一次就不再说
SIDES = ("android.notifications", "android.app_watch", "android.screen")  # 同一句消息可能从这几边进来，入库前互相去重
SELF = ("我", "Me", "me")  # 通知里他自己回的那句（MessagingStyle 的发言人）
_PUNCT = re.compile(r"[\s\u3000，。,.!！?？:：…~～\"'“”‘’（）()\[\]【】]+")


def pol() -> design.Policy:
    return design.policy(DOMAIN)


def _j(s: Any, default: Any) -> Any:
    try:
        v = json.loads(s) if isinstance(s, str) and s else s
    except ValueError:
        return default
    return v if isinstance(v, type(default)) else default


def _norm(s: Any) -> str:
    return _PUNCT.sub("", str(s or "")).lower()


def _covers(a: str, b: str) -> bool:
    """同一句话的两种样子：通知里是全文、会话列表里是截断的预览（可能带「…」），短的是长的开头就算同一句。"""
    if not a or not b:
        return False
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    return len(short) >= 2 and long_.startswith(short)


def mine(e: dict) -> bool:
    return e.get("direction") == "out" or str(e.get("actor") or "") in SELF


def _same_line(a: dict, b: dict) -> bool:
    """两边记的是不是同一句：正文互为开头（预览截断），或者一边把发言人拼进了正文（群聊通知「发言人: 话」、前面还可能带「[2条]」），另一边是分开的。"""
    ab, bb = _norm(a.get("body")), _norm(b.get("body"))
    if _covers(ab, bb):
        return True
    for x, xb, yb in ((a, ab, bb), (b, bb, ab)):
        full = _norm(x.get("actor")) + xb
        if len(full) > len(xb) and yb.endswith(full) and len(yb) - len(full) <= 8:
            return True
    return False


def drop_seen(db, src: str, obs: list[dict]) -> list[dict]:
    """一批 notifications / app_watch / screen 观察里，别的几边 dedup_window_hours 内已经入过库的同一会话同一句话去掉。"""
    others = tuple(s for s in SIDES if s != f"android.{src}")
    hours = float(pol().get("dedup_window_hours", 48))
    out: list[dict] = []
    for o in obs:
        ev = o.get("event") or {}
        pkg, conv, body = str(ev.get("package") or ""), str(ev.get("conversation") or ""), _norm(ev.get("body"))
        if ev.get("cls") != "message" or not pkg or not conv or not body:
            out.append(o)
            continue
        at = float(o.get("observed_at") or now())
        rows = db.all(f"SELECT source, event FROM observations WHERE source IN ({','.join('?' * len(others))}) AND event_class='message' "
                      "AND COALESCE(observed_at, created_at)>=? AND event LIKE ?", (*others, at - hours * 3600, f'%"package": "{pkg}"%'))
        hit = next((r["source"] for r in rows if (e := _j(r["event"], {})) and str(e.get("conversation") or "") == conv and _same_line(e, ev)), None)
        if hit:
            log.info("im_patrol: %s 里已经有这一句（%s），%s 这条不再入库", hit, pkg, src)
            continue
        out.append(o)
    return out


class ImPatrol:
    def __init__(self, app: "App"):
        self.app = app
        self.db = app.db
        ib = getattr(app, "inbox", None)
        if ib is not None:
            ib.on(self.on_event)

    def on(self) -> bool:
        mods = getattr(self.app, "modules", None)
        return (mods is None or mods.enabled(MODULE)) and bool(pol().get("enabled", True)) and switches.on("im_patrol")

    def _local(self, t: float) -> datetime:
        return datetime.fromtimestamp(t, ps.tz(self.app))

    # ---------- 1. 每轮巡检补看 ----------
    def patrol(self) -> dict:
        """巡检一轮：created_at 在上次之后、observed_at 在 window_hours 之内的消息，到的时候没进过触发的补成触发。返回 {seen, queued, skipped}。"""
        if not self.on():
            return {"skipped": "off"}
        tr = getattr(self.app, "proactive", None)
        if tr is None:
            return {"skipped": "no_triggers"}
        t = now()
        cur = self.db.kv_get(CURSOR)
        if cur is None:  # 第一次：从现在看起，不把装好之前回填的旧通知翻出来
            self.db.kv_set(CURSOR, str(t))
            return {"seen": 0, "queued": 0, "skipped": "first_round"}
        p = pol()
        since = t - float(p.get("patrol.window_hours", 24)) * 3600
        classes = [str(x) for x in p.get("patrol.classes", ["message"])]
        rows = self.db.all(f"SELECT o.*, b.text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE o.created_at>? AND o.created_at<=? AND COALESCE(o.observed_at, o.created_at)>=? "
                           f"AND o.event_class IN ({','.join('?' * len(classes))}) ORDER BY COALESCE(o.observed_at, o.created_at), o.id",
                           (float(cur), t, since, *classes))
        self.db.kv_set(CURSOR, str(t))
        if not rows:
            return {"seen": 0, "queued": 0}
        # 每一轮最多补 max_per_round 个会话：没轮到的留在窗口里等下一轮，游标不越过它们（以前一律推到 t，没轮到的会话永远不再被补看）
        evs = [row_event(r) for r in rows]
        replied: dict[str, float] = {}  # 会话 → 他最后一次自己回的时刻
        for e in evs:
            if mine(e):
                o = event_fields(e)["origin"]
                replied[o] = max(replied.get(o, 0.0), float(e.get("observed_at") or e["created_at"]))
        todo: dict[str, list[dict]] = {}
        for e in evs:
            if mine(e) or e.get("contentless") or not (e.get("body") or e.get("text")):
                continue
            o, at = event_fields(e)["origin"], float(e.get("observed_at") or e["created_at"])
            if replied.get(o, 0.0) >= at or self._judged(e["obs_id"], o, float(e["created_at"])):
                continue
            todo.setdefault(o, []).append(e)
        cap = int(p.get("patrol.max_per_round", 6))
        ranked = sorted(todo.items(), key=lambda kv: -float(kv[1][-1].get("observed_at") or 0))
        picked = ranked[:cap]
        if len(ranked) > cap and tr.enabled() and tr.kind_on("event"):  # 触发那头关着时补不进去，照旧往前走，免得每轮都卡在同几个会话上
            floor = min(float(e["created_at"]) for _o, es in ranked[cap:] for e in es)
            self.db.kv_set(CURSOR, str(max(float(cur), floor - 1e-6)))
        for _o, es in picked:
            for e in es:
                tr.events.on_event({**e, "patrol": True})
        n = sum(len(es) for _o, es in picked)
        if picked:
            log.info("im_patrol: 补看 %d 个会话 %d 条", len(picked), n)
        return {"seen": len(rows), "queued": n, "conversations": len(picked), "dropped": max(0, len(todo) - cap)}

    def _judged(self, obs_id: str, origin: str, created_at: float) -> bool:
        """这一条进过触发，或者这个会话在它到了之后又判过（更晚的那次已经带着它当上下文）。"""
        return self.db.one("SELECT 1 FROM proactive_triggers WHERE kind='event' AND (refs LIKE ? OR (origin=? AND created_at>=?)) LIMIT 1",
                           (f'%"obs:{obs_id}"%', origin, created_at)) is not None

    # ---------- 2. 补漏：不带内容的通知、免打扰的常用会话 ----------
    def on_event(self, ev: dict) -> None:
        if ev.get("replay") or not self.on():
            return
        pkg = str(ev.get("package") or "")
        if ev.get("source") == SIDES[0] and pkg:
            self._track_contentless(pkg, str(ev.get("app") or pkg), bool(ev.get("contentless")), float(ev.get("observed_at") or now()))
        if ev.get("source") == SIDES[1] and ev.get("muted") and pkg and ev.get("conversation"):
            self._track_muted(pkg, str(ev.get("app") or pkg), str(ev["conversation"]), float(ev.get("observed_at") or now()))

    def _track_contentless(self, pkg: str, app_name: str, hidden: bool, at: float) -> None:
        if pkg not in IM_PACKAGES:
            return
        st = _j(self.db.kv_get(CONTENTLESS), {})
        if not hidden:
            if pkg in st:  # 带内容的来了：他已经打开了（或只是部分会话不显示），从头数
                st.pop(pkg)
                self.db.kv_set(CONTENTLESS, json.dumps(st, ensure_ascii=False))
            return
        c = st.get(pkg) or {"app": app_name, "count": 0, "first": at}
        c.update(count=int(c.get("count") or 0) + 1, last=at, app=app_name)
        st[pkg] = c
        self.db.kv_set(CONTENTLESS, json.dumps(st, ensure_ascii=False))
        self._hint_contentless(pkg, app_name)  # 第一条就说（N-01，原来要连着 3 条）；每个 App 只说一次

    def where(self, pkg: str, app_name: str) -> str:
        if i18n.effective(self.app) == "en":
            if pkg in ("org.telegram.messenger", "org.telegram.messenger.web"):
                return "Turn on message previews for chats and groups in Telegram › Settings › Notifications and Sounds"
            if pkg in ("com.tencent.mm", "com.tencent.wework"):
                return f"Turn on message previews in {app_name} › Me › Settings › Message Notifications"
            return f"Turn on message previews in the notification settings for {app_name}"
        w = pol().get("contentless.where", {}) or {}
        return str(w.get(pkg) or w.get("default") or "在「{app}」的设置里找「通知」，打开「通知显示消息详情」").replace("{app}", app_name)

    def _hint_contentless(self, pkg: str, app_name: str) -> None:
        key = f"contentless:{pkg}"
        hinted = _j(self.db.kv_get(HINTED), {})
        if key in hinted:
            return
        ex = getattr(self.app, "proactive_exits", None)
        if ex is None:
            return
        en = i18n.effective(self.app) == "en"
        it = ex.post(exit="notice", seen=f"{app_name} notifications hide the sender and message." if en else f"{app_name} 的通知不显示发件人和消息内容。",
                     did=self.where(pkg, app_name) + ("." if en else "。"),
                     button=ex.program_button("fix"), topic=key, kind="im_hint", payload={"open": "settings.data_sources", "package": pkg})
        if it is not None:  # 主动消息模块关着时没出去，下次再说
            hinted[key] = now()
            self.db.kv_set(HINTED, json.dumps(hinted, ensure_ascii=False))

    def _track_muted(self, pkg: str, app_name: str, conv: str, at: float) -> None:
        p = pol()
        lookback = float(p.get("muted.lookback_days", 14))
        k = f"{pkg}\t{conv}"
        st = _j(self.db.kv_get(MUTED), {})
        day = self._local(at).strftime("%Y-%m-%d")
        floor = self._local(now() - lookback * 86400).strftime("%Y-%m-%d")
        c = st.get(k) or {"app": app_name, "conv": conv, "days": []}
        c["days"] = sorted({d for d in [*c.get("days", []), day] if d >= floor})
        c["last"] = at
        st[k] = c
        # 只留最近还在读到的：超过 lookback 没再见过的会话丢掉，kv 不越长越大
        st = {kk: v for kk, v in st.items() if float(v.get("last") or 0) >= now() - lookback * 86400}
        self.db.kv_set(MUTED, json.dumps(st, ensure_ascii=False))
        if len(c["days"]) >= int(p.get("muted.min_days", 3)):
            self._hint_muted(pkg, app_name, conv)

    def _hint_muted(self, pkg: str, app_name: str, conv: str) -> None:
        key = f"muted:{pkg}\t{conv}"
        hinted = _j(self.db.kv_get(HINTED), {})
        if key in hinted:
            return
        ex = getattr(self.app, "proactive_exits", None)
        if ex is None:
            return
        en = i18n.effective(self.app) == "en"
        it = ex.post(exit="notice", seen=(f"“{conv}” in {app_name} is muted and has been active lately." if en
                                         else f"{app_name} 里的「{conv}」设了免打扰，最近常有新消息。"),
                     did=(f"To get alerts, open the chat in {app_name} and turn notifications back on." if en
                          else f"想及时收到提醒，可以在 {app_name} 的会话设置里关掉「消息免打扰」。"),
                     button=ex.program_button("fix"), topic=f"muted:{conv}"[:40], kind="im_hint", payload={"open": "settings.data_sources", "package": pkg})
        if it is not None:
            hinted[key] = now()
            self.db.kv_set(HINTED, json.dumps(hinted, ensure_ascii=False))

    def notes(self, source: str) -> list[str]:
        """数据源页这一源下面常驻的几行状态（sources.list 的 notes）。"""
        if not self.on():
            return []
        p = pol()
        en = i18n.effective(self.app) == "en"
        if source == SIDES[0]:
            return [(f"{c.get('app') or k} notifications hide message previews. " if en else f"{c.get('app') or k} 的通知不显示消息内容。")
                    + self.where(k, str(c.get('app') or k))
                    for k, c in _j(self.db.kv_get(CONTENTLESS), {}).items() if int(c.get("count") or 0) >= 1]
        if source == SIDES[1]:
            d = int(p.get("muted.min_days", 3))
            return [(f"“{c.get('conv')}” in {c.get('app')} is muted and has been active lately." if en
                     else f"「{c.get('conv')}」（{c.get('app')}）设了免打扰，常有新消息")
                    for c in _j(self.db.kv_get(MUTED), {}).values() if len(c.get("days") or []) >= d]
        return []

    # ---------- 3. 主动读未读的安排 ----------
    def plan(self) -> dict:
        """手机每轮先问：读不读、多久一轮、现在是不是安静时段、读哪些 App、微信主屏补读的条件、锁屏时怎么办。
        后台功能总开关 features.im_read 关着也回 enabled=false（只停手机读未读，巡检照常）。"""
        if not self.on() or not switches.on("im_read"):
            return {"enabled": False}
        p = pol()
        t = ps.now_local(self.app)
        quiet = bool(p.get("read.skip_quiet_hours", False)) and ps.in_quiet(t)  # 默认安静时段照读：安静只压通知
        start, end, _learned = ps.effective_quiet()
        wx = p.get("read.wechat", {}) or {}
        return {"enabled": True, "interval_s": int(float(p.get("read.interval_minutes", 60)) * 60),
                "in_quiet": quiet, "quiet_until_ms": int(ps.quiet_end_after(t).timestamp() * 1000) if quiet else None,
                "quiet": {"start": start, "end": end} if ps.quiet_window() else None,
                "apps": [str(x) for x in p.get("read.apps", [])],
                "when_locked": str(p.get("read.when_locked", "auto")),
                "lock_fail_backoff_s": int(float(p.get("read.lock_fail_backoff_hours", 168)) * 3600),
                "wechat": {"enabled": bool(wx.get("enabled", True)), "idle_s": int(float(wx.get("idle_minutes", 5)) * 60),
                           "need_charging": bool(wx.get("need_charging", True)), "min_interval_s": int(float(wx.get("min_interval_minutes", 60)) * 60),
                           "confirm_backoff_s": int(float(wx.get("confirm_backoff_hours", 24)) * 3600)}}


def routes(app) -> "list[Route]":
    async def plan(p, conn):
        from ..base.rpc_base import RpcError

        ip = getattr(app, "im_patrol", None)
        if ip is None:
            raise RpcError("unavailable", "Message checks are unavailable." if i18n.effective(app) == "en" else "暂时无法检查消息。")
        return ip.plan()

    return [Route("im_patrol.plan", plan, owner="U19-proactive", kind="read")]
