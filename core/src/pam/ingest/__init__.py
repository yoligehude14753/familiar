# 数据摄取层（ingest 模块，C0 设计 §3/§4/§7；接口约定 status/mvp/contracts/ingest-schema.md）：数据源登记、观察记录入库（hash 去重）、水位、
# 未摘要观察交给 summarizer 钩子写进 memory_items、TTL 清理、整源删除。具体采集（C0-2/3/4/8/9）、解析与摘要（C0-5）、推断（C0-6）不在这里。
# 用法：app.ingest.register_source("agent.claude_code", platform="core", origin_kind="agent_runtime")
#       app.ingest.put_observations("agent.claude_code", [{"kind": "session", "text": "…"}], cursor={"offset": 10})
# 模块关着时写入类方法返回 0 / 不动作；RPC 见 pam/ingest/rpc.py。
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from concurrent.futures import Future
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable, NamedTuple, NotRequired, TypedDict

from ..base import oscompat
from ..guard import credentials
from ..base import design, diskspace
from ..base.timeconv import ms
from ..conf import switches
from ..jobs import bg as jobs_bg, gate_of, run_center
from ..jobs.admission import WAITING, Ticket
from ..model import model_gate
from ..store.db import dumps, missing_table, new_id, now, write_off_loop
from . import file_origin, hygiene, recognition

if TYPE_CHECKING:
    from ..app import App
    from ..store.events import EventBus
    from ..conf.config import Config
    from ..store.db import DB

log = logging.getLogger("pam.ingest")
MODULE = "ingest"
INGEST_UPDATED = "ingest.updated"
SYNC_REQUESTED = "ingest.sync_requested"
SOURCE_RE = re.compile(r"^[a-z0-9_]+(\.[a-z0-9_]+){1,2}$")
PLATFORMS = ("android", "ios", "macos", "windows", "linux", "core")
ORIGIN_KINDS = ("device", "file", "browser", "agent_runtime", "screen", "mail", "message", "import", "app", "image")
STATES = ("idle", "syncing", "error", "unavailable")
PERMISSIONS = ("granted", "denied", "not_determined", "restricted", "not_required")
MAX_KIND = 32
MAX_REFS = 50  # memory_items.source_ref 里最多列几个观察 id

DEVICE_OFF_KV = "ingest.device_off"  # {源 id: [关了读取的设备 id]}
STUCK_KV = "ingest.stuck:"  # + 源 id：摘要卡住时缩小的批次和单条重试次数
STUCK_TRIES = 3  # 缩到一条之后同一条最多试几次
STUCK_NOTE = "整理卡住"
SKIP_NOTE = "部分内容整理不了"
SKIP_FLAG = "summarize_failed"
SKIPPED_KV = "ingest.skipped:"  # + 源 id：隔离了几条
TTL_PENDING_KV = "ingest.ttl_pending"  # TTL 删了观察、还没清掉的原件：{refs: [raw:…], imports: [import.…]}（purge_expired）
# 模型暂时用不了（连不上、key、额度、限流、超时、服务商出错）：不算这批的错，不缩批、不隔离，等模型好了照常摘
TRANSIENT_KINDS = {"connect", "proxy", "auth", "quota", "region", "forbidden", "rate", "model", "timeout", "network", "upstream", "config",
                   "paid_fallback_needs_ok", "no_source", "share_short", "share_error", "share_background"}

_EPOCH_UNSET = object()  # accept_observations 未显式给 expected_epoch 时：等待写锁前现取当前来源删除水位/epoch


def transient(e: BaseException) -> bool:
    kind = getattr(e, "kind", None)
    return kind in TRANSIENT_KINDS or (isinstance(kind, str) and kind.startswith("share")) or isinstance(e, (asyncio.TimeoutError, ConnectionError))

Syncer = Callable[["App", str], Awaitable[Any]]
Summarizer = Callable[["App", list[dict]], Awaitable[list[dict]]]
WaitingSources = dict[str, tuple[Ticket, float, float]]


class Accept(NamedTuple):
    """写入原语的受理结果，和「新增了几条」分开：committed 表示这批已经受理（added 仍可能是 0：重复数据、按天原地更新、
    遗忘围栏或合法过滤）；deferred 表示这次没有受理（模块 / 来源 / 各设备 / 总开关关着），数据库里一个字都没写，
    调用方必须保留旧水位。deferred 不是「零新增」，不能拿来推进游标。"""
    status: str  # "committed" | "deferred"
    added: int = 0
    reason: str | None = None  # deferred 的原因：module_off / read_disabled / device_off / switch_off

    @property
    def committed(self) -> bool:
        return self.status == "committed"

    @property
    def deferred(self) -> bool:
        return self.status == "deferred"


class Observation(TypedDict):
    kind: str
    text: str
    observed_at: NotRequired[float]
    entities: NotRequired[list[dict]]
    raw_ref: NotRequired[str]
    dedup_key: NotRequired[str]


def pol(key: str, default: Any) -> Any:
    return design.policy("ingest").get(key, default)


def _ttl_rules() -> list[tuple[str, float]]:
    """单源（ttl.by_source，源 id 全等）和前缀（ttl.by_prefix，以「.」结尾，如 "agent."）的保留天数；单源在前，先认它。"""
    out = []
    for key in ("ttl.by_source", "ttl.by_prefix"):
        rules = pol(key, {})  # 源 id 带点号，不能走 get 的点号路径
        if isinstance(rules, dict):
            out += [(str(k), float(v)) for k, v in rules.items() if isinstance(v, (int, float)) and not isinstance(v, bool)]
    return out


def _bump_data_revision(db: Any) -> None:
    if db is None:
        return
    try:
        from ..agent_ingest.scanner import bump_data_revision
        bump_data_revision(db)
    except (ImportError, AttributeError, TypeError, ValueError, RuntimeError):
        pass


def ttl_days(source: str) -> float:
    """这个来源的观察留几天（0 = 不过期）：单源 > 前缀 > ttl.days。"""
    for pat, days in _ttl_rules():
        if source == pat or (pat.endswith(".") and source.startswith(pat)):
            return days
    return float(pol("ttl.days", 90) or 0)


def ttl_after(source: str, t: float) -> float | None:
    """摘要过的观察留到什么时候：摘要时间 + 保留天数（ttl_days，0 = 不过期）。"""
    days = ttl_days(source)
    return t + days * 86400 if days > 0 else None


EXPIRED_PREFIX = "（原文已过期删除"  # expired_stub 写出的那一行以此开头：读正文的地方（主动判断 / 研究工作单）据此如实少于，不把留痕当成内容


def expired_stub(source: str, observed_at: float | None) -> str:
    """过期但还被记忆当出处的观察：正文换成这一行。"""
    from datetime import datetime

    day = datetime.fromtimestamp(observed_at).strftime("%Y-%m-%d") if observed_at else ""
    return f"{EXPIRED_PREFIX}，只留出处：{source}{'，' + day if day else ''}）"


def content_hash(source: str, item: dict, observed_at: float) -> str:
    key = item.get("dedup_key")
    if not key:
        key = f"{item['kind']}\0{round(observed_at, 3)}\0{item['text']}"
    return hashlib.sha256(f"{source}\0{key}".encode()).hexdigest()


_OBS_COLS = ("id", "source", "kind", "observed_at", "entities", "raw_ref", "device_id", "content_hash", "created_at", "ttl_until",
             "event_class", "event")
AGENT_OBS_TABLE = "agent_observations"
AGENT_BODIES_TABLE = "agent_observation_bodies"
AGENT_SOURCES_TABLE = "agent_ingest_sources"


def is_agent_source(source: str | None) -> bool:
    return str(source or "").startswith("agent.")


def insert_observation(c, row: dict, *, agent: bool = False) -> int:
    """观察的唯一写入口（Ingest.accept_observations、AgentIngest 的批量受理都走这里），在调用方的写事务 c 里写。
    row 含 _OBS_COLS 里的列（entities / event 已是 JSON 字符串）和 text。返回写入条数（0 / 1）：content_hash 撞了已有的是 0。
    agent=True 时写 agent_sessions.db 的 agent_observations / agent_observation_bodies。"""
    cols = [k for k in _OBS_COLS if k in row]
    marks = ",".join("?" * len(cols))
    vals = tuple(row[k] for k in cols)
    if agent:
        cur = c.execute(f"INSERT OR IGNORE INTO agent_observations({','.join(cols)}) VALUES({marks})", vals)
        if cur.rowcount:
            c.execute("INSERT INTO agent_observation_bodies(obs_id, text) VALUES(?,?)", (row["id"], row["text"]))
        return cur.rowcount
    cur = c.execute(f"INSERT OR IGNORE INTO observations({','.join(cols)}) VALUES({marks})", vals)
    if cur.rowcount:
        c.execute("INSERT INTO observation_bodies(obs_id, text) VALUES(?,?)", (row["id"], row["text"]))
    return cur.rowcount


def _source_insert(c, table: str, args: tuple) -> None:
    if table == AGENT_SOURCES_TABLE:
        c.execute("INSERT INTO agent_ingest_sources(source, platform, origin, state, permission, read_enabled, sync_enabled, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?)"
                  " ON CONFLICT(source) DO UPDATE SET platform=excluded.platform, permission=excluded.permission, updated_at=excluded.updated_at", args)
    else:
        c.execute("INSERT INTO ingest_sources(source, platform, origin, state, permission, read_enabled, sync_enabled, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?)"
                  " ON CONFLICT(source) DO UPDATE SET platform=excluded.platform, permission=excluded.permission, updated_at=excluded.updated_at", args)


def _source_update(c, table: str, set_sql: str, args: tuple) -> Any:
    if table == AGENT_SOURCES_TABLE:
        return c.execute(f"UPDATE agent_ingest_sources SET {set_sql}", args)
    return c.execute(f"UPDATE ingest_sources SET {set_sql}", args)


def _obs_update(c, table: str, set_sql: str, args, where_sql: str, *, many: bool = False) -> Any:
    """按表名分派到静态 UPDATE（agent_sessions.db 的 agent_* 表与 pam.db 的 observations/body）。"""
    if table in ("agent_observations", "agent_observation_bodies"):
        name = "agent_observations" if table == "agent_observations" else "agent_observation_bodies"
    else:
        name = "observations" if table == "observations" else "observation_bodies"
    if name == "agent_observations":
        sql = f"UPDATE agent_observations SET {set_sql} WHERE {where_sql}"
    elif name == "agent_observation_bodies":
        sql = f"UPDATE agent_observation_bodies SET {set_sql} WHERE {where_sql}"
    elif name == "observations":
        sql = f"UPDATE observations SET {set_sql} WHERE {where_sql}"
    else:
        sql = f"UPDATE observation_bodies SET {set_sql} WHERE {where_sql}"
    return c.executemany(sql, args) if many else c.execute(sql, args)


def _obs_delete_ids(c, obs_table: str, body_table: str, ids: list[str], *, bodies: bool = True) -> None:
    q = ",".join("?" * len(ids))
    if obs_table == "agent_observations":
        c.execute(f"DELETE FROM agent_observations WHERE id IN ({q})", ids)
        if bodies:
            c.execute(f"DELETE FROM agent_observation_bodies WHERE obs_id IN ({q})", ids)
    else:
        c.execute(f"DELETE FROM observations WHERE id IN ({q})", ids)
        if bodies:
            c.execute(f"DELETE FROM observation_bodies WHERE obs_id IN ({q})", ids)


def _clean(item: Any, max_chars: int) -> dict:
    if not isinstance(item, dict):
        raise ValueError("每条观察必须是对象")
    kind, text = item.get("kind"), item.get("text")
    if not isinstance(kind, str) or not kind.strip() or len(kind) > MAX_KIND:
        raise ValueError(f"kind 必须是 1–{MAX_KIND} 字的字符串")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text 不能为空")
    at = item.get("observed_at")
    if at is not None and (isinstance(at, bool) or not isinstance(at, (int, float)) or at <= 0):
        raise ValueError("observed_at 必须是 epoch 秒")
    ents = item.get("entities", [])
    if not isinstance(ents, list) or not all(isinstance(e, dict) for e in ents):
        raise ValueError("entities 必须是对象数组")
    for k in ("raw_ref", "dedup_key"):
        if item.get(k) is not None and not isinstance(item[k], str):
            raise ValueError(f"{k} 必须是字符串")
    ev = item.get("event")
    text = file_origin.merge(text[:max_chars] if max_chars else text, item.get("file"))  # 端上带的文件原始信息折进正文末尾的 [meta] 行（旧端没有 file，原样）
    return {"kind": kind.strip().lower(), "text": text, "observed_at": float(at) if at else None,
            "entities": ents, "raw_ref": item.get("raw_ref") or None, "dedup_key": item.get("dedup_key") or None,
            **({"event": ev} if isinstance(ev, dict) else {}), **({"dedup_key_fixed": True} if item.get("dedup_key_fixed") is True else {})}


TALLY_TTL_S = 3.0  # Ingest.tally 缓存最长保留多久（不发事件的写之后数字最多旧这么久）


class StatsFlights:
    """仅合并同代工作线程的统计，不留已完成结果。等待方不占读连接。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._running: dict[tuple, Future] = {}

    def run(self, key: tuple, compute: Callable):
        with self._lock:
            flight = self._running.get(key)
            leader = flight is None
            if flight is None:
                flight = self._running[key] = Future()
        if not leader:
            return flight.result()
        try:
            result = compute()
        except BaseException as exc:
            flight.set_exception(exc)
            raise
        else:
            flight.set_result(result)
            return result
        finally:
            with self._lock:
                del self._running[key]


class Ingest:
    def __init__(self, app: "App", db: "DB", cfg: "Config", bus: "EventBus"):
        self.app = app
        self.db = db
        self.cfg = cfg
        self.bus = bus
        self.syncers: dict[str, Syncer] = {}
        self.summarizers: dict[str | None, Summarizer] = {}  # None = 管全部源
        self.summary_run_id: str | None = None
        self.device_hooks: dict[str, Callable[[str], list[str]]] = {}  # 源 id 前缀（agent）→ 还没出过观察、但在那台设备上找到过的设备
        self._tally: dict[str, tuple[float, int, dict]] = {}  # 数据源页的三个整源计数（tally）的缓存：源 → (过期时间, 代数, 结果)
        self._tally_gen: dict[str, int] = {}
        self._tally_lock = threading.Lock()
        self._tally_flights = StatsFlights()
        self._forgetting: set[str] = set()  # 正在整源删除的来源：清理期间关闭受理，避免并发摄取把旧批次写回
        self._forget_guard = threading.Lock()
        recognition.ensure(db)

    # ---------- 数据源 ----------
    def on(self) -> bool:
        return self.app.modules.enabled(MODULE)

    # ---------- 双库路由（agent.* 在 agent_sessions.db，其余在 pam.db） ----------
    def _agent_db(self):
        adb = getattr(self.app, "agent_db", None)
        return adb

    def _source_db(self, source: str):
        if is_agent_source(source):
            adb = self._agent_db()
            if adb is not None:
                return adb
        return self.db

    def _source_table(self, source: str) -> str:
        return AGENT_SOURCES_TABLE if is_agent_source(source) else "ingest_sources"

    def _obs_tables(self, source: str) -> tuple[str, str]:
        return (AGENT_OBS_TABLE, AGENT_BODIES_TABLE) if is_agent_source(source) else ("observations", "observation_bodies")

    def _source_epoch(self, source: str):
        """来源当前的整源删除水位/代次（epoch）：就是 ingest_sources.deleted_at 的值（None = 从未删过）。
        每次 forget_source 在来源库单笔事务里单调推进它；摄取批次在等写锁之前记下它，事务内发现变了就整批拒绝。"""
        table = self._source_table(source)
        try:
            row = self._source_db(source).one(f"SELECT deleted_at FROM {table} WHERE source=?", (source,))
        except sqlite3.OperationalError as e:
            if missing_table(e) or "no such column" in str(e).lower():
                return None
            raise
        return None if not row else row["deleted_at"]

    def _is_forgetting(self, source: str) -> bool:
        with self._forget_guard:
            return source in self._forgetting

    def _set_forgetting(self, source: str, on: bool) -> None:
        with self._forget_guard:
            if on:
                self._forgetting.add(source)
            else:
                self._forgetting.discard(source)

    def _policy_sources_db(self):
        return self._agent_db()

    def register_source(self, source: str, *, platform: str, origin_kind: str, permission: str = "not_required",
                        state: str | None = None, conn=None) -> dict:
        """幂等：没有就建（读取、持续同步默认值取 config.toml [sources]：新装关，旧配置没有这一段 = 开）；有就只更新 platform / permission / state，不动用户开关和 origin。
        agent.* 写 agent_sessions.db 的 agent_ingest_sources；conn 给了就在调用方的写事务里写（不另开事务）。"""
        if not isinstance(source, str) or len(source) > 64 or not SOURCE_RE.match(source):
            raise ValueError("source 要写成 <平台>.<名字>（小写字母、数字、下划线，2–3 段，最多 64 字）")
        if platform not in PLATFORMS:
            raise ValueError(f"platform 取 {' / '.join(PLATFORMS)}")
        if origin_kind not in ORIGIN_KINDS:
            raise ValueError(f"origin_kind 取 {' / '.join(ORIGIN_KINDS)}")
        if permission not in PERMISSIONS:
            raise ValueError(f"permission 取 {' / '.join(PERMISSIONS)}")
        if state is not None and state not in STATES:
            raise ValueError(f"state 取 {' / '.join(STATES)}")
        t = now()
        # 用户自己点导入的批次（paste / 文件）是明确动作，登记即开；别的 AI 工具运行时的会话（agent_runtime）也是只读扫描，
        # 默认开（D5：agent_ingest 新装默认只读扫描，hooks 另算）。其余设备 / 浏览器等来源按 config.toml [sources] 的默认（新装关）
        by_default = origin_kind in ("import", "agent_runtime")
        d_read = True if by_default else bool(getattr(self.cfg, "source_default_read", True))
        d_sync = True if by_default else bool(getattr(self.cfg, "source_default_sync", True))
        from ..agent_ingest import policy as agent_policy
        logical_agent = agent_policy.agent_for_source(source)
        if logical_agent is not None:
            # 新行一开始就跟随唯一逻辑策略：只在新设置里关掉时，之后登记行不会以默认开制造假冲突。
            d_read = bool(agent_policy.safe_evaluate_agent(self.db, logical_agent, sources_db=self._policy_sources_db())["read"])
        table = self._source_table(source)
        args = (source, platform, f"{origin_kind}:{source}", state or "idle", permission, int(d_read), int(d_sync), t, t)
        def run(c) -> None:
            _source_insert(c, table, args)
            if state is not None:
                _source_update(c, table, "state=? WHERE source=?", (state, source))
        if conn is not None:
            run(conn)
        else:
            with self._source_db(source).write() as c:
                run(c)
        return self.get_source(source)  # type: ignore[return-value]

    @staticmethod
    def _source_row(r: dict) -> dict:
        r["cursor"] = json.loads(r["cursor"]) if r["cursor"] else None
        r["read_enabled"], r["sync_enabled"] = bool(r["read_enabled"]), bool(r["sync_enabled"])
        return r

    def get_source(self, source: str) -> dict | None:
        table = self._source_table(source)
        r = self._source_db(source).one(f"SELECT * FROM {table} WHERE source=?", (source,))
        return self._source_row(r) if r else None

    def _need(self, source: str) -> dict:
        r = self.get_source(source)
        if not r:
            raise KeyError(f"数据源 {source} 没登记")
        return r

    def sources(self) -> list[dict]:
        rows = list(self.db.all("SELECT * FROM ingest_sources ORDER BY platform, source"))
        adb = self._agent_db()
        if adb is not None:
            try:
                rows += list(adb.all("SELECT * FROM agent_ingest_sources ORDER BY platform, source"))
            except sqlite3.OperationalError as e:
                if not missing_table(e):
                    raise
            except AttributeError:
                pass
        rows.sort(key=lambda r: (str(r.get("platform") or ""), str(r.get("source") or "")))
        return [self._source_row(r) for r in rows]

    def enabled(self, source: str) -> bool:
        r = self.get_source(source)
        if not (self.on() and r):
            return False
        from ..agent_ingest import policy as agent_policy
        logical_agent = agent_policy.agent_for_source(source)
        if logical_agent is not None:
            return bool(agent_policy.effective_read(self.db, logical_agent, sources_db=self._policy_sources_db()))
        return bool(r["read_enabled"])

    def set_switches(self, source: str, *, read_enabled: bool | None = None, sync_enabled: bool | None = None) -> dict:
        cur = self._need(source)
        from ..agent_ingest import policy as agent_policy
        logical_agent = agent_policy.agent_for_source(source)
        if logical_agent is not None and read_enabled is not None:
            if not isinstance(read_enabled, bool) or (sync_enabled is not None and not isinstance(sync_enabled, bool)):
                raise ValueError("read_enabled / sync_enabled 必须是布尔值")
            res = agent_policy.set_user_decision(self.db, logical_agent, read_enabled, sync_enabled=sync_enabled,
                                                 sources_db=self._policy_sources_db())
            self._emit_many(sorted(set(res["touched"]) | {source}), "settings")
            return self._need(source)
        sets = {k: int(v) for k, v in (("read_enabled", read_enabled), ("sync_enabled", sync_enabled)) if v is not None}
        if any(bool(v) != cur[k] for k, v in sets.items()):
            table = self._source_table(source)
            set_sql = ", ".join(f"{k}=?" for k in sets) + ", updated_at=? WHERE source=?"
            with self._source_db(source).write() as c:
                _source_update(c, table, set_sql, (*sets.values(), now(), source))
            self._emit(source, 0, "settings")
        return self._need(source)

    # ---------- 每台设备一行（T-358）：同一来源在每台电脑、每台手机各有开关，关掉的那台不读不收 ----------
    def _device_off_all(self) -> dict[str, list[str]]:
        try:
            v = json.loads(self.db.kv_get(DEVICE_OFF_KV) or "{}")
        except ValueError:
            v = {}
        return v if isinstance(v, dict) else {}

    def device_on(self, source: str, device_id: str | None) -> bool:
        return not device_id or device_id not in (self._device_off_all().get(source) or [])

    def _device_source_keys(self, source: str) -> set[str]:
        """一条观察 source 可能对应的人数/历史别名/物理 parser 键，统一检查每台设备开关。"""
        from ..agent_ingest import policy as agent_policy
        keys = {str(source or "")}
        probe = keys.copy()
        for raw in list(probe):
            if raw.startswith("agent:"):
                keys.add("agent." + raw.split(":", 1)[1])
            if raw.startswith("agent."):
                keys.add("agent:" + raw.split(".", 1)[1])
        logical = None
        for raw in list(keys):
            if not raw:
                continue
            logical = agent_policy.agent_for_source(raw)
            if logical:
                break
        if logical:
            keys.add(logical)
            keys.add(f"agent.{logical}")
            try:
                keys.update(agent_policy.ingest_source_ids(logical))
            except (AttributeError, TypeError, ValueError, KeyError):
                pass
            alias = getattr(agent_policy, "SOURCE_ALIAS", {}).get(logical)
            if alias:
                keys.update((alias, f"agent.{alias}"))
        return {k for k in keys if k}

    def source_allowed_now(self, source: str, device_id: str | None = None) -> bool:  # default-ok: 缺省设备=本机/不按设备过滤
        """模型发送前复核当前有效授权：设备开关、逻辑 Agent 读取策略与来源 read_enabled。"""
        source = str(source or "")
        if not source.startswith("import."):
            from ..agent_ingest import policy as agent_policy
            logical = agent_policy.agent_for_source(source)
            if logical is not None and not agent_policy.effective_read(self.db, logical, sources_db=self._policy_sources_db()):
                return False
            src = self.get_source(source)
            if src is not None and not src.get("read_enabled", 1):
                return False
            if source in getattr(getattr(self.app, "ingest_summarizer", None), "gate_sources", ()):
                if src is None or src["permission"] not in ("granted", "not_required"):
                    return False
        if device_id:
            return all(self.device_on(k, device_id) for k in self._device_source_keys(source))
        return True

    def _device_off_for(self, source: str) -> set[str]:
        allv = self._device_off_all()
        return {str(d) for k in self._device_source_keys(source) for d in (allv.get(k) or []) if d}

    def set_device_switch(self, source: str, device_id: str, read_enabled: bool) -> None:
        self._need(source)
        allv = self._device_off_all()
        off = set(allv.get(source) or [])
        if (device_id not in off) == read_enabled:
            return
        off = off - {device_id} if read_enabled else off | {device_id}
        if off:
            allv[source] = sorted(off)
        else:
            allv.pop(source, None)
        self.db.kv_set(DEVICE_OFF_KV, dumps(allv))
        self._emit(source, 0, "settings")

    def tally(self, source: str) -> dict:
        """数据源页要的三个整源计数：{observations: 这个源的总条数, pending: 这个源待摘要条数, devices: {device_id: {n, last}}}。
        同一来源同一代只查一次覆盖索引。新增和删除在提交后只失效本来源，开关和采集状态不影响数量。
        对没有新观察事件的摘要和过期清理，展示值最多滞后 TALLY_TTL_S 秒。
        决定要不要摘要、够不够条数的地方用 pending()（精确），不用这里。线程里调用（sources.list 在工作线程里拼）。"""
        t = time.monotonic()
        with self._tally_lock:
            hit, gen = self._tally.get(source), self._tally_gen.get(source, 0)
        if hit and hit[0] > t and hit[1] == gen:
            return hit[2]
        return self._tally_flights.run((source, gen), lambda: self._count_source(source, gen, t))

    def _count_source(self, source: str, gen: int, t: float) -> dict:
        # 无设备的组也计入总数和待摘要数，只在设备列表里排除。
        obs_t, _ = self._obs_tables(source)
        # 设备更新时间取最后一条入库记录的接收时间。observed_at 可能是明天的闹钟。
        # 按设备用覆盖索引找最后写入的 rowid，每组只回表一次取 created_at。
        rows = self._source_db(source).all(
            f"SELECT g.device_id, g.n, g.pending, o.created_at AS last FROM ("
            f"SELECT device_id, COUNT(*) AS n, SUM(summarized_at IS NULL) AS pending, MAX(rowid) AS latest "
            f"FROM {obs_t} WHERE source=? GROUP BY device_id) g JOIN {obs_t} o ON o.rowid=g.latest", (source,))
        r = {"observations": sum(row["n"] for row in rows), "pending": sum(row["pending"] for row in rows),
             "devices": {row["device_id"]: {"n": row["n"], "last": row["last"]} for row in rows if row["device_id"] is not None}}
        with self._tally_lock:
            if gen == self._tally_gen.get(source, 0):  # 算的时候没有新的写：才留；有就这一份只给这一次用
                self._tally[source] = (t + TALLY_TTL_S, gen, r)
        return r

    def devices(self, source: str, *, tally: dict | None = None) -> list[dict]:
        """这个来源在哪几台设备上有数据：每台 {device_id, name, platform, observations, last_at, read_enabled}；
        数据来自 observations.device_id（tally 缓存），再并上开关关着、或 extra 里报过（AI 工具在那台电脑上找到过会话）的设备"""
        rows = (tally if tally is not None else self.tally(source))["devices"]
        disabled = self._device_off_all().get(source) or []
        ids = list(rows) + [d for d in disabled if d not in rows]
        hook = self.device_hooks.get(source.split(".", 1)[0])
        if hook is not None:
            ids += [d for d in hook(source) if d not in ids]
        nodes = getattr(self.app, "nodes", None)
        known = {n["node_id"]: n for n in (nodes.list() if nodes is not None else [])}
        remote = getattr(getattr(self.app, "agent_ingest", None), "remote", None)
        auth = getattr(self.app, "auth", None)
        prefix_platform = {"win": "windows", "mac": "macos", "android": "android", "ios": "ios"}

        def fallback_platform(device_id: str) -> str:
            if remote is not None and hasattr(remote, "device"):
                try:
                    dev = remote.device(device_id)
                    plat = str((dev or {}).get("platform") or "") if isinstance(dev, dict) else ""
                    if plat:
                        return plat
                except (sqlite3.DatabaseError, OSError, ValueError, RuntimeError, AttributeError, KeyError):
                    pass
            return prefix_platform.get(str(device_id or "").split("-", 1)[0].lower(), "")

        def fallback_name(device_id: str) -> str:
            row = None
            if auth is not None and hasattr(auth, "device"):
                try:
                    row = auth.device(device_id)
                except (sqlite3.DatabaseError, OSError, ValueError, RuntimeError, AttributeError, KeyError):
                    row = None
            if row is None:
                try:
                    row = self.db.one("SELECT display_name FROM devices WHERE node_id=?", (device_id,))
                except (sqlite3.DatabaseError, OSError, ValueError, RuntimeError, AttributeError, KeyError):
                    row = None
            name = str((row or {}).get("display_name") or "").strip()
            return name if name and name != device_id else ""

        out = []
        for d in ids:
            n, r = known.get(d) or {}, rows.get(d) or {}
            platform = n.get("platform") or fallback_platform(d)
            name = n.get("display_name") or fallback_name(d) or d
            out.append({"device_id": d, "name": name, "platform": platform,
                        "observations": int(r.get("n") or 0), "last_at": ms(r.get("last")), "read_enabled": not d or d not in disabled})
        out.sort(key=lambda x: (-(x["last_at"] or 0), x["device_id"]))
        return out

    def set_state(self, source: str, state: str, error: str | None = None) -> None:
        if state not in STATES:
            raise ValueError(f"state 取 {' / '.join(STATES)}")
        cur = self._need(source)
        err = (error or "")[:500] or None if state == "error" else None
        if cur["state"] == state and cur["error"] == err:
            return
        table = self._source_table(source)
        with self._source_db(source).write() as c:
            _source_update(c, table, "state=?, error=?, updated_at=? WHERE source=?", (state, err, now(), source))
        self._emit(source, 0, "state")

    def _emit(self, source: str, added: int, change: str) -> None:
        if change not in ("state", "settings"):
            self._invalidate_tally(source)
        self.bus.emit(INGEST_UPDATED, {"source": source, "added": added, "change": change})

    def _invalidate_tally(self, source: str) -> None:
        with self._tally_lock:
            self._tally_gen[source] = self._tally_gen.get(source, 0) + 1
            self._tally.pop(source, None)

    def _emit_many(self, sources: list[str], change: str) -> None:
        for source in sources:
            self.bus.emit(INGEST_UPDATED, {"source": source, "added": 0, "change": change})

    # ---------- 水位 ----------
    def get_cursor(self, source: str) -> dict | None:
        return self._need(source)["cursor"]

    def set_cursor(self, source: str, cursor: dict) -> None:
        """只在这批数据已写进 observations 之后调；推荐直接 put_observations(cursor=…)。"""
        if not isinstance(cursor, dict):
            raise ValueError("cursor 必须是对象")
        self._need(source)
        table = self._source_table(source)
        with self._source_db(source).write() as c:
            _source_update(c, table, "cursor=?, updated_at=? WHERE source=?", (dumps(cursor), now(), source))

    # ---------- 写观察 ----------
    def put_observations(self, source: str, items: list, *, cursor: dict | None = None, device_id: str | None = None,
                         clock_skew: float | None = None, expected_epoch: Any = _EPOCH_UNSET) -> int:
        """一个事务：插入（content_hash 去重）+ 推进水位 + 计数，返回新增条数。任一条不合法整批不写；没受理（模块 / 来源 / 设备关着）返回 0。
        「返回 0」有两种意思（没受理 / 受理了但没有新增）：要分辨就用 accept_observations 拿受理结果，别拿 added 猜。
        clock_skew：上报端的钟比 Core 慢多少秒（device_data.clock_skew）。条目自带的发生时间加上它再入库，「新发生」按 Core 钟判（G-C8-08）；
        去重仍按上报的原值算，同一条换个钟差重报不会多出一条。
        mac.fs / win.fs 不该记的条目（工具缓存、源代码、从没入过库的删除等，hygiene.fs_filter）直接丢；按天合并的 browser.visit 已有同一 raw_ref 就原地更新、不算新增。"""
        return self.accept_observations(source, items, cursor=cursor, device_id=device_id, clock_skew=clock_skew,
                                        expected_epoch=expected_epoch).added

    def accept_observations(self, source: str, items: list, *, cursor: dict | None = None, device_id: str | None = None,  # default-ok: device_id 只是归属标注（None=本机），受理判断另按来源开关
                            clock_skew: float | None = None, conn=None, expected_epoch: Any = _EPOCH_UNSET) -> Accept:
        """摄取写入原语：返回受理结果（Accept），不是新增条数。conn 给了就并进调用方那一段写事务（Scanner 用它把观察、
        解析状态、offset/size/mtime/closed 一起提交）；没给就自己开一个事务。受理判断读的是当次开关值，不用候选扫描时的快照。
        deferred 时一个字都没写（也不会推进 cursor），调用方必须保留旧水位；committed 时 added 可以是 0。"""
        if conn is not None:
            return self._accept(conn, source, items, cursor=cursor, device_id=device_id, clock_skew=clock_skew,
                                expected_epoch=expected_epoch)
        # 在等待来源库写锁之前先记下当前删除水位/epoch：若整源删除在等锁期间推进了它，这批旧代次在事务内会被拒绝。
        if expected_epoch is _EPOCH_UNSET:
            expected_epoch = self._source_epoch(source)
        with self._source_db(source).write() as c:
            return self._accept(c, source, items, cursor=cursor, device_id=device_id, clock_skew=clock_skew,
                                expected_epoch=expected_epoch)

    def _off(self, source: str, src: dict, device_id: str | None) -> str | None:
        """这次收不收（读当次开关值）：收返回 None，不收返回 deferred 的原因。"""
        imported = source.startswith("import.")  # 他自己导入的文件照收（模块关着也收：导入是用户主动动作）
        if not imported and not self.on():
            return "module_off"
        if not imported:
            from ..agent_ingest import policy as agent_policy
            logical_agent = agent_policy.agent_for_source(source)
            if logical_agent is not None and not agent_policy.effective_read(self.db, logical_agent, sources_db=self._policy_sources_db()):
                return "read_disabled"
        if not src["read_enabled"]:
            return "read_disabled"
        if not self.device_on(source, device_id):
            return "device_off"
        if not imported and not switches.on("ingest"):  # 总开关 features.ingest
            return "switch_off"
        return None

    def _accept(self, c, source: str, items: list, *, cursor: dict | None, device_id: str | None, clock_skew: float | None,
                expected_epoch: Any = _EPOCH_UNSET) -> Accept:
        src_table = self._source_table(source)
        row = c.execute(f"SELECT * FROM {src_table} WHERE source=?", (source,)).fetchone()
        if row is None:
            src = self._need(source)
        else:
            src = self._source_row(dict(row))
        # 整源删除原子关闭受理：删除事务已推进删除水位/epoch，或正在清理时，旧代次 / 清理窗口内的批次直接拒绝（不写任何行，不推进水位）。
        if expected_epoch is not _EPOCH_UNSET and src.get("deleted_at") != expected_epoch:
            return Accept("deferred", 0, "stale_epoch")
        if self._is_forgetting(source):
            return Accept("deferred", 0, "forgetting")
        agent = is_agent_source(source)
        obs_table, body_table = self._obs_tables(source)
        reason = self._off(source, src, device_id)
        if reason is not None:
            return Accept("deferred", 0, reason)
        diskspace.guard(self.app, "bulk_ingest" if diskspace.is_bulk(source) else "ingest")  # 低水位：不写，抛 disk_full，端上游标不往前走
        if not isinstance(items, list):
            raise ValueError("items 必须是数组")
        cap = int(pol("batch.max_items", 500))
        if len(items) > cap:
            raise ValueError(f"单次最多 {cap} 条，分批写")
        if cursor is not None and not isinstance(cursor, dict):
            raise ValueError("cursor 必须是对象")
        max_chars = int(pol("text.max_chars", 100000))
        from ..mem.privacy_scope import mask_entity
        from . import inbox
        from . import images

        clean = [images.intake(self, source, x) for x in (inbox.normalize(source, _clean(i, max_chars)) for i in items) if x]  # 敏感的图：文字抹掉、图删掉
        clean = images.by_content(self, source, clean)  # 换了手机同一张图不再入库、不再读
        red = getattr(self.app, "redactor", None)
        mask_item = red.batch_masker() if red is not None and clean else None
        for x in clean:  # 材料里「密码是 / 验证码」后面的值不进观察（各采集端各自的脱敏之外再兜一层）；放在 intake 之后，敏感图照原文判
            x["text"] = credentials.redact(x["text"])[0]
            if mask_item is not None:  # 密钥规则（已知密钥、按格式认出的 key）：正文、实体、引用都过，入库的是遮盖词
                for k in ("text", "raw_ref"):
                    if x.get(k):
                        x[k] = mask_item(x[k])
                x["entities"] = [mask_entity(ent, mask_item) for ent in x["entities"]]
        if source in hygiene.FS_SOURCES:  # 没升级的客户端还在按旧规则报：这里挡掉，水位照常推进
            clean = hygiene.fs_filter(self.db, clean, source)
        t = now()
        ttl = None  # 还没摘要的不过期：摘要写回时才按「摘要时间 + 保留天数」记过期时间（_write_items）
        added, ids = 0, []
        visit_changed = False
        deleted_before = src.get("deleted_at")  # 整源删除的时间水位（forget_source 写）：发生在它之前的再报上来不入库，之后的照常采集
        for it in clean:
            hat = it["observed_at"] or t
            at = hat + clock_skew if it["observed_at"] and isinstance(clock_skew, (int, float)) and not isinstance(clock_skew, bool) else hat
            if deleted_before and it["observed_at"] and at < deleted_before:
                continue
            if hygiene.is_day_visit(it):  # 同一网址同一天只有一条：次数 / 最近访问时间变了就改这一条，已摘要的不重新摘要
                old = c.execute(f"SELECT id, content_hash FROM {obs_table} WHERE source=? AND kind='browser.visit' AND raw_ref=? LIMIT 1",
                                (source, it["raw_ref"])).fetchone()
                if old:
                    if old["content_hash"] != content_hash(source, it, hat):
                        if agent:
                            rc = c.execute("UPDATE OR IGNORE agent_observations SET observed_at=?, entities=?, content_hash=? WHERE id=?",
                                           (at, dumps(it["entities"]), content_hash(source, it, hat), old["id"]))
                        else:
                            rc = c.execute("UPDATE OR IGNORE observations SET observed_at=?, entities=?, content_hash=? WHERE id=?",
                                           (at, dumps(it["entities"]), content_hash(source, it, hat), old["id"]))
                        if rc.rowcount:
                            visit_changed = True
                            if agent:
                                c.execute("UPDATE agent_observation_bodies SET text=? WHERE obs_id=?", (it["text"], old["id"]))
                            else:
                                c.execute("UPDATE observation_bodies SET text=? WHERE obs_id=?", (it["text"], old["id"]))
                    continue
            oid, ev = new_id("obs"), it.get("event") or {}
            n = insert_observation(c, {"id": oid, "source": source, "kind": it["kind"], "observed_at": at, "entities": dumps(it["entities"]),
                                       "raw_ref": it["raw_ref"], "device_id": device_id, "content_hash": content_hash(source, it, hat),
                                       "created_at": t, "ttl_until": ttl, "event_class": ev.get("cls"), "event": dumps(ev) if ev else None,
                                       "text": it["text"]}, agent=agent)
            added += n
            if n:
                ids.append(oid)
        _source_update(c, src_table, "items_count=items_count+?, last_synced_at=?, state='idle', error=NULL, updated_at=?"
                       + (", cursor=?" if cursor is not None else "") + " WHERE source=?",
                       (added, t, t, *((dumps(cursor),) if cursor is not None else ()), source))
        state0 = src["state"]

        def after() -> None:  # 事务提交之后才发事件、交识别：回滚了不能让人以为已经入库
            if added or visit_changed:
                _bump_data_revision(self.db)  # 数据版本在事务提交后自增，不在持 agent/pam 写事务期间跨库加锁
            if visit_changed and not added:
                self._invalidate_tally(source)  # 原行更新会改变设备的最近观察时间。
            for it in clean:
                if it["kind"] == images.KIND and (p := self._raw_path(it.get("raw_ref"))) is not None and p.is_file() \
                        and images.worth_recognizing(self.app, {**it, "device_id": device_id}):
                    recognition.submit(self.app, owner=recognition.DEVICE, ref_id=it["raw_ref"], sha256=recognition.sha256_of(p), kind=images.KIND,
                                       path=it["raw_ref"], urgent=False, device_id=device_id)
            if added:
                self._emit(source, added, "observations")
                if (ib := getattr(self.app, "inbox", None)) is not None:
                    ib.emit_rows(ids)
            elif state0 != "idle":
                self._emit(source, 0, "state")

        self._source_db(source).after_commit(after)
        return Accept("committed", added)

    # ---------- 原始仓 ----------
    def raw_root(self) -> Path:
        return self.cfg.data_dir / "raw"

    def raw_dir(self, source: str) -> Path:
        if not SOURCE_RE.match(source or ""):
            raise ValueError("source 不合规")
        d = self.raw_root() / source
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _raw_path(self, ref: str | None) -> Path | None:
        """raw:<source>/<相对路径>[#片段] → 原始仓里的文件；不在原始仓里的（../ 跳出去）当没有。"""
        if not ref or not ref.startswith("raw:"):
            return None
        root = self.raw_root().resolve()
        p = (root / ref[4:].split("#", 1)[0]).resolve()
        return p if p != root and root in p.parents else None

    def _owned_raw_ref(self, row: dict) -> str | None:
        from . import images

        ref = row.get("raw_ref") or ""
        if not ref.startswith("raw:"):
            return None
        if row.get("kind") == images.KIND and images.original_path(self, row["source"], ref) is None:
            return None
        return ref.split("#", 1)[0]

    # ---------- 采集触发 ----------
    def register_syncer(self, source: str, fn: Syncer) -> None:
        self.syncers[source] = fn

    async def run_syncer(self, source: str) -> Any:
        fn = self.syncers[source]
        self.set_state(source, "syncing")
        try:
            out = await fn(self.app, source)
        except Exception as e:
            log.exception("ingest syncer %s failed", source)
            self.set_state(source, "error", f"{type(e).__name__}: {e}")
            return None
        if self._need(source)["state"] == "syncing":
            self.set_state(source, "idle")
        return out

    # ---------- 摘要钩子（summarizer 由 C0-5 登记）----------
    def register_summarizer(self, fn: Summarizer, *, sources: list[str] | None = None) -> None:
        for s in sources or [None]:
            self.summarizers[s] = fn

    def _summarizer(self, source: str) -> Summarizer | None:
        return self.summarizers.get(source) or self.summarizers.get(None)

    def pending(self, source: str | None = None) -> int:
        n = 0
        if source is not None:
            obs_t, _ = self._obs_tables(source)
            q, a = f"SELECT COUNT(*) AS n FROM {obs_t} WHERE summarized_at IS NULL AND source=?", (source,)
            return int(self._source_db(source).one(q, a)["n"])
        n += int(self.db.one("SELECT COUNT(*) AS n FROM observations WHERE summarized_at IS NULL")["n"])
        adb = self._agent_db()
        if adb is not None:
            try:
                n += int(adb.one("SELECT COUNT(*) AS n FROM agent_observations WHERE summarized_at IS NULL")["n"])
            except sqlite3.OperationalError as e:
                if not missing_table(e):
                    raise
            except AttributeError:
                pass
        return n

    def waiting_sources(self) -> WaitingSources:
        """只取来源摘要的排队票，保留原对象和当时的入队、最后请求时刻。"""
        gate = gate_of(self.app)
        if gate is None:
            return {}
        return {src: (t, t.enq, t.touched) for t in gate.tickets.values()
                if t.kind == "ingest" and t.state == WAITING and t.key.startswith("ingest:")
                and SOURCE_RE.fullmatch(src := t.key.removeprefix("ingest:"))}

    def _device_filter(self, source: str) -> tuple[str, list[str]]:
        off = sorted(self._device_off_for(source))
        if not off:
            return "", []
        marks = ",".join("?" * len(off))
        return f" AND (o.device_id IS NULL OR o.device_id='' OR o.device_id NOT IN ({marks}))", off

    def _waiting_work(self, sources: tuple[str, ...]) -> tuple[set[str], set[str]]:
        """线程内区分可执行、确已排空和暂时不能判断。过滤后的空批次不能证明来源已空。"""
        from . import images
        from .summarize import busy_ahead

        runnable, drained = set(), set()
        adb = self._agent_db()
        if adb is None or not switches.on("ingest_summarize") or self.app.background.paused() or busy_ahead(self.app):
            return runnable, drained
        for source in sources:
            if not source.startswith("import.") and not self.on():
                continue
            if self._summarizer(source) is None or (images.is_source(source) and not switches.on("read_images")):
                continue
            src = self.get_source(source)
            if src and (not src["read_enabled"] or src["permission"] not in ("granted", "not_required")):
                continue
            if not self.source_allowed_now(source):
                continue
            main = self.db.one("SELECT 1 FROM observations WHERE summarized_at IS NULL AND source=? LIMIT 1", (source,))
            agent = adb.one("SELECT 1 FROM agent_observations WHERE summarized_at IS NULL AND source=? LIMIT 1", (source,))
            if main is None and agent is None:
                drained.add(source)
            elif src:
                obs, bodies = self._obs_tables(source)
                dev_sql, devices = self._device_filter(source)
                if self._source_db(source).one(
                    f"SELECT 1 FROM {obs} o JOIN {bodies} b ON b.obs_id=o.id"
                    " WHERE o.source=? AND o.summarized_at IS NULL" + dev_sql + " LIMIT 1", (source, *devices)
                ):
                    runnable.add(source)
        return runnable, drained

    async def reconcile_waiting(self, waiting: WaitingSources) -> set[str]:
        """读完双库回到事件循环，同步核对并撤票。新请求、等算力和已开工的票都不动。"""
        if not waiting:
            return set()
        try:
            runnable, drained = await self.db.control_read(self._waiting_work, tuple(waiting))
        except (sqlite3.Error, OSError, RuntimeError, ValueError, AttributeError) as exc:
            log.warning("检查排队来源失败，保留原请求：%s", exc)
            return set()
        gate = gate_of(self.app)
        for source, (ticket, enq, touched) in waiting.items():
            if (gate.tickets.get(ticket.key) is not ticket or ticket.kind != "ingest" or ticket.state != WAITING
                    or ticket.enq != enq or ticket.touched != touched):
                runnable.discard(source)
            elif source in drained:
                gate.drop_waiting(ticket.key)
        return runnable

    async def observations_to_items(self, limit: int | None = None) -> dict:
        """待摘要观察 → summarizer → memory_items（source=origin）。没有待摘要的就直接返回，不调模型。"""
        from ..mem.memory import looks_secret
        from .summarize import Deferred

        out = {"observations": 0, "items": 0, "pending": 0, "skipped_sources": []}
        from . import images, rollup

        outer = model_gate.current_task()
        nested = None if outer else gate_of(self.app)
        resuming = getattr(getattr(self.app, "ingest_summarizer", None), "gate_sources", None)
        waiting = self.waiting_sources()
        if resuming:
            waiting.update(resuming)  # 预检通过后、外层拿到名额前重排的同名票也不能撤
        base = max(1, int(limit or pol("summarize.batch", 200)))
        big, big_sources = max(base, int(pol("summarize.big_batch", 2000))), tuple(pol("summarize.big_sources", []))
        budget = int(pol("summarize.max_batches", 20))
        grouped: dict[str, dict] = {}
        qs = [(self.db, "SELECT o.source, s.origin, MAX(o.observed_at) AS last FROM observations o JOIN ingest_sources s ON s.source=o.source"
               " WHERE o.summarized_at IS NULL GROUP BY o.source")]
        adb = self._agent_db()
        if adb is not None:
            qs.append((adb, "SELECT o.source, s.origin, MAX(o.observed_at) AS last FROM agent_observations o JOIN agent_ingest_sources s ON s.source=o.source"
                            " WHERE o.summarized_at IS NULL GROUP BY o.source"))
        for dbx, q in qs:
            try:
                part = await jobs_bg.current().thread(dbx.all, q, kind="ingest_group", name="ingest.pending_sources")
            except sqlite3.OperationalError as e:
                if not missing_table(e):
                    raise
                waiting.clear()
                continue
            except AttributeError:
                waiting.clear()
                continue
            for r in part:
                grouped.setdefault(r["source"], r)
        # 空位只交还给预检通过的来源。其它来源仍由自己的导入、去抖或周期作业处理。
        rows = [r for src, r in grouped.items() if not resuming or src in resuming]
        from ..agent_ingest import policy as agent_policy
        if not self.on():
            rows = [r for r in rows if r["source"].startswith("import.")]
        rows.sort(key=lambda r: (rollup.priority(r["source"]), -(r["last"] or 0)))  # 先高信息量的来源（消息、通知、日历、位置、通话），量大的浏览、读屏在后
        for r in rows:
            source, origin = r["source"], r["origin"]
            logical_agent = agent_policy.agent_for_source(source)
            if logical_agent is not None and not agent_policy.effective_read(self.db, logical_agent, sources_db=self._policy_sources_db()):
                out["skipped_sources"].append(source)  # 关掉的逻辑来源：已入库待摘要也不送进模型，开关回来再摘
                continue
            fn = self._summarizer(source)
            if fn is None:
                out["skipped_sources"].append(source)
                continue
            # 量大、单条信息少的来源（浏览、文件元数据、通话…）一批多取：代码先按周 / 目录 / 对方归并，再给模型
            batch = base if limit else (big if any(source.endswith(x) or x in source for x in big_sources) else base)
            left = budget
            if images.is_source(source) and not switches.on("read_images"):  # 读图的总开关关着：图片来源留着待读，开回来接着读
                out["skipped_sources"].append(source)
                continue
            if images.is_source(source):  # 一张图一次模型调用：一小批一小批读，读完一批就落库；一次作业只读几批，别的来源新到的东西不用等它
                batch = min(batch, max(1, int(pol("summarize.image_batch", 8))))
                left = max(1, int(pol("summarize.image_max_batches", 3)))
            full = batch
            while budget > 0 and left > 0:
                stuck = self._stuck(source)
                batch = min(full, stuck["size"]) if stuck else full
                dev_sql, dev_args = self._device_filter(source)
                obs_table, body_table = self._obs_tables(source)
                src_db = self._source_db(source)
                obs = await jobs_bg.current().thread(
                    src_db.all, f"SELECT o.*, b.text FROM {obs_table} o JOIN {body_table} b ON b.obs_id=o.id"
                    " WHERE o.source=? AND o.summarized_at IS NULL" + dev_sql +
                    " ORDER BY o.observed_at DESC, o.created_at DESC LIMIT ?", (source, *dev_args, batch),
                    kind="ingest_group", name="ingest.batch")
                if not source.startswith("import.") and not self.on():
                    waiting.pop(source, None)
                    break
                devices = {item.get("device_id") for item in obs}
                allowed = {device for device in devices if self.source_allowed_now(source, device)}
                if devices != allowed:
                    waiting.pop(source, None)
                obs = [item for item in obs if item.get("device_id") in allowed]
                gkey = f"ingest:{source}"
                # 外层已经持有准入票（例如 sched:heartbeat-ingest-summarize 调进来）：不再申请嵌套票 ingest:<源>，
                # 否则外层票占着名额、内层又在等同一张闸门的余量，会自锁死；这批的模型调用仍记在外层任务名下。
                if not obs:
                    break
                budget -= 1
                left -= 1
                for o in obs:
                    o["entities"] = json.loads(o["entities"] or "[]")
                if nested is not None and not nested.request("ingest", gkey, source, rank=nested.rank_of("ingest")):
                    log.debug("ingest %s 排队等任务闸门", source)
                    break
                try:
                    with model_gate.task_scope(gkey if nested is not None else outer):  # 这批摘要的模型调用记在它名下
                        specs = await fn(self.app, obs)
                except Exception as e:  # 这批不标，下次再试
                    waiting.pop(source, None)
                    if isinstance(e, Deferred):  # summarizer 主动延后（去抖、用户在用、额度）：不算失败
                        log.debug("ingest summarizer deferred %s: %s", source, e)
                    elif transient(e):
                        # 暂时的（没配模型来源 / 连不上 / 额度 / 限流…）：每个来源每拍都会撞一次，不是这批的错；一行警告，不打堆栈、不记 ERROR
                        # （本机核没配模型时之前每拍每个来源一屏 traceback，一天几千条，淹掉真错）
                        log.warning("ingest summarizer %s 暂时没摘成（%s: %s），下次再试", source, type(e).__name__, str(e)[:120])
                    else:
                        log.exception("ingest summarizer failed for %s", source)
                        await write_off_loop(self._failed, source, obs, batch, e)
                    break
                finally:
                    if nested is not None:
                        nested.release(gkey)
                written, processed = await write_off_loop(self._write_items, origin, obs, specs or [], looks_secret, source=source)
                if processed != len(obs):
                    waiting.pop(source, None)
                out["items"] += written
                out["observations"] += processed
                if stuck:
                    await write_off_loop(self._unstuck, source)
                if len(obs) < batch:
                    break
        if out["items"]:
            await self.app.memory.areindex()
        out["pending"] = await jobs_bg.current().thread(self.pending, kind="ingest_group", name="ingest.pending")
        for source in out["skipped_sources"]:
            waiting.pop(source, None)
        await self.reconcile_waiting(waiting)
        return out

    # ---------- 摘要卡住：缩小批次找出坏条、隔离（kv ingest.stuck:<源> = {size, tries, ids}）----------
    def _stuck(self, source: str) -> dict | None:
        try:
            d = json.loads(self.db.kv_get(STUCK_KV + source) or "null")
        except ValueError:
            return None
        return d if isinstance(d, dict) and isinstance(d.get("size"), int) else None

    def _failed(self, source: str, obs: list[dict], batch: int, e: BaseException) -> None:
        """这批必然失败（模型交不出合格结果、某条触发异常，不是连不上 / 额度这类暂时的）：下次只取一半，一直缩到一条；
        同一条单独试 STUCK_TRIES 次还失败就隔离（标成摘要过、不出记忆、带 skip 标记），这个来源接着往下摘。来源状态标「整理卡住」。"""
        ids = [o["id"] for o in obs]
        cur = self._stuck(source) or {}
        if len(ids) > 1:
            st = {"size": max(1, min(batch, len(ids)) // 2), "tries": 0, "ids": []}
        else:
            tries = int(cur.get("tries") or 0) + 1 if cur.get("ids") == ids else 1
            st = {"size": 1, "tries": tries, "ids": ids}
            if tries >= STUCK_TRIES:
                self._quarantine(obs, f"{type(e).__name__}: {e}")
                self.db.kv_set(STUCK_KV + source, json.dumps({"size": 1, "tries": 0, "ids": []}))
                self.set_state(source, "error", f"{SKIP_NOTE}：有 {self.skipped(source)} 条整理不了，已跳过")
                return
        self.db.kv_set(STUCK_KV + source, json.dumps(st))
        self.set_state(source, "error", f"{STUCK_NOTE}：正在缩小范围找出整理不了的那条")

    def _unstuck(self, source: str) -> None:
        """卡住之后又摘成一批：恢复整批大小；隔离过的条数留在状态里（sources.list 的 skipped_items）。"""
        self.db.kv_set(STUCK_KV + source, "null")
        src = self.get_source(source)
        if src and src["state"] == "error" and (src["error"] or "").startswith(STUCK_NOTE):
            n = self.skipped(source)
            if n:
                self.set_state(source, "error", f"{SKIP_NOTE}：有 {n} 条整理不了，已跳过")
            else:
                self.set_state(source, "idle")

    def _quarantine(self, obs: list[dict], why: str) -> None:
        t = now()
        src = obs[0]["source"] if obs else ""
        obs_t, _ = self._obs_tables(src)
        with self._source_db(src).write() as c:
            for o in obs:
                ents = [x for x in (o["entities"] if isinstance(o["entities"], list) else json.loads(o["entities"] or "[]")) if isinstance(x, dict)]
                _obs_update(c, obs_t, "summarized_at=?, ttl_until=?, entities=?",
                            (t, ttl_after(o["source"], t), dumps(ents + [{"type": "skip", "value": SKIP_FLAG, "why": why[:200]}]), o["id"]), "id=?")
        self.db.kv_set(SKIPPED_KV + src, str(self.skipped(src) + len(obs)))
        log.warning("ingest: 隔离了整理不了的观察 %s（%s）", [o["id"] for o in obs], why[:200])

    def reopen(self, ids: list[str], c=None) -> None:
        """这几条观察放回「待整理」：摘要时间、保留期清掉，实体清空（图没读成要重读时用）。c：调用方已经在写事务里的连接。"""
        rows = [(i,) for i in ids]
        if c is not None:
            have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            table = AGENT_OBS_TABLE if AGENT_OBS_TABLE in have else "observations"
            _obs_update(c, table, "summarized_at=NULL, ttl_until=NULL, entities='[]'", rows, "id=?", many=True)
            return
        with self.db.write() as cx:
            cx.executemany("UPDATE observations SET summarized_at=NULL, ttl_until=NULL, entities='[]' WHERE id=?", rows)
        adb = self._agent_db()
        if adb is not None:
            try:
                with adb.write() as ac:
                    ac.executemany("UPDATE agent_observations SET summarized_at=NULL, ttl_until=NULL, entities='[]' WHERE id=?", rows)
            except sqlite3.OperationalError as e:
                if not missing_table(e):
                    raise
            except AttributeError:
                pass

    @staticmethod
    def _reset_imports_pam(cx) -> None:
        tables = {r[0] for r in cx.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "ingest_sources" in tables:
            cx.execute("DELETE FROM ingest_sources WHERE source LIKE 'import.%'")
            cx.execute("UPDATE ingest_sources SET items_count=0, error=NULL")
        if "agent_ingest_files" in tables:
            cx.execute("UPDATE agent_ingest_files SET observations=0")

    @staticmethod
    def _blank_agent_file_state_sql() -> str:
        """agent_ingest_files.state 里属于读到的内容的部分清空；偏移 / 游标 / 统计键保留。"""
        return ("CASE WHEN json_valid(state) THEN json_set(state, '$.title', '', '$.files', json('[]'), "
                "'$.turns', 0, '$.tools', json('{}'), '$.pending', json('[]'), '$.privacy_files', json('[]'), "
                "'$.cwd', '', '$.branch', '') ELSE '{}' END")

    @classmethod
    def _reset_imports_agent(cls, cx) -> None:
        tables = {r[0] for r in cx.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "agent_ingest_sources" in tables:
            cx.execute("UPDATE agent_ingest_sources SET items_count=0, error=NULL")
        if "agent_ingest_files" in tables:
            cols = {str(r[1]) for r in cx.execute("PRAGMA table_info(agent_ingest_files)").fetchall()}
            if "state" in cols:
                cx.execute(f"UPDATE agent_ingest_files SET observations=0, state={cls._blank_agent_file_state_sql()}")
            else:
                cx.execute("UPDATE agent_ingest_files SET observations=0")

    def reset_imports_agent(self, c=None) -> None:
        """agent_sessions.db 一侧的 reset_imports。c：调用方已经开着的 agent 写事务连接（和 pam 那笔分开提交）。"""
        adb = self._agent_db()
        if adb is None:
            return
        try:
            if c is not None:
                self._reset_imports_agent(c)
            else:
                with adb.write() as ac:
                    self._reset_imports_agent(ac)
            _bump_data_revision(self.db)
        except sqlite3.OperationalError as e:
            if not missing_table(e):
                raise
        except AttributeError:
            pass

    def reset_imports(self, c=None) -> None:
        """整库重置但留着来源时：导入来的来源（import.*）删掉，其余来源的条数和报错清零，AI 工具文件扫描记的「已出观察数」清零。
        c：已经在 pam.db 写事务里的连接——此时只做 pam 那一半，agent 写出调用方在 pam 事务提交之后走 reset_imports_agent()，
        绝不在 pam 事务提交前把 agent 库先改掉。"""
        if c is not None:
            self._reset_imports_pam(c)
            _bump_data_revision(self.db)
            return
        with self.db.write() as cx:
            self._reset_imports_pam(cx)
            _bump_data_revision(self.db)
        self.reset_imports_agent()

    def skipped(self, source: str) -> int:
        """这个来源有几条因为整理不了被隔离（整源删除时清零）。"""
        try:
            return int(self.db.kv_get(SKIPPED_KV + source) or 0)
        except ValueError:
            return 0

    def _write_items(self, origin: str, obs: list[dict], specs: list[dict], looks_secret, *, source: str) -> tuple[int, int]:
        """每批一个来源。取得写锁后复核设备授权和待摘要状态；非 agent 在 pam.db 同事务写条目并标记观察；
        agent.*：先写确定性 ID 的 memory_items 到 pam.db 并提交，再在 agent_sessions.db 标记已摘要（崩溃重试靠稳定 ID 幂等）。"""
        agent = is_agent_source(source)
        t, n = now(), 0
        until = ttl_after(source, t)
        prepared = []
        for sp in specs:
            text = str((sp or {}).get("text") or "").strip()
            if text and not looks_secret(text):
                prepared.append((sp, text))
        devices = {o.get("device_id") for o in obs}
        allowed = {device for device in devices if self.source_allowed_now(source, device)}
        ids = [o["id"] for o in obs if o.get("device_id") in allowed]

        def alive_ids(cx, table: str) -> set[str]:
            return {r[0] for k in range(0, len(ids), 500) for r in cx.execute(
                f"SELECT id, summarized_at FROM {table} WHERE id IN ({','.join('?' * len(ids[k:k + 500]))})", ids[k:k + 500])
                if r[1] is None}

        def alive_now(adb) -> set[str]:
            """不开启写事务、提交状态下复核这些观察仍未被遗忘 / 已摘要。"""
            out: set[str] = set()
            for k in range(0, len(ids), 500):
                part = ids[k:k + 500]
                for r in adb.all(f"SELECT id, summarized_at FROM agent_observations WHERE id IN ({','.join('?' * len(part))})", tuple(part)):
                    if r["summarized_at"] is None:
                        out.add(r["id"])
            return out

        if agent:
            adb = self._source_db(source)
            with adb.write() as ac:
                alive = alive_ids(ac, "agent_observations")
            by_id = {o["id"]: o for o in obs if o["id"] in alive}
            written: list[tuple[str, list[str]]] = []
            # 写 memory_items 前再复核一次观察仍存活：与 forget 并发时，已经删掉的观察不能把内容重新写回记忆。
            # 这次复核在 pam 写事务之外做（保持单库锁序，不在持 pam 写锁时去抢 agent 库）；提交后再复核一次兜住两次检查间的窗口。
            fresh = alive_now(adb)
            by_id = {i: o for i, o in by_id.items() if i in fresh}
            with self.db.write() as c:
                for sp, text in prepared:
                    refs = [x for x in (sp.get("refs") or by_id) if x in by_id]
                    if not refs:
                        continue
                    rrefs = sorted(set(refs))
                    kinds = {by_id[x]["kind"] for x in refs}
                    at = sp.get("observed_at") or max(by_id[x]["observed_at"] for x in refs)
                    kind = sp.get("kind") or (kinds.pop() if len(kinds) == 1 else None)
                    # 确定性 ID 只由稳定输入（来源、稳定观察 ID 集合、类别）决定，不掺模型生成的 text 或输出次序 si：
                    # 崩溃后重跑摘要 / 模型换序导致 refs 次序变化都落在同一 item_id 上，不会重复建记忆条目。
                    item_id = "mem_" + hashlib.sha256(
                        (f"{source}\0{kind or ''}\0{os.pathsep.join(rrefs)}").encode("utf-8")).hexdigest()[:12]
                    if c.execute("SELECT 1 AS x FROM memory_items WHERE item_id=?", (item_id,)).fetchone():
                        continue  # 上次崩溃前已写入同一确定性条目：不重复计
                    self.app.memory.item_put({"item_id": item_id, "text": text, "source": origin, "created_at": t,
                                              "source_ref": ",".join(f"obs:{x}" for x in rrefs[:MAX_REFS]), "observed_at": float(at), "kind": kind}, c=c)
                    written.append((item_id, rrefs))
                    n += 1
            # 提交后一旦 forget 已删掉其中某些出处（跨库窗口），立刻撤回刚写的条目，避免恢复已遗忘内容。
            after_alive = alive_now(adb)
            stale_items = [item_id for item_id, rrefs in written if any(x not in after_alive for x in rrefs)]
            if stale_items:
                with self.db.write() as c:
                    c.executemany("DELETE FROM memory_items WHERE item_id=?", [(i,) for i in stale_items])
                n -= len(stale_items)
                stale = set(stale_items)
                written = [(i, r) for i, r in written if i not in stale]
            if by_id:
                keep = set(after_alive)
                with adb.write() as ac:
                    ac.executemany("UPDATE agent_observations SET summarized_at=?, ttl_until=? WHERE id=? AND summarized_at IS NULL",
                                   ((t, until, i) for i in by_id if i in keep))
            return n, len([i for i in by_id if i in after_alive])
        with self.db.write() as c:
            alive = alive_ids(c, "observations")
            by_id = {o["id"]: o for o in obs if o["id"] in alive}
            for sp, text in prepared:
                refs = [x for x in (sp.get("refs") or by_id) if x in by_id]
                if not refs:  # 撤权、删除或已处理的出处不能改挂到别的观察上
                    continue
                kinds = {by_id[x]["kind"] for x in refs}
                at = sp.get("observed_at") or max(by_id[x]["observed_at"] for x in refs)
                kind = sp.get("kind") or (kinds.pop() if len(kinds) == 1 else None)
                self.app.memory.item_put({"item_id": new_id("mem"), "text": text, "source": origin, "created_at": t,
                                                 "source_ref": ",".join(f"obs:{x}" for x in refs[:MAX_REFS]), "observed_at": float(at), "kind": kind}, c=c)
                n += 1
            c.executemany("UPDATE observations SET summarized_at=?, ttl_until=? WHERE id=?", ((t, until, i) for i in by_id))
        return n, len(by_id)

    # ---------- TTL ----------
    def purge_expired(self, at: float | None = None, stop: Callable[[], bool] | None = None) -> dict:
        """删到期的观察：只删摘要过的（过期时间在摘要时才记）。被记忆条目或结论当出处的不删行，正文换成一行出处说明、原图删掉，
        出处不悬空；一批导入的观察都过期了，原件（导出文件）一起删，批次说明留着（撤销仍可用）。
        摘要时记下的 ttl_until 到了算到期；保留规则后来改短了（ttl.by_prefix / by_source，如 agent.* 30 天），按摘要时间 + 新天数也算到期。
        每批 ttl.batch 行一个短写事务、批间停 ttl.pause_ms：一天回填的十几万行会在同一天到期，一个大事务会把 WAL 撑到同样大、写锁占几十秒。"""
        t = at if at is not None else now()
        conds, args = ["ttl_until<?"], [t]
        rules = _ttl_rules()
        exact = [p for p, _ in rules if not p.endswith(".")]
        for pat, days in rules:
            if days <= 0:
                continue
            if not pat.endswith("."):
                conds.append("(source=? AND summarized_at<?)")
                args += [pat, t - days * 86400]
            else:  # 前缀规则不管另有单源规则的那几个源（单源优先，见 ttl_days）
                skip = f" AND source NOT IN ({','.join('?' * len(exact))})" if exact else ""
                conds.append(f"(substr(source,1,?)=? AND summarized_at<?{skip})")
                args += [len(pat), pat, t - days * 86400, *exact]
        where = f"ttl_until IS NOT NULL AND summarized_at IS NOT NULL AND ({' OR '.join(conds)})"
        batch, pause = max(1, int(pol("ttl.batch", 2000))), float(pol("ttl.pause_ms", 50)) / 1000
        cited: set[str] | None = None
        dropped = kept = 0
        # 原件清理记账（ING-03）：要清的原件和导入批次跟删行写在同一个事务里（TTL_PENDING_KV），每批提交后马上删这批的原件再销账。
        # 中途停机或删文件出错，账还在库里，下一次 purge_expired 开头接着清，不会留下库里没人引用、再也找不回的孤儿文件
        files = self._release_raw_refs()
        targets = [(self.db, "observations", "observation_bodies", False)]
        adb = self._agent_db()
        if adb is not None:
            targets.append((adb, AGENT_OBS_TABLE, AGENT_BODIES_TABLE, True))
        for dbx, obs_t, body_t, is_agent in targets:
            while not (stop and stop()):
                try:
                    due = dbx.all(f"SELECT id, source, kind, observed_at, raw_ref FROM {obs_t} WHERE {where} LIMIT ?", (*args, batch))
                except sqlite3.OperationalError as e:
                    if not missing_table(e):
                        raise
                    break
                if not due:
                    break
                if cited is None:
                    cited = self._cited_observations()
                drop = [r for r in due if r["id"] not in cited]
                keep = [r for r in due if r["id"] in cited]
                refs = {ref for row in due if (ref := self._owned_raw_ref(row))}
                imports = {r["source"] for r in due if r["source"].startswith("import.")}
                pending_payload: str | None = None
                if refs or imports:
                    pending = self._ttl_pending()
                    # 账记在 pam.db：pam.db 自己的待在同一个事务里和删行一起提交；agent 库跨库先在 pam.db 记账，
                    # _release_raw_refs 只消费真正不再被引用的 refs，删行还没提交时活引用不会被销账。
                    payload = {"refs": sorted(set(pending["refs"]) | refs),
                               "imports": sorted(set(pending["imports"]) | imports)}
                    pending_payload = dumps(payload)
                if is_agent and pending_payload is not None:
                    with self.db.write() as c:
                        self.db.kv_set_tx(c, TTL_PENDING_KV, pending_payload)
                with dbx.write() as c:  # 出处那行 ttl_until 置空，下一批不会再选到它
                    if not is_agent and pending_payload is not None:
                        self.db.kv_set_tx(c, TTL_PENDING_KV, pending_payload)
                    if obs_t == "agent_observations":
                        c.executemany("DELETE FROM agent_observations WHERE id=?", [(r["id"],) for r in drop])
                        c.executemany("DELETE FROM agent_observation_bodies WHERE obs_id=?", [(r["id"],) for r in drop])
                        c.executemany("UPDATE agent_observations SET entities='[]', event=NULL, raw_ref=NULL, ttl_until=NULL WHERE id=?", [(r["id"],) for r in keep])
                        c.executemany("UPDATE agent_observation_bodies SET text=? WHERE obs_id=?", [(expired_stub(r["source"], r["observed_at"]), r["id"]) for r in keep])
                    else:
                        c.executemany("DELETE FROM observations WHERE id=?", [(r["id"],) for r in drop])
                        c.executemany("DELETE FROM observation_bodies WHERE obs_id=?", [(r["id"],) for r in drop])
                        c.executemany("UPDATE observations SET entities='[]', event=NULL, raw_ref=NULL, ttl_until=NULL WHERE id=?", [(r["id"],) for r in keep])
                        c.executemany("UPDATE observation_bodies SET text=? WHERE obs_id=?", [(expired_stub(r["source"], r["observed_at"]), r["id"]) for r in keep])
                if drop or keep:
                    _bump_data_revision(self.db)
                dropped, kept = dropped + len(drop), kept + len(keep)
                files += self._release_raw_refs()
                if len(due) < batch:
                    break
                time.sleep(pause)
        if not (stop and stop()):  # 整批导入都过期才删导出原件：要等这一轮全部删完；被叫停的这一轮账留着，下次跑完再删
            files += self._release_import_originals()
        if not dropped and not kept and not files:
            return {"observations": 0, "kept_as_ref": 0, "raw_files": 0}
        return {"observations": dropped, "kept_as_ref": kept, "raw_files": files}

    def _ttl_pending(self) -> dict:
        try:
            pending = json.loads(self.db.kv_get(TTL_PENDING_KV) or "{}")
        except ValueError:
            pending = {}
        return {"refs": list(pending.get("refs") or []), "imports": list(pending.get("imports") or [])}

    def _release_raw_refs(self) -> int:
        """清账上记着的原件：还有观察引用的留着，没人引用的放掉识别引用、删文件，然后销掉这几笔账；重跑无害。返回删了几个文件。"""
        pending = self._ttl_pending()
        refs = set(pending["refs"])
        if not refs:
            return 0
        prefixes = sorted({ref.split("/", 1)[0] + "/" for ref in refs})  # raw:<源>/ ：只查这几个源的引用，不每批扫整张表
        alive = {(r["raw_ref"] or "").split("#", 1)[0] for prefix in prefixes
                 for r in self.db.all("SELECT DISTINCT raw_ref FROM observations WHERE substr(raw_ref,1,?)=?", (len(prefix), prefix))}
        adb = self._agent_db()
        if adb is not None:
            try:
                alive |= {(r["raw_ref"] or "").split("#", 1)[0] for prefix in prefixes
                          for r in adb.all("SELECT DISTINCT raw_ref FROM agent_observations WHERE substr(raw_ref,1,?)=?", (len(prefix), prefix))}
            except sqlite3.OperationalError as e:
                if not missing_table(e):
                    raise
            except AttributeError:
                pass
        dead = sorted(refs - alive)
        recognition.drop_refs(self.db, recognition.DEVICE, dead)  # 识别结果随观察过期：设备引用放掉，没人引用的结果删（墓碑留着）
        files = 0
        for ref in dead:
            p = self._raw_path(ref)
            if p and p.is_file():
                p.unlink()
                files += 1
        with self.db.write() as c:  # 读账和销账之间别的批次可能又记了新账：只销这次处理过的
            left = self._ttl_pending()
            # 仍被观察引用的 refs 不能销账：跨库删行可能还没提交，等它真删掉 / 不再被引用时再消费，避免留孤儿文件
            self.db.kv_set_tx(c, TTL_PENDING_KV, dumps({"refs": sorted(set(left["refs"]) - set(dead)), "imports": left["imports"]}))
        return files

    def _release_import_originals(self) -> int:
        pending = self._ttl_pending()
        if not pending["imports"]:
            return 0
        sources = set(pending["imports"])
        purged: set[str] = set()
        files = self._purge_import_originals(sources, purged=purged)
        with self.db.write() as c:
            left = self._ttl_pending()
            self.db.kv_set_tx(c, TTL_PENDING_KV, dumps({"refs": left["refs"], "imports": sorted(set(left["imports"]) - purged)}))
        return files

    def _cited_observations(self) -> set[str]:
        """记忆条目和没被遗忘的结论里当出处的观察 id（source_ref 里的 obs:<id>）。"""
        from ..mem.memory_files import HIDDEN_STATUS

        rows = self.db.all("SELECT source_ref FROM memory_items WHERE source_ref LIKE '%obs:%'")
        rows += [r for r in self.db.all("SELECT source_ref, status FROM memory_claims WHERE source_ref LIKE '%obs:%'") if r["status"] not in HIDDEN_STATUS]
        return {x.strip()[4:] for r in rows for x in (r["source_ref"] or "").split(",") if x.strip().startswith("obs:")}

    def _purge_import_originals(self, sources: set[str], *, purged: set[str] | None = None) -> int:
        """这批导入里已经没有还没过期的观察：删原始仓里的导出原件，留批次说明（imports.META）。"""
        from .imports import META

        files = 0
        for s in sources:
            if self.db.one("SELECT 1 FROM observations WHERE source=? AND (summarized_at IS NULL OR ttl_until IS NOT NULL) LIMIT 1", (s,)):
                continue
            d = self.raw_root() / s
            for p in (d.iterdir() if d.is_dir() else []):
                if p.is_file() and p.name != META:
                    p.unlink()
                    files += 1
            if purged is not None:
                purged.add(s)
        return files

    # ---------- 入库卫生（hygiene.py）----------
    def merge_visits(self) -> dict:
        return hygiene.merge_visits(self.db, self.app.tasks.tz)

    # ---------- 整源删除 ----------
    async def forget_source(self, source: str) -> dict:
        """删该源全部观察、该 origin 的 memory_items、只由它撑着的 claims（逐条 memory.forget 连带撤回，不算用户纠正）、原始仓目录；计数清空，开关保留。
        别的来源也印证过的 claim 不删：去掉这一份证据和原话、把握降一档（review.source_removed_penalty）。
        整源删除先原子关闭来源受理并推进时间水位 deleted_at / 代次 epoch：发生时间早于水位、或携带旧 epoch 的再报上来一律拒绝；
        清理完成后再放开受理，之后的新数据照常采集；不关开关。游标水位不清：端上看到水位还在就不会清本机游标从头重读。
        人物页、画像、从这个 AI 工具拉进来的目标跟着改。"""
        from ..mem.memory_files import HIDDEN_STATUS, forget_claim
        from ..base.rpc_base import RpcError

        src = self._need(source)
        origin = src["origin"]
        src_table = self._source_table(source)
        # 第一步（在任何数据清理之前、单笔来源库事务内）：关闭来源受理窗口 + 推进删除水位与 epoch。
        # 并发摄取要么在拿到写锁后看到新 epoch（旧批次直接拒绝），要么先提交后由下面的清理按来源删掉。
        prev_deleted_at = src.get("deleted_at")
        cutoff = now()
        if prev_deleted_at is not None and cutoff <= float(prev_deleted_at):
            cutoff = float(prev_deleted_at) + 1e-6  # 同一时刻连续删除也保证水位/epoch 严格前进
        self._set_forgetting(source, True)
        try:
            with self._source_db(source).write() as c:
                _source_update(c, src_table,
                               "items_count=0, last_synced_at=NULL, error=NULL, state='idle', deleted_at=?, updated_at=? WHERE source=?",
                               (cutoff, cutoff, source))
            rows = [r for r in self.db.all("SELECT * FROM memory_claims WHERE origin=?", (origin,)) if r["status"] not in HIDDEN_STATUS]
            backed = self._other_evidence([r["claim_id"] for r in rows], origin)
            live = [r for r in rows if r["claim_id"] not in backed]
            texts = [r["text"] for r in live if r["text"]]
            for r in live:
                try:
                    forget_claim(self.app, r["claim_id"], correction=False)
                except RpcError as e:
                    if e.code != "not_found":
                        raise
            kept = self._downweight(origin, [r for r in rows if r["claim_id"] in backed], backed)
            from ..mem import forget_run

            scope = forget_run.make_scope(self.app, source=source, origin=origin)
            reports = forget_run.run(self.app, scope)  # 观察（含指纹围栏、原始文件、按人计数重数）、条目、结论各归各的属主钩子清
            n = forget_run.layers(reports).get("observations", 0)
            items = scope.result.get("items", 0)
            self.db.kv_del(STUCK_KV + source)
            self.db.kv_del(SKIPPED_KV + source)
            d = self.raw_root() / source
            raw = d.is_dir()
            if raw:
                oscompat.rmtree(d)
            derived = self._forget_derived(source, texts, bool(rows)) if (n or items or rows) else {}
            _bump_data_revision(self.db)
            if items or kept:
                await self.app.memory.areindex()
            self._emit(source, 0, "forgotten")
            return {"source": source, "observations": n, "items": items, "claims": len(live), "kept_claims": kept, "raw_deleted": raw, **derived}
        finally:
            self._set_forgetting(source, False)

    def _other_evidence(self, ids: list[str], origin: str) -> dict[str, dict]:
        """claim_id → 最新一份不是这个来源的印证（memory_evidence）。没有别的来源的不在里面。"""
        out: dict[str, dict] = {}
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            for r in self.db.all(f"SELECT claim_id, source_ref, origin, observed_at FROM memory_evidence WHERE stance='support' AND origin!=?"
                                 f" AND claim_id IN ({','.join('?' * len(part))}) ORDER BY observed_at", (origin, *part)):
                out[r["claim_id"]] = r
        return out

    def _downweight(self, origin: str, rows: list[dict], backed: dict[str, dict]) -> int:
        """删一个来源时别的来源还撑着的结论：出处换成剩下最新的那份、原话清掉、把握降一档；另有从这个来源来的印证的别家结论也去掉那份、降一档。"""
        rv = self.app.memory_review
        pen = float(design.policy("memory").get("review.source_removed_penalty", 0.2))
        zh = self.app.memory.lang() == "zh"
        why = "删掉了其中一个来源，别的来源也这么说，留着、把握降低" if zh else "one source was deleted; others still say this, so it stays with less certainty"
        cross = [r for r in self.db.all("SELECT c.* FROM memory_claims c JOIN memory_evidence e ON e.claim_id=c.claim_id"
                                        " WHERE e.origin=? AND e.stance='support' AND c.origin!=? GROUP BY c.claim_id", (origin, origin))
                 if r["status"] not in ("forgotten", "retracted", "superseded")]
        with self.db.write() as cx:
            for c in rows + cross:
                e = backed.get(c["claim_id"])
                to = c.get("confidence")
                if not rv.settled({**c, "origin": e["origin"] if e else c.get("origin")}):
                    to = round(max(0.05, (to or 0.0) - pen), 4)
                if e:
                    self.app.memory.claim_set(c["claim_id"], cx, origin=e["origin"], source_ref=e["source_ref"], source=e["source_ref"],
                                              observed_at=e["observed_at"], quote="", confidence=to)
                else:
                    self.app.memory.claim_set(c["claim_id"], cx, confidence=to)
                self.app.memory.evidence_drop(c["claim_id"], origin, c=cx)
                rv.change(cx, c, "demoted", why, to=to)
        return len(rows) + len(cross)

    def _forget_derived(self, source: str, texts: list[str], had_claims: bool) -> dict:
        """由这个来源推出的别处内容：人物页里和删掉的结论字面重合的行、「我了解的你」画像（整段作废、下次按新的重写）、从这个 AI 工具拉进来的目标。"""
        out = {"people_lines": self.app.forget.scrub_people(texts) if texts else 0}
        portrait = getattr(self.app, "portrait", None)
        if had_claims and portrait is not None:
            portrait.clear()
        if source.startswith("agent."):
            from ..mem import history_loop
            from ..agent_ingest import agent_of
            from ..agent_ingest.sources import NAMES

            agent = agent_of(source)  # 会话登记里的标题等已在 forget 钩子里抹掉（读到哪的偏移留着，不从头重读）
            out.update(history_loop.forget_tool(self.app, NAMES.get(agent, agent)))
        return out

    # ---------- 作业（tasks kind ingest）----------
    async def run(self, job: str = "", trigger: str = "") -> dict:
        if job == "media_text":  # 媒体识别的闲时执行（recognition.py：图片、录音、视频一个队列，有人在等的先做）
            return await recognition.run(self.app)
        if job == "ttl":  # 每天顺带把没升级的客户端报上来的零散访问并一遍
            purged = await write_off_loop(self.purge_expired)  # 分批删、批间停，放线程里不卡事件循环
            return {**purged, "visits_merged": self.merge_visits()["deleted"]}
        slot = run_center.SLOT.get()
        self.summary_run_id = slot.run_id if slot else None
        summarizer = getattr(self.app, "ingest_summarizer", None)
        asked = bool(summarizer and summarizer.kicked and not summarizer.gate_sources)
        out = await self.observations_to_items()
        self.last_run_items = out.get("items") or 0
        if out.get("items"):  # 摘出了新条目：接着整理进记忆（等整点那次的话，新读到的东西最多晚一小时才进画像）
            from .imports import consolidate_soon

            # 这一轮是他导入触发的（Summarizer.kicked）才算他在等；其余按闲时的活排
            consolidate_soon(self.app, asked=asked)
        return out


def forget(app: "App", scope, cx=None) -> dict[str, int]:
    """遗忘钩子（forget_run，读到的观察和各数据源的属主）：
    观察（pam.db 的 observations / observation_bodies 与 agent_sessions.db 的 agent_observations / agent_observation_bodies）：
    写到这件事的 / 点名的（按设备、按主题的 plan）/ 来自要删的数据源的整行删（整源删除之后，删除前发生的再报上来由时间水位 deleted_at 挡）；
    只被它们引用的原始文件（raw/）一起删；按人的计数是从观察数出来的，删了就清掉，闲时重数。
    agent_ingest_files：会话登记里的标题、改过的文件、回合数也是读到的内容：命中的（或整个 agent 来源要删）抹掉，读到哪的偏移留着，不从头重读。"""
    d = scope.conn(app, cx)
    out: dict[str, int] = {}
    if scope.device:
        recognition.release_device(d, scope.device)
    ing = getattr(app, "ingest", None)
    # 两个库里的观察表 / 正文表；Conn 按表名自动路由到对应库
    obs_sets = [("observations", "observation_bodies"),
                (AGENT_OBS_TABLE, AGENT_BODIES_TABLE)]
    want_all = set(scope.keys.get("observations", ())) | set(scope.keys.get("agent_observations", ()))
    raw_refs_by_owned: dict[str, list[dict]] = {}
    for obs_table, body_table in obs_sets:
        if not d.has(obs_table):
            continue
        sel = "id, content_hash, raw_ref, kind, source"  # kind / source：_owned_raw_ref 判断原图是不是 Core 自己存的
        bodies = d.has(body_table)  # 备份包副本可能是升级前（版本 1）的库：没有冷表
        rows: dict[Any, dict] = {}
        for part in scope.chunks(sorted(want_all)):
            for r in d.all(f"SELECT {sel} FROM {obs_table} WHERE id IN ({','.join('?' * len(part))})", part):
                rows[r["id"]] = r
        if scope.source:
            lit = scope.source.replace("'", "''")
            for r in d.scan_where(sel, obs_table, f"source='{lit}'"):
                rows[r["id"]] = r
        if scope.matching:  # 大表：比对在子进程里做（forget_scan），这里只按命中的行号取回；正文在冷表、实体和原始引用在热表，各比各的
            hit = {r["id"] for r in scope.hit_rows(d, obs_table, ("entities", "event", "raw_ref"), extra=("id",))}
            if bodies:
                hit |= {r["obs_id"] for r in scope.hit_rows(d, body_table, ("text",), extra=("obs_id",))}
            for part in scope.chunks(sorted(hit - set(rows))):
                for r in d.all(f"SELECT {sel} FROM {obs_table} WHERE id IN ({','.join('?' * len(part))})", part):
                    rows[r["id"]] = r
        if not rows:
            continue
        ids = list(rows)
        refs = {(r.get("raw_ref") or "").split("#", 1)[0] for r in rows.values() if (r.get("raw_ref") or "").startswith("raw:")}
        for part in scope.chunks(ids):
            with d.write() as c:
                _obs_delete_ids(c, obs_table, body_table, list(part), bodies=bodies)
            if scope.pause:
                time.sleep(scope.pause)
        out["observations"] = out.get("observations", 0) + len(ids)
        for r in rows.values():
            if (r.get("raw_ref") or "").startswith("raw:"):
                raw_refs_by_owned.setdefault(r["id"], []).append(r)
        recognition.release(d, recognition.DEVICE, sorted(refs))  # 结果随引用清掉；被忘的内容再识别出来由 _save 的写入检查写空
        if cx is None:
            alive = {(r["raw_ref"] or "").split("#", 1)[0] for r in d.all(f"SELECT DISTINCT raw_ref FROM {obs_table} WHERE raw_ref LIKE 'raw:%'")}
            owned = set()
            for row in rows.values():
                if ing is not None and (ref := ing._owned_raw_ref(row)):
                    owned.add(ref)
                elif ing is not None:
                    pass
            # 还要看另一个库里的引用：只有两边都没人引用时才删原图
            other = AGENT_OBS_TABLE if obs_table == "observations" else "observations"
            if d.has(other):
                alive |= {(r["raw_ref"] or "").split("#", 1)[0] for r in d.all(f"SELECT DISTINCT raw_ref FROM {other} WHERE raw_ref LIKE 'raw:%'")}
            gone = 0
            for ref in sorted(owned - alive):
                p = ing._raw_path(ref) if ing is not None else None
                if p and p.is_file():
                    p.unlink()
                    gone += 1
            if gone:
                scope.result["raw_files"] = scope.result.get("raw_files", 0) + gone
    if cx is None and out.get("observations"):
        from ..mem import people_graph

        people_graph.recount(app)  # 按人的计数是从观察数出来的：清掉，闲时从剩下的重数
    if d.has("agent_ingest_files") and "state" in d.cols("agent_ingest_files"):
        blank = ("CASE WHEN json_valid(state) THEN json_set(state, '$.title', '', '$.files', json('[]'), '$.turns', 0, "
                 "'$.tools', json('{}'), '$.pending', json('[]'), '$.privacy_files', json('[]'), '$.cwd', '', '$.branch', '') ELSE '{}' END",)
        if scope.source and scope.source.startswith("agent."):
            from ..agent_ingest import agent_of

            with d.write() as c:
                c.execute(f"UPDATE agent_ingest_files SET state={blank[0]} WHERE agent=?", (agent_of(scope.source),))
        elif scope.matching:
            rows = scope.hit_rows(d, "agent_ingest_files", ("state",))
            for part in scope.chunks([r["_rid"] for r in rows]):
                with d.write() as c:
                    c.execute(f"UPDATE agent_ingest_files SET state={blank[0]} WHERE rowid IN ({','.join('?' * len(part))})", part)
            if rows:
                out["agent_sessions"] = len(rows)
    if scope.source and scope.source.startswith("agent."):
        # 整源删除后 agent_ingest_sources 由 forget_source 标 deleted_at，这里只确认 source 行不删
        pass
    if out.get("observations") or out.get("agent_sessions"):
        _bump_data_revision(getattr(app, "db", None))
    return out
