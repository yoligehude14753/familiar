# 手机主动上报的数据源（契约 §4、muse-android 逆向 §1.4）：RPC device.data.publish {device_id, source, items, mode?, done?, queue?, seqs?} → 事件总线 device.data。
# mode=backfill 是首次开启时的存量回填批，最后一批 done=true（可以是空批）；读到底了但系统只让读一部分（MIUI 没给「通知类短信」）时最后一批改带 partial=<原因>，
# 不算回填完。mode=history 是回填读完之后往更早读的批（从新到旧），带 history{oldest_at, left, done}，回应带下一批的节奏 history{batch, wait_ms, yield}
# （docs/design/backfill-history.md）。落库见 ingest/android.py（C0-2）。
# 增量批（0.3.9.13 起）来自手机端的持久队列（DataOutbox）：queue = 这份队列的 id（重装 / 清数据后换新），seqs = 每条在队列里的序号（同源递增）。
# Core 按（设备, 源）记住这份队列收到的最大序号，不大于它的条目是重发（上次回应丢了），不再发事件；回 acked_seq，手机删掉序号不大于它的。旧手机不带 queue，照旧逐批收。
# 手机带 device_now_ms（发出那刻手机的钟）时，Core 算出两边钟差，落库时按它把发生时间挪到 Core 钟上、事件多带 clock_skew_s（G-C8-08）。
# 用法：rpc.py 的 DOMAINS 调 routes(app) 登记；落库（ingest/android.py）在回应前同步做，落库成功才发 DEVICE_DATA 事件给 hooks（payload：device_id、source、items，回填批另带 mode、done）。
# 属于 phone 模块，关着时回 module_disabled、事件不发；数据来源模块关着或这个来源关了读取回 source_off，落库出错回 store_failed，两种都不算收下。
# 校验：device_id 必须是这条连接 node.register 登记过的节点；source 限 SOURCES；items 是对象数组，单次最多 MAX_ITEMS 条。
from __future__ import annotations

import json
import logging
import time
from typing import TYPE_CHECKING
from ..base.rpc_base import Route
from ..identity import trust

if TYPE_CHECKING:
    from ..entry.gateway_conn import Conn
    from ..app import App

DEVICE_DATA = "device.data"  # 事件名（不进 events.py，归 phone 模块）
SOURCES = ("alarms", "battery", "calendar", "call_log", "contacts", "geofences", "health", "location", "notifications", "photos", "reminders", "sms",
           "screen",  # screen：无障碍被动观察的前台界面摘要（C0-9，契约「手机无障碍服务」§4）
           "app_watch")  # app_watch：后台副屏只读巡视 App 读到的订单 / 物流、未读会话，加每轮一条 round（主动性设计 §2 第 2 类）
MAX_ITEMS = 200
SKEW_MIN_S = 60  # 手机钟和 Core 钟差这么多以上才校正条目的发生时间
log = logging.getLogger("pam.device_data")
OFF_LOG_EVERY_S = 300  # 同一台设备同一个来源同一种原因，source_off 日志最多 5 分钟一条
_off_logged: dict[tuple, float] = {}
SEQ_KV = "device_data.seq:"  # + 设备:源 → {"queue": 队列 id, "seq": 收到的最大序号}


def seq_mark(db, nid: str, source: str, queue: str) -> int:
    """这台设备这个源、这份队列已收到的最大序号；换了队列（重装、清数据）从 0 算。"""
    try:
        d = json.loads(db.kv_get(f"{SEQ_KV}{nid}:{source}") or "{}")
    except ValueError:
        d = {}
    return int(d.get("seq") or 0) if d.get("queue") == queue else 0


def _off(nid: str | None, source: str, why: str, msg: str):
    """回 source_off 前留一条限频日志（设备、来源、哪一种触发）：11-19 手机被回了 source_off 停采 4 小时，Core 日志里一点痕迹都没有。"""
    from ..base.rpc_base import RpcError

    now = time.monotonic()
    k = (nid, source, why)
    if now - _off_logged.get(k, -OFF_LOG_EVERY_S) >= OFF_LOG_EVERY_S:
        _off_logged[k] = now
        log.warning("device.data.publish 回 source_off：node=%s source=%s 原因=%s", nid, source, why)
    return RpcError("source_off", msg)


def gate(app: "App", source: str, nid: str | None = None) -> None:
    """数据来源模块关着、或这个来源在数据源页关了读取：回 source_off，不当成收下（R3-25）。手机见了停采这个源、回填不前移水位，
    关着期间的增量丢掉不补（原则 29）；来源还没登记过的照收（第一次上报时登记）。"""
    from ..base.rpc_base import RpcError

    ing = app.ingest
    if not ing.on():
        raise _off(nid, source, "module_off", "数据来源已关闭，手机上的数据不再收")
    if (closed := app.modules.sensitive_closed("source", source)):  # 高敏手机能力关着（modules/sensitive.toml sources）：旧版 App 照报也不收
        raise _off(nid, source, f"sensitive_off:{closed}", f"「{app.modules.display_name(closed)}」功能已关闭，这个来源的数据不再收")
    from .android import source_id

    row = ing.get_source(source_id(source, app.ingest_android.platform_of(nid)))
    if row is not None and not row["read_enabled"]:
        raise _off(nid, source, "source_read_off", "这个来源的读取已关闭")
    if row is not None and not ing.device_on(row["source"], nid):
        raise _off(nid, source, "device_read_off", "这台设备上的这个来源已关闭读取")


def store(app: "App", nid: str, source: str, items: list, **kw) -> None:
    """同步落库再回应：落库出错回 store_failed，手机不确认、下次重发（不再先回成功、事后才在事件订阅者里失败）。"""
    from ..base.rpc_base import RpcError

    try:
        app.ingest_android.receive(nid, source, items, **kw)
    except Exception as e:
        raise RpcError("store_failed", f"这批没存进去，稍后重发：{type(e).__name__}") from e


def clock_skew(device_now_ms) -> float | None:
    """Core 钟减手机钟（秒），手机带了发出那刻的 device_now_ms 才有（G-C8-08）。差不到 SKEW_MIN_S 当没差：网络来回的抖动不去改发生时间。"""
    from ..store.db import now

    if isinstance(device_now_ms, bool) or not isinstance(device_now_ms, (int, float)) or device_now_ms <= 0:
        return None
    d = now() - device_now_ms / 1000
    return round(d, 3) if abs(d) >= SKEW_MIN_S else None


def routes(app) -> "list[Route]":
    from ..base.rpc_base import RpcError, need

    async def publish(p: dict, conn: "Conn | None") -> dict:
        need(p, "device_id", "source")
        nid, source, items = p["device_id"], p["source"], p.get("items")
        if conn is not None and nid not in trust.subject_nodes(conn):  # 别的连接不能冒充这台设备上报（授权只认认证主体）；conn=None 是进程内调用
            raise RpcError("forbidden", f"设备 {nid} 不是这条连接登记的节点")
        if source not in SOURCES:
            raise RpcError("bad_request", f"source 取 {' / '.join(SOURCES)}")
        if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
            raise RpcError("bad_request", "items 必须是对象数组")
        if len(items) > MAX_ITEMS:
            raise RpcError("bad_request", f"items 单次最多 {MAX_ITEMS} 条，分批上报")
        mode = p.get("mode")
        if mode not in (None, "backfill", "history"):
            raise RpcError("bad_request", "mode 只能是 backfill（存量回填批）、history（往更早读的一批）或不给")
        if mode == "history" and not isinstance(p.get("history"), dict):
            raise RpcError("bad_request", "history 批要带 history{oldest_at, left, done}")
        skew = clock_skew(p.get("device_now_ms"))
        extra = {"clock_skew_s": skew} if skew is not None else {}  # 手机钟不准：落库（store）时把条目的发生时间挪到 Core 钟上，事件里也带上
        items = app.redactor.redact_obj(items, stash=False)  # 密钥规则在发事件前过一遍：events 表、hook、观察里都是遮盖词
        queue, seqs = p.get("queue"), p.get("seqs")
        if queue is not None:
            if mode or not isinstance(queue, str) or not 0 < len(queue) <= 64:
                raise RpcError("bad_request", "queue 是 1–64 字的队列 id，只用于增量批")
            if not isinstance(seqs, list) or len(seqs) != len(items) or not all(isinstance(s, int) and not isinstance(s, bool) and s > 0 for s in seqs):
                raise RpcError("bad_request", "seqs 要和 items 一一对应，每个是正整数")
        gate(app, source, nid)
        if queue is not None:
            last = seq_mark(app.db, nid, source, queue)
            fresh = [it for it, s in zip(items, seqs) if s > last]
            acked = max([last, *seqs])
            # 顺序是 落库 → 记序号 → 发事件：落库按 content_hash 去重、重放无害，所以停在落库和记序号之间时，
            # 手机重发只会再落一遍空、事件照发一次；序号记下之后再发事件，停在中间最多少发一次 hook，不会让有副作用的 hook 发两次（S18-F5）
            if fresh:
                store(app, nid, source, fresh, clock_skew=skew)
            if acked != last:
                app.db.kv_set(f"{SEQ_KV}{nid}:{source}", json.dumps({"queue": queue, "seq": acked}))
            if fresh:
                app.bus.emit(DEVICE_DATA, {"device_id": nid, "source": source, "items": fresh, **extra})
            return {"accepted": len(fresh), "duplicates": len(items) - len(fresh), "acked_seq": acked}
        ev = {"device_id": nid, "source": source, "items": items, **extra}
        if mode == "history":  # 往更早读的一批：同回填批只给进程内订阅者；回应里带下一批的节奏（ingest/history.py）
            from . import history

            ev.update(mode=mode, history=history.clean(p["history"]))
            store(app, nid, source, items, mode=mode, history=ev["history"], clock_skew=skew)
            app.bus.emit_ephemeral(DEVICE_DATA, ev)
            return {"accepted": len(items), "history": history.advice(app)}
        if mode:  # 回填批只给进程内订阅者，不写会复制的 events 表、不触发用户自建 hook
            ev.update(mode=mode, done=bool(p.get("done")))
            if isinstance(p.get("partial"), str) and p["partial"].strip():  # 读完了但系统没让读全（A14）：不算回填完，权限变了手机会重报
                ev.update(done=False, partial=p["partial"].strip()[:64])
            store(app, nid, source, items, mode=mode, done=ev["done"], partial=ev.get("partial"), clock_skew=skew)
            app.bus.emit_ephemeral(DEVICE_DATA, ev)
            from . import history

            return {"accepted": len(items), "history": history.advice(app)}  # 下一批回填前等多久（用户在前台时更久）
        store(app, nid, source, items, clock_skew=skew)
        app.bus.emit(DEVICE_DATA, ev)
        return {"accepted": len(items)}

    return [Route("device.data.publish", publish, owner="U11-ingest", kind="write")]
