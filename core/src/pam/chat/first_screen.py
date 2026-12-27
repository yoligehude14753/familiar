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
import json
import sqlite3
from typing import TYPE_CHECKING, Any

from ..store.db import missing_table, now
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

# 首屏推荐里的「直接动作」由插件登记（provider 自己决定显隐、校验和执行），首屏只负责生成通用条目。
# provider 可选方法：
#   recommendations(app, fs) -> [推荐项]
#   validate(app, session_id, action, args, prompt) -> bool
#   execute(...) / classify_proactive_card(row) / validate_proactive_snapshot(snapshot, card, action) ...
_DIRECT_ACTIONS: dict[str, Any] = {}
_DIRECT_ACTION_PREFIXES: dict[str, str] = {}


def register_direct_action(owner: str, provider: Any) -> None:
    """登记一个首屏直接动作 / 主动卡直接动作的插件（同名覆盖）。"""
    _DIRECT_ACTIONS[owner] = provider


def reset_direct_actions() -> None:
    _DIRECT_ACTIONS.clear()
    _DIRECT_ACTION_PREFIXES.clear()


def direct_action_provider(owner: str | None) -> Any | None:
    return _DIRECT_ACTIONS.get(owner) if owner else None


def _provider_hook(provider: Any, name: str, *args: Any, default: Any = None) -> Any:
    fn = getattr(provider, name, None) if provider is not None else None
    return fn(*args) if callable(fn) else default


def direct_action_of(run: Any = None, meta: Any = None) -> dict | None:  # default-ok: None = 未提供 run；改用 meta / provider 解析
    """从排队行 run / 消息 meta 里取直接动作描述；承接 provider 投影字段。"""
    r = run if isinstance(run, dict) else {}
    m = meta if isinstance(meta, dict) else {}
    raw = r.get("direct_action") or m.get("direct_action")
    if isinstance(raw, dict) and raw.get("owner"):
        return dict(raw)
    for owner, provider in _DIRECT_ACTIONS.items():
        got = _provider_hook(provider, "parse_projected_run", r, m, default=None)
        if isinstance(got, dict) and got.get("owner"):
            return dict(got)
        if isinstance(got, dict) and got.get("action"):
            return {"owner": owner, **got}
    return None


def direct_action_of_turn(ctx_turn: Any) -> dict | None:
    """这一轮上下文里有没有直接动作：入口直接触发 / 主动卡认领都要走插件执行器。"""
    t = ctx_turn if isinstance(ctx_turn, dict) else {}
    raw = t.get("direct_action")
    if isinstance(raw, dict) and raw.get("owner"):
        return raw
    pc = t.get("proactive")
    if isinstance(pc, dict) and isinstance(pc.get("direct_action"), dict) and pc["direct_action"].get("owner"):
        return pc["direct_action"]
    return None


def direct_action_of_kwargs(kwargs: dict) -> dict | None:
    """旧调用方直接把投影字段当关键字参数传进来时，也交给 provider 还原成通用动作。"""
    if not isinstance(kwargs, dict) or not kwargs:
        return None
    for owner, provider in _DIRECT_ACTIONS.items():
        got = _provider_hook(provider, "parse_extra_kwargs", kwargs, default=None)
        if isinstance(got, dict) and got.get("action"):
            return {"owner": owner, **got}
    return None


def _provider_id_prefixes(provider: Any, app: Any = None, fs: Any = None) -> tuple[str, ...]:
    """provider 在 recommendations 里通过 projection.id_prefix 声明的入口前缀。"""
    try:
        recs = _provider_hook(provider, "recommendations", app, fs, default=()) or ()
    except (AttributeError, TypeError, KeyError, ValueError, IndexError):
        recs = ()
    out: list[str] = []
    for rec in recs:
        if not isinstance(rec, dict):
            continue
        projection = rec.get("projection")
        if not isinstance(projection, dict):
            continue
        prefix = projection.get("id_prefix")
        if isinstance(prefix, str) and prefix and prefix not in out:
            out.append(prefix)
    return tuple(out)


def direct_action_starter_owner(starter_id: Any, app: Any = None, fs: Any = None) -> str | None:
    """这个 first_screen_id 是不是某个 provider 的直接动作入口（即使已过期 / 伪造也要拦住，不能降级成普通消息）。"""
    if not isinstance(starter_id, str) or not starter_id:
        return None
    for prefix, owner in _DIRECT_ACTION_PREFIXES.items():
        if owner in _DIRECT_ACTIONS and starter_id.startswith(prefix) and len(starter_id) > len(prefix):
            return owner
    for owner, provider in _DIRECT_ACTIONS.items():
        if _provider_hook(provider, "owns_starter_id", starter_id, default=False):
            return owner
        for prefix in _provider_id_prefixes(provider, app, fs):
            if starter_id.startswith(prefix) and len(starter_id) > len(prefix):
                return owner
    if starter_id.startswith("fs_action_"):
        rest = starter_id[len("fs_action_"):]
        for owner in _DIRECT_ACTIONS:
            if rest.startswith(owner + "_"):
                return owner
    return None


def projected_queue_fields(run: Any) -> dict:
    """排队列表里给旧客户端保留的 provider 投影字段（例如专用触发的标记）。"""
    action = direct_action_of(run)
    if not action:
        return {}
    provider = direct_action_provider(action.get("owner"))
    got = _provider_hook(provider, "queue_fields", action, default={})
    return dict(got) if isinstance(got, dict) else {}


def strip_direct_action(run: Any) -> dict:
    """编辑排队文本 / 加附件后取消直接动作：去掉通用描述和 provider 的全部旧投影键。"""
    out = dict(run) if isinstance(run, dict) else {}
    out.pop("direct_action", None)
    for provider in _DIRECT_ACTIONS.values():
        keys = getattr(provider, "run_keys", ()) or ()
        if callable(keys):
            keys = keys()
        for key in keys:
            out.pop(key, None)
    return out


def run_fields_for(action: dict, app: Any) -> dict:
    """把通用动作写进排队 run / 上下文时附带的 provider 旧字段投影。"""
    provider = direct_action_provider(action.get("owner"))
    projected = _provider_hook(provider, "projection_run", action, app, default={})
    return {"direct_action": dict(action), **(dict(projected) if isinstance(projected, dict) else {})}


def proactive_card_action(row: Any) -> dict | None:
    """这张主动卡是不是某个 provider 的直接动作卡；是则返回动作描述。"""
    if not isinstance(row, dict):
        return None
    for owner, provider in _DIRECT_ACTIONS.items():
        got = _provider_hook(provider, "classify_proactive_card", row, default=None)
        if isinstance(got, dict) and got.get("action"):
            return {"owner": got.get("owner") or owner, **got}
    return None


def validate_proactive_snapshot(snapshot: Any, card: Any, action: dict) -> dict | None:
    provider = direct_action_provider(action.get("owner") if isinstance(action, dict) else None)
    got = _provider_hook(provider, "validate_proactive_snapshot", snapshot, card, action, default=None)
    return got if isinstance(got, dict) else None


def snapshot_direct_owner(snapshot: Any) -> str | None:
    if not isinstance(snapshot, dict):
        return None
    for owner, provider in _DIRECT_ACTIONS.items():
        if _provider_hook(provider, "looks_like_proactive_snapshot", snapshot, default=False):
            return owner
    return None


def proactive_snapshot_fields(action: dict) -> dict:
    provider = direct_action_provider(action.get("owner"))
    got = _provider_hook(provider, "proactive_snapshot_fields", action, default={})
    return dict(got) if isinstance(got, dict) else {}


def proactive_context_fields(action: dict, attempt_row: dict) -> dict:
    provider = direct_action_provider(action.get("owner"))
    got = _provider_hook(provider, "proactive_context_fields", action, attempt_row, default={})
    return dict(got) if isinstance(got, dict) else {}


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
        counts: dict[str, int] = {r["source"]: r["n"] for r in self.db.all("SELECT source, COUNT(*) AS n FROM observations GROUP BY source")}
        adb = getattr(self.app, "agent_db", None)
        if adb is not None:
            try:
                for r in adb.all("SELECT source, COUNT(*) AS n FROM agent_observations GROUP BY source"):
                    counts[r["source"]] = counts.get(r["source"], 0) + int(r["n"])
            except sqlite3.OperationalError as e:
                if not missing_table(e):
                    raise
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
    @staticmethod
    def _sid(prefix: str, owner: str, action: str, args: dict, text: str) -> str:
        payload = f"{owner}\0{action}\0{json.dumps(args, ensure_ascii=False, sort_keys=True)}\0{text}"
        return prefix + hashlib.sha256(payload.encode()).hexdigest()[:12]

    def _public_item(self, rec: dict, text: str) -> tuple[dict, dict]:
        owner = str(rec["owner"])
        action = str(rec["action"])
        args = dict(rec.get("args") or {})
        projection = rec.get("projection")
        if not isinstance(projection, dict):
            projection = {}
        prefix = str(projection.get("id_prefix") or f"fs_action_{owner}_")
        if projection.get("id_prefix"):
            _DIRECT_ACTION_PREFIXES[prefix] = owner
        item = {
            "id": self._sid(prefix, owner, action, args, text),
            "kind": str(projection.get("kind") or owner),
            "text": text,
            "prompt": text,
            "by": str(projection.get("by") or "trigger"),
            "sources": [],
            "source_labels": [],
            "refs": [],
        }
        descriptor = {
            "owner": owner,
            "action": action,
            "args": args,
            "independent_turn": bool(rec.get("independent_turn", True)),
            "main_only": bool(rec.get("main_only", False)),
            "block_attachments": bool(rec.get("block_attachments", rec.get("independent_turn", True))),
            "block_side": bool(rec.get("block_side", rec.get("independent_turn", True))),
        }
        return item, descriptor

    def _recommendations(self) -> list[tuple[dict, dict]]:
        if not onboarding.first_screen_pending(self.app):
            return []
        name = self.app.persona.identity()["name"]
        out: list[tuple[dict, dict]] = []
        for owner, provider in _DIRECT_ACTIONS.items():
            for rec in _provider_hook(provider, "recommendations", self.app, self, default=()) or ():
                if not isinstance(rec, dict) or not rec.get("action"):
                    continue
                rec = {**rec, "main_only": rec.get("main_only", bool(getattr(provider, "main_only", False)))}
                text = self._t(str(rec.get("text_zh") or rec.get("label_zh") or ""),
                               str(rec.get("text_en") or rec.get("label_en") or ""))
                out.append(self._public_item({**rec, "owner": rec.get("owner") or owner}, text))
        picks = (
            self._t("我这几天忙了啥，帮我梳理一下", "What have I been busy with these past few days? Help me sort it out."),
            self._t(f"{name}，你记得我什么？", f"{name}, what do you remember about me?"),
        )
        for text in picks:
            item = {"id": "fs_" + hashlib.sha256(("pick\0" + text).encode()).hexdigest()[:12], "kind": "pick", "text": text,
                    "prompt": text, "by": "pick", "sources": [], "source_labels": [], "refs": []}
            out.append((item, {"owner": "", "action": "", "args": {}, "independent_turn": False, "pick": True}))
        return out[:FIRST_ASK_MAX]

    def ideas(self) -> list[dict]:
        """新用户首次完成引导后显示三条固定入口，按当前助理名称称呼，不调用模型；插件登记的直接动作排在最前。"""
        return [item for item, _ in self._recommendations()]

    def resolve_direct_action(self, session_id: str, starter_id: object, prompt: str) -> dict | None:
        """校验首屏推荐对应的直接动作：id / 文案必须对得上当前推荐，并由 provider 校验会话与动作本身。"""
        if not isinstance(starter_id, str):
            return None
        for item, descriptor in self._recommendations():
            if item["id"] != starter_id or item["prompt"] != prompt:
                continue
            owner = descriptor.get("owner")
            provider = direct_action_provider(owner)
            if provider is None:
                return None
            ok = _provider_hook(provider, "validate", self.app, session_id, descriptor["action"], descriptor["args"], prompt, default=False)
            return descriptor if ok else None
        return None

    def direct_action_reject_reason(self, session_id: str, starter_id: object, prompt: str) -> str:
        """直接动作拒绝原因（旧客户端按 reason 清入口）。"""
        if session_id != "main":
            owner = direct_action_starter_owner(starter_id, self.app, self)
            provider = direct_action_provider(owner)
            if getattr(provider, "main_only", True):
                return "main_chat_only"
        if not onboarding.first_screen_pending(self.app):
            return "already_consumed"
        return "text_or_id_mismatch"

    # 实例上的通用转发（供入口与核心模块调用，不触碰具体 provider 名字）
    def direct_action_starter_owner(self, starter_id: object) -> str | None:
        return direct_action_starter_owner(starter_id, self.app, self)

    def direct_action_of(self, run: Any = None, meta: Any = None) -> dict | None:  # default-ok: None = 未提供 run；改用 meta / provider 解析
        return direct_action_of(run, meta)

    def direct_action_provider(self, owner: str | None) -> Any | None:
        return direct_action_provider(owner)

    def run_fields_for(self, action: dict, app: Any = None) -> dict:
        return run_fields_for(action, app or self.app)

    def projected_queue_fields(self, run: Any) -> dict:
        return projected_queue_fields(run)

    def strip_direct_action(self, run: Any) -> dict:
        return strip_direct_action(run)

    def proactive_card_action(self, row: Any) -> dict | None:
        return proactive_card_action(row)

    def validate_proactive_snapshot(self, snapshot: Any, card: Any, action: dict) -> dict | None:
        return validate_proactive_snapshot(snapshot, card, action)

    def snapshot_direct_owner(self, snapshot: Any) -> str | None:
        return snapshot_direct_owner(snapshot)

    def proactive_snapshot_fields(self, action: dict) -> dict:
        return proactive_snapshot_fields(action)

    def proactive_context_fields(self, action: dict, attempt_row: dict) -> dict:
        return proactive_context_fields(action, attempt_row)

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
