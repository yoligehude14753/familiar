# 共享算力·分享方（模块 compute_share，默认开、配了中继才连出；proto/CONTRACT.md「共享算力 v1」）：把本机 token 工厂（平台组 / Strata）分享给别人，别人只能在 Familiar 里用。
# 分享方建分享拿到口令（明文只返回一次）和邀请链接 share_url（官方口令页 <站点>/s#<口令>），设每日 / 总 token、到期、人数、并发上限；看每个兑换人的用量，单独踢人或整体撤销，立即生效。
# 默认是一次性链接（max_members = 1，一条链接只给一台设备）默认 30 天到期（显式 expires_at: null = 长期有效）：朋友兑完拿到长期算力授权，直到分享方撤销或额度用完。
# 兑换和转发都经公网 relay：本机主动连出（link.py），relay 转来兑换和请求，这里本地再执行一遍限额（forward.py / store.py）。
# 两种方式（quota 按 token 分 / unlimited 不限量分并发；旧的 seat 席位照常能用）、两种范围（public 公开口令 / direct 指定的人，按兑换方设备 id 名单），见 store.py。
# 中继地址见 share_relay.py（<数据目录>/familiar.env 的 PAM_SHARE_RELAY_URL，设置 › 模型 › 共享算力 里填的也是它；空格分隔可写多个，连不上换下一个；
#   和兑换方 share_receive.py 同一套）。config.toml [compute_share] 另有 model = "<平台模型名>"（空 = [models] chat）、
#   max_shared_concurrency = N（这台分享方所有分享合计同时最多几个请求，给自己留并发；0 = 不限；不写按 policies/runs.toml runs.share_host）。模块关着：RPC 回 module_disabled、断开 relay，数据不删。
# 用法：app.compute_share = ComputeShare(app)；gateway serve 里 create_task(app.compute_share.link.run(stop))
from __future__ import annotations

import json
import re
import logging
import time
from typing import TYPE_CHECKING

from ..model import share_relay
from ..identity import trust
from ..conf import familiar_env
from ..conf.config_check import read_section
from ..store.db import now
from ..jobs import bg
from ..chat.naming import sharer_name
from .forward import Forwarder
from .link import Identity, ShareLink
from .store import MAX_MEMBERS, Denied, Store, check_limits, effective_limits
from ..base.rpc_base import Route

if TYPE_CHECKING:
    from ..conf.config import Config
    from ..store.db import DB
    from ..store.events import EventBus

log = logging.getLogger("pam.compute_share")
MODULE_ID = "compute_share"
EVENT = "share.updated"
FRESH_S = 120  # 兑换刚建的成员记这么久：中继超时（10 s）后发 redeem.cancel 时能对上
SHARE_TTL_S = 30 * 86400  # 默认有效期：30 天（一次性算力链接；limits.expires_at: null = 长期有效，不过期）
DEFAULT_MEMBERS = 1  # 默认人数：严格一次性兑换（一条链接一台设备），见 store.join 的一次性判定


def create_limits(raw, mode: str = "quota", scope: str = "public") -> dict:
    """share.create 的默认值收口（CONTRACT「共享算力 v1」）：不传人数就是 1（严格一次性兑换），不传到期就是 30 天后。
    显式写 expires_at: null = 长期有效；显式写 max_members（包括 null = 不限）照传，不覆盖。
    指定的人（direct）的人数是名单人数、席位（seat）的人数默认 1，都不在这里补。"""
    if raw is not None and not isinstance(raw, dict):
        raise ValueError("limits 必须是对象")
    out = dict(raw or {})
    if mode != "seat" and scope != "direct" and "max_members" not in out:
        out["max_members"] = DEFAULT_MEMBERS
    if "expires_at" not in out:
        out["expires_at"] = now() + SHARE_TTL_S
    return out


def public(s: dict) -> dict:
    """给端上看的分享：limits 是实际生效的（指定的人的人数 = 名单人数），库里不存这个派生值。"""
    return {**{k: v for k, v in s.items() if not k.startswith("_")}, "limits": effective_limits(s)}


class ComputeShare:
    def __init__(self, app, db: "DB", cfg: "Config", bus: "EventBus"):
        self.app = app
        self.db, self.cfg, self.bus = db, cfg, bus
        self.store = Store(app)
        self.forward = Forwarder(self)
        self.link = ShareLink(self)
        self._identity: Identity | None = None
        self._fresh: dict[str, tuple[float, str, str, str]] = {}  # redeem 帧 id -> (时刻, share_id, member_id, how)
        self.relay_diff: dict[str, dict] = {}  # share_id -> 中继最近一次报来的「它的计数和我这边不一样」（已按我这边校正），给 usage.reconcile 看
        raw = read_section(app.cfg.data_dir, "compute_share")
        self._src: list[str] | None = None
        self.relays: list[str] = []
        self.relay = ""
        self._refresh()
        self.model_name = str(raw.get("model", ""))
        v = raw.get("max_shared_concurrency")
        self.shared_cap = int(v) if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None  # None = 照 runs.toml

    @property
    def identity(self) -> Identity:
        if self._identity is None:  # 第一次用到才生成密钥：模块从没开过的 Core 不多一个文件
            self._identity = Identity(self.cfg.data_dir)
        return self._identity

    def resync(self) -> None:
        """数据整个换过（导入 / 用备份恢复）之后：把现在的分享表整张发给中继，表里没有的中继撤掉（朋友立即看到原因，不再转来请求）。"""
        self._fresh.clear()
        self.link.push(self.sync_frame())

    def relink(self) -> None:
        """分享身份换了（导入时搬来了旧电脑的分享密钥）：断开重连，用新身份连中继，连上先发 sync。"""
        self._identity = None
        ws = self.link.ws
        if ws is not None and not ws.closed:
            bg.spawn(ws.close(), name="compute_share.close_ws", quiet=True)  # 换库那一步可能在别的线程里跑：没有事件循环就不关

    def on(self) -> bool:
        return self.app.modules.enabled(MODULE_ID)

    def sharing(self) -> bool:
        """有中继要知道的分享（进行中 / 已过期，同 sync_frame）：没有就不以分享方身份连中继。"""
        return any(s["status"] in ("active", "expired") for s in self.store.all())

    def _refresh(self) -> None:
        """地址来源（share_relay）变了才重读：用户在设置里改了中继，下一轮连接用新地址。"""
        cur = share_relay.relays(self.app)
        if cur != self._src:
            self._src = cur
            self.relays = list(cur)
            self.relay = cur[0] if cur else ""

    def relay_url(self) -> str:
        self._refresh()
        return self.relay

    def next_relay(self) -> None:
        """当前 relay 连不上：换下一个（只配了一个就不变）。"""
        if len(self.relays) > 1:
            self.relay = self.relays[(self.relays.index(self.relay) + 1) % len(self.relays)] if self.relay in self.relays else self.relays[0]

    def max_shared_concurrency(self) -> int | None:
        """这台分享方所有分享合计同时几个朋友的请求：config.toml 写的 → 运行时覆盖的 runs.share_host → 实际分享模型
        （self.model() → machine_slots()）容量的一半（pam.concurrency.friends，只有 1 个时 0 = 不分）。None = 不限（config / runs 写 0）。"""
        from ..model import concurrency
        from ..jobs import run_center

        if self.shared_cap is not None:
            return self.shared_cap if self.shared_cap > 0 else None
        if (f := concurrency.friends(self.app, self.machine_slots())) is not None:
            return f
        n = int(run_center.limit("runs.share_host", 3))
        return n if n > 0 else None

    def borrowed_cap(self, host_cap: int | None) -> int | None:
        """分享名额 host_cap 加上自己没用上的名额（任务闸门 friends_cap）：自己没活在排时朋友可以多用，自己一有活就退回 host_cap。"""
        tg = getattr(getattr(self.app, "job_manager", None), "gate", None)
        return tg.friends_cap(host_cap) if tg is not None else host_cap

    def model(self) -> str:
        return self.model_name or self.cfg.base_model_for("chat")

    def model_ready(self) -> bool:
        """Agent Computer 有没有能接朋友请求的模型（分享用的那个模型有可用的后端；朋友分享给我的不算）。

        注意用户来源（设置 › 模型 里自己加的）注册成 `src:<id>`，serve 的模型名与 chat 的 `base_model_for("chat")`
        不同名，所以 `providers_for(chat_model)` 看不见它们 —— 真机实测：只有用户来源时 `share.create` 恒 400
        「Agent Computer 还没有能分享出去的模型」，而同一台机 `models.set` 自检全绿。这里放宽成「cfg 里存在任何非分享进来的后端」。"""
        if any(not str(p.name).startswith("share:") for p in self.cfg.providers_for(self.model())):
            return True
        return any(not str(p.name).startswith("share:") for p in self.cfg.providers)

    def machine_slots(self) -> int:
        """分享出去的那个模型（self.model()）后端同时能跑几个请求：模型门的 effective_cap / capacity_of（含显式物理资源上限与降档），
        模型门不可用时按后端自己配的 concurrency，都没有按 1。"""
        provs = self.cfg.providers_for(self.model())
        if not provs:
            provs = [p for p in self.cfg.providers if not str(p.name).startswith("share:")]
        if not provs:
            return 1
        p = provs[0]
        gate = getattr(getattr(self.app, "llm", None), "gate", None)
        if gate is not None and hasattr(gate, "effective_cap") and hasattr(gate, "lane"):
            try:
                return max(1, int(gate.effective_cap(gate.lane(p))))
            except (AttributeError, TypeError, ValueError, RuntimeError):
                pass
        try:
            from ..model import model_gate

            cap = max(1, int(model_gate.capacity_of(p)))
            res = model_gate.explicit_resource(p)
            return min(cap, int(res.max_inflight)) if res is not None else cap
        except (ImportError, AttributeError):
            n = getattr(p, "concurrency", None)
            return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 1

    def unlimited_cap(self) -> int:
        """一份分享最多给几个并发。规则（用户 11-11「最多这台机器名额的一半」）管的是整台机器合计：合计 = 名额的一半（pam.concurrency.friends），
        一份分享不会比合计多（多了也轮不上）、也不该比合计少（少了就是「合计 3、单份只能选 1」），所以单份上限 = 合计（max_shared_concurrency）：
        config.toml 的 max_shared_concurrency 或运行时覆盖的 runs.share_host 写了多少就是多少，没写就是名额的一半。
        合计不限（0 = 不限）或这台机器只有 1 个名额（合计 0 = 不分）时按名额的一半，至少 1。"""
        host = self.max_shared_concurrency()
        if host:
            return host
        return max(1, self.machine_slots() // 2)

    # ---------- relay 帧 ----------
    def from_name(self, s: dict) -> str:
        """给兑换方看的署名：这个分享单独填的 display_name，没填用用户的称呼（naming），都没有是空串（对方显示「一位朋友」）。"""
        return s["display_name"] or sharer_name(self.app)

    def share_frame(self, s: dict) -> dict:
        # label 是给兑换方看的署名（from_name，比如「小宇」）；分享方自己的备注 label 不出本机
        return {"share_id": s["share_id"], "label": self.from_name(s), "code_hash": s["_code_hash"], "pw": None, "mode": s["mode"], "scope": s["scope"],
                "allow": s["allow"], "limits": effective_limits(s),  # 中继收到的仍是具体数字
                "kicked": self.store.kicked(s["share_id"])}

    def sync_frame(self) -> dict:
        return {"t": "sync", "host": {"max_shared_concurrency": self.max_shared_concurrency()},
                # 过期的也发：中继按 expires_at 回「已过期」；不发的话中继当成被撤销，朋友看到「已停止」（G-D27-40）
                # usage：分享方这边的额度用量（权威），中继据此校正自己的计数；老中继不认这个字段、照常工作（只加字段，不改协议）
                "shares": [{**self.share_frame(s), "usage": self.store.usage_snapshot(s["share_id"])} for s in self.store.all() if s["status"] in ("active", "expired")]}

    def usage_frame(self) -> dict:
        """周期性把各分享的用量发给中继（link._keepalive）：中继的计数在取消 / 出错 / 重装之后会和这边差一点，靠它拉回一致。"""
        return {"t": "usage", "shares": [self.store.usage_snapshot(s["share_id"]) for s in self.store.all() if s["status"] in ("active", "expired")]}

    def on_usage_diff(self, f: dict) -> None:
        """中继回报：它的计数和我这边不一样，已经按我这边校正。额度以分享方为准（真实的上游用量在这边）；差异记下来给 usage.reconcile 看，不打扰用户。"""
        sid = str(f.get("share_id") or "")
        host, relay = f.get("host") or {}, f.get("relay") or {}
        if not sid or not isinstance(host, dict) or not isinstance(relay, dict):
            return
        d = {k: int(host.get(k) or 0) - int(relay.get(k) or 0) for k in ("today", "total")}
        self.relay_diff[sid] = {"at": now(), "host": {k: int(host.get(k) or 0) for k in ("today", "total")},
                                "relay": {k: int(relay.get(k) or 0) for k in ("today", "total")}, "diff": d, "corrected": True}
        log.info("共享算力：中继的额度计数与本机不一致，已按本机校正 share=%s 今天差 %+d 累计差 %+d", sid, d["today"], d["total"])

    async def on_redeem(self, f: dict) -> dict:
        rid, sid, dev = f.get("id"), str(f.get("share_id") or ""), str(f.get("device_id") or "")
        try:
            if not self.on():
                raise Denied(503, "分享方已暂停共享算力")
            if not dev:
                raise Denied(400, "缺少设备 id")
            try:
                mid, how = self.store.join(sid, dev, clean_name(f.get("user")))
            except KeyError:
                raise Denied(401, "口令无效或分享已撤销") from None
        except Denied as e:
            return {"t": "redeem.err", "id": rid, "status": e.status, "error": str(e)}
        if how != "same":
            t = time.monotonic()
            self._fresh = {k: v for k, v in self._fresh.items() if t - v[0] < FRESH_S}
            self._fresh[str(rid)] = (t, sid, mid, how)
        self.bus.emit(EVENT, {"share_id": sid})
        return {"t": "redeem.ok", "id": rid, "member_id": mid}

    def on_redeem_cancel(self, f: dict) -> None:
        """中继等回话超时、朋友那边已经报了错：撤掉这次兑换刚建的成员，不留占名额的空成员（G-D27-43）。"""
        got = self._fresh.pop(str(f.get("id") or ""), None)
        if got:
            _t, sid, mid, how = got
            self.store.undo_redeem(mid, how)
            self.bus.emit(EVENT, {"share_id": sid})

    def on_leave(self, f: dict) -> None:
        """朋友删掉了共享来源（中继转告）：标「已退出」、放出名额、停掉他在跑的请求。"""
        sid, mid = str(f.get("share_id") or ""), str(f.get("member_id") or "")
        if sid and mid and self.store.leave(sid, mid):
            self.forward.cancel_member(sid, mid, 401, "你已退出这个分享")
            self.bus.emit(EVENT, {"share_id": sid})

    # ---------- 分享方操作 ----------
    def invite_url(self, code: str) -> str:
        """邀请链接：官方口令页 <站点>/s#<口令>（和端上 sharePageUrl 同一拼法：口令只跟在 # 后面，不发给服务器）。
        站点地址的唯一来源是 familiar.env 的 PAM_SITE_URL（默认值见配置表）；取不到就不给链接。"""
        base = (familiar_env.get("PAM_SITE_URL", self.cfg.data_dir) or "").rstrip("/")
        return f"{base}/s#{code}" if base else ""

    def create(self, label: str, limits: dict, mode: str = "quota", scope: str = "public", allow=None,
               display_name: str = "") -> dict:
        if not self.model_ready():
            raise ValueError("Connect a model to the Agent Computer before sharing." if self.cfg.language == "en" else "Agent Computer 还没有能分享出去的模型，请先连接模型。")
        s = self.store.create(label, check_limits(limits, mode, scope, allow, self.unlimited_cap()), display_name)
        self.link.push({"t": "share.put", "share": self.share_frame(s)})
        self.bus.emit(EVENT, {"share_id": s["share_id"]})
        # code 明文只在这里给一次；share_url 是一次性链接本身（官方口令页），端上不用再把口令攒在本地
        return {**public(s), "code": s["code"], "share_url": self.invite_url(s["code"])}

    def update(self, share_id: str, label: str | None, limits: dict | None, allow=None, display_name: str | None = None) -> dict:
        """改额度 / 名单 / 备注。名单里去掉的设备立即移出；改到低于已用量时之后的请求直接 429。"""
        s = self.store.get(share_id)
        extend = s["status"] == "expired" and (limits or {}).get("expires_at") is not None  # 过期的能延期：改到期时间就重新生效（G-D27-21）
        if s["status"] != "active" and not extend:
            raise ValueError("这个分享已过期，要接着用就改一个新的到期时间" if s["status"] == "expired" else "这个分享已停止，不能再改")
        if limits is not None and not isinstance(limits, dict):
            raise ValueError("limits 必须是对象")
        if allow is not None and s["scope"] == "direct":  # 名单里去掉的人是被移出（永久），加回来也用不了：直接说，不悄悄收下（G-D27-24）
            gone = {m["_device_id"] for m in self.store.usage(share_id) if m["kicked_at"]} & set(allow) - set(s["allow"])
            if gone:
                raise ValueError("名单里去掉的人已经被移出这份分享，加回来也不能再用。要给他用，就新建一份分享。")
        # 只改传进来的项：没带的保持原值，显式写 null 才是改成不限（CONTRACT share.update「不带的项不变」）
        merged = {**s["limits"], **(limits or {})}
        # 并发上限只在改并发时查：机器名额后来变小了，改备注、到期这些不该被拦
        spec = check_limits(merged, s["mode"], s["scope"], s["allow"] if allow is None else allow,
                            self.unlimited_cap() if "concurrency" in (limits or {}) else None,
                            cap_people="max_members" in (limits or {}) or allow is not None)
        self.store.update(share_id, label, spec, display_name)
        if s["scope"] == "direct":
            for m in self.store.usage(share_id):
                if not m["kicked_at"] and m["_device_id"] not in spec["allow"]:
                    self.store.kick(share_id, m["member_id"])
                    self.forward.cancel_member(share_id, m["member_id"])
        s = self.store.get(share_id)
        self.link.push({"t": "share.put", "share": self.share_frame(s)})
        self.bus.emit(EVENT, {"share_id": share_id})
        return public(s)

    def revoke(self, share_id: str) -> dict:
        self.store.revoke(share_id)
        self.forward.cancel_share(share_id)  # 先停本地在跑的请求：relay 没连上也立即生效
        self.link.push({"t": "share.revoke", "share_id": share_id})
        self.bus.emit(EVENT, {"share_id": share_id})
        return public(self.store.get(share_id))

    def delete(self, share_id: str) -> dict:
        """从列表里删掉一份已停止 / 已过期的分享（MC8）。进行中的要先停止，免得一步误删就断了别人在用的。
        relay 那边留着撤销记录（接收方仍看到「已停止」而不是「口令无效」）：过期的这里补发一次 share.revoke。"""
        s = self.store.get(share_id)
        if s["status"] == "active":
            raise ValueError("进行中的分享要先停止才能删除")
        if s["status"] == "expired":
            self.link.push({"t": "share.revoke", "share_id": share_id})
        self.store.delete(share_id)
        self.forward.forget_share(share_id)
        self.bus.emit(EVENT, {"share_id": share_id, "deleted": True})
        return {"share_id": share_id, "deleted": True}

    def kick(self, share_id: str, member_id: str) -> dict:
        self.store.kick(share_id, member_id)
        self.forward.cancel_member(share_id, member_id)
        self.link.push({"t": "member.kick", "share_id": share_id, "member_id": member_id})
        self.bus.emit(EVENT, {"share_id": share_id})
        return {"share_id": share_id, "member_id": member_id, "kicked": True}

    def summary(self, s: dict) -> dict:
        """today / total_tokens 是整个分享合计，含已移出的人用掉的；removed 单列已移出的人数和用量，
        详情页接收方列表只列在用的人时，在用的人之和 + removed = 合计（bugs-0.3.9.1 M14：16.4 万对 10.3 万）。"""
        today, total = self.store.used(s["share_id"])
        members = self.store.usage(s["share_id"])
        gone = [m for m in members if m["kicked_at"] or m["left_at"]]  # 被移出的和自己退出的都不占名额
        return {**public(s), "from_name": self.from_name(s), "today_tokens": today, "total_tokens": total, "tokens_split": self.store.split(s["share_id"]),
                "members": len(members) - len(gone), "left": sum(1 for m in gone if not m["kicked_at"]),
                "removed": {"members": len(gone), "today_tokens": sum(m["today_tokens"] for m in gone), "total_tokens": sum(m["total_tokens"] for m in gone)},
                "active_requests": self.forward.active.get(s["share_id"], 0), "running_requests": self.forward.running.get(s["share_id"], 0),
                "waiting_requests": self.forward.waiting_of(s["share_id"]), "recent": self.forward.load.share_stats(s["share_id"])}

    @staticmethod
    def state_of(shares: list[dict], relay: dict) -> dict:
        """模型页入口和分享页共用的一个状态（M14：入口按「有没有进行中的分享」写「未开启」，分享页按中继连接写「已连接」）。
        state：no_relay 没配中继 | idle 没有进行中的分享（这时本来就不连中继）| offline 有分享、没连上 | active 有分享、连着。"""
        act = [s for s in shares if s["status"] == "active"]
        state = "no_relay" if not relay["configured"] else "idle" if not act else "active" if relay["connected"] else "offline"
        return {"state": state, "active_shares": len(act), "today_tokens": sum(s["today_tokens"] for s in shares)}  # 今天停掉的分享用掉的也算（M14）

    def listing(self) -> dict:
        shares = [self.summary(s) for s in self.store.all()]
        relay = {"configured": bool(self.relay_url()), "url": self.relay, "connected": self.link.connected, "share_host_id": Identity.peek(self.cfg.data_dir) if self.on() else None}
        return {"shares": shares, "relay": relay, "status": self.state_of(shares, relay),
                "host": {"max_shared_concurrency": self.max_shared_concurrency(), "active_requests": sum(self.forward.active.values()),
                         "running_requests": sum(self.forward.running.values()), "waiting_requests": self.forward.waiting_of(),
                         "recent": self.forward.load.host_stats(),
                         "machine_slots": self.machine_slots(), "unlimited_max_concurrency": self.unlimited_cap(), "max_concurrency": self.unlimited_cap(),
                         "max_members": MAX_MEMBERS, "model_ready": self.model_ready()},
                "now": now(), "left_behind": self.left_behind()}

    def left_behind(self) -> list[dict]:
        """从备份恢复时选了不搬的分享（data_controls.LEFT_KV）：分享页列「这些分享留在旧电脑上」，朋友要重新拿口令。"""
        try:
            v = json.loads(self.db.kv_get("share.left_behind") or "[]")
        except ValueError:
            return []
        return [{k: x.get(k) for k in ("share_id", "label", "code_hint", "created_at")} for x in v if isinstance(x, dict)] if isinstance(v, list) else []

    def usage(self, share_id: str) -> dict:
        return {**self.summary(self.store.get(share_id)),
                "member_usage": [{**{k: v for k, v in m.items() if not k.startswith("_")},
                                  "active": self.forward.active_member.get(m["member_id"], 0) > 0} for m in self.store.usage(share_id)]}


def clean_name(v) -> str:
    """兑换方带来的称呼（relay 已截到 20 字）：一行，去掉控制字符和尖括号；不是字符串就空。"""
    return re.sub(r"[\x00-\x1f\x7f<>]", "", v).strip()[:20] if isinstance(v, str) else ""


def routes(app) -> "list[Route]":
    from ..base.rpc_base import RpcError, need

    svc: ComputeShare = app.compute_share
    en = app.cfg.language == "en"

    def sid(p) -> str:
        need(p, "share_id")
        if not isinstance(p["share_id"], str):
            raise RpcError("bad_request", "Choose a share to manage." if en else "请选择要管理的分享。")
        return p["share_id"]

    def display(p) -> str | None:
        v = p.get("display_name")
        if v is not None and (not isinstance(v, str) or len(v.strip()) > 20):
            raise RpcError("bad_request", "Use a display name of up to 20 characters." if en else "显示名称不能超过 20 个字。")
        return None if v is None else v.strip()

    def owner(msg: str):
        """写类接口一律只给本人设备（口令明文、名单、并发、删除都在这里）：一处套，别在每个接口里各写各的（以前 create / update / delete 漏了）。"""
        def deco(fn):
            async def wrapped(p, conn):
                trust.require(trust.who_of(conn), "owner_device", msg=msg)
                return await fn(p, conn)
            return wrapped
        return deco

    @owner("Sign in to create a share." if en else "只有已登录的设备能新建共享")
    async def create(p, conn):
        label = p.get("label") or ""
        if p.get("password"):
            raise RpcError("bad_request", "Use the compute link without a separate password." if en else "使用算力链接即可，无需另设密码。")
        if not isinstance(label, str) or len(label) > 40:
            raise RpcError("bad_request", "Use a share name of up to 40 characters." if en else "分享名称不能超过 40 个字。")
        mode, scope = p.get("mode") or "quota", p.get("scope") or "public"
        try:
            limits = create_limits(p.get("limits"), mode, scope)  # 默认一次性（人数 1）+ 30 天到期；显式 null 才是不限 / 长期
        except ValueError as e:
            raise RpcError("bad_request", str(e)) from None
        return svc.create(label.strip(), limits, mode, scope, p.get("allow"), display(p) or "")

    @owner("Sign in to edit a share." if en else "只有已登录的设备能修改共享")
    async def update(p, conn):
        label = p.get("label")
        if label is not None and (not isinstance(label, str) or len(label) > 40):
            raise RpcError("bad_request", "Use a share name of up to 40 characters." if en else "分享名称不能超过 40 个字。")
        if p.get("allow") is not None and not isinstance(p["allow"], list):
            raise RpcError("bad_request", "Choose who to share with from the device list." if en else "请从设备列表中选择共享对象。")
        return svc.update(sid(p), label.strip() if label else None, p.get("limits"), p.get("allow"), display(p))

    async def listing(p, conn):
        return svc.listing()

    async def usage(p, conn):
        return svc.usage(sid(p))

    @owner("Sign in to stop sharing." if en else "只有已登录的设备能撤销共享")
    async def revoke(p, conn):
        return svc.revoke(sid(p))

    @owner("Sign in to remove members." if en else "只有已登录的设备能移出共享成员")
    async def kick(p, conn):
        need(p, "member_id")
        return svc.kick(sid(p), str(p["member_id"]))

    @owner("Sign in to delete a share." if en else "只有已登录的设备能删除共享")
    async def delete(p, conn):
        return svc.delete(sid(p))

    return [
        Route("share.create", create, owner="U23-compute-share", kind="write"),
        Route("share.update", update, owner="U23-compute-share", kind="write"),
        Route("share.list", listing, owner="U23-compute-share", kind="read"),
        Route("share.usage", usage, owner="U23-compute-share", kind="read"),
        Route("share.revoke", revoke, owner="U23-compute-share", kind="write"),
        Route("share.kick", kick, owner="U23-compute-share", kind="write"),
            Route("share.delete", delete, owner="U23-compute-share", kind="write")]
