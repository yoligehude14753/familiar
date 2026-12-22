# 输入来源健康（FAMILIAR 主动性设计 §2「输入要被监控」）：每个来源的「上次收到时间」= ingest_sources.last_synced_at（每批上报都会刷新，哪怕全被滤掉），
# 「预期间隔」按来源类型给默认（DEFAULTS），sources.health.set 可逐源改（0 = 不监控）。超时先自愈，自愈不了在主聊天说一次，恢复后静默清掉。
# 自愈：安卓源调手机命令 datasource.heal（重绑通知监听、重挂采集器、补扫、把持久队列补传），手机回每源 ok / 原因 / 修复入口；
#       Mac 源先 ingest.status 看开关和权限，没问题就发 ingest.sync_requested 让它补同步（照 Muse 的 forward sync + reconcile）。
# 判定：自愈后再等 HEAL_WAIT_S 仍没数据——端上说一切正常 = 真的安静（夜里没通知），过一个预期间隔再看，不出声；端上说坏了 / 设备没连上 = 说一次。
# 用法：gateway 起 loop(app, stop)；RPC sources.health / sources.health.set / sources.health.check（ingest 模块）。状态存 kv source_health。
from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ..conf import switches
from ..base.rpc_base import Route
from ..initiative import restraint

if TYPE_CHECKING:
    from ..app import App
    from ..store.events import EventBus
    from ..store.db import DB

log = logging.getLogger("pam.source_health")
KV = "source_health"
CHECK_EVERY_S = 600
FIRST_CHECK_S = 180  # Core 刚起来：等设备重连、补传完再查
HEAL_WAIT_S = 1800
RECHECK_BROKEN_S = 6 * 3600  # 说过之后仍不时悄悄再修一次
HEAL_CMD = "datasource.heal"
PEER_ACTIVE_S = 1800  # 同一台设备上别的来源这么久内还在入库，就说明设备在线、链路是通的
# 这条通知的记账档：restraint 的 _COUNTED 把 urgent / high 排除在预算之外，所以它必须留在这两档之外——
# 通知先过 check 里的 hold(urgent=False)，超预算 / 安静时段先存着，发出去算一条用量（与 proactive_deliver 的 "regular" 同一档）。
PRIORITY = "regular"
H = 3600
# 预期间隔（秒）。按事情多久该来一次定：通知一天里不会断几个小时；短信、相册、通话、日程本身稀疏；位置只在挪动 500 米时报
DEFAULTS: dict[str, int] = {
    "android.notifications": 4 * H, "android.location": 12 * H, "android.sms": 48 * H, "android.photos": 72 * H,
    "android.call_log": 72 * H, "android.calendar": 7 * 24 * H,
    "android.app_watch": 24 * H,  # 副屏巡视每轮都报一条 round（推迟、没 shell 也报），平时最长 12 小时一轮
    "mac.fs": 24 * H, "mac.safari_history": 24 * H, "mac.chrome_history": 24 * H, "mac.edge_history": 24 * H,
    "mac.arc_history": 24 * H, "mac.brave_history": 24 * H, "mac.mail": 48 * H, "mac.imessage": 72 * H,
}
LABELS = {
    "notifications": ("通知", "notifications"), "sms": ("短信", "SMS"), "photos": ("相册", "photos"), "call_log": ("通话记录", "call log"),
    "calendar": ("日程", "calendar"), "location": ("位置", "location"), "contacts": ("通讯录", "contacts"), "fs": ("文件", "files"),
    "mail": ("邮件", "mail"), "imessage": ("iMessage", "iMessage"), "eventkit_calendar": ("日历", "calendar"), "screen": ("屏幕", "screen"),
    "app_watch": ("订单与未读会话", "orders and unread chats"), "recordings": ("录音", "recordings"), "videos": ("视频", "videos"),
}
DEVICE = {"android": ("手机", "phone"), "ios": ("iPhone", "iPhone"), "macos": ("Mac", "Mac")}
WHY = {
    "permission": ("Familiar 的权限被关了", "Familiar lost the permission"),
    "listener": ("通知监听没在运行，重启也没起来", "the notification listener isn't running and didn't restart"),
    "old_client": ("手机上的 Familiar 版本旧，修不了", "the Familiar app on the phone is too old to repair it"),
    "unavailable": ("Mac 上缺权限或这台 Mac 没有它", "it's missing a permission on the Mac"),
    "no_reply": ("设备没回应", "the device didn't respond"),
    "consent": ("Familiar 的「设备通知」读取被关了", "reading device notifications is switched off in Familiar"),
    "shell": ("手机助手（无线调试配对）没连上，后台看不了订单和未读会话", "the phone helper (wireless debugging pairing) isn't connected, so orders and unread chats can't be checked"),
}
HOW = {
    "notification_access": ("到 设置 › 通知使用权 里给 Familiar 打开", "turn Familiar on in Settings › Notification access"),
    "notification_toggle": ("到 设置 › 通知使用权 里把 Familiar 关掉再打开", "turn Familiar off and on again in Settings › Notification access"),
    "device_notifications": ("在手机 Familiar 的 设置 › 服务 › 设备通知 里重新开启", "turn it back on in Familiar on the phone under Settings › Services › Device notifications"),
    "app_permissions": ("到 设置 › 应用 › Familiar › 权限 里打开", "allow it in Settings › Apps › Familiar › Permissions"),
    "mac_permissions": ("在 Mac 的 系统设置 › 隐私与安全性 里给 Familiar 打开", "allow Familiar in System Settings › Privacy & Security on the Mac"),
    "update_app": ("更新手机上的 Familiar", "update Familiar on the phone"),
    "phone_helper": ("在手机 Familiar 的权限页点「无线调试配对（后台操作手机）」重新连一下（手机重启后要连一次）；"
                     "如果手机现在没连 Wi-Fi（只用流量），回到 Wi-Fi 后会自己连回来，想以后断 Wi-Fi 也不停，在开发者选项里打开「USB 调试」（不用插线）",
                     "reconnect it from \u201cWireless debugging pairing\u201d on the Familiar permissions page on the phone (needed again after a reboot); "
                     "if the phone is off Wi-Fi (mobile data only) it reconnects by itself when Wi-Fi is back, and turning on USB debugging in Developer options (no cable needed) keeps it running without Wi-Fi"),
}


def label(source: str, lang: str = "zh") -> str:
    name = source.split(".", 1)[-1]
    if name.endswith("_history"):
        return "浏览记录" if lang != "en" else "browsing history"
    zh, en = LABELS.get(name, (name, name))
    return en if lang == "en" else zh


def _ago(s: float, lang: str) -> str:
    h = max(1, int(s // H))
    if h >= 48:
        return f"{h // 24} days" if lang == "en" else f"{h // 24} 天"
    return f"{h} hours" if lang == "en" else f"{h} 小时"


class SourceHealth:
    def __init__(self, app: "App", db: "DB", bus: "EventBus"):
        self.app = app
        self.db = db
        self.bus = bus
        self._warned_peers: set[str] = set()

    # ---------- 状态 ----------
    def _load(self) -> dict:
        try:
            d = json.loads(self.db.kv_get(KV) or "{}")
        except ValueError:
            d = {}
        return d if isinstance(d, dict) else {}

    def _save(self, d: dict) -> None:
        self.db.kv_set(KV, json.dumps({k: v for k, v in d.items() if v}, ensure_ascii=False, sort_keys=True) if d else None)

    def expected(self, source: str, st: dict | None = None) -> int:
        st = st if st is not None else self._load().get(source) or {}
        v = st.get("expected_s")
        return int(v) if isinstance(v, int) else DEFAULTS.get(source, 0)

    def set_expected(self, source: str, expected_s: int | None) -> dict:
        d = self._load()
        st = dict(d.get(source) or {})
        st.pop("expected_s", None)
        if expected_s is not None:
            st["expected_s"] = int(expected_s)
        d[source] = st
        self._save(d)
        return self.view(source)

    def _lang(self) -> str:
        from ..base import locale

        try:
            return locale.effective(self.app)
        except AttributeError:
            return "zh"

    @staticmethod
    def peers_active(rows: list[dict], r: dict, t: float) -> list[str]:
        """同一平台上、除自己外最近 PEER_ACTIVE_S 内还在入库的来源。本源很久没数据而它们在入库 = 设备在线、问题在本源（例如通知被设置挡住）。"""
        return sorted(x["source"] for x in rows if x["platform"] == r["platform"] and x["source"] != r["source"]
                      and x.get("last_synced_at") and t - x["last_synced_at"] < PEER_ACTIVE_S)

    def _rows(self) -> list[dict]:
        return self.app.ingest.sources()

    def _row_state(self, r: dict, st: dict, t: float, peers: list[str] | None = None) -> dict:
        sid, exp, last = r["source"], self.expected(r["source"], st), r.get("last_synced_at")
        out: dict[str, Any] = {"source": sid, "platform": r["platform"], "label": label(sid, self._lang()), "expected_s": exp,
                               "default_expected_s": DEFAULTS.get(sid, 0), "last_at": int(last * 1000) if last else None, "reason": None, "fix": None}
        heal = st.get("heal") or {}
        watch = (r.get("cursor") or {}).get("watch") or {}
        if not self.app.ingest.on() or not r["read_enabled"] or not r["sync_enabled"] or heal.get("reason") == "disabled":
            state = "off"
        elif not exp:
            state = "unmonitored"
        elif r.get("state") == "unavailable" and watch.get("reason"):  # 端上明说这一类做不了（没有 shell 通道）：不算断，写明原因
            state = "unavailable"
            out["reason"] = str(watch["reason"])[:200]
        elif not last or not (r.get("items_count") or watch):
            state = "waiting"  # 还没收到过：多半没授权或刚装，不算断
        elif t - last < exp:
            state = "ok"
        elif st.get("noticed_at") or (heal and heal.get("ok") is False and t - st.get("heal_at", t) >= HEAL_WAIT_S):
            state = "broken"
        elif st.get("heal_at"):
            state = "healing"
        elif st.get("quiet_until", 0) > t:
            state = "quiet"
        else:
            state = "stale"
        if state in ("broken", "healing", "stale", "quiet") and last:
            out["overdue_s"] = int(t - last)
            if peers:
                out["peers_active"] = peers  # 可观测信号：本源超时、同设备其它源在入库
        if heal.get("ok") is False and state != "unavailable":
            out["reason"], out["fix"] = heal.get("reason"), heal.get("fix")
        out["state"] = state
        out["noticed"] = bool(st.get("noticed_at"))
        return out

    def view(self, source: str, t: float | None = None) -> dict:
        r = self.app.ingest.get_source(source)
        if r is None:
            return {"source": source, "state": "unregistered", "expected_s": self.expected(source), "default_expected_s": DEFAULTS.get(source, 0)}
        t = t or time.time()
        return self._row_state(r, self._load().get(source) or {}, t, self.peers_active(self._rows(), r, t))

    def status(self, t: float | None = None) -> list[dict]:
        t, d = t or time.time(), self._load()
        rows = self._rows()
        return [self._row_state(r, d.get(r["source"]) or {}, t, self.peers_active(rows, r, t)) for r in rows if r["platform"] in DEVICE]

    # ---------- 巡检 ----------
    async def check(self, t: float | None = None) -> dict:
        """查一遍：超时的先自愈，等过 HEAL_WAIT_S 还没数据再判；要说的按设备合成一条发主聊天。返回本次 {healed, noticed}。"""
        t = t or time.time()
        if not self.app.ingest.on():
            return {"healed": [], "noticed": []}
        d = self._load()
        to_heal: dict[str, list[str]] = {}
        to_notice: dict[str, list[tuple[str, dict, float]]] = {}
        rows = self._rows()
        for r in rows:
            sid, plat = r["source"], r["platform"]
            if plat not in DEVICE:
                continue
            st = dict(d.get(sid) or {})
            exp, last = self.expected(sid, st), r.get("last_synced_at")
            beats = bool((r.get("cursor") or {}).get("watch"))  # 副屏巡视：没读到变化也每轮报一条 round，有心跳就监控
            if not exp or not last or not (r.get("items_count") or beats) or not r["read_enabled"] or not r["sync_enabled"]:
                if any(k != "expected_s" for k in st):
                    d[sid] = {k: v for k, v in st.items() if k == "expected_s"}
                continue
            if t - last < exp:  # 有数据了：恢复，之前说过的也不再提
                self._warned_peers.discard(sid)
                d[sid] = {k: v for k, v in st.items() if k == "expected_s"}
                continue
            heal_at, heal = st.get("heal_at"), st.get("heal") or {}
            peers = self.peers_active(rows, r, t)
            if peers and sid not in self._warned_peers:  # 同设备其它源在入库、本源早该来却没来：每个源每次进程只警告一次，不刷屏
                self._warned_peers.add(sid)
                log.warning("source health: %s 已 %d 分钟没数据，同设备 %s 仍在入库（设备在线，问题多半在本源的开关 / 同意 / 监听）", sid, int((t - last) // 60), ",".join(peers))
            if st.get("noticed_at"):
                if not heal_at or t - heal_at >= max(exp, RECHECK_BROKEN_S):
                    to_heal.setdefault(plat, []).append(sid)
                elif heal.get("ok") is True and t - heal_at >= HEAL_WAIT_S:
                    st["quiet_until"] = t + exp
            elif st.get("quiet_until", 0) > t:
                pass
            elif not heal_at:
                to_heal.setdefault(plat, []).append(sid)
            elif t - heal_at >= HEAL_WAIT_S:
                if heal.get("ok") is True or heal.get("reason") == "disabled":  # 端上一切正常：真的没新东西，过一个间隔再看
                    st.pop("heal_at", None), st.pop("heal", None)
                    st["quiet_until"] = t + exp
                elif heal.get("reason") == "offline" and self._online(plat):  # 等的时候又连上了：重新修
                    to_heal.setdefault(plat, []).append(sid)
                else:
                    to_notice.setdefault(plat, []).append((sid, heal, last))
            d[sid] = st
        healed = []
        for plat, sids in to_heal.items():
            res = await self._heal(plat, sids)
            for sid in sids:
                st = dict(d.get(sid) or {})
                st.pop("quiet_until", None)
                st["heal_at"], st["heal"] = t, res.get(sid) or {"ok": False, "reason": "no_reply"}
                d[sid] = st
                healed.append(sid)
        noticed = []
        for plat, entries in to_notice.items():
            # Keep the failed heal pending so the next check can retry or discard it if the source recovers.
            if restraint.hold(self.app) or not self._notice(plat, entries, t):
                continue
            for sid, _h, _l in entries:
                d[sid] = {**(d.get(sid) or {}), "noticed_at": t}
                noticed.append(sid)
        self._save(d)
        if healed or noticed:
            log.info("source health: healed=%s noticed=%s", healed, noticed)
        return {"healed": healed, "noticed": noticed}

    def _nodes(self, plat: str, command: str | None = None) -> list[dict]:
        nodes = getattr(self.app, "nodes", None)
        return nodes.candidates(plat, command) if nodes is not None else []

    def _online(self, plat: str) -> bool:
        return bool(self._nodes(plat))

    async def _heal(self, plat: str, sids: list[str]) -> dict[str, dict]:
        """返回 {源: {ok, reason?, fix?}}；ok=True 只说明端上能收，不保证有新数据。"""
        if not self._online(plat):
            return {s: {"ok": False, "reason": "offline"} for s in sids}
        try:
            if plat == "ios":  # iPhone 后台不常驻：没有自愈命令，请它下次醒来时补传
                return self._heal_ios(sids)
            return await (self._heal_android(sids) if plat == "android" else self._heal_mac(sids))
        except Exception as e:  # noqa: BLE001  修不了就当没回应，等下一步判
            log.warning("source heal %s %s: %s", plat, sids, e)
            return {s: {"ok": False, "reason": "no_reply"} for s in sids}

    async def _heal_android(self, sids: list[str]) -> dict[str, dict]:
        nodes = self._nodes("android", HEAL_CMD)
        if not nodes:
            return {s: {"ok": False, "reason": "old_client", "fix": "update_app"} for s in sids}
        names = [s.split(".", 1)[1] for s in sids]
        r = await self.app.nodes.invoke(nodes[0]["node_id"], HEAL_CMD, {"sources": names})
        got = ((r or {}).get("result") or {}).get("sources") or {} if (r or {}).get("ok") else {}
        out = {}
        for s, n in zip(sids, names):
            g = got.get(n) if isinstance(got.get(n), dict) else None
            out[s] = ({"ok": bool(g.get("ok")), **{k: str(g[k])[:120] for k in ("reason", "fix") if g.get(k)}} if g
                      else {"ok": False, "reason": "no_reply"})
            if out[s].get("reason") == "listener":
                out[s]["fix"] = "notification_toggle"
        return out

    def _heal_ios(self, sids: list[str]) -> dict[str, dict]:
        from . import SYNC_REQUESTED

        for s in sids:
            self.bus.emit(SYNC_REQUESTED, {"source": s, "platform": "ios"})
        return {s: {"ok": True} for s in sids}

    async def _heal_mac(self, sids: list[str]) -> dict[str, dict]:
        from . import SYNC_REQUESTED

        nid = self._nodes("macos", "ingest.status")
        listed: dict[str, dict] = {}
        if nid:
            r = await self.app.nodes.invoke(nid[0]["node_id"], "ingest.status", {})
            for x in ((r or {}).get("result") or {}).get("sources") or []:
                if isinstance(x, dict) and x.get("core_source"):
                    listed[x["core_source"]] = x
        out = {}
        for s in sids:
            x = listed.get(s)
            if x is not None and x.get("enabled") is False:
                out[s] = {"ok": False, "reason": "disabled"}
            elif x is not None and x.get("available") is False:
                out[s] = {"ok": False, "reason": "unavailable", "fix": "mac_permissions"}
            elif x is not None and x.get("last_error"):
                out[s] = {"ok": False, "reason": str(x["last_error"])[:120]}
            else:
                self.bus.emit(SYNC_REQUESTED, {"source": s, "platform": "macos"})
                out[s] = {"ok": True}
        return out

    # ---------- 告诉用户 ----------
    def _notice(self, plat: str, entries: list[tuple[str, dict, float]], t: float) -> bool:
        agent = getattr(self.app, "agent", None)
        if agent is None:
            return False
        lang = self._lang()
        en = lang == "en"
        dev = DEVICE[plat][1 if en else 0]
        offline = [(s, last) for s, h, last in entries if h.get("reason") == "offline"]
        broken = [(s, h, last) for s, h, last in entries if h.get("reason") != "offline"]
        parts: list[str] = []
        if offline:
            since = self._since(plat, min(last for _s, last in offline))
            names = ("、" if not en else ", ").join(label(s, lang) for s, _ in offline)
            ago = _ago(t - min(last for _s, last in offline), lang)
            if en:
                parts.append(f"Familiar on your {dev} hasn't been connected since {since}, so {names} haven't come through for {ago}. "
                             + ("The phone keeps them and sends them once it reconnects. Open Familiar on the phone to check the connection; "
                                "if a different build got installed, switch back to the regular one." if plat == "android"
                                else f"Open Familiar on the {dev} and it will catch up."))
            else:
                parts.append(f"{dev}上的 Familiar 从 {since} 起没连上，{names}已经 {ago} 没传过来。"
                             + ("手机上会先存着，连上后自动补传。打开手机上的 Familiar 看看连接；装过别的版本的话换回正式版。" if plat == "android"
                                else f"打开 {dev} 上的 Familiar 就会接着更新。"))
        fixes = []
        for s, h, last in broken:
            reason, fix = h.get("reason") or "", h.get("fix")
            why = WHY.get(reason, (reason, reason))[1 if en else 0] or ("unknown" if en else "原因不明")
            how = HOW.get(fix or "", ("", ""))[1 if en else 0]
            ago = _ago(t - last, lang)
            if en:
                parts.append(f"{label(s, lang).capitalize()} from your {dev}: nothing for {ago}, and I couldn't fix it ({why})." + (f" To restore it, {how}." if how else ""))
            else:
                parts.append(f"{dev}的{label(s, lang)}已经 {ago} 没收到，自己修不好：{why}。" + (f"恢复办法：{how}。" if how else ""))
            if fix:
                fixes.append({"source": s, "fix": fix})
        meta: dict[str, Any] = {"source": "system", "route": "in_app"}
        if fixes:
            meta["source_fix"] = {"platform": plat, "fixes": fixes}
        session_store = agent.app.session_store
        # 要不要说已由 check 里的 hold 同步判过（那一道是 urgent=False：预算与安静时段都算它）；这里把这一条记进**同一份预算**
        # （先占位、发完写上消息 id），所以 reserve 的 urgent=True 只是「别再拦一次」，不是「这条紧急」。
        # 它是一条 system 通知（meta.source=system、outlet 在 OUTLET_NO_CATEGORY）：类别照实写 system，设置页与基线才分得开；
        # priority 必须留在**计数档**——restraint 的 _COUNTED 排除 urgent / high，写成 urgent 这条通知就不再吃预算（基线那两条
        # 「超预算 / 安静时段先存着、发出去算一条」的用例就是量这个）。
        slot, _ = restraint.reserve(self.app, f"source_health:{plat}", run_id=None, urgent=True, priority=PRIORITY, category="system")
        try:
            message_id = session_store.post_agent_message(session_store.main_session_id(), "\n\n".join(parts), meta=meta)
        except BaseException:
            restraint.release(self.app, slot)
            raise
        restraint.settle(self.app, slot, "delivered", message_id, priority=PRIORITY, key=f"source_health:{plat}:{message_id}")
        return True

    def _since(self, plat: str, fallback: float) -> str:
        """设备最后在线的时间（没有就用最后收到数据的时间），按用户时区写成 时:分（不是今天的带日期）。"""
        nodes = getattr(self.app, "nodes", None)
        seen = [n["last_seen_at"] for n in (nodes.list() if nodes is not None else []) if n.get("platform") == plat and n.get("last_seen_at")]
        at = max(seen) if seen else fallback
        tz = getattr(getattr(self.app, "tasks", None), "tz", None)
        d, today = datetime.fromtimestamp(at, tz=tz), datetime.fromtimestamp(time.time(), tz=tz)
        return d.strftime("%H:%M") if d.date() == today.date() else d.strftime("%m-%d %H:%M")


def get(app: "App") -> SourceHealth:
    h = getattr(app, "_source_health", None)
    if h is None:
        h = app._source_health = SourceHealth(app, app.db, app.bus)  # type: ignore[attr-defined]
    return h


async def beat(app: "App") -> None:
    """一拍：查一次来源。gateway 里经 app.job_manager.loop 登记（first_delay_s = FIRST_CHECK_S，every_s = CHECK_EVERY_S）。"""
    try:
        if switches.on("source_health"):  # 总开关关着：这一轮不查不修，开回来下一轮接着
            with switches.scope("source_health"):
                await get(app).check()
    except switches.SwitchedOff:
        pass
    except Exception:  # 巡检失败只记日志，下一轮再来
        log.exception("source health check")


def routes(app) -> "list[Route]":
    from ..base.rpc_base import RpcError, need

    async def health(p, conn):
        return {"sources": get(app).status(), "defaults": DEFAULTS}

    async def set_(p, conn):
        need(p, "source")
        v = p.get("expected_s")
        if v is not None and (isinstance(v, bool) or not isinstance(v, int) or v < 0 or v > 90 * 24 * H):
            raise RpcError("bad_request", "expected_s 是 0–7776000 的整数秒（0 = 不监控，null = 恢复默认）")
        return {"source": get(app).set_expected(str(p["source"]), v)}

    async def check(p, conn):
        return await get(app).check()

    return [
        Route("sources.health", health, owner="U11-ingest", kind="read", audience="internal", category="ops"),
        Route("sources.health.set", set_, owner="U11-ingest", kind="write", audience="internal", category="ops"),
        Route("sources.health.check", check, owner="U11-ingest", kind="write", audience="internal", category="ops")]


def services() -> list:
    from ..base.lifecycle import Service

    return [Service("source_health.loop", "U11-ingest", "background",
                    lambda app, ctx: ctx.jm.loop("health_loop", lambda: beat(app), every_s=CHECK_EVERY_S, first_delay_s=FIRST_CHECK_S, stop=ctx.stop), kind="loop", needs_gateway=True)]
