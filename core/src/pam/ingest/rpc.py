# 数据源 RPC（ingest 模块，proto/CONTRACT.md「数据摄取（ingest）」）：sources.list / set / sync / forget / register / publish / observations。
# 时间字段对外一律毫秒；模块关着时 Rpc.call 统一回 module_disabled，这里不判断。
from __future__ import annotations

from typing import TYPE_CHECKING

import json

from . import SYNC_REQUESTED, history, images, media_text
from ..base.rpc_base import Route
from ..identity import trust
from ..jobs import bg as jobs_bg

if TYPE_CHECKING:
    from ..entry.gateway_conn import Conn

MAX_PUBLISH = 200
CURSOR_VALUE_MAX = 200  # source 对象里水位的单个值超过这么多字就只给开头（书签源把整份基线放在水位里，31 KB）
OBS_PAGE, OBS_PAGE_MAX, OBS_TEXT = 50, 200, 500


def cursor_brief(cur: dict | None) -> dict | None:
    """给列表看的水位：键都在、null 仍是 null（客户端靠它判断「被整源删除」），过长的值换成开头 40 字 + 总长。完整水位只在 sources.publish 的返回里。"""
    if cur is None:
        return None
    out = {}
    for k, v in cur.items():
        s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
        out[k] = v if len(s) <= CURSOR_VALUE_MAX else f"{s[:40]}…（共 {len(s)} 字，已省略）"
    return out


def routes(app, bg) -> "list[Route]":
    from ..base.rpc_base import RpcError, need
    from ..base.timeconv import ms

    def progress(r: dict) -> dict | None:
        """图片内容源的阅读进度（设备写在水位里，docs/design/portrait.md §A.3）：{done, total, skipped, oldest_at, state, wait}；别的源没有。"""
        cur = r["cursor"] or {}
        if not images.is_source(r["source"]) or "done" not in cur:
            return None

        def num(k):
            try:
                return int(float(cur.get(k) or 0))
            except (TypeError, ValueError):
                return 0

        return {"done": num("done"), "total": num("total"), "skipped": num("skipped"), "oldest_at": num("oldest") or None,
                "state": str(cur.get("state") or "reading"), "wait": str(cur.get("wait") or "") or None}

    def view(r: dict) -> dict:
        ing = app.ingest
        t = ing.tally(r["source"])  # 整源计数走缓存（线上 2 GB 库上每个 0.3–0.6 s）；整个 view 只在工作线程里拼，见 off()
        fs = getattr(app, "first_screen", None)
        hist = history.progress(r["source"], r["cursor"])
        from ..agent_ingest import policy as agent_policy
        logical_agent = agent_policy.agent_for_source(r["source"])
        decision = agent_policy.public_decision(app.db, logical_agent) if logical_agent is not None else None
        out = {"label": fs.label(r["source"]) if fs is not None else r["source"], "progress": progress(r),
                "history": hist, "history_text": history.text(app, hist),
                "source": r["source"], "platform": r["platform"], "origin": r["origin"], "state": r["state"], "permission": r["permission"],
                "read_enabled": bool(decision["read"]) if decision is not None else r["read_enabled"],
                "sync_enabled": r["sync_enabled"], "cursor": cursor_brief(r["cursor"]), "last_synced_at": ms(r["last_synced_at"]),
                "items_count": r["items_count"], "observations": t["observations"], "pending": t["pending"], "error": r["error"],
                "summarize_stuck": ing._stuck(r["source"]) is not None, "skipped_items": ing.skipped(r["source"]),
                "devices": ing.devices(r["source"]),
                "can_sync": r["source"] in ing.syncers or r["platform"] != "core"}
        if decision is not None:
            out["stored_read_enabled"] = r["read_enabled"]
            out["source_policy"] = decision
            if decision["status"] == "blocked":
                out["notes"] = ["这个数据源当前被保守排除，不计入统计范围"]
        return out

    async def off(fn, *args):
        """拼数据源页的一行 / 整页：里面有整源计数、整表聚合、逐行解析 state，线上库上整页几百毫秒到几秒；放登记线程，不占事件循环（11-20 线上卡顿 12–24 s 的一部分）"""
        return await jobs_bg.current().thread(fn, *args, kind="ingest_view", name="sources.view")

    def get(p: dict) -> dict:
        need(p, "source")
        r = app.ingest.get_source(str(p["source"]))
        if not r:
            raise RpcError("not_found", f"数据源 {p['source']} 没登记")
        return r

    def with_text(v: dict) -> dict:
        """其他 AI 工具的会话（agent.*）：「已读几个会话、读到哪一天、还剩多少」由 agent_ingest 拼好，端上有 progress_text 就只显示它"""
        ai = getattr(app, "agent_ingest", None)
        if ai is not None and v["source"].startswith("agent."):
            from ..agent_ingest import agent_of

            agent = agent_of(v["source"])
            v["progress_text"] = ai.remote.text(agent)
            for d in v.get("devices") or []:
                d["progress_text"] = ai.remote.text(agent, d["device_id"])
        ip = getattr(app, "im_patrol", None)  # 消息巡检：哪个 App 的通知不显示内容、哪个常用会话设了免打扰
        if ip is not None and (notes := ip.notes(v["source"])):
            v["notes"] = [*(v.get("notes") or []), *notes]
        return v

    async def list_(p, conn):
        from .summarize import ROLE

        def build() -> dict:
            return {"sources": [with_text(view(r)) for r in app.ingest.sources()], "media_text": media_text.status(app)}

        page = await off(build)
        return {"sources": page["sources"], "images": await images.status(app, ROLE), "media_text": page["media_text"]}

    async def media_text_set(p, conn):
        """录音和视频转成文字（docs/design/media-text.md）：on = false 时不再收、排着没转的音频删掉。"""
        if not isinstance(p.get("on"), bool):
            raise RpcError("bad_request", "on 必须是布尔值")
        media_text.set_on(app, p["on"])
        return {"media_text": media_text.status(app)}

    async def images_set(p, conn):
        """读图设置（docs/design/portrait.md §A.5）：cloud = allow（默认，图片交给用户配置的云端模型读）/ deny（只用设备上取出的文字）。"""
        from .summarize import ROLE

        choice = p.get("cloud")
        if choice not in images.CLOUD_CHOICES:
            raise RpcError("bad_request", "cloud 只能是 allow / deny")
        images.set_cloud_choice(app, choice)
        return {"images": await images.status(app, ROLE)}

    async def set_(p, conn):
        r = get(p)
        vals = {k: p[k] for k in ("read_enabled", "sync_enabled") if k in p}
        if not vals:
            raise RpcError("bad_request", "缺少参数：read_enabled 或 sync_enabled")
        if not all(isinstance(v, bool) for v in vals.values()):
            raise RpcError("bad_request", "read_enabled / sync_enabled 必须是布尔值")
        if p.get("device_id"):  # 只关 / 开这台设备的那一行
            if "read_enabled" not in vals:
                raise RpcError("bad_request", "按设备只能开关 read_enabled")
            app.ingest.set_device_switch(r["source"], str(p["device_id"]), vals["read_enabled"])
            return {"source": await off(lambda: with_text(view(app.ingest._need(r["source"]))))}
        return {"source": await off(view, app.ingest.set_switches(r["source"], **vals))}  # 写在循环里（短、要发事件），拼一行放线程

    async def sync(p, conn):
        r = get(p)
        if not app.ingest.enabled(r["source"]):
            raise RpcError("bad_request", "这个数据源的读取已关闭，先打开读取")
        if r["source"] in app.ingest.syncers:
            app.ingest.set_state(r["source"], "syncing")
            bg(app.ingest.run_syncer(r["source"]))
            return {"source": r["source"], "started": "core"}
        app.bus.emit(SYNC_REQUESTED, {"source": r["source"], "platform": r["platform"]})
        return {"source": r["source"], "started": "client"}

    async def forget(p, conn):
        r = get(p)
        return await app.ingest.forget_source(r["source"])

    async def register(p, conn):
        need(p, "source", "platform", "origin_kind")
        kw = {k: p[k] for k in ("permission", "state") if p.get(k) is not None}
        return {"source": await off(view, app.ingest.register_source(str(p["source"]), platform=p["platform"], origin_kind=p["origin_kind"], **kw))}

    async def publish(p, conn: "Conn | None"):
        r = get(p)
        items, nid = p.get("items"), p.get("device_id")
        # 别的连接不能冒充这台设备上报；登录时带的设备 id 也算（Windows 壳不单独 node.register，同 agents.ingest.*，S18-F1）。
        # 以认证主体为准：subject_nodes 有主体时只认 who.node_id（登录令牌里带的就是设备 id），没有主体（进程内替身）才回退 node_ids
        if nid and conn is not None and nid not in trust.subject_nodes(conn):
            raise RpcError("forbidden", f"设备 {nid} 不是这条连接登记的节点")
        if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
            raise RpcError("bad_request", "items 必须是对象数组")
        if len(items) > MAX_PUBLISH:
            raise RpcError("bad_request", f"items 单次最多 {MAX_PUBLISH} 条，分批上报")
        cursor = p.get("cursor")
        if cursor is not None and not isinstance(cursor, dict):
            raise RpcError("bad_request", "cursor 必须是对象")
        conv = []
        for i in items:  # 对外 observed_at 是毫秒
            at = i.get("observed_at")
            if at is not None and (isinstance(at, bool) or not isinstance(at, (int, float))):
                raise RpcError("bad_request", "observed_at 必须是 epoch 毫秒")
            conv.append({**i, "observed_at": at / 1000 if at else None})
        # 入库（去重查库、写事务、脱敏）整段放线程：图片一批几十张，在事件循环里同步跑会让所有连接的 ping / 回包一起等（事件循环卡顿 2026-11-20）
        added = await jobs_bg.current().thread(lambda: app.ingest.put_observations(r["source"], conv, cursor=cursor, device_id=nid or None), kind="ingest_publish", name="ingest.publish")
        return {"added": added, "cursor": app.ingest.get_cursor(r["source"]), "history": history.advice(app)}

    def when(p: dict, key: str) -> float | None:
        v = p.get(key)
        if v is None:
            return None
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
            raise RpcError("bad_request", f"{key} 必须是 epoch 毫秒")
        return v / 1000

    def count(p: dict, key: str, default: int, top: int) -> int:
        v = p.get(key, default)
        if isinstance(v, bool) or not isinstance(v, int) or v < 1:
            raise RpcError("bad_request", f"{key} 必须是正整数")
        return min(v, top)

    async def observations(p, conn):
        """只读：某个源的观察记录，新的在前（observed_at, id 倒序），before 接上一页的 next。"""
        r = get(p)
        limit, chars = count(p, "limit", OBS_PAGE, OBS_PAGE_MAX), count(p, "max_chars", OBS_TEXT, 100000)
        q, a = ["source=?"], [r["source"]]
        for key, op in (("since", ">="), ("until", "<")):
            t = when(p, key)
            if t is not None:
                q.append(f"observed_at{op}?")
                a.append(t)
        if p.get("kind") is not None:
            q.append("kind=?")
            a.append(str(p["kind"]).strip().lower())
        total = app.db.one(f"SELECT COUNT(*) AS n FROM observations WHERE {' AND '.join(q)}", tuple(a))["n"]
        if p.get("before") is not None:
            try:
                at, _, oid = str(p["before"]).partition(":")
                q.append("(observed_at<? OR (observed_at=? AND id<?))")
                a += [float(at), float(at), oid]
            except ValueError:
                raise RpcError("bad_request", "before 要用上一页返回的 next") from None
        rows = app.db.all("SELECT id, source, kind, observed_at, substr(b.text, 1, ?) AS text, length(b.text) AS text_chars, entities, raw_ref, device_id, created_at, summarized_at"
                          f" FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE {' AND '.join(q)} ORDER BY observed_at DESC, id DESC LIMIT ?", (chars, *a, limit + 1))
        more, rows = len(rows) > limit, rows[:limit]
        out = [{"id": o["id"], "source": o["source"], "kind": o["kind"], "observed_at": ms(o["observed_at"]), "text": o["text"], "text_chars": o["text_chars"],
                "entities": json.loads(o["entities"] or "[]"), "raw_ref": o["raw_ref"], "device_id": o["device_id"], "created_at": ms(o["created_at"]),
                "summarized": o["summarized_at"] is not None} for o in rows]
        return {"observations": out, "total": total, "next": f"{rows[-1]['observed_at']!r}:{rows[-1]['id']}" if more else None}

    return [
        Route("sources.list", list_, owner="U11-ingest", kind="read"),
        Route("sources.set", set_, owner="U11-ingest", kind="write"),
        Route("sources.sync", sync, owner="U11-ingest", kind="write", audience="internal", category="ops"),
        Route("sources.forget", forget, owner="U11-ingest", kind="write"),
            Route("sources.register", register, owner="U11-ingest", kind="write"),
            Route("sources.publish", publish, owner="U11-ingest", kind="write"),
            Route("sources.observations", observations, owner="U11-ingest", kind="read", audience="internal", category="ops"),
            Route("sources.images.set", images_set, owner="U11-ingest", kind="write"),
            Route("sources.media_text.set", media_text_set, owner="U11-ingest", kind="write")]
