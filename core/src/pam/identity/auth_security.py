# 登录安全：登录事件与系统通知（docs/design/user-device-management.md §5 M4）。
# Throttle：auth_throttle 表的一层通用「按 scope 存一行 JSON」计数（来源只存加盐哈希，盐在 kv owner.throttle_salt，不存 IP 明文）。
#   口令连错的按来源锁、全局失败阈值收紧、熟来源、auth.guard.release 手动解除都在本轮**物理删除**：
#   身份内核没有口令了，能收紧的东西不存在，guard 这套阈值/解除逻辑一并消失；表保留（重置保留、不导出），留给按来源计数的场景。
# Events：成功加入 / 其他设备被退出 / 设备被移除都记一行 login_events，并发 security.notice（系统通知：文案由 Core 按语言写好，
#   不经模型；push 戳恒为 security 类，不受「推送档位」和安静时段限制），最近 EVENT_KEEP_DAYS 天的事件设备页可看。
# 用法：Throttle(app.db) / events.record(app, kind, ...) / events.recent(app)
from __future__ import annotations

import hashlib
import json
import secrets
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..app import App
    from ..store.db import DB

# ---------- 限速常量（口令连错的按来源规则沿用 access.py 原值） ----------
SOURCE_STALE_S = 86400            # 一天没再错：该来源从头算
TRUST_TTL_S = 30 * 86400          # 「熟来源」：近 30 天在这个来源上成功登录过
TRUST_MAX = 200                   # 熟来源最多记这么多（超了丢最旧的）
SWEEP_AFTER_S = 2 * 86400         # 过期这么久的来源行才清

EVENT_KEEP_DAYS = 90
EVENT_MAX = 500
# 这些事件发系统通知（其余只记录）。口令变更 / 恢复码这几个 kind 已随口令与恢复码一起删除，不再产生
NOTIFY_KINDS = ("device_joined", "logout_others")
ALWAYS_ON: tuple[str, ...] = ()
SECURITY_NOTICE = "security.notice"


def _now() -> float:
    return time.time()  # 取属性：测试 monkeypatch time.time 能挪动这里


class Throttle:
    """按 scope 存的一行 JSON 计数：fail:<来源哈希> / ask:<来源哈希> / rec:<来源哈希> / trust:<来源哈希> / global / change / dataops。"""

    def __init__(self, db: "DB"):
        self.db = db

    # ----- 存取 -----
    def salt(self) -> str:
        s = self.db.kv_get("owner.throttle_salt")
        if not s:
            s = secrets.token_hex(16)
            self.db.kv_set("owner.throttle_salt", s)
        return s

    def key(self, scope: str, source: str = "") -> str:
        if not source:
            return scope
        return f"{scope}:" + hashlib.sha256((self.salt() + "|" + source).encode()).hexdigest()[:20]

    def get(self, key: str) -> dict | None:
        r = self.db.one("SELECT data FROM auth_throttle WHERE scope=?", (key,))
        if not r:
            return None
        try:
            d = json.loads(r["data"])
        except ValueError:
            return None
        return d if isinstance(d, dict) else None

    def put(self, key: str, data: dict) -> None:
        with self.db.write() as c:
            c.execute("INSERT INTO auth_throttle(scope,data,updated_at) VALUES(?,?,?) ON CONFLICT(scope) DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at",
                      (key, json.dumps(data), _now()))

    def drop(self, key: str) -> None:
        with self.db.write() as c:
            c.execute("DELETE FROM auth_throttle WHERE scope=?", (key,))

    def count(self, prefix: str) -> int:
        r = self.db.one("SELECT COUNT(*) AS n FROM auth_throttle WHERE scope LIKE ?", (prefix + "%",))
        return int(r["n"]) if r else 0

    def sweep(self) -> None:
        """清掉早就过期的来源行（锁定已解、一天以上没再错 / 熟来源过期 / 申请记录过了窗口）。"""
        t = _now()
        with self.db.write() as c:
            for r in c.execute("SELECT scope, data FROM auth_throttle WHERE scope LIKE 'fail:%' OR scope LIKE 'rec:%' OR scope LIKE 'ask:%' OR scope LIKE 'trust:%'").fetchall():
                try:
                    d = json.loads(r["data"])
                except ValueError:
                    d = {}
                scope = r["scope"]
                if scope.startswith("trust:"):
                    dead = t - float(d.get("at", 0)) > TRUST_TTL_S
                elif scope.startswith("ask:"):
                    dead = not [x for x in d.get("times", []) if t - x < SWEEP_AFTER_S]
                else:
                    dead = float(d.get("until", 0)) < t and t - float(d.get("at", 0)) > SWEEP_AFTER_S
                if dead:
                    c.execute("DELETE FROM auth_throttle WHERE scope=?", (scope,))

    # ----- 按来源的连错计数（口令已删除，只留通用计数：数据操作等按来源的失败次数用它） -----
    def fail(self, key: str, max_n: int, locks: tuple[int, ...]) -> int:
        """记一次错；返回锁住前还能再试几次（0 = 这次刚锁上）。"""
        t = _now()
        f = self.get(key)
        if f is None or t - float(f.get("at", 0)) > SOURCE_STALE_S:
            f = {"n": 0, "stage": 0, "until": 0.0, "at": t}
        f["n"], f["at"] = int(f["n"]) + 1, t
        if f["n"] >= max_n:
            f["until"] = t + locks[min(int(f["stage"]), len(locks) - 1)]
            f["n"], f["stage"] = 0, int(f["stage"]) + 1
            self.put(key, f)
            return 0
        self.put(key, f)
        return max_n - f["n"]

    # ----- 一个窗口内最多 N 次（改口令 / 数据操作前验口令输错；登录申请频率共用） -----
    def window(self, key: str, window_s: float) -> list[float]:
        t = _now()
        f = self.get(key) or {}
        return [x for x in f.get("times", []) if t - x < window_s]

    # ----- 熟来源 -----
    def trust(self, source: str) -> None:
        if not source:
            return
        k = self.key("trust", source)
        self.put(k, {"at": _now()})
        if self.count("trust:") > TRUST_MAX:
            with self.db.write() as c:
                c.execute("DELETE FROM auth_throttle WHERE scope IN (SELECT scope FROM auth_throttle WHERE scope LIKE 'trust:%' ORDER BY updated_at LIMIT ?)",
                          (self.count("trust:") - TRUST_MAX,))

    def trusted(self, source: str) -> bool:
        if not source:
            return False
        d = self.get(self.key("trust", source))
        return bool(d) and _now() - float(d.get("at", 0)) <= TRUST_TTL_S


# ---------- 登录事件 + 系统通知 ----------
def _en(app: "App") -> bool:
    return getattr(app.cfg, "language", "zh") == "en"


METHOD_ZH = {"passphrase": "登录口令", "approved": "已登录设备的确认", "pairing": "加入链接", "claim": "一次性口令", "local": "本机", "open": "首次连接", "recovery": "恢复码"}
METHOD_EN = {"passphrase": "passphrase", "approved": "approval on a signed-in device", "pairing": "join link", "claim": "one-time code", "local": "this computer",
             "open": "first connection", "recovery": "recovery code"}
ROUTE_ZH = {"local": "本机", "lan": "局域网", "tailscale": "Tailscale", "public": "公网", "relay": "远程连接"}
ROUTE_EN = {"local": "this computer", "lan": "local network", "tailscale": "Tailscale", "public": "internet", "relay": "remote connection"}
PLATFORM_ZH = {"android": "安卓", "ios": "iPhone", "macos": "Mac", "web": "网页", "windows": "Windows", "linux": "Linux"}


def _who(en: bool, name: str, platform: str) -> str:
    name = (name or "").strip()
    if name:
        return f"\u201c{name}\u201d"
    if en:
        return f"A {platform} device" if platform else "A device"
    return f"一台{PLATFORM_ZH.get(platform, '')}设备"


def notice_text(app: "App", kind: str, *, name: str = "", platform: str = "", method: str = "", route: str = "", n: int = 0) -> tuple[str, str]:
    """系统通知的标题和正文（Core 按语言写好，不经模型）。只说发生了什么，不写说明。"""
    en = _en(app)
    who = _who(en, name, platform)
    m = (METHOD_EN if en else METHOD_ZH).get(method, "")
    r = (ROUTE_EN if en else ROUTE_ZH).get(route, "")
    via = "，".join(x for x in (m, r) if x) if not en else ", ".join(x for x in (m, r) if x)
    if kind == "device_joined":
        return (("A new device joined", f"{who} joined" + (f" ({via})" if via else "") + ".") if en
                else ("有新设备加入", f"{who}已加入" + (f"（{via}）" if via else "") + "。"))
    if kind == "logout_others":
        return (("Other devices signed out", f"{who} signed out all other devices.") if en
                else ("其他设备已退出", f"{who}让其他设备全部退出了登录。"))
    return ("Sign-in activity", "") if en else ("登录动态", "")


class Events:
    def record(self, app: "App", kind: str, *, node_id: str = "", name: str = "", platform: str = "", method: str = "", route: str = "",
               by: str = "", detail: dict | None = None, notify: bool | None = None, actor: str = "") -> dict:
        """记一行登录事件；notify（默认按 NOTIFY_KINDS）为真时发 security.notice。actor：做这件事的设备（客户端据此不给自己弹通知）。返回事件字典。"""
        t = _now()
        with app.db.write() as c:
            cur = c.execute("INSERT INTO login_events(at,kind,node_id,name,platform,method,route,by_node_id,detail) VALUES(?,?,?,?,?,?,?,?,?)",
                            (t, kind, node_id or None, (name or "")[:60] or None, platform or None, method or None, route or None, by or None,
                             json.dumps(detail, ensure_ascii=False) if detail else None))
            eid = int(cur.lastrowid)
            c.execute("DELETE FROM login_events WHERE at<?", (t - EVENT_KEEP_DAYS * 86400,))
            c.execute("DELETE FROM login_events WHERE id<=(SELECT MAX(id) FROM login_events)-?", (EVENT_MAX,))
        ev = {"id": eid, "at": int(t * 1000), "kind": kind, "node_id": node_id or None, "name": name or None, "platform": platform or None,
              "method": method or None, "route": route or None, "by_node_id": by or None}
        if (kind in NOTIFY_KINDS) if notify is None else notify:
            title, text = notice_text(app, kind, name=name, platform=platform, method=method, route=route, n=int((detail or {}).get("n") or 0))
            try:
                app.bus.emit(SECURITY_NOTICE, {"event_id": eid, "kind": kind, "node_id": node_id or None, "actor_node_id": actor or None, "name": name or None,
                                               "platform": platform or None, "method": method or None, "route": route or None, "at": ev["at"],
                                               "always": kind in ALWAYS_ON, "notify_title": title, "notify_body": text})
            except Exception:  # 通知发不出去不能挡住登录 / 改口令本身
                import logging

                logging.getLogger("pam.auth").exception("发安全通知失败（%s）", kind)
        return ev

    def recent(self, app: "App", limit: int = 50) -> list[dict]:
        """最近的事件（新的在前）；by_name = 批准 / 生成加入链接的那台设备现在的名字（设备被移除过则为空）。"""
        rows = app.db.all("SELECT * FROM login_events ORDER BY id DESC LIMIT ?", (max(1, min(int(limit), EVENT_MAX)),))
        out = []
        for r in rows:
            by = r.get("by_node_id")
            d = app.auth.device(by) if by else None
            by_name = ((d.get("custom_name") or d.get("display_name") or "") if d else "")
            out.append({"id": r["id"], "at": int(r["at"] * 1000), "kind": r["kind"], "node_id": r["node_id"], "name": r["name"] or "", "platform": r["platform"],
                        "method": r["method"], "route": r["route"], "by_name": "" if by_name == by else by_name})
        return out


events = Events()
