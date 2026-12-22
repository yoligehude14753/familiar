# 主聊天空着时那一屏（MVP A3）：接上了哪些数据来源、各读到多少条，加几条点一下就发进主聊天的推荐。
# 首启是零选择（直达第一个 Token）：没有再问一遍的四选一、没有 25 个控件的问卷，首屏只要这三条一键首问
# （FIRST_ASK_MAX）——点一下就发进主聊天，第一轮回复就是第一个 Token。
# 首次完成引导后下发三条固定推荐，年报按钮用独立 ID，不调用模型决定是否生成。
# 首屏开着时（want_seconds 内有人拉过 home.first_screen）新数据进来去抖后发 home.updated 让端重拉（来源和条数会变）。
# 「正在为你做的事」（doing()）：主聊天还空着时后台就开始写今天的第一期动态，首屏一张卡先显示进度、写好后是前几条标题；只用公开网页和模型，不读用户数据。
# 旧的「按已读数据拼示例、后台让模型补写」那条路 11-12 整段删了（S-02）；线上覆盖里留着它的键（data_starters、fallback、push_senders…）不读、不报错。
# 用法：app.first_screen.snapshot()；RPC 见 routes；参数在 policies/ingest.toml [first_screen]。
from __future__ import annotations

import asyncio
import hashlib
from typing import TYPE_CHECKING, Any

from ..base import clock
from ..store.db import now
from ..ingest import INGEST_UPDATED
from ..ingest import pol as ingest_pol
from ..base import design
from ..base.rpc_base import Route, RpcError
from ..onboarding import state as onboarding

if TYPE_CHECKING:
    from ..app import App
    from ..store.events import EventBus
    from ..conf.config import Config
    from ..store.db import DB

HOME_UPDATED = "home.updated"
FIRST_SCREEN_EXPIRED = "expired"
FIRST_SCREEN_CONSUMED_CHANGE = "first_screen_consumed"
DOING_UNITS = 3  # 「正在为你做的事」卡上最多列几条标题
FIRST_ASK_MAX = 3  # 新用户首次完成引导后只显示这三条一键首问
ANNUAL_REPORT_TRIGGER = "annual_report"


def starter_expired_error(app: "App", reason: str) -> RpcError:
    """首屏专用触发被拒的统一错误：明确错误码给新端清入口，reason 保留具体分支便于诊断。"""
    return RpcError(FIRST_SCREEN_EXPIRED, "This starter has expired." if app.cfg.language == "en" else "这条首屏推荐已失效。", reason=reason)


LABELS: dict[str, tuple[str, str]] = {
    "android.notifications": ("手机通知", "Phone notifications"),
    "android.sms": ("短信", "SMS"),
    "android.call_log": ("通话记录", "Call log"),
    "android.contacts": ("手机通讯录", "Phone contacts"),
    "android.calendar": ("手机日历", "Phone calendar"),
    "android.reminders": ("手机提醒", "Phone reminders"),
    "android.alarms": ("闹钟", "Alarms"),
    "android.location": ("位置", "Location"),
    "android.battery": ("电量", "Battery"),
    "android.health": ("健康", "Health"),
    "android.geofences": ("地点提醒", "Geofences"),
    "android.apps": ("手机上的 App", "Apps on the phone"),
    "android.photos": ("相册", "Photos"),
    "android.screenshots": ("手机截图", "Phone screenshots"),
    "android.pictures": ("手机照片", "Phone photos"),
    "android.recordings": ("手机录音", "Phone recordings"),
    "android.videos": ("手机视频", "Phone videos"),
    "first_open": ("你刚开始用时告诉我的", "What you told me when you started"),
    "mac.screenshots": ("电脑截图", "Computer screenshots"),
    "mac.pictures": ("电脑上的图片", "Pictures on your computer"),
    "android.screen": ("手机屏幕", "Phone screen"),
    "android.app_watch": ("订单与未读会话", "Orders and unread chats"),
    "ios.photos": ("iPhone 照片", "iPhone photos"),
    "ios.calendar": ("iPhone 日历", "iPhone calendar"),
    "ios.reminders": ("iPhone 提醒事项", "iPhone reminders"),
    "ios.location": ("iPhone 位置", "iPhone location"),
    "ios.contacts": ("iPhone 通讯录", "iPhone contacts"),
    "mac.safari_history": ("Safari 浏览记录", "Safari history"),
    "mac.chrome_history": ("Chrome 浏览记录", "Chrome history"),
    "mac.edge_history": ("Edge 浏览记录", "Edge history"),
    "mac.arc_history": ("Arc 浏览记录", "Arc history"),
    "mac.brave_history": ("Brave 浏览记录", "Brave history"),
    "mac.bookmarks": ("浏览器书签", "Bookmarks"),
    "mac.mail": ("邮件", "Mail"),
    "mac.imessage": ("信息", "Messages"),
    "mac.eventkit_calendar": ("日历", "Calendar"),
    "mac.eventkit_reminders": ("提醒事项", "Reminders"),
    "mac.contacts": ("通讯录", "Contacts"),
    "mac.fs": ("文件", "Files"),
    "win.chrome_history": ("Chrome 浏览记录", "Chrome history"),
    "win.edge_history": ("Edge 浏览记录", "Edge history"),
    "win.brave_history": ("Brave 浏览记录", "Brave history"),
    "win.bookmarks": ("浏览器书签", "Bookmarks"),
    "win.fs": ("文件", "Files"),
    "mac.screen": ("屏幕上的应用", "On-screen apps"),
}


def pol(key: str, default: Any) -> Any:
    return ingest_pol(f"first_screen.{key}", default)


class FirstScreen:
    def __init__(self, app: "App", db: "DB", cfg: "Config", bus: "EventBus"):
        self.app = app
        self.db = db
        self.cfg = cfg
        self.bus = bus
        self._wanted = 0.0
        self._kick: asyncio.Task | None = None
        bus.observe(self._on_event)

    # ---------- 小工具 ----------
    def _en(self) -> bool:
        return self.cfg.language == "en"

    def _t(self, zh: str, en: str) -> str:
        return en if self._en() else zh

    def label(self, source: str) -> str:
        if source in LABELS:
            return LABELS[source][1 if self._en() else 0]
        if source.startswith("agent."):
            from ..agent_ingest import agent_of
            from ..agent_ingest.sources import NAMES

            name = NAMES.get(agent_of(source), source.split(".", 1)[1])
            return self._t(f"{name} 会话", f"{name} sessions")
        return source

    # ---------- 来源与条数 ----------
    def sources(self) -> list[dict]:
        ing = self.app.ingest
        if not ing.on():
            return []
        counts = {r["source"]: r["n"] for r in self.db.all("SELECT source, COUNT(*) AS n FROM observations GROUP BY source")}
        out = []
        for r in ing.sources():
            n = counts.get(r["source"], 0)
            if not ing.enabled(r["source"]) or (n == 0 and r["permission"] in ("denied", "restricted")):
                continue  # 关了读取、或没授权也没读到：不算「接上了」
            backfill = ((r["cursor"] or {}).get("backfill") or {}) if isinstance(r["cursor"], dict) else {}
            reading = r["state"] == "syncing" or any((v or {}).get("state") == "running" for v in backfill.values() if isinstance(v, dict))
            out.append({"source": r["source"], "label": self.label(r["source"]), "platform": r["platform"], "observations": n,
                        "state": r["state"], "reading": reading or (n == 0 and r["cursor"] is None and r["state"] != "error"),
                        "last_synced_at": round(r["last_synced_at"] * 1000) if r["last_synced_at"] else None})
        out.sort(key=lambda s: (-s["observations"], s["source"]))
        return out

    # ---------- 推荐 ----------
    def _sid(self, kind: str, refs: list[str]) -> str:
        prefix = "fs_annual_" if kind == ANNUAL_REPORT_TRIGGER else "fs_"
        return prefix + hashlib.sha256(f"{kind}\0{','.join(refs)}".encode()).hexdigest()[:12]

    def ideas(self) -> list[dict]:
        """新用户首次完成引导后显示三条固定入口，按当前助理名称称呼，不调用模型。"""
        if not onboarding.first_screen_pending(self.app):
            return []
        year = clock.now_local().year
        name = self.app.persona.identity()["name"]
        prompts = (
            (ANNUAL_REPORT_TRIGGER, self._t(f"帮我生成 {year} AI 年报", f"Generate my {year} AI year in review")),
            ("pick", self._t("我这几天忙了啥，帮我梳理一下", "What have I been busy with these past few days? Help me sort it out.")),
            ("pick", self._t(f"{name}，你记得我什么？", f"{name}, what do you remember about me?")),
        )
        return [
            {"id": self._sid(kind, [str(year), text]), "kind": kind, "text": text, "prompt": text,
             "by": "trigger" if kind == ANNUAL_REPORT_TRIGGER else "pick",
             "sources": [], "source_labels": [], "refs": []}
            for kind, text in prompts[:FIRST_ASK_MAX]
        ]

    def is_annual_report_trigger(self, session_id: str, starter_id: object, prompt: str) -> bool:
        """校验首屏的专用触发，只允许主聊里当前语言与当前年份的年报入口。"""
        if session_id != "main" or not isinstance(starter_id, str):
            return False
        item = next((x for x in self.ideas() if x["kind"] == ANNUAL_REPORT_TRIGGER), None)
        return bool(item and item["id"] == starter_id and item["prompt"] == prompt)

    def snapshot(self) -> dict:
        """返回形状和以前一样（旧端还在读 refining、每条推荐的 by / sources / source_labels / refs）：refining 恒为 False，年报 by=trigger、普通推荐 by=pick，均不带引用。"""
        srcs = self.sources()
        total = sum(s["observations"] for s in srcs)
        reading = any(s["reading"] for s in srcs)
        state = "ready" if total else "reading" if reading else "no_sources" if not srcs else "empty"
        return {"state": state, "sources": srcs, "total": total, "reading": reading, "starters": self.ideas(), "refining": False, "updated_at": round(now() * 1000)}

    def doing(self, background) -> dict | None:
        """首屏那张「正在为你做的事」卡：24 小时内没有一期动态就在后台开写（同打开动态页，feed.auto_start），返回 {kind:"feed", state:"working"}；
        已有一期返回 {state:"done", edition_id, units:[{unit_id, title}]}（最多 DOING_UNITS 条）。
        动态模块关着、没有可用模型、写不出来（没联网、没材料，10 分钟内不重试）时返回 None，首屏只剩推荐。端上进度看 job.progress{workflow:"feed"}，写完收 feed.updated。"""
        if not self.app.modules.enabled("feed"):
            return None
        feed = self.app.feed
        if not feed.generating():
            ed = next((e for e in feed.show(days=1) if e["units"] and now() - e["generated_at"] < feed.AUTO_STALE_S), None)
            if ed:
                return {"kind": "feed", "state": "done", "edition_id": ed["edition_id"],
                        "units": [{"unit_id": u["unit_id"], "title": u["title"]} for u in ed["units"][:DOING_UNITS]]}
            if not design.policy("feed").get("first_screen.auto_start", True):  # 新装默认关（D-PRO-04 / F-02）：首屏不替他开写第一期，他打开动态页再写；旧数据目录没有这个键 = 旧行为
                return None
            try:
                from ..model.model_sources import usable
                if not usable(self.app.model_sources.view(refresh=False)["sources"]):
                    return None
            except Exception:  # noqa: BLE001  读不出模型来源：当没有，不开写
                return None
        return {"kind": "feed", "state": "working", "units": []} if feed.auto_start(background) else None

    # ---------- 数据陆续进来：去抖后通知端 ----------
    def want(self) -> None:
        self._wanted = now()

    def wanted(self) -> bool:
        return now() - self._wanted <= float(pol("want_seconds", 600))

    def _on_event(self, ev: dict) -> None:
        if ev.get("event") != INGEST_UPDATED or not self.wanted():
            return
        if (ev.get("payload") or {}).get("change") not in ("observations", "forgotten", "settings"):
            return
        if self._kick and not self._kick.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        async def go():
            await asyncio.sleep(float(pol("debounce_seconds", 5)))
            self.bus.emit(HOME_UPDATED, {"change": "sources"})

        self._kick = loop.create_task(go())


def routes(app, bg) -> "list[Route]":

    async def first_screen(p, conn):  # 不带参数
        fs = app.first_screen
        fs.want()
        out = fs.snapshot()
        out["doing"] = fs.doing(bg)
        return out

    return [Route("home.first_screen", first_screen, owner="U14-session-persona", kind="write")]
