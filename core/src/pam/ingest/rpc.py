# 数据源 RPC（ingest 模块，proto/CONTRACT.md「数据摄取（ingest）」）：sources.list / set / sync / forget / register / publish / observations。
# 时间字段对外一律毫秒；模块关着时 Rpc.call 统一回 module_disabled，这里不判断。
from __future__ import annotations

from typing import TYPE_CHECKING

import json

from . import SYNC_REQUESTED, history, images, media_text
from ..base.rpc_base import Route
from ..identity import trust
from ..jobs import bg as jobs_bg
from ..store.db import write_off_loop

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
    from ..agent_ingest import policy as agent_policy
    from ..base.rpc_base import RpcError, need
    from ..base.timeconv import ms

    def flag(value, name: str) -> bool:
        if not isinstance(value, bool):
            raise RpcError("bad_request", f"{name} 必须是布尔值", param=name)
        return value

    def source_decision(source: str, decisions: dict | None) -> dict | None:
        agent = agent_policy.agent_for_source(source)
        if agent is None:
            return None
        return decisions[agent] if decisions is not None else agent_policy.public_decision(app.db, agent, sources_db=getattr(app, "agent_db", None))

    def control(r: dict, disabled: dict, decisions: dict | None = None) -> dict:
        """采集端只需知道能否读、能否同步和水位。未列出的设备默认开，无需从历史观察枚举设备。"""
        source = r["source"]
        decision = source_decision(source, decisions)
        return {"source": source, "read_enabled": bool(decision["read"]) if decision is not None else r["read_enabled"],
                "sync_enabled": r["sync_enabled"], "cursor": cursor_brief(r["cursor"]),
                "devices": [{"device_id": d, "read_enabled": False} for d in disabled.get(source) or []]}

    def control_sources() -> tuple[list[dict], dict]:
        with app.db.snapshot():
            rows = app.ingest.sources()
            decisions = agent_policy.safe_evaluate_db(app.db, rows, sources_db=getattr(app, "agent_db", None))
            disabled = app.ingest._device_off_all()
            return [control(row, disabled, decisions) for row in rows], media_text.capture_settings(app)

    def agent_ingest_available() -> bool:
        """完整列表里的摘要归 agent_ingest 模块管：服务在且模块开着才计算，关着回 null，不能绕过关模块泄漏摘要。"""
        ai = getattr(app, "agent_ingest", None)
        if ai is None:
            return False
        modules = getattr(app, "modules", None)
        rpc_ok = getattr(modules, "rpc_ok", None)
        if callable(rpc_ok):
            return not rpc_ok("agents.ingest.status")
        enabled = getattr(modules, "enabled", None)
        return bool(enabled("agent_ingest")) if callable(enabled) else True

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

    def view(r: dict, decisions: dict | None = None) -> dict:
        ing = app.ingest
        t = ing.tally(r["source"])  # 整源计数走缓存（线上 2 GB 库上每个 0.3–0.6 s）；整个 view 只在工作线程里拼，见 off()
        fs = getattr(app, "first_screen", None)
        hist = history.progress(r["source"], r["cursor"])
        decision = source_decision(r["source"], decisions)
        out = {"label": fs.label(r["source"]) if fs is not None else r["source"], "progress": progress(r),
                "history": hist, "history_text": history.text(app, hist),
                "source": r["source"], "platform": r["platform"], "origin": r["origin"], "state": r["state"], "permission": r["permission"],
                "read_enabled": bool(decision["read"]) if decision is not None else r["read_enabled"],
                "sync_enabled": r["sync_enabled"], "cursor": cursor_brief(r["cursor"]), "last_synced_at": ms(r["last_synced_at"]),
                "items_count": r["items_count"], "observations": t["observations"], "pending": t["pending"], "error": r["error"],
                "summarize_stuck": ing._stuck(r["source"]) is not None, "skipped_items": ing.skipped(r["source"]),
                "devices": ing.devices(r["source"], tally=t),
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

    def with_text(views: list[dict]) -> list[dict]:
        """其他 AI 工具的会话（agent.*）：「已读几个会话、读到哪一天、还剩多少」由 agent_ingest 拼好，端上有 progress_text 就只显示它"""
        ai = getattr(app, "agent_ingest", None)
        if ai is not None:
            from ..agent_ingest import agent_of

            targets = []
            for row in views:
                if row["source"].startswith("agent."):
                    agent = agent_of(row["source"])
                    targets.append(((agent, None), row))
                    targets.extend(((agent, device["device_id"]), device) for device in row["devices"])
            if targets:
                stats = ai.list_progress({key for key, _ in targets})
                for key, target in targets:
                    target["progress_text"] = ai.remote.progress_text(stats[key])
        ip = getattr(app, "im_patrol", None)  # 消息巡检：哪个 App 的通知不显示内容、哪个常用会话设了免打扰
        for row in views:
            if ip is not None and (notes := ip.notes(row["source"])):
                row["notes"] = [*(row.get("notes") or []), *notes]
        return views

    def build_source_page(include_agent_ingest: bool) -> dict:
        with app.db.snapshot():
            rows = app.ingest.sources()
            decisions = agent_policy.safe_evaluate_db(app.db, rows, sources_db=getattr(app, "agent_db", None))
        sources = with_text([view(r, decisions) for r in rows])
        page = {"sources": sources, "media_text": media_text.status(app)}
        if not include_agent_ingest:
            return page
        # 总开关包含尚未登记的工具。复用列表已算出的现存条数，不再请求文件扫描、分类型计数和 hooks。
        page["agent_ingest"] = None
        if agent_ingest_available():
            counts: dict[str, int] = {}
            for row in sources:
                agent = agent_policy.agent_for_source(row["source"])
                if agent is not None:
                    counts[agent] = counts.get(agent, 0) + row["observations"]
            page["agent_ingest"] = {"agents": [{"agent": agent, "enabled": bool(decision["read"]), "observation_count": counts.get(agent, 0)}
                                               for agent, decision in decisions.items()]}
        return page

    async def list_(p, conn):
        include_agent_ingest = flag(p.get("include_agent_ingest", False), "include_agent_ingest")
        if flag(p.get("control_only", False), "control_only"):
            rows, capture = await app.db.control_read(control_sources)
            return {"sources": rows, "media_text": capture}

        from .summarize import ROLE

        page = await off(build_source_page, include_agent_ingest)
        image_settings = await images.status(app, ROLE)
        if include_agent_ingest:
            return {"sources": page["sources"], "images": image_settings, "media_text": page["media_text"], "agent_ingest": page["agent_ingest"]}
        return {"sources": page["sources"], "images": image_settings, "media_text": page["media_text"]}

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

    def update_source(source: str, vals: dict, device, brief: bool) -> dict:
        # 开关 / 逻辑 Agent 策略各自在自己的库里做原子写；这里不套 pam 写事务，避免 agent.* 源嵌套持 pam→agent 双库锁。
        try:
            if device:
                app.ingest.set_device_switch(source, str(device), vals["read_enabled"])
                row = app.ingest._need(source)
            else:
                row = app.ingest.set_switches(source, **vals)
        except KeyError:
            raise RpcError("not_found", f"数据源 {source} 没登记") from None
        return control(row, app.ingest._device_off_all()) if brief else row

    async def set_(p, conn):
        brief = flag(p.get("control_only", False), "control_only")
        need(p, "source")
        vals = {k: p[k] for k in ("read_enabled", "sync_enabled") if k in p}
        if not vals:
            raise RpcError("bad_request", "缺少参数：read_enabled 或 sync_enabled")
        if not all(isinstance(v, bool) for v in vals.values()):
            raise RpcError("bad_request", "read_enabled / sync_enabled 必须是布尔值")
        device = p.get("device_id")
        if device and "read_enabled" not in vals:
            raise RpcError("bad_request", "按设备只能开关 read_enabled")

        app.bus.bind_loop()
        row = await write_off_loop(update_source, str(p["source"]), vals, device, brief)
        if brief:
            return {"source": row}
        return {"source": await off(lambda: with_text([view(row)])[0] if device else view(row))}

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

    def register_source(source: str, platform: str, origin_kind: str, kw: dict, brief: bool) -> dict:
        # register_source 按来源落到 pam 或 agent_sessions，各自开自己那一个事务；外层不能再套 pam 写锁。
        row = app.ingest.register_source(source, platform=platform, origin_kind=origin_kind, **kw)
        return control(row, app.ingest._device_off_all()) if brief else row

    async def register(p, conn):
        brief = flag(p.get("control_only", False), "control_only")
        need(p, "source", "platform", "origin_kind")
        kw = {k: p[k] for k in ("permission", "state") if p.get(k) is not None}

        row = await write_off_loop(register_source, str(p["source"]), p["platform"], p["origin_kind"], kw, brief)
        return {"source": row if brief else await off(view, row)}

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
        agent = str(r["source"]).startswith("agent.")
        obs_t = "agent_observations" if agent else "observations"
        body_t = "agent_observation_bodies" if agent else "observation_bodies"
        dbx = getattr(app, "agent_db", None) if agent else app.db
        if dbx is None:
            dbx = app.db
        total = dbx.one(f"SELECT COUNT(*) AS n FROM {obs_t} WHERE {' AND '.join(q)}", tuple(a))["n"]
        if p.get("before") is not None:
            try:
                at, _, oid = str(p["before"]).partition(":")
                q.append("(observed_at<? OR (observed_at=? AND id<?))")
                a += [float(at), float(at), oid]
            except ValueError:
                raise RpcError("bad_request", "before 要用上一页返回的 next") from None
        rows = dbx.all(f"SELECT id, source, kind, observed_at, substr(b.text, 1, ?) AS text, length(b.text) AS text_chars, entities, raw_ref, device_id, created_at, summarized_at"
                       f" FROM {obs_t} o JOIN {body_t} b ON b.obs_id=o.id WHERE {' AND '.join(q)} ORDER BY observed_at DESC, id DESC LIMIT ?", (chars, *a, limit + 1))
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
