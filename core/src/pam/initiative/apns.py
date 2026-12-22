# iPhone 站外通知（APNs，token 方式）：推不推、响不响仍由 push.stamp 定（和 Android 同一套分档、去重、间隔），这里只把放行的那条
# 经 HTTP/2 发到 api.push.apple.com（开发包的设备 token 发 api.sandbox.push.apple.com）。端上前台时自己压掉（willPresent），这里不判。
# 配置 config.toml [apns]：key_file（developer.apple.com → Keys 新建、勾 Apple Push Notifications service 的 .p8）、key_id、team_id、topic（App 的 bundle id）。
# 密钥文件只放在 Core 的数据目录或 ops/secrets 这类不入仓的地方；没配 / 缺 h2 时只记一行原因，不影响别的。
# 设备：push.apns.register {token, env} 把这台 iPhone 的 device token 记进 apns_tokens；设备被移除时一并删掉。
# 合并：同一会话的消息用同一个 collapse-id（新的顶掉旧的）+ thread-id；alert=false 不响（interruption-level passive）；审批 / 登录卡已决定、
# 会话在别处看过后发一条静默推送（content-available）让端上撤掉通知。不带角标数字。说明：docs/design/push.md「iPhone（APNs）」。
# 实时活动：登记时带了 live_token（push-to-start）的 iPhone，待批的审批另推一条开始实时活动（build_live），锁屏上只提醒、不带按钮，点开卡再批。
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from ..store.db import now
from ..store.workspace import DEFAULT_NAME
from ..identity import trust
from ..base.rpc_base import Route

if TYPE_CHECKING:
    from ..app import App
    from ..store.db import DB
    from ..conf.config import Config
    from ..store.events import EventBus

log = logging.getLogger("pam.apns")
HOSTS = {"production": "https://api.push.apple.com", "sandbox": "https://api.sandbox.push.apple.com"}
ENVS = tuple(HOSTS)
DEFAULT_TOPIC = "dev.yoli.pam.ios"
TOKEN_RE = re.compile(r"^[0-9a-fA-F]{64,200}$")
JWT_TTL_S = 40 * 60  # Apple：provider token 最长 1 小时有效、20 分钟内不要换
OUTSTANDING_S = 24 * 3600  # 发过的通知记多久（只为之后发「撤掉」）
DROP_REASONS = ("BadDeviceToken", "Unregistered", "DeviceTokenNotForTopic", "TopicDisallowed")
_SCHEMA = ("CREATE TABLE IF NOT EXISTS apns_tokens (node_id TEXT PRIMARY KEY, token TEXT NOT NULL, env TEXT NOT NULL, topic TEXT NOT NULL DEFAULT '',"
           " updated_at REAL NOT NULL, last_error TEXT NOT NULL DEFAULT '')")
# 审批实时活动的 push-to-start token（iPhone 17.2 起）：有待批的审批时推一条开始，锁屏 / 灵动岛上直接点允许 / 拒绝
_LIVE_SCHEMA = "CREATE TABLE IF NOT EXISTS apns_live_tokens (node_id TEXT PRIMARY KEY, token TEXT NOT NULL, updated_at REAL NOT NULL)"
LIVE_ATTRIBUTES = "ApprovalAttributes"  # 端上 ios/FamiliarWidgets/Shared/ApprovalActivity.swift 的类型名，字段名同它的属性
LIVE_STALE_S = 30 * 60  # 半小时没处理，锁屏上显示为过时

# transport(url, headers, body) -> (HTTP 状态, 回应 JSON 或 {})；测试换成假 APNs
Transport = Callable[[str, dict, bytes], Awaitable[tuple[int, dict]]]


class Unavailable(Exception):
    pass


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def provider_token(key_pem: bytes, key_id: str, team_id: str, iat: int) -> str:
    """ES256 JWT：header {alg, kid}，claims {iss=team_id, iat}。"""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

    key = serialization.load_pem_private_key(key_pem, None)
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise ValueError("APNs 密钥要是 .p8（P-256）")
    head = _b64(json.dumps({"alg": "ES256", "kid": key_id}, separators=(",", ":")).encode())
    body = _b64(json.dumps({"iss": team_id, "iat": iat}, separators=(",", ":")).encode())
    r, s = decode_dss_signature(key.sign(f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256())))
    return f"{head}.{body}.{_b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


async def _httpx_transport_factory() -> Transport:
    try:
        import h2  # noqa: F401  httpx 的 HTTP/2 要它
        import httpx
    except ImportError as e:
        raise Unavailable("缺少 h2（APNs 只收 HTTP/2）：core 依赖里有 h2，重新同步一次依赖") from e
    client = httpx.AsyncClient(http2=True, timeout=httpx.Timeout(15.0, connect=10.0))

    async def send(url: str, headers: dict, body: bytes) -> tuple[int, dict]:
        r = await client.post(url, headers=headers, content=body)
        try:
            data = r.json() if r.content else {}
        except ValueError:
            data = {}
        return r.status_code, data if isinstance(data, dict) else {}

    return send


def _cut(s: Any, n: int) -> str:
    t = re.sub(r"\s+", " ", str(s or "")).strip()
    return t if len(t) <= n else t[: n - 1] + "…"


class Apns:
    def __init__(self, app: "App", db: "DB", cfg: "Config", bus: "EventBus", transport: Transport | None = None):
        self.app = app
        self.db, self.cfg, self.bus = db, cfg, bus
        self._transport = transport
        self._jwt: tuple[str, float] | None = None
        self.error = ""  # 最近一次整体性的问题（没配、密钥不对、缺 h2），给 push.apns.status
        self._outstanding: dict[str, float] = {}  # collapse-id → 发出时间
        self._tasks: set[asyncio.Task] = set()
        app.db.ensure([_SCHEMA, _LIVE_SCHEMA])

    # ---------- 配置 ----------
    def conf(self) -> dict:
        c = getattr(self.cfg, "apns", None) or {}
        return {"key_file": str(c.get("key_file") or ""), "key_id": str(c.get("key_id") or ""), "team_id": str(c.get("team_id") or ""),
                "topic": str(c.get("topic") or DEFAULT_TOPIC)}

    def configured(self) -> bool:
        c = self.conf()
        return bool(c["key_file"] and c["key_id"] and c["team_id"])

    def _bearer(self, fresh: bool = False) -> str:
        t = time.time()
        if self._jwt and not fresh and t - self._jwt[1] < JWT_TTL_S:
            return self._jwt[0]
        c = self.conf()
        pem = Path(c["key_file"]).expanduser().read_bytes()
        tok = provider_token(pem, c["key_id"], c["team_id"], int(t))
        self._jwt = (tok, t)
        return tok

    # ---------- 设备 ----------
    def register(self, node_id: str, token: str, env: str, topic: str = "", live_token: str = "") -> None:
        if not node_id:
            raise ValueError("没有设备 id")
        if not TOKEN_RE.match(token or ""):
            raise ValueError("token 要是 APNs 给的十六进制 device token")
        if live_token and not TOKEN_RE.match(live_token):
            raise ValueError("live_token 要是 APNs 给的十六进制 token")
        if env not in ENVS:
            raise ValueError(f"env 取 {' / '.join(ENVS)}")
        with self.db.write() as c:
            c.execute("INSERT INTO apns_tokens(node_id,token,env,topic,updated_at,last_error) VALUES(?,?,?,?,?,'')"
                      " ON CONFLICT(node_id) DO UPDATE SET token=excluded.token, env=excluded.env, topic=excluded.topic,"
                      " updated_at=excluded.updated_at, last_error=''", (node_id, token.lower(), env, topic, now()))
            if live_token:
                c.execute("INSERT INTO apns_live_tokens(node_id,token,updated_at) VALUES(?,?,?)"
                          " ON CONFLICT(node_id) DO UPDATE SET token=excluded.token, updated_at=excluded.updated_at", (node_id, live_token.lower(), now()))

    def unregister(self, node_id: str) -> bool:
        with self.db.write() as c:
            c.execute("DELETE FROM apns_live_tokens WHERE node_id=?", (node_id,))
            return c.execute("DELETE FROM apns_tokens WHERE node_id=?", (node_id,)).rowcount > 0

    def devices(self, live: bool = False) -> list[dict]:
        """live=True：有实时活动 token 的设备，token 换成实时活动的那个（环境、topic 跟着设备）"""
        if live:
            return self.db.all("SELECT t.node_id, l.token, t.env, t.topic, t.updated_at, t.last_error FROM apns_live_tokens l"
                                   " JOIN apns_tokens t ON t.node_id = l.node_id ORDER BY t.updated_at")
        return self.db.all("SELECT node_id, token, env, topic, updated_at, last_error FROM apns_tokens ORDER BY updated_at")

    def status(self) -> dict:
        return {"configured": self.configured(), "devices": len(self.devices()), "error": self.error or None}

    # ---------- 事件 → 通知 ----------
    def attach(self) -> None:
        self.bus.observe(self._on_event)

    def _on_event(self, ev: dict) -> None:
        event, p = ev.get("event") or "", ev.get("payload") or {}
        msgs = [m for m in (self.build(event, p), self.build_live(event, p)) if m is not None]
        if not msgs or not self.devices():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        for msg in msgs:
            t = loop.create_task(self.deliver(msg))
            self._tasks.add(t)
            t.add_done_callback(self._tasks.discard)

    def build_live(self, event: str, p: dict) -> dict | None:
        """待批的审批 → 开始一个实时活动（push-to-start）。付款（要先解锁）和危险命令（要看全文）不开；已决定后端上自己收起（跟着静默推送 dismiss）。"""
        if event != "approval.requested" or not isinstance(p.get("push"), dict) or not p["push"].get("alert", True):
            return None
        card = p.get("card") if isinstance(p.get("card"), dict) else {}
        aid = str(p.get("approval_id") or "")
        if not aid or bool(p.get("payment")) or card.get("kind") in ("payment", "danger"):
            return None
        title, body = self._approval_text(card, False, self._en())
        ts = int(time.time())
        aps = {"timestamp": ts, "event": "start", "attributes-type": LIVE_ATTRIBUTES, "attributes": {"approvalId": aid},
               "content-state": {"title": title, "body": body or title, "status": "pending"}, "stale-date": ts + LIVE_STALE_S}
        return {"push_type": "liveactivity", "priority": "10", "collapse": "", "live": True, "body": {"aps": aps}}

    def _en(self) -> bool:
        return getattr(self.cfg, "language", "zh") == "en"

    def _name(self) -> str:
        try:
            return str(self.app.persona.public_identity().get("name") or DEFAULT_NAME)
        except Exception:  # noqa: BLE001  测试替身没有人设
            return DEFAULT_NAME

    def build(self, event: str, p: dict) -> dict | None:
        """事件 → {headers 片段, body}；不推的返回 None。push 戳为 None / 没有的不推（站内就够）。"""
        if event == "approval.decided":
            key = f"apr:{p.get('approval_id')}"
            return self._dismiss([key]) if key in self._outstanding else None
        if event == "sessions.updated" and p.get("change") == "seen" and p.get("session_id"):
            key = f"s:{p['session_id']}"
            return self._dismiss([key]) if key in self._outstanding else None
        push = p.get("push")
        if not isinstance(push, dict):
            return None
        alert = bool(push.get("alert", True))
        en = self._en()
        if event == "bot_message":
            sid = str(p.get("session_id") or "main")
            lab = p.get("label")  # Familiar 自己发起的那几类（msg_label）：标题用标签那一行「哪一类 · 哪一件 · 状态」，同聊天里那条顶上写的
            title = (str(lab.get("text") or "") if isinstance(lab, dict) else "") or str(p.get("notify_title") or "") or (
                self._name() if sid == "main" else str(p.get("title") or "") or self._name())
            body = p.get("notify_body") or p.get("preview") or ""
            info = {"kind": "message", "session_id": sid, "message_id": p.get("message_id")}
            return self._alert(_cut(title, 60), _cut(body, 300), collapse=f"s:{sid}", thread=f"s:{sid}", alert=alert, info=info)
        if event == "approval.requested":
            aid = str(p.get("approval_id") or "")
            card = p.get("card") if isinstance(p.get("card"), dict) else {}
            pay = bool(p.get("payment")) or card.get("kind") == "payment"
            src = (p.get("source") or {}).get("kind") if isinstance(p.get("source"), dict) else None
            sid = str(p.get("session_id") or "main") if (src or "chat") == "chat" else "main"
            title, body = self._approval_text(card, pay, en)
            info = {"kind": "approval", "approval_id": aid, "session_id": sid, "payment": pay}
            # 所有审批通知（付款、危险命令、普通 send 类……）一律只提醒、不带按钮 / 通知类别：点开卡再批（规矩《审批卡》《付款确认》；Core 也拒 via=notification 的批准）
            return self._alert(title, body, collapse=f"apr:{aid}", thread="approvals", alert=alert, info=info)
        if event == "security.notice":  # 登录安全通知（auth_security.py）：文案 Core 已按语言写好，不经模型
            title, body = str(p.get("notify_title") or ""), str(p.get("notify_body") or "")
            if not title:
                return None
            return self._alert(_cut(title, 60), _cut(body, 300), collapse=f"sec:{p.get('event_id')}", thread="security", alert=alert,
                               info={"kind": "security", "event_id": p.get("event_id")})
        return None

    def _approval_text(self, card: dict, pay: bool, en: bool) -> tuple[str, str]:
        if pay:
            rows = {r.get("key"): r.get("value") for r in card.get("rows") or [] if isinstance(r, dict)} if isinstance(card.get("rows"), list) else {}
            amount = (rows.get("amount") or {}).get("value") if isinstance(rows.get("amount"), dict) else rows.get("amount")
            if not amount and isinstance(card.get("rows"), dict):
                amount = (card["rows"].get("amount") or {}).get("value")
            shop = card.get("merchant") or card.get("shop") or ""
            body = " · ".join(_cut(x, 60) for x in (shop, amount) if x)
            return ("Approve a payment" if en else "要你确认一笔付款"), (body + ("\nEach payment needs your OK" if en else "\n付款每一笔都要你点头")).strip()
        if card.get("kind") == "danger":
            cmd = str(card.get("command") or "").split("\n", 1)[0]
            dev = card.get("device_display") or ""
            head = f"{dev}：{cmd}" if dev and not en else (f"{dev}: {cmd}" if dev else cmd)
            return ("Run a risky command" if en else "要运行危险命令"), _cut(head, 200) + ("\nOpen it to read the full command before approving" if en else "\n点开看完整命令后再批")
        if card.get("kind") == "send":
            who = card.get("recipient_display") or card.get("recipient") or ""
            body = card.get("edited_body") or card.get("body") or ""
            return ("Approve sending" if en else "要你确认发出去"), _cut(f"{who}：{body}" if who else body, 300)
        what = card.get("title") or card.get("summary") or card.get("body") or ""
        return ("Needs your OK" if en else "要你确认一件事"), _cut(what, 300)

    def _alert(self, title: str, body: str, *, collapse: str, thread: str, alert: bool, info: dict) -> dict:
        aps: dict = {"alert": {"title": title, "body": body or title}, "thread-id": thread,
                     "interruption-level": "active" if alert else "passive"}
        if alert:
            aps["sound"] = "default"
        return {"push_type": "alert", "priority": "10" if alert else "5", "collapse": collapse[:64],
                "body": {"aps": aps, "familiar": {k: v for k, v in info.items() if v not in (None, "")}}}

    def _dismiss(self, keys: list[str]) -> dict:
        for k in keys:
            self._outstanding.pop(k, None)
        return {"push_type": "background", "priority": "5", "collapse": "", "body": {"aps": {"content-available": 1}, "familiar": {"dismiss": keys}}}

    # ---------- 发 ----------
    async def _transport_fn(self) -> Transport:
        if self._transport is None:
            self._transport = await _httpx_transport_factory()
        return self._transport

    async def deliver(self, msg: dict) -> dict:
        """发给每台登记的 iPhone；回 {sent, failed, dropped}。整体问题（没配、密钥被拒、缺 h2）记进 self.error。"""
        out = {"sent": 0, "failed": 0, "dropped": 0}
        if not self.configured():
            self.error = "没配 APNs 密钥（config.toml [apns]）"
            return out
        try:
            send = await self._transport_fn()
            bearer = self._bearer()
        except Unavailable as e:
            self.error = str(e)
            log.warning("APNs 发不了：%s", e)
            return out
        except (OSError, ValueError) as e:
            self.error = f"APNs 密钥读不了：{type(e).__name__}"
            log.warning("APNs 密钥读不了（%s）", type(e).__name__)
            return out
        topic_default = self.conf()["topic"]
        body = json.dumps(msg["body"], ensure_ascii=False, separators=(",", ":")).encode()
        if msg["collapse"]:
            self._outstanding[msg["collapse"]] = now()
            cut = now() - OUTSTANDING_S
            self._outstanding = {k: v for k, v in self._outstanding.items() if v >= cut}
        live = bool(msg.get("live"))
        for d in self.devices(live=live):
            topic = (d["topic"] or topic_default) + (".push-type.liveactivity" if live else "")
            headers = {"apns-push-type": msg["push_type"], "apns-priority": msg["priority"], "apns-topic": topic}
            if msg["collapse"]:
                headers["apns-collapse-id"] = msg["collapse"]
            url = f"{HOSTS.get(d['env'], HOSTS['production'])}/3/device/{d['token']}"
            for attempt in (0, 1):
                try:
                    code, data = await send(url, {**headers, "authorization": f"bearer {bearer}"}, body)
                except Exception as e:  # noqa: BLE001  网络问题：这一条这台算失败，不重试（下一条照发）
                    code, data = 0, {"reason": type(e).__name__}
                reason = str(data.get("reason") or "")
                if code == 403 and reason == "ExpiredProviderToken" and attempt == 0:
                    bearer = self._bearer(fresh=True)
                    continue
                break
            if code == 200:
                out["sent"] += 1
                continue
            if code == 410 or reason in DROP_REASONS:
                if live:  # 只丢实时活动的 token，普通通知照发
                    with self.db.write() as c:
                        c.execute("DELETE FROM apns_live_tokens WHERE node_id=?", (d["node_id"],))
                else:
                    self.unregister(d["node_id"])
                out["dropped"] += 1
                log.info("APNs 说 %s 的 token 不能用了（%s），删掉，等它下次登记", d["node_id"], reason or code)
                continue
            out["failed"] += 1
            if code == 403 and reason == "BadEnvironmentKeyInToken":
                self.error = (f"这把 APNs Key 不能用于 {d['env']} 环境：TestFlight / App Store 包要 Production，开发包要 Sandbox，"
                              "在 developer.apple.com → Keys 里把环境改成 Sandbox & Production 或另建一把")
            elif code == 403:
                self.error = f"APNs 拒绝了密钥（{reason or code}）：要用勾了 Apple Push Notifications service 的那把 Key"
            with self.db.write() as c:
                c.execute("UPDATE apns_tokens SET last_error=? WHERE node_id=?", (f"{code} {reason}".strip()[:120], d["node_id"]))
            log.warning("APNs 发给 %s 失败：%s %s", d["node_id"], code, reason)
        if out["sent"] and not out["failed"]:
            self.error = ""
        return out


def routes(app) -> "list[Route]":
    from ..base.rpc_base import RpcError

    def node_of(p: dict, conn) -> str:
        who = conn.who if conn is not None else {}
        nid = str(p.get("node_id") or who.get("node_id") or "")
        if conn is not None and nid not in trust.subject_nodes(conn):
            raise RpcError("forbidden", "只能登记这条连接自己的设备")
        if not nid:
            raise RpcError("bad_request", "缺少 node_id")
        return nid

    async def register(p, conn):
        try:
            app.apns.register(node_of(p, conn), str(p.get("token") or ""), str(p.get("env") or "production"), str(p.get("topic") or ""),
                              str(p.get("live_token") or ""))
        except ValueError as e:
            raise RpcError("bad_request", str(e)) from None
        return app.apns.status()

    async def unregister(p, conn):
        return {"removed": app.apns.unregister(node_of(p, conn))}

    async def status(p, conn):
        return app.apns.status()

    return [
        Route("push.apns.register", register, owner="U19-proactive", kind="write"),
        Route("push.apns.unregister", unregister, owner="U19-proactive", kind="write", audience="internal"),
        Route("push.apns.status", status, owner="U19-proactive", kind="read", audience="internal")]
