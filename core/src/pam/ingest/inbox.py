# 事件入口（主动链路第一层，docs/design/proactive.md「现状与重构」）：所有端上报的新事件——通知、短信、相册新增、订单 / 物流通知、日程、文件——
# 都经 Ingest.put_observations 落 observations，落库前在这里归一：过滤（系统界面、常驻、本 App、空正文）、规整（会话名 / 发送人 / 正文不叠字）、
# 分类（event_class：message / notice / order / media / calendar / file / other）、语义去重键（同一条通知更新、几分钟内重发同一句只算一次）。
# 落库成功的每一条发一个 event.in（payload = Event 字段 + obs_id + replay），下游（主动触发、记忆、重放钩子）只订阅这一个事件，不再各自按 kind 名单扫表。
# 进 events 表的那份不带原文（wire_event：摘要 + obs_id），原文只在 observations 里；Inbox.on 的订阅者拿带原文的。
# 用法：inbox.normalize(source, item) -> item | None（put_observations 内部调）；app.inbox.on(fn)；app.inbox.replay(obs_id)；
#       app.inbox.inject("android.notifications", {...通知字段...}) —— 测试 / 「立即运行」/ e2e 用，走和真上报完全相同的路径。
from __future__ import annotations

import json
import logging
import re
import sqlite3
from typing import TYPE_CHECKING, Any, Callable

from ..base import design
from ..store.db import missing_table, now

if TYPE_CHECKING:
    from ..app import App
    from ..store.events import EventBus
    from ..store.db import DB

log = logging.getLogger("pam.inbox")

EVENT_IN = "event.in"
CLASSES = ("message", "notice", "order", "media", "calendar", "file", "other")

# 不是「发生在他身上的事」的通知：系统界面、系统框架、输入法、本 App；可在 policies/ingest.toml [notifications] ignore_packages 追加
IGNORE_PACKAGES = ("android", "com.android.systemui", "com.miui.systemui", "dev.yoli.pam", "com.android.phone", "com.android.providers.downloads",
                   "com.miui.securitycenter", "com.android.settings", "com.lbe.security.miui", "com.miui.powerkeeper", "com.xiaomi.xmsf")
NOISE_CATEGORIES = ("progress", "service", "transport", "sys", "status", "navigation", "stopwatch", "location_sharing", "call")
IM_PACKAGES = ("com.tencent.mm", "com.tencent.mobileqq", "com.tencent.tim", "com.ss.android.lark", "com.larksuite.suite", "com.alibaba.android.rimet",
               "com.tencent.wework", "org.telegram.messenger", "org.telegram.messenger.web", "com.whatsapp", "jp.naver.line.android", "com.discord", "com.Slack",
               "com.android.mms", "com.google.android.apps.messaging", "com.xiaomi.mms")
ORDER_PACKAGES = ("com.sankuai.meituan", "com.sankuai.meituan.takeoutnew", "me.ele", "com.xunmeng.pinduoduo", "com.taobao.taobao", "com.jingdong.app.mall",
                  "com.tmall.wireless", "com.sf.activity", "com.cainiao.wireless", "com.eg.android.AlipayGphone", "com.dianping.v1")
ORDER_RE = re.compile(r"订单|发货|签收|派送|派件|快递|物流|取件|驿站|已送达|骑手|外卖|退款|order|shipped|delivered|out for delivery|parcel|package", re.I)
# 不是 App 的通知来源：adb `cmd notification post` 发的测试通知挂在 com.android.shell 名下，系统给的应用名是「Shell」。
# 事件照常进（测试 / 重放靠它），但 App 名留空——提议和卡片里不该出现「Shell」（0.3.9.16 T2 重放）
DEBUG_PACKAGES = ("com.android.shell",)
DEBUG_APP_NAMES = ("Shell",)
# 常见 App 包名 → 用户认得的名字（中, 英）。手机没给应用名、只剩包名时卡片上用它；表里没有的说「某个应用」，不把 com.xxx 露给用户（11-15 sunny）
PACKAGE_NAMES = {
    "com.tencent.mm": ("微信", "WeChat"), "com.tencent.wework": ("企业微信", "WeCom"), "com.tencent.mobileqq": ("QQ", "QQ"), "com.tencent.tim": ("TIM", "TIM"),
    "com.ss.android.lark": ("飞书", "Feishu"), "com.larksuite.suite": ("Lark", "Lark"), "com.alibaba.android.rimet": ("钉钉", "DingTalk"),
    "org.telegram.messenger": ("Telegram", "Telegram"), "org.telegram.messenger.web": ("Telegram", "Telegram"), "com.whatsapp": ("WhatsApp", "WhatsApp"),
    "jp.naver.line.android": ("LINE", "LINE"), "com.discord": ("Discord", "Discord"), "com.Slack": ("Slack", "Slack"),
    "com.android.mms": ("短信", "Messages"), "com.google.android.apps.messaging": ("信息", "Messages"), "com.xiaomi.mms": ("短信", "Messages"),
    "com.sankuai.meituan": ("美团", "Meituan"), "com.sankuai.meituan.takeoutnew": ("美团外卖", "Meituan Delivery"), "me.ele": ("饿了么", "Ele.me"),
    "com.xunmeng.pinduoduo": ("拼多多", "Pinduoduo"), "com.taobao.taobao": ("淘宝", "Taobao"), "com.jingdong.app.mall": ("京东", "JD.com"),
    "com.tmall.wireless": ("天猫", "Tmall"), "com.sf.activity": ("顺丰速运", "SF Express"), "com.cainiao.wireless": ("菜鸟", "Cainiao"),
    "com.eg.android.AlipayGphone": ("支付宝", "Alipay"), "com.dianping.v1": ("大众点评", "Dianping"),
    "com.google.android.gm": ("Gmail", "Gmail"), "com.tencent.androidqqmail": ("QQ 邮箱", "QQ Mail"), "com.netease.mail": ("网易邮箱", "NetEase Mail"),
    "com.android.email": ("邮件", "Email"), "com.microsoft.office.outlook": ("Outlook", "Outlook"),
    "com.ss.android.ugc.aweme": ("抖音", "Douyin"), "com.xingin.xhs": ("小红书", "Xiaohongshu"), "com.sina.weibo": ("微博", "Weibo"),
    "com.smile.gifmaker": ("快手", "Kuaishou"), "tv.danmaku.bili": ("哔哩哔哩", "Bilibili"), "com.zhihu.android": ("知乎", "Zhihu"),
    "com.autonavi.minimap": ("高德地图", "Amap"), "com.baidu.BaiduMap": ("百度地图", "Baidu Maps"), "com.didi.passenger": ("滴滴出行", "DiDi"),
    "com.tencent.mtt": ("QQ 浏览器", "QQ Browser"), "com.android.chrome": ("Chrome", "Chrome"),
    "com.android.calendar": ("日历", "Calendar"), "com.google.android.calendar": ("日历", "Calendar"), "com.miui.calendar": ("日历", "Calendar"),
    "com.android.contacts": ("通讯录", "Contacts"), "com.android.dialer": ("电话", "Phone"), "com.android.incallui": ("电话", "Phone"),
}
_PACKAGE_LIKE = re.compile(r"^(?:(?:com|org|net|me|cn|io|jp|tv|de|uk|dev|app|android|ai|co)\.[A-Za-z0-9_.-]+|[A-Za-z][\w-]*(?:\.[A-Za-z0-9_-]+){2,})$")  # Node.js 这类带点的应用名不算包名


def app_label(name: str, package: str = "", en: bool = False) -> str:
    """卡片上 / 提示里给用户看的应用名：手机给了应用名就用它；只有包名（com.tencent.mm）就查常见包名表；都认不出写「某个应用」。"""
    name, package = str(name or "").strip(), str(package or "").strip()
    if name and not _PACKAGE_LIKE.match(name):
        return name
    for key in (name, package):
        if key in PACKAGE_NAMES:
            return PACKAGE_NAMES[key][1 if en else 0]
    if not name and not package:
        return ""
    return "an app" if en else "某个应用"


DEDUP_BUCKET_S = 600  # 同一会话、同一人、同一句话 10 分钟内只算一次（通知更新 / 重发）；隔了更久再说同一句算新事件（T2-6「LL 再发同一句」）
_SEP = re.compile(r"\s*[·•|｜]\s*")
# 不带内容的消息通知：App 设了「通知不显示消息详情」时只有一句「你收到了一条消息」，看不出谁说了什么（im_patrol 据此提示去打开）。
# 这是默认；policies/im_patrol.toml 的 contentless.patterns 配了就用那份（各 App 改了措辞直接加）
CONTENTLESS = re.compile(r"^(?:\[\d+条\]\s*)?(?:你|您)?(?:收到|有)了?\s*(?:\d+|一|两|几|新的)?\s*(?:个联系人给你发过来\s*\d+\s*)?[条則则封]?\s*新?(?:消息|訊息|信息)[。.!！]?$"
                         r"|^新(?:消息|訊息)[。.!！]?$|^(?:you\s+(?:have|received|got)\s+)?(?:a|an|\d+)?\s*new\s+messages?(?:\s+from\s+\d+\s+chats?)?[.!]?$", re.I)


_contentless_cache: tuple[tuple[str, ...], list[re.Pattern]] = ((), [])


def contentless(body: str) -> bool:
    pats = tuple(str(x) for x in (design.policy("im_patrol").get("contentless.patterns", None) or ()))
    if not pats:
        return bool(CONTENTLESS.match(body))
    global _contentless_cache
    if _contentless_cache[0] != pats:
        _contentless_cache = (pats, [re.compile(p, re.I) for p in pats])
    return any(r.match(body) for r in _contentless_cache[1])


def pol(key: str, default: Any) -> Any:
    return design.policy("ingest").get(key, default)


def _s(v: Any) -> str:
    return re.sub(r"\s+", " ", v).strip() if isinstance(v, str) else ("" if v is None else str(v).strip())


def _dedupe_name(name: str) -> str:
    """「LL · LL」「LL：LL」这类端上拼重复的名字收成一个。"""
    parts = [p for p in _SEP.split(name) if p]
    out: list[str] = []
    for p in parts:
        p = re.sub(r"^(.+?)[:：]\s*\1$", r"\1", p)
        if p not in out:
            out.append(p)
    return " · ".join(out)


def strip_prefix(text: str, *names: str) -> str:
    """正文开头重复的「发送人：」「会话名：」去掉（可能叠了几层：「LL：LL：家里水快喝完了」「LL · LL：LL：家里水快喝完了」）。
    名字后面跟冒号或端上拼名字用的分隔符（· | ｜）才算前缀；剥完是空的保留原文（正文本来就只有这个名字）。"""
    t = text.strip()
    for _ in range(6):
        for n in names:
            m = re.match(re.escape(n) + r"\s*(?:[:：]|[·•|｜])\s*", t) if n else None
            if m and t[m.end():].strip():
                t = t[m.end():]
                break
        else:
            break
    return t.strip()


def _ignored_packages() -> set[str]:
    extra = pol("notifications.ignore_packages", [])
    return set(IGNORE_PACKAGES) | {str(x) for x in extra if isinstance(extra, list)} if isinstance(extra, list) else set(IGNORE_PACKAGES)


def notification_event(item: dict, scrub: Callable[[str], str] = lambda s: s) -> dict | None:
    """手机上报的一条通知（NotificationCommands.item 形状）→ 归一后的事件字段；不该进来的返回 None。
    规则：忽略系统界面 / 本 App / 常驻 / 噪声类别；MessagingStyle 取最后一位发言人和他说的话（去掉正文里叠的「名字：」前缀）；
    没有发言人列表时，标题（单聊里就是对方）当发言人；正文为空的不进。"""
    pkg = _s(item.get("package"))
    if pkg in _ignored_packages() or item.get("ongoing") is True or _s(item.get("category")) in NOISE_CATEGORIES:
        return None
    app_name = _dedupe_name(_s(item.get("app_name")) or pkg)
    title = _dedupe_name(_s(item.get("title")))
    conv = _dedupe_name(_s(item.get("conversation")))
    conv = "" if conv in (app_name, pkg) else conv
    msgs = []
    for m in item.get("messages") or []:
        if not isinstance(m, dict):
            continue
        who = _dedupe_name(_s(m.get("sender")))
        body = scrub(strip_prefix(_s(m.get("text")), who, conv, title))
        if body:
            msgs.append((who, body))
    if msgs:
        actor, body = msgs[-1]
        actor = actor or (title if title not in ("", app_name) else conv)
    else:
        actor = title if title not in ("", app_name) else conv
        body = scrub(strip_prefix(_s(item.get("text")), actor, conv, title))
    if not body:
        return None
    hidden = not msgs and not actor and contentless(body)
    group = bool(item.get("is_group")) or bool(msgs and conv and actor and conv != actor)
    # 单聊：头里写对方，正文只写话；群聊：头里写群名，每行「发言人：话」（旧格式 app · 标题：正文，首屏等按它解析）
    lines = [f"{w}：{t}" if w and group else t for w, t in msgs[-5:]] if msgs else [body]
    if hidden:  # 看不出谁说了什么：不当成一条消息去判断，只记下这个 App 在发不带内容的通知
        cls = "notice"
    elif pkg in ORDER_PACKAGES and not msgs:
        cls = "order"
    elif msgs or pkg in IM_PACKAGES or _s(item.get("category")) == "msg":
        cls = "message"
    elif ORDER_RE.search(f"{title} {body}"):
        cls = "order"
    else:
        cls = "notice"
    head = " · ".join(x for x in (app_name, conv if group else actor) if x)
    text = f"通知 {head}：" + ("\n".join(lines) if len(lines) > 1 else lines[0])
    # 最后一句之前的几句（带发言人）：只看最后一句「行」「看情况」判不出在答应什么（T3：朋友约出行、他回「行」）
    context = [f"{w or conv or title}：{t}" for w, t in msgs[-5:-1]]
    return {"cls": cls, "app": "" if pkg in DEBUG_PACKAGES or app_name in DEBUG_APP_NAMES else app_name, "package": pkg, "conversation": conv or actor, "actor": actor, "body": body, "group": group,
            "direction": "in", "text": text, "can_reply": bool(item.get("can_reply")), **({"context": context} if context else {}),
            **({"contentless": True} if hidden else {})}


def parse_notification_text(text: str) -> dict | None:
    """notification_event 拼的 text（「通知 <App> · <会话或发言人>：<正文>」）反解出 app / conversation / actor / body：
    事件入口上线前入库的旧行没有 event 列，按观察重放时靠它找回「谁、在哪个 App 说的」。单聊：会话 = 发言人；
    多行（一条通知带几句）取最后一行，群聊行是「发言人：话」。头里只有 App、没有会话的解析不出，返回 None。"""
    m = re.match(r"通知 (.+?) · (.+?)：(.+)$", (text or "").strip(), re.S)
    if not m:
        return None
    app_name, conv, rest = (x.strip() for x in m.groups())
    conv = _dedupe_name(conv)
    lines = [x.strip() for x in rest.split("\n") if x.strip()]
    said = re.match(r"(.+?)：(.+)$", lines[-1]) if len(lines) > 1 else None
    actor, body = (_dedupe_name(said[1].strip()), said[2].strip()) if said else (conv, lines[-1] if lines else "")
    body = strip_prefix(body, actor, conv)  # 旧行的正文里叠着「LL · LL：LL：」：发言人只在头里出现一次
    if not conv or not body:
        return None
    return {"app": "" if app_name in DEBUG_APP_NAMES else app_name, "conversation": conv, "actor": actor, "body": body, "group": bool(said), "direction": "in"}


def classify(source: str, kind: str, text: str) -> str:
    """没有专门归一的源按 kind 归类。"""
    segs = kind.split(".")
    if "sms" in segs or "imessage" in segs or kind.startswith("message"):
        return "message"
    if "photo" in segs or "video" in segs or "media" in segs:
        return "media"
    if "event" in segs or "calendar" in segs:
        return "calendar"
    if "file" in segs or "document" in segs:
        return "file"
    if "notification" in segs:
        return "order" if ORDER_RE.search(text) else "notice"
    return "other"


def semantic_key(source: str, ev: dict, observed_at: float) -> str:
    """同一会话里同一人同一句话，DEDUP_BUCKET_S 内只算一次（不看通知 key / posted_at：通知更新、换 key 重发都不算新事件）。"""
    bucket = int(observed_at // DEDUP_BUCKET_S)
    return f"ev:{ev.get('cls')}:{ev.get('package', '')}:{ev.get('conversation', '')}:{ev.get('actor', '')}:{ev.get('body', '')}:{bucket}"


def normalize(source: str, item: dict) -> dict | None:
    """put_observations 每条 clean 后调：带 event 的（端适配层已归一）补齐分类与去重键；没带的按 kind 归类。返回 None = 丢掉。"""
    ev = item.get("event") if isinstance(item.get("event"), dict) else None
    if ev is None:
        ev = {"cls": classify(source, item["kind"], item["text"])}
    cls = ev.get("cls") if ev.get("cls") in CLASSES else "other"
    ev = {**ev, "cls": cls}
    out = {**item, "event": ev}
    if ev.get("body") and not item.get("dedup_key_fixed"):
        out["dedup_key"] = semantic_key(source, ev, item.get("observed_at") or now())
    out.pop("dedup_key_fixed", None)
    return out


_SMS_TEXT = re.compile(r"^短信(来自|发给) (.+?)：(.+)$", re.S)  # ingest/android.py 渲染的短信正文


def sms_event(kind: str, text: str) -> dict:
    """没带会话的短信行（0.3.9.33 及以前入库的、照原记录重报的）按正文补出发件人和正文：短信按发件人分会话。"""
    m = _SMS_TEXT.match(text or "") if "sms" in (kind or "").split(".") else None
    if not m or m[2] == "未知号码":
        return {}
    out = m[1] == "发给"
    return {"conversation": m[2], "actor": "我" if out else m[2], "body": m[3].strip(), "group": False, "direction": "out" if out else "in"}


def row_event(row: dict, replay: bool = False) -> dict:
    """observations 一行 → event.in 的 payload。"""
    try:
        ev = json.loads(row.get("event") or "{}")
    except ValueError:
        ev = {}
    ev = ev if isinstance(ev, dict) else {}
    if not ev.get("conversation"):
        ev = {**ev, **sms_event(row.get("kind") or "", row.get("text") or "")}
    return {"obs_id": row["id"], "source": row["source"], "kind": row["kind"], "cls": row.get("event_class") or ev.get("cls") or "other",
            "text": row["text"], "observed_at": row["observed_at"], "created_at": row["created_at"], "device_id": row.get("device_id"),
            **{k: ev.get(k) for k in ("app", "package", "conversation", "actor", "body", "group", "direction", "can_reply", "context", "contentless", "muted", "side")
               if k in ev},
            "replay": replay}


WIRE_DROP = ("text", "body", "context")


def wire_event(p: dict) -> dict:
    """event.in 写进 events 表（会补推、会复制）的样子：不带原文（text / body / context），只带 obs_id、来源、时间、会话字段和一段摘要。
    原文按 obs_id 去 observations 查；进程内订阅者（Inbox.on）拿到的仍是带原文的 row_event。幂等：已经瘦过的再瘦一次不变。"""
    n = int(design.policy("retention").get("events.in_summary_chars", 200))
    out = {k: v for k, v in p.items() if k not in WIRE_DROP}
    src = _s(p.get("body")) or _s(p.get("text")) or _s(p.get("summary"))
    out["summary"] = src if len(src) <= n else src[:n - 1] + "…"
    return out


class Inbox:
    """事件入口的运行时一侧：落库后的广播、订阅、重放、注入。"""

    def __init__(self, app: "App", db: "DB", bus: "EventBus"):
        self.app = app
        self.db = db
        self.bus = bus
        self._subs: list[Callable[[dict], None]] = []

    def on(self, fn: Callable[[dict], None]) -> None:
        """订阅 event.in（同步回调，别在里面做慢事：要调模型就自己排任务）。"""
        self._subs.append(fn)

    def _obs_dbs(self):
        """观察可能落在 pam.db（observations）或 agent_sessions.db（agent_observations）：按 id / 来源查要覆盖两库。"""
        yield self.db, "observations", "observation_bodies"
        adb = getattr(self.app, "agent_db", None)
        if adb is not None:
            yield adb, "agent_observations", "agent_observation_bodies"

    def _query_rows(self, where_sql: str, args: tuple, order_sql: str = "") -> list[dict]:
        rows: list[dict] = []
        for dbx, obs_t, body_t in self._obs_dbs():
            try:
                rows.extend(dbx.all(
                    f"SELECT o.*, b.text FROM {obs_t} o JOIN {body_t} b ON b.obs_id=o.id WHERE {where_sql} {order_sql}", args))
            except sqlite3.OperationalError as e:
                if not missing_table(e):
                    raise
            except AttributeError:
                pass
        return rows

    def _one_obs(self, obs_id: str) -> dict | None:
        for dbx, obs_t, body_t in self._obs_dbs():
            try:
                r = dbx.one(f"SELECT o.*, b.text FROM {obs_t} o JOIN {body_t} b ON b.obs_id=o.id WHERE o.id=?", (obs_id,))
            except sqlite3.OperationalError as e:
                if not missing_table(e):
                    raise
                continue
            except AttributeError:
                continue
            if r:
                return r
        return None

    def emit_rows(self, ids: list[str], replay: bool = False) -> int:
        if not ids:
            return 0
        rows = self._query_rows(f"o.id IN ({','.join('?' * len(ids))})", tuple(ids))
        rows.sort(key=lambda r: (r.get("created_at") or 0, str(r.get("id") or "")))
        for r in rows:
            p = row_event(r, replay)
            self.bus.emit(EVENT_IN, wire_event(p))
            for fn in list(self._subs):
                try:
                    fn(p)
                except Exception:  # 一个订阅者出错不挡别的
                    log.exception("event.in subscriber failed")
        return len(rows)

    def replay(self, obs_id: str) -> dict:
        """把一条已入库的观察当成刚到的事件再发一次（重放：测试样例原则 5「当场出结果」）；下游按 replay=true 跳过新鲜度判断。"""
        r = self._one_obs(obs_id)
        if not r:
            raise KeyError(f"没有这条观察：{obs_id}")
        self.emit_rows([obs_id], replay=True)
        return row_event(r, True)

    def inject(self, source: str, item: dict, *, device_id: str | None = None) -> dict:
        """注入一条端上原始上报（android.notifications 给通知字段；其他源给 Observation），走和真上报一样的归一与入库。
        返回 {added, obs_id?, event?}；被过滤或去重掉时 added=0。"""
        if source.startswith("android."):
            from .android import AndroidIngest

            before = now()
            added = AndroidIngest(self.app, self.db).store(device_id, source.split(".", 1)[1], [item])
        else:
            before = now()
            added = self.app.ingest.put_observations(source, [item], device_id=device_id)
        rows = self._query_rows("o.source=? AND o.created_at>=?", (source, before)) if added else []
        r = max(rows, key=lambda x: (x.get("created_at") or 0, str(x.get("id") or ""))) if rows else None
        return {"added": added, **({"obs_id": r["id"], "event": row_event(r)} if r else {})}
