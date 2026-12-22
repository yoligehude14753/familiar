# 安卓手机数据源落库（C0-2，设计 §2.1 D/E/I 行；接口约定 status/mvp/contracts/ingest-schema.md §4.2）：device.data.publish 回应前同步落库，
# 把 12 个源（device_data.SOURCES，0.3.9.2 起多了相册 photos）映射成 android.<源>，每条上报渲染成一行可读文本 + 实体，写进 observations；短信、通话记录、通知全部进（用户 §10 #3）。
# 用法：app.py 建好 ingest 后建 AndroidIngest(app)，device.data.publish 调 receive() 同步落库；rpc.py client.register_capabilities 收到 data_sources 时调 on_capabilities() 登记源与授权状态。
# 回填批（device.data.publish 带 mode=backfill）照常落库，done=true 时在源水位里记下「这台手机回填完了」。验证码在落库前抹掉（设计 §2.2）。
# 去重键按内容（号码、时间、正文 / 文件名、拍摄时间、尺寸），不按手机库里的行号：换了手机、两台手机都有的同一条只存一份（T-358）。
# 0.3.9.36 之前按行号记的（sms:<id> / call:<id> / photo:<id>）在 store 里也认，升级后手机重报不再多出一份。
# iPhone（节点 platform=ios）走同一条路：只认 IOS_SOURCES 里的源，落成 ios.<源>；相册不走 device.data，照片逐张经 /v1/ingest/image + sources.publish
# 进 ios.photos（图片内容源，ingest/images.py），这里只在能力上报时登记它和授权状态。说明：docs/design/ios-node.md。
from __future__ import annotations

import hashlib
import logging
import re
from datetime import date, datetime, timezone
from typing import TYPE_CHECKING, Any

from ..store.db import now
from . import file_origin
from .device_data import SOURCES

if TYPE_CHECKING:
    from ..app import App
    from ..store.db import DB

log = logging.getLogger("pam.ingest.android")

# 每源：观察 kind、origin_kind（消息类归 message，其余归 device）
KINDS: dict[str, tuple[str, str]] = {
    "alarms": ("alarm", "device"),
    "battery": ("battery", "device"),
    "calendar": ("event", "device"),
    "call_log": ("call", "device"),
    "contacts": ("contact", "device"),
    "geofences": ("geofence", "device"),
    "health": ("health", "device"),
    "location": ("location", "device"),
    "notifications": ("notification", "message"),
    "photos": ("photo", "device"),
    "reminders": ("reminder", "device"),
    "sms": ("sms", "message"),
    "screen": ("screen", "screen"),  # 无障碍被动观察的前台界面摘要（C0-9）
    "app_watch": ("app_watch", "app"),  # 副屏只读巡视：订单 / 物流状态、未读会话（event.cls = order / message），每轮另有一条 round 只记进水位
}
assert set(KINDS) == set(SOURCES)
IOS = "ios"
# iPhone 上报的 device.data 源（字段同安卓，提醒事项另有写法；geofences 是围栏进出事件，health 是 HealthKit 的今日步数 / 最近心率）；ios.photos 是图片内容源，不在这里
IOS_SOURCES = ("calendar", "contacts", "location", "reminders", "geofences", "health")
IOS_PHOTOS = "ios.photos"

CALL_TYPES = {"incoming": "来电", "outgoing": "去电", "missed": "未接来电", "rejected": "拒接", "blocked": "已拦截", "voicemail": "语音信箱"}
# 验证码：关键词后 12 字内的 4–8 位数字（或数字在前、关键词在后）
_OTP = re.compile(r"((?:验证码|校验码|动态码|确认码|激活码|动态密码|verification code|security code|passcode|otp|code)[^0-9a-zA-Z]{0,12})(\d{4,8})(?!\d)", re.I)
_OTP_BEFORE = re.compile(r"(?<!\d)(\d{4,8})(\s*(?:是|为)?\s*(?:您|你)?的?(?:验证码|校验码|动态码|动态密码))", re.I)
MAX_TEXT = 4000
# 人发来的聊天：这些 App 的通知、或 MessagingStyle 通知，渲染时带 {"type": "chat", "value": 会话名}，主动触发（proactive_triggers 消息类）只看带它的
CHAT_PACKAGES = {"com.tencent.mm", "com.tencent.wework", "com.tencent.mobileqq", "com.tencent.tim", "com.ss.android.lark", "com.larksuite.suite",
                 "com.alibaba.android.rimet", "org.telegram.messenger", "org.telegram.messenger.web", "com.whatsapp", "org.thoughtcrime.securesms", "com.discord", "com.Slack",
                 "jp.naver.line.android", "com.facebook.orca"}
CHAT_APP_NAMES = re.compile(r"^(微信|WeChat|企业微信|飞书|Lark|Feishu|钉钉|DingTalk|QQ|TIM|Telegram|Slack|WhatsApp|Signal|Discord|LINE|Messenger)$", re.I)
NOT_CHAT_PACKAGES = {"android", "com.android.systemui", "dev.yoli.pam"}


def source_id(src: str, platform: str = "android") -> str:
    return f"{IOS if platform == IOS else 'android'}.{src}"


def scrub(s: str) -> str:
    """抹掉短信 / 通知里的验证码数字，其余原样保留。"""
    s = _OTP.sub(lambda m: m.group(1) + "[验证码]", s)
    return _OTP_BEFORE.sub(lambda m: "[验证码]" + m.group(2), s)


def is_chat(item: dict) -> bool:
    """一条通知是不是人发来的聊天：聊天 App 的通知，或 MessagingStyle（带 messages）且不是系统界面。系统和 Familiar 自己的通知手机端已经滤掉一部分，这里再挡一次。"""
    pkg = _s(item.get("package"))
    if pkg in NOT_CHAT_PACKAGES or item.get("ongoing"):
        return False
    if pkg in CHAT_PACKAGES or CHAT_APP_NAMES.match(_s(item.get("app_name"))) or _s(item.get("category")) == "msg":
        return True
    return any(isinstance(m, dict) and _s(m.get("text")) for m in item.get("messages") or [])


def parse_time(v: Any) -> float | None:
    """手机上报的本地 ISO 时间（带偏移）/ 全天日期 / 毫秒数 → epoch 秒。"""
    if isinstance(v, bool) or v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v) / 1000 if v > 1e11 else float(v)
    if not isinstance(v, str):
        return None
    try:
        if len(v) == 10:
            return datetime.combine(date.fromisoformat(v), datetime.min.time(), tzinfo=timezone.utc).timestamp()
        d = datetime.fromisoformat(v.replace("Z", "+00:00"))
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
    except ValueError:
        return None


def _s(v: Any) -> str:
    return v.strip() if isinstance(v, str) else ("" if v is None else str(v))


def _join(*parts: str, sep: str = "；") -> str:
    return sep.join(p for p in parts if p)


def _generic(item: dict) -> str:
    """没有专门写法的源：标量字段按 键=值 列出（跳过空值）。"""
    out = []
    for k, v in item.items():
        if isinstance(v, (dict, list)) or v is None or v == "":
            continue
        out.append(f"{k}={v}")
    return "，".join(out)


def app_watch_item(item: dict) -> tuple[str, dict, str] | None:
    """副屏巡视上报的一条（hands/watch/AppWatch.kt）→ (文本, 事件字段, 去重键)；round 和缺字段的返回 None。
    order：{package, app, order_id?, title, status, prev_status?, detail?}；chat：{package, app, conversation, unread, preview, time?}。
    去重键只含状态 / 最后一句：同一单同一状态、同一会话同一句只入库一次，状态变了（发货→派送→签收）、来了新的一句才是新事件。"""
    what, pkg = _s(item.get("kind")), _s(item.get("package"))
    app_name = _s(item.get("app")) or pkg
    if what == "order":
        oid, title, status = _s(item.get("order_id")), _s(item.get("title")), _s(item.get("status"))
        name = title[:60] or (f"订单 {oid}" if oid else "")
        if not status or not name:
            return None
        prev, detail = _s(item.get("prev_status")), scrub(_s(item.get("detail")))
        body = _join(status, detail, sep="，")
        text = f"订单 {app_name} · {name}" + (f"（订单号 {oid}）" if oid else "") + f"：{body}" + (f"（之前：{prev}）" if prev else "")
        ev = {"cls": "order", "app": app_name, "package": pkg, "conversation": name, "actor": app_name, "body": body, "group": False, "direction": "in"}
        return text, ev, f"appwatch:order:{pkg}:{oid or title}:{status}"
    if what == "chat":
        conv, preview = _s(item.get("conversation")), scrub(_s(item.get("preview")))
        if not conv or not preview:
            return None
        n = item.get("unread")
        count = f"{int(n)} 条未读" if isinstance(n, (int, float)) and not isinstance(n, bool) and n > 0 else "有未读"
        when = _s(item.get("time"))
        text = f"未读 {app_name} · {conv}：{preview}（{_join(count, when, sep='，')}）"
        # 会话列表里群聊的预览是「发言人: 话」
        said = re.match(r"^(.{1,20}?)[:：]\s*(.+)$", preview)
        actor, body = (said[1].strip(), said[2].strip()) if said else (conv, preview)
        ev = {"cls": "message", "app": app_name, "package": pkg, "conversation": conv, "actor": actor, "body": body, "group": bool(said), "direction": "in",
              **({"muted": True} if item.get("muted") is True else {})}
        return text, ev, f"appwatch:chat:{pkg}:{conv}:{preview}"
    return None


def screen_chat_item(item: dict) -> tuple[str, dict] | None:
    """读屏读到的一条新消息（ingest/screen.py expand 从一次读屏的 list.added 拆出来的，旧端直接报 kind=chat）→ (文本, 事件字段)。
    {kind: chat, package, app, conversation, group, both_sides, side: in / out / unknown, sender?, text, before: [{side, sender, text}], ocr?}。
    会话名、发言人、正文按通知那条路的口径填：同一个会话归同一个触发（origin 按包名 + 会话名），通知里见过的同一句不再入库（im_patrol.drop_seen）。
    side=out 是他自己发的（direction=out，不触发，巡检据此知道他回过）；side=unknown 是屏上看不出谁发的：不填发言人，前面几行各自在哪边作为上文一起给判断。
    聊天 App 名单里的、或者这一屏两边都有气泡的算消息；只有一边气泡的别的 App（评论区之类）只记下，不当成有人给他发消息。"""
    from .inbox import IM_PACKAGES

    pkg, conv, body = _s(item.get("package")), _s(item.get("conversation")), scrub(_s(item.get("text")))
    if not pkg or not conv or not body:
        return None
    app_name = _s(item.get("app")) or pkg
    group = item.get("group") is True

    def who(side: str, sender: str) -> str:
        return "我" if side == "out" else (sender or conv) if side == "in" else ""

    side = _s(item.get("side")) if item.get("side") in ("in", "out") else "unknown"
    actor = who(side, _s(item.get("sender")))
    ctx = []
    for b in item.get("before") or []:
        t = scrub(_s(b.get("text"))) if isinstance(b, dict) else ""
        s = _s(b.get("side")) if isinstance(b, dict) else ""
        if t and s != "center":
            ctx.append(f"{who(s, _s(b.get('sender'))) or '（看不出是谁）'}：{t}")
    if side == "unknown":
        ctx.append("（这句是读屏读到的，屏上看不出是对方还是他自己发的）")
    if item.get("ocr") is True:
        ctx.append("（这几句是截图识字读到的，可能有错字）")
    cls = "message" if pkg in CHAT_PACKAGES or pkg in IM_PACKAGES or item.get("both_sides") is True else "notice"
    ev = {"cls": cls, "app": app_name, "package": pkg, "conversation": conv, "actor": actor, "body": body, "group": group,
          "direction": "out" if side == "out" else "in", **({"side": "unknown"} if side == "unknown" else {}), **({"context": ctx[-4:]} if ctx else {})}
    said = f"{actor}：{body}" if actor and (group or side == "out") else body
    return f"读屏 {app_name} · {conv}：{said}", ev


def _ios_reminder(item: dict) -> tuple[str, float | None, str | None]:
    """iPhone 提醒事项（EventKit）：{reminder_id, title, due?, completed?, completed_at?, list?, notes?, priority?, change?, last_updated?}。"""
    rid = _s(item.get("reminder_id"))
    if item.get("change") == "delete":
        return f"提醒事项已删除（reminder_id {rid}）", parse_time(item.get("deleted_at")), f"reminder:{rid}:deleted"
    title, due, notes = _s(item.get("title")), _s(item.get("due")), _s(item.get("notes"))
    text = _join(f"提醒事项：{title or '（无标题）'}", f"到期：{due}" if due else "", f"清单：{_s(item.get('list'))}" if item.get("list") else "",
                 "已完成" if item.get("completed") else "", "重要" if isinstance(item.get("priority"), int) and 0 < item["priority"] <= 4 else "",
                 f"备注：{notes}" if notes else "")
    at = parse_time(item.get("completed_at")) if item.get("completed") else None
    return text, at or parse_time(item.get("last_updated")) or parse_time(due), f"reminder:{rid}:{item.get('last_updated') or ''}:{text}"


def render(src: str, item: dict, platform: str = "android") -> dict | None:
    """一条上报 → Observation（kind/text/observed_at/entities/raw_ref/dedup_key）；渲染不出文本的返回 None。platform=ios 时 raw_ref 记成 ios.<源>。"""
    kind = KINDS[src][0]
    sid = source_id(src, platform)
    ents: list[dict] = []
    at: float | None = None
    raw_ref = dedup = None
    ev: dict | None = None
    file: dict | None = None  # 文件的原始信息（相册照片 / 视频），折进正文末尾的 [meta] 行（file_origin.merge）
    text = ""
    change = item.get("change")

    if src == "contacts":
        cid = _s(item.get("contact_id"))
        if change == "delete":
            at = parse_time(item.get("deleted_at"))
            text, dedup = f"联系人已删除（contact_id {cid}）", f"contact:{cid}:deleted"
        else:
            name = _s(item.get("name"))
            phones = [_s(p.get("number")) for p in item.get("phones") or [] if isinstance(p, dict) and p.get("number")]
            emails = [_s(e.get("address")) for e in item.get("emails") or [] if isinstance(e, dict) and e.get("address")]
            org = _join(_s(item.get("organization")), _s(item.get("job_title")), sep=" ")
            text = _join(f"联系人：{name or '（无名）'}", "电话：" + "、".join(phones) if phones else "", "邮箱：" + "、".join(emails) if emails else "",
                         f"单位：{org}" if org else "", f"备注：{_s(item.get('note'))}" if item.get("note") else "", "星标" if item.get("starred") else "")
            at = parse_time(item.get("last_updated"))
            ents += [{"type": "person", "value": name}] if name else []
            ents += [{"type": "phone", "value": p} for p in phones] + [{"type": "email", "value": e} for e in emails]
            ents += [{"type": "org", "value": _s(item.get("organization"))}] if item.get("organization") else []
            dedup = f"contact:{text}"
        raw_ref = f"row:{sid}:{cid}" if cid else None
    elif src == "calendar":
        eid = _s(item.get("event_id"))
        if change == "delete":
            text, dedup = f"日程已删除（event_id {eid}）", f"event:{eid}:deleted"
        else:
            title, loc = _s(item.get("title")), _s(item.get("location"))
            when = f"{_s(item.get('start'))} 至 {_s(item.get('end'))}" + ("（全天）" if item.get("all_day") else "")
            desc = _s(item.get("description"))
            text = _join(f"日程：{title or '（无标题）'}", f"时间：{when}", f"地点：{loc}" if loc else "", f"日历：{_s(item.get('calendar'))}" if item.get("calendar") else "",
                         "重复" if item.get("recurring") else "", f"说明：{desc}" if desc else "")
            at = parse_time(item.get("start"))
            ents += [{"type": "place", "value": loc}] if loc else []
        raw_ref = f"row:{sid}:{eid}" if eid else None
    elif src == "sms":
        who = _s(item.get("contact_name")) or _s(item.get("address"))
        out = item.get("direction") == "out"
        body = scrub(_s(item.get("body")))
        text = f"短信{'发给' if out else '来自'} {who or '未知号码'}：{body}"
        at = parse_time(item.get("timestamp_local"))
        mid = _s(item.get("message_id"))
        ents += [{"type": "person", "value": _s(item.get("contact_name")), "role": "recipient" if out else "sender"}] if item.get("contact_name") else []
        ents += [{"type": "phone", "value": _s(item.get("address"))}] if item.get("address") else []
        if not out and item.get("contact_name") and body:  # 通讯录里的人发来的短信算聊天；没存名字的多是通知类短信
            ents.append({"type": "chat", "value": _s(item.get("contact_name"))})
        raw_ref = f"msg:android:{mid}" if mid else None
        if at:
            dedup = f"sms:{'out' if out else 'in'}:{_s(item.get('address'))}:{round(at)}:{_digest(body)}"
        elif mid:
            dedup = f"sms:{mid}"
        if who and body:  # 按发件人（通讯录名，没有就号码）成一个会话：主动判断按会话并触发，不同发件人不挤进同一个
            ev = {"cls": "message", "conversation": who, "actor": "我" if out else who, "body": body, "group": False, "direction": "out" if out else "in"}
    elif src == "call_log":
        who = _s(item.get("name")) or _s(item.get("number"))
        typ = CALL_TYPES.get(_s(item.get("type")), _s(item.get("type")) or "通话")
        dur = item.get("duration_s")
        text = _join(f"{typ}：{who or '未知号码'}", f"时长 {int(dur) // 60} 分 {int(dur) % 60} 秒" if isinstance(dur, (int, float)) and dur > 0 else "", sep="，")
        at = parse_time(item.get("timestamp_local"))
        ents += [{"type": "person", "value": _s(item.get("name"))}] if item.get("name") else []
        ents += [{"type": "phone", "value": _s(item.get("number"))}] if item.get("number") else []
        cid = _s(item.get("call_id"))
        if at:
            dedup = f"call:{_s(item.get('number'))}:{round(at)}:{_s(item.get('type'))}:{dur}"
        elif cid:
            dedup = f"call:{cid}"
    elif src == "notifications":
        from .inbox import notification_event

        ev = notification_event(item, scrub)
        if ev is None:  # 系统界面、常驻、本 App、空正文：不是发生在他身上的事
            return None
        text = ev.pop("text")
        at = parse_time(item.get("posted_at"))
        ents += [{"type": "app", "value": ev["app"]}] if ev["app"] else []
        senders = [ev["actor"]] if ev["actor"] else []
        if ev["body"] and is_chat(item) and not ev.get("contentless"):
            ents.append({"type": "chat", "value": ev["conversation"] or ev["app"]})
            senders += [_s(m.get("sender")) for m in item.get("messages") or [] if isinstance(m, dict)]
        ents += [{"type": "person", "value": s, "role": "sender"} for s in dict.fromkeys(senders) if s]
        raw_ref = f"notif:{_s(item.get('key'))}" if item.get("key") else None
    elif src == "photos":
        pid = _s(item.get("photo_id"))
        video = item.get("media") == "video"
        dur = item.get("duration_ms")
        loc = item.get("location") if isinstance(item.get("location"), dict) else {}
        lat, lon = loc.get("latitude"), loc.get("longitude")
        text = _join(f"相册新增{'视频' if video else '照片'}：{_s(item.get('name')) or pid}",
                     f"拍摄于 {_s(item.get('taken_at'))}" if item.get("taken_at") else "",
                     f"时长 {int(dur) // 60000} 分 {int(dur) // 1000 % 60} 秒" if video and isinstance(dur, (int, float)) and dur > 0 else "",
                     f"相册 {_s(item.get('album'))}" if item.get("album") else "", f"来源 {_s(item.get('source'))}" if item.get("source") else "",
                     f"{item.get('width')}×{item.get('height')}" if item.get("width") and item.get("height") else "",
                     f"地点 {lat}, {lon}" if lat is not None and lon is not None else "", sep="，")
        # 「相册新增」发生在进相册那一刻（added_at，0.3.9.4 起端上报）：拍了几小时后才导入的一批照样算新到的材料；旧端没有就用拍摄时间
        at = parse_time(item.get("added_at")) or parse_time(item.get("taken_at"))
        ents += [{"type": "place", "value": f"{lat},{lon}"}] if lat is not None and lon is not None else []
        raw_ref, dedup = (f"row:android.photos:{pid}", f"photo:{pid}") if pid else (None, None)
        file = {"created_at": parse_time(item.get("taken_at")), "taken_at": parse_time(item.get("taken_at")), "added_at": parse_time(item.get("added_at")),
                "modified_at": parse_time(item.get("modified_at")), "size_bytes": item.get("size"), "mime": item.get("mime"),
                "path": _s(item.get("path")), "duration_ms": dur if video else None}  # 文件原始信息（旧端没有的键就缺，回退到 observed_at）
        if item.get("name") and item.get("taken_at"):
            dedup = f"photo:{_s(item.get('name'))}:{_s(item.get('taken_at'))}:{item.get('width')}x{item.get('height')}"
    elif src == "location":
        lat, lon = item.get("latitude"), item.get("longitude")
        if lat is None or lon is None:
            return None
        acc = item.get("accuracy_m")
        text = f"位置：{lat}, {lon}" + (f"（精度约 {round(float(acc))} 米）" if isinstance(acc, (int, float)) else "")
        at = parse_time(item.get("timestamp_local"))
        ents.append({"type": "place", "value": f"{lat},{lon}"})
    elif src == "screen" and item.get("kind") == "chat":
        r = screen_chat_item(item)
        if r is None:
            return None
        text, ev = r
        at = parse_time(item.get("ts_ms"))
        ents.append({"type": "app", "value": ev["app"]})
        ents.append({"type": "chat", "value": ev["conversation"]})
        ents += [{"type": "person", "value": ev["actor"], "role": "sender"}] if ev["actor"] and ev["direction"] == "in" else []
    elif src == "screen":
        # 手机端已降噪、密码类字段已遮成 [redacted]；这里只再抹一遍验证码
        app_name, pkg = _s(item.get("app")), _s(item.get("package"))
        ocr = scrub(_s(item.get("ocr")))
        text = _join(scrub(_s(item.get("summary"))), f"[截图识字]\n{ocr}" if ocr else "", sep="\n")
        at = parse_time(item.get("ts_ms"))
        ents += [{"type": "app", "value": app_name or pkg}] if (app_name or pkg) else []
        dedup = f"screen:{pkg}:{_s(item.get('digest'))}" + (f":{_digest(ocr)}" if ocr else "") if item.get("digest") else None
    elif src == "reminders" and platform == IOS:
        text, at, dedup = _ios_reminder(item)
        rid = _s(item.get("reminder_id"))
        raw_ref = f"row:{sid}:{rid}" if rid else None
    elif src == "app_watch":
        r = app_watch_item(item)
        if r is None:
            return None
        text, ev, dedup = r
        at = parse_time(item.get("ts_ms"))
        ents.append({"type": "app", "value": ev["app"]})
        ents.append({"type": "order", "value": _s(item.get("order_id")) or ev["conversation"]} if ev["cls"] == "order" else {"type": "chat", "value": ev["conversation"]})
    else:
        text = _generic(item)
        if src == "geofences" and item.get("label"):
            ents.append({"type": "place", "value": _s(item.get("label"))})
        at = next((t for t in (parse_time(item.get(k)) for k in ("timestamp_local", "triggered_at", "time", "next_alarm_local", "start")) if t), None)
        text = {"alarms": "闹钟：", "battery": "电量：", "geofences": "地点提醒：", "health": "健康：", "reminders": "提醒："}.get(src, "") + text

    text = text.strip()[:MAX_TEXT]
    if not text:
        return None
    if file:
        text = file_origin.merge(text, file)
    ob: dict = {"kind": kind, "text": text, "entities": [e for e in ents if e.get("value")]}
    if src in ("notifications", "app_watch") or (src in ("sms", "screen") and ev):
        ob["event"] = ev
    if src == "app_watch" or (src == "sms" and dedup):  # 去重按订单状态 / 会话最后一句 / 短信 id，不按 10 分钟一桶：45 分钟后再看到同一个状态不算新事件
        ob["dedup_key_fixed"] = True
    if at:
        ob["observed_at"] = at
    if raw_ref:
        ob["raw_ref"] = raw_ref
    if dedup:
        ob["dedup_key"] = dedup
    return ob


def _digest(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()[:16]


class AndroidIngest:
    def __init__(self, app: "App", db: "DB"):
        self.app = app
        self.db = db
        self._registered: set[str] = set()

    def platform_of(self, device_id: str | None) -> str:
        """上报设备的平台：节点表 → 设备表，都查不到按安卓（旧路径、进程内注入）。"""
        if not device_id:
            return "android"
        nodes = getattr(self.app, "nodes", None)
        d = nodes.describe(device_id) if nodes is not None else None
        plat = (d or {}).get("platform") or ""
        if not plat:
            auth = getattr(self.app, "auth", None)
            try:
                plat = ((auth.device(device_id) if auth is not None else None) or {}).get("platform") or ""
            except Exception:  # noqa: BLE001  测试替身没有设备表
                plat = ""
        return IOS if plat == IOS else "android"

    def accepts(self, src: str, platform: str) -> bool:
        return src in IOS_SOURCES if platform == IOS else src in KINDS

    def register(self, src: str, permission: str | None = None, platform: str = "android") -> None:
        sid = IOS_PHOTOS if platform == IOS and src == "photos" else source_id(src, platform)
        if sid in self._registered and permission is None:
            return
        cur = self.app.ingest.get_source(sid)
        perm = permission or (cur["permission"] if cur else "not_determined")
        plat = IOS if platform == IOS else "android"
        if cur is None or cur["permission"] != perm or cur["platform"] != plat:
            origin = "image" if sid == IOS_PHOTOS else KINDS[src][1]
            self.app.ingest.register_source(sid, platform=plat, origin_kind=origin, permission=perm)
        self._registered.add(sid)

    def on_capabilities(self, client_id: str, data_sources: Any, platform: str | None = None) -> None:
        """手机报的 data_sources{源: {is_permission_granted, emits_proactively, supports_backfill}} → 登记源、更新授权状态。
        iPhone 报 IOS_SOURCES 和 photos（登记成图片内容源 ios.photos）。"""
        if not isinstance(data_sources, dict):
            return
        plat = IOS if (platform or self.platform_of(client_id)) == IOS else "android"
        for src, d in data_sources.items():
            if not isinstance(d, dict) or not (self.accepts(src, plat) or (plat == IOS and src == "photos")):
                continue
            g = d.get("is_permission_granted")
            try:
                self.register(src, "granted" if g is True else "denied" if g is False else None, plat)
            except Exception:  # 登记失败不影响能力上报
                log.exception("register %s source %s from %s", plat, src, client_id)

    def receive(self, device_id: str | None, src: str, items: list, **kw: Any) -> int:
        """device.data.publish 回应前同步调：落库失败把来源标 error 再抛出，手机不确认这批、下次重发。iPhone 报了它不该有的源（短信等）丢弃。"""
        plat = self.platform_of(device_id)
        if not self.accepts(src, plat):
            log.info("%s 不收 %s 源的 device.data（%s），丢弃", plat, src, device_id)
            return 0
        try:
            return self.store(device_id, src, items, platform=plat, **kw)
        except Exception as e:
            log.exception("%s ingest %s", plat, src)
            sid = source_id(src, plat)
            if self.app.ingest.get_source(sid):
                self.app.ingest.set_state(sid, "error", f"{type(e).__name__}: {e}")
            raise

    def store(self, device_id: str | None, src: str, items: list, *, mode: str | None = None, done: bool = False, partial: str | None = None,
              history: dict | None = None, platform: str = "android", clock_skew: float | None = None) -> int:
        """一批上报落库，返回新增条数。回填批在水位里按设备记进度（running / done；partial = 读到底了但系统只让读一部分，带原因）；
        往更早读的批（mode=history）按设备记 history{oldest_at, left, done, at}（ingest/history.py）。"""
        ing = self.app.ingest
        if not ing.on():
            return 0
        self.register(src, platform=platform)
        sid = source_id(src, platform)
        if src == "screen":  # 一次读屏一条：列表里新多出来、算消息的几行另拆成 kind=chat
            from .screen import expand

            items = [x for i in items if isinstance(i, dict) for x in expand(i)]
        obs = [o for o in (render(src, i, platform) for i in items if isinstance(i, dict)) if o]
        if src in ("notifications", "app_watch", "screen"):  # 同一句话通知里看到过、副屏在会话列表里或读屏在会话页上又读到：只入库一次
            from ..initiative.im_patrol import drop_seen

            obs = drop_seen(self.db, src, obs)
        cursor = None
        if mode == "backfill" and device_id:
            cur = ing.get_cursor(sid) or {}
            bf = dict(cur.get("backfill") or {})
            bf[device_id] = ({"state": "partial", "reason": partial, "at": round(now(), 3)} if partial
                             else {"state": "done" if done else "running", "at": round(now(), 3)})
            cursor = {**cur, "backfill": bf}
        elif mode == "history" and device_id and history:
            cur = ing.get_cursor(sid) or {}
            cursor = {**cur, "history": {**dict(cur.get("history") or {}), device_id: history}}
        elif ing.get_cursor(sid) is None:
            cursor = {"last_report_at": round(now(), 3)}
        watch = watch_round(items) if src == "app_watch" else None
        if watch is not None:
            cursor = {**(cursor or ing.get_cursor(sid) or {}), "watch": watch}
        added = ing.put_observations(sid, obs, cursor=cursor, device_id=device_id, clock_skew=clock_skew)
        if watch is not None and watch.get("reason"):  # 没有 shell 通道 / 无障碍没开：这一类不做，原因在水位 watch.reason
            ing.set_state(sid, "unavailable")
        return added


def watch_round(items: list) -> dict | None:
    """app_watch 一批里最后一条 round（每轮巡视一条，没读到变化也发）→ 水位里的 watch：
    {at, next_in_s, expected_interval_s, tracking, apps{包: 结果}, reason?, deferred?}。来源健康监控按 at + expected_interval_s 判断这一源断没断。"""
    r = next((i for i in reversed(items) if isinstance(i, dict) and i.get("kind") == "round"), None)
    if r is None:
        return None
    at = parse_time(r.get("ts_ms")) or now()
    nxt = r.get("next_in_s") if isinstance(r.get("next_in_s"), (int, float)) and not isinstance(r.get("next_in_s"), bool) else None
    apps = {str(k)[:80]: str(v)[:80] for k, v in (r.get("apps") or {}).items()} if isinstance(r.get("apps"), dict) else {}
    out = {"at": round(at, 3), "apps": apps, "tracking": int(r.get("tracking") or 0) if isinstance(r.get("tracking"), int) else 0}
    if nxt is not None:
        # 推迟（熄屏 / 低电量 / 用户在用）会让下一轮晚到：给健康监控的预期间隔放宽一倍
        out.update(next_in_s=int(nxt), expected_interval_s=int(nxt) * 2)
    reason, deferred = _s(r.get("unavailable")), _s(r.get("deferred"))
    if reason:
        out["reason"] = reason[:200]
    if deferred:  # 熄屏 / 低电量 / 用户在用手机：这一轮推迟了，源是好的
        out["deferred"] = deferred[:80]
    return out


def backfill_state(app: "App", src: str) -> dict:
    """android.<src> 水位里的回填进度 {device_id: {state, at}}；没登记 / 没回填过是空。"""
    row = app.ingest.get_source(source_id(src))
    return dict(((row or {}).get("cursor") or {}).get("backfill") or {})
