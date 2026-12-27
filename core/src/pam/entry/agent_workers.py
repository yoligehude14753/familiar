# Agent Computer 子任务协议（有限能力、仅 JSON、无外部 shell 命令）：
#   owner Core 在进程内原子 enqueue 一个子任务；已认证的 Agent Computer 节点按能力 / 指定节点领取，
#   heartbeat / progress / complete / fail / unknown / cancel 都带单调 attempt + fence 与租约，状态全部持久化在本模块的表里。
#
# 安全边界（先只读核对源码后的结论）：
#   1) Route.audience 只是方法表元数据。Rpc._bind 只执行 route.auth_policy（trust.require），
#      trust.CAPS 里没有 node 能力，网关也从不按 audience 拦截；因此本模块不靠 audience 鉴权。
#   2) 节点主体唯一来源是 trust.subject_of(conn)（conn.who["node_id"]）；conn=None / who 缺 node_id / 只有
#      conn.node_ids 的连接都不算已认证节点。每个 node 路由入口显式调用 _require_node(conn)，
#      拒绝内部登录、core peer 和内置内部节点，绝不接受报文里自称的 node_id。
#   3) 指定 target_node_id 的任务只允许该节点领取；节点离线时保持 queued，不会被换给别的设备。
from __future__ import annotations

import json
import math
import time
from typing import Any

from ..base.rpc_base import Field, Route, RpcError, Schema
from ..identity import trust
from ..identity.auth import INTERNAL_NODES, PLATFORMS

__all__ = ["AgentWorkers", "ensure_schema", "routes"]

OWNER = "U25-entry-shell"
TASKS_TABLE = "agent_worker_tasks"
NODES_TABLE = "agent_worker_nodes"
MAX_ID_LEN = 256
MAX_TYPE_LEN = 128
MAX_CAPABILITY_LEN = 128
MAX_CAPABILITIES = 64
MAX_CONCURRENCY = 64
MAX_PAYLOAD_BYTES = 64 * 1024
MAX_OUTPUT_BYTES = 8 * 1024
MAX_ERROR_BYTES = 2 * 1024
DEFAULT_LEASE_S = 60.0
STATUSES = ("queued", "running", "completed", "failed", "unknown", "cancelled", "expired")
TERMINAL_STATUSES = frozenset({"completed", "failed", "unknown", "cancelled", "expired"})
RESUME_POLICIES = ("retry_safe", "unknown")
_RESUME_ALIASES = {"retry": "retry_safe", "requeue": "retry_safe", "no_retry": "unknown", "fail_unknown": "unknown"}

SCHEMA = [
    f"""CREATE TABLE IF NOT EXISTS {TASKS_TABLE} (
  task_id TEXT PRIMARY KEY,
  parent_session_id TEXT NOT NULL,
  task_type TEXT NOT NULL,
  payload TEXT NOT NULL,
  required_capability TEXT NOT NULL,
  target_node_id TEXT,
  resume_policy TEXT NOT NULL,
  expires_at REAL,
  lease_s REAL NOT NULL,
  max_attempts INTEGER,
  status TEXT NOT NULL,
  attempt INTEGER NOT NULL DEFAULT 0,
  fence INTEGER NOT NULL DEFAULT 0,
  worker_node_id TEXT,
  lease_expires_at REAL,
  progress_json TEXT NOT NULL DEFAULT 'null',
  result_json TEXT,
  error TEXT,
  cancel_reason TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  claimed_at REAL,
  finished_at REAL
);""",
    f"""CREATE INDEX IF NOT EXISTS ix_agent_worker_tasks_claim
  ON {TASKS_TABLE}(status, target_node_id, created_at);""",
    f"""CREATE INDEX IF NOT EXISTS ix_agent_worker_tasks_worker
  ON {TASKS_TABLE}(worker_node_id, status);""",
    f"""CREATE TABLE IF NOT EXISTS {NODES_TABLE} (
  node_id TEXT PRIMARY KEY,
  capabilities TEXT NOT NULL,
  max_concurrency INTEGER NOT NULL,
  updated_at REAL NOT NULL
);""",
]


def ensure_schema(db: Any) -> None:
    """建本模块的表和索引（幂等；只走 DB.ensure，不碰其它模块的表）。"""
    db.ensure(SCHEMA)


def _bad(param: str, message: str) -> RpcError:
    return RpcError("bad_request", message, param=param)


def _require_text(param: str, value: Any, *, limit: int = MAX_ID_LEN) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _bad(param, f"{param} 要是非空字符串")
    if len(value) > limit:
        raise _bad(param, f"{param} 太长（最多 {limit} 个字符）")
    return value


def _require_int(param: str, value: Any, *, minimum: int = 1) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise _bad(param, f"{param} 要是不小于 {minimum} 的整数")
    return value


def _finite_number(param: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise _bad(param, f"{param} 要是有限数字")
    return float(value)


def _lease_seconds(value: Any) -> float:
    lease = _finite_number("lease_s", value)
    if lease <= 0:
        raise _bad("lease_s", "lease_s 要大于 0")
    return lease


def _target_node(value: Any) -> str | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not value.strip():
        raise _bad("target_node_id", "target_node_id 要是非空字符串或 null")
    if len(value) > MAX_ID_LEN:
        raise _bad("target_node_id", f"target_node_id 太长（最多 {MAX_ID_LEN} 个字符）")
    return value


def _resume_policy(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _bad("resume_policy", f"resume_policy 取 {' / '.join(RESUME_POLICIES)}")
    policy = _RESUME_ALIASES.get(value.strip(), value.strip())
    if policy not in RESUME_POLICIES:
        raise _bad("resume_policy", f"resume_policy 取 {' / '.join(RESUME_POLICIES)}")
    return policy


def _json_text(value: Any, *, param: str) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        raise _bad(param, f"{param} 要是合法 JSON 值（不能含 NaN / 非 JSON 类型）") from None


def _validate_payload(payload: Any) -> str:
    if not isinstance(payload, dict):
        raise _bad("payload", "payload 要写成 JSON 对象")
    if any(not isinstance(k, str) for k in payload):
        raise _bad("payload", "payload 的键要是字符串")
    text = _json_text(payload, param="payload")
    if len(text.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise _bad("payload", f"payload 超过上限（最多 {MAX_PAYLOAD_BYTES} 字节）")
    return text


def _clip_text(value: Any, limit: int) -> str:
    text = str(value)
    if len(text.encode("utf-8")) <= limit:
        return text
    suffix = "…"
    if limit < len(suffix.encode("utf-8")):
        return suffix.encode("utf-8")[:limit].decode("utf-8", errors="ignore")
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        candidate = text[:mid] + suffix
        if len(candidate.encode("utf-8")) <= limit:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo] + suffix


def _bounded_output(param: str, value: Any, limit: int = MAX_OUTPUT_BYTES) -> tuple[Any, str, bool]:
    """把 progress / result 限制成有界 JSON：放得下原样保存，放不下返回带 truncated 标记的结构。"""
    text = _json_text(value, param=param)
    if len(text.encode("utf-8")) <= limit:
        return value, text, False
    if isinstance(value, str):
        suffix = "…"
        lo, hi = 0, len(value)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            candidate = value[:mid] + suffix
            if len(_json_text(candidate, param=param).encode("utf-8")) <= limit:
                lo = mid
            else:
                hi = mid - 1
        out = value[:lo] + suffix
        return out, _json_text(out, param=param), True
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        marker = {"truncated": True, "preview": text[:mid]}
        if len(_json_text(marker, param=param).encode("utf-8")) <= limit:
            lo = mid
        else:
            hi = mid - 1
    out = {"truncated": True, "preview": text[:lo]}
    return out, _json_text(out, param=param), True


def _row_to_task(row: Any) -> dict:
    return {
        "task_id": row["task_id"],
        "parent_session_id": row["parent_session_id"],
        "task_type": row["task_type"],
        "payload": json.loads(row["payload"]),
        "required_capability": row["required_capability"],
        "target_node_id": row["target_node_id"],
        "resume_policy": row["resume_policy"],
        "expires_at": row["expires_at"],
        "lease_s": row["lease_s"],
        "max_attempts": row["max_attempts"],
        "status": row["status"],
        "attempt": int(row["attempt"]),
        "fence": int(row["fence"]),
        "worker_node_id": row["worker_node_id"],
        "lease_expires_at": row["lease_expires_at"],
        "progress": json.loads(row["progress_json"]) if row["progress_json"] not in (None, "") else None,
        "result": json.loads(row["result_json"]) if row["result_json"] not in (None, "") else None,
        "error": row["error"],
        "cancel_reason": row["cancel_reason"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "claimed_at": row["claimed_at"],
        "finished_at": row["finished_at"],
    }


def _require_node(conn: Any) -> str:
    """只认已认证连接的主体节点；不读报文里的 node_id，也不回退 conn.node_ids。"""
    if conn is None:
        raise RpcError("forbidden", "这个接口只允许已认证的 Agent Computer 节点调用")
    who = trust.who_of(conn) or {}
    node_id = trust.subject_of(conn)
    if not node_id:
        raise RpcError("forbidden", "这条连接没有已认证的节点主体")
    if not isinstance(who, dict):
        raise RpcError("forbidden", "这条连接的身份信息不完整")
    platform = who.get("platform")
    if who.get("internal") or platform == "core" or node_id in INTERNAL_NODES:
        raise RpcError("forbidden", "内部连接或 Familiar 对端不能当 Agent Computer 执行节点")
    if platform is not None and platform not in PLATFORMS:
        raise RpcError("forbidden", "只有已登录的设备节点能领取 Agent Computer 任务")
    return node_id


def _service(app: Any) -> "AgentWorkers":
    workers = getattr(app, "agent_workers", None)
    if isinstance(workers, AgentWorkers):
        return workers
    return AgentWorkers(app)


class AgentWorkers:
    """持久化队列 + 节点认领/回调协议。实例不保存任务写状态，所有状态变化都落 SQLite。"""

    def __init__(self, app: Any, *, lease_s: float = DEFAULT_LEASE_S, clock: Any = None) -> None:
        self.app = app
        self.db = app.db
        self.lease_s = _lease_seconds(lease_s)
        self.clock = clock or time.time
        ensure_schema(self.db)

    def _now(self) -> float:
        value = _finite_number("clock", self.clock())
        return value

    # ---------------------------------------------------------------- owner Core 入队
    def enqueue(
        self,
        task_id: str,
        parent_session_id: str,
        task_type: str,
        payload: dict,
        required_capability: str,
        target_node_id: str | None = None,  # default-ok: None=不定向节点，按能力匹配任意已注册节点
        *,
        expires_at: float | None = None,
        ttl_s: float | None = None,
        resume_policy: str = "retry_safe",
        lease_s: float | None = None,
        max_attempts: int | None = None,
    ) -> dict:
        """owner Core 原子入队。task_id 是幂等键：同一 task/content 重放返回原记录，不覆盖、不重复。"""
        task_id = _require_text("task_id", task_id)
        parent_session_id = _require_text("parent_session_id", parent_session_id)
        task_type = _require_text("task_type", task_type, limit=MAX_TYPE_LEN)
        payload_text = _validate_payload(payload)
        required_capability = _require_text("required_capability", required_capability, limit=MAX_CAPABILITY_LEN)
        target = _target_node(target_node_id)
        policy = _resume_policy(resume_policy)
        task_lease_s = _lease_seconds(self.lease_s if lease_s is None else lease_s)
        max_att = None if max_attempts is None else _require_int("max_attempts", max_attempts)
        if expires_at is not None and ttl_s is not None:
            raise _bad("expires_at", "expires_at 和 ttl_s 只能给一个")
        now = self._now()
        if ttl_s is not None:
            ttl = _finite_number("ttl_s", ttl_s)
            if ttl <= 0:
                raise _bad("ttl_s", "ttl_s 要大于 0")
            expires = now + ttl
        elif expires_at is not None:
            expires = _finite_number("expires_at", expires_at)
        else:
            expires = None
        with self.db.write() as c:
            existing = c.execute(f"SELECT * FROM {TASKS_TABLE} WHERE task_id=?", (task_id,)).fetchone()
            if existing is not None:
                same = (
                    existing["parent_session_id"] == parent_session_id
                    and existing["task_type"] == task_type
                    and existing["payload"] == payload_text
                    and existing["required_capability"] == required_capability
                    and existing["target_node_id"] == target
                    and existing["resume_policy"] == policy
                    and float(existing["lease_s"]) == task_lease_s
                    and existing["max_attempts"] == max_att
                )
                if not same:
                    raise RpcError("conflict", f"任务 {task_id} 已存在，且入队内容不同")
                return _row_to_task(existing)
            c.execute(
                f"INSERT INTO {TASKS_TABLE}(task_id,parent_session_id,task_type,payload,required_capability,"
                "target_node_id,resume_policy,expires_at,lease_s,max_attempts,status,attempt,fence,progress_json,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,'queued',0,0,'null',?,?)",
                (task_id, parent_session_id, task_type, payload_text, required_capability, target, policy, expires,
                 task_lease_s, max_att, now, now),
            )
            row = c.execute(f"SELECT * FROM {TASKS_TABLE} WHERE task_id=?", (task_id,)).fetchone()
            return _row_to_task(row)

    def get(self, task_id: str) -> dict | None:
        row = self.db.one(f"SELECT * FROM {TASKS_TABLE} WHERE task_id=?", (task_id,))
        return _row_to_task(row) if row is not None else None

    def list_tasks(self, *, status: str | None = None, parent_session_id: str | None = None) -> list[dict]:
        clauses, args = [], []
        if status is not None:
            clauses.append("status=?")
            args.append(status)
        if parent_session_id is not None:
            clauses.append("parent_session_id=?")
            args.append(parent_session_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.db.all(f"SELECT * FROM {TASKS_TABLE}{where} ORDER BY created_at, rowid", tuple(args))
        return [_row_to_task(row) for row in rows]

    def select_unique_candidate(
        self,
        required_capability: str | tuple[str, ...] | list[str],
        authorized_node_ids: Any,
        online_node_ids: Any,
    ) -> str | None:
        """返回唯一同时获项目授权、当前在线且已登记该 worker capability 的节点。"""
        required = (
            (_require_text("required_capability", required_capability, limit=MAX_CAPABILITY_LEN),)
            if isinstance(required_capability, str)
            else tuple(
                _require_text("required_capability", capability, limit=MAX_CAPABILITY_LEN)
                for capability in required_capability
            )
            if isinstance(required_capability, (list, tuple))
            else ()
        )
        if not required:
            return None
        if not isinstance(authorized_node_ids, (list, tuple, set, frozenset)):
            return None
        if not isinstance(online_node_ids, (list, tuple, set, frozenset)):
            return None
        authorized = {str(node_id) for node_id in authorized_node_ids if isinstance(node_id, str) and node_id}
        online = {str(node_id) for node_id in online_node_ids if isinstance(node_id, str) and node_id}
        eligible: list[str] = []
        for row in self.db.all(f"SELECT node_id, capabilities FROM {NODES_TABLE}"):
            node_id = str(row["node_id"])
            if node_id not in authorized or node_id not in online:
                continue
            try:
                capabilities = json.loads(row["capabilities"] or "[]")
            except (TypeError, ValueError):
                continue
            if isinstance(capabilities, list) and all(capability in capabilities for capability in required):
                eligible.append(node_id)
        return eligible[0] if len(eligible) == 1 else None

    def supports_node(self, node_id: str, required_capability: str | tuple[str, ...] | list[str]) -> bool:
        """只认由认证 worker RPC 登记的能力；普通 node command 不能替代 durable worker registration。"""
        row = self.db.one(f"SELECT capabilities FROM {NODES_TABLE} WHERE node_id=?", (_require_text("node_id", node_id),))
        if row is None:
            return False
        try:
            capabilities = json.loads(row["capabilities"] or "[]")
        except (TypeError, ValueError):
            return False
        required = (required_capability,) if isinstance(required_capability, str) else required_capability
        return isinstance(capabilities, list) and isinstance(required, (list, tuple)) and all(
            isinstance(capability, str) and capability in capabilities for capability in required
        )

    def registered_nodes(self) -> list[dict]:
        """已登记的 DSH Worker 能力事实（合法来源只有认证 worker RPC 的 register_node）。"""
        out: list[dict] = []
        for row in self.db.all(f"SELECT node_id, capabilities, max_concurrency, updated_at FROM {NODES_TABLE} ORDER BY node_id"):
            try:
                caps = json.loads(row["capabilities"] or "[]")
            except (TypeError, ValueError):
                caps = []
            if not isinstance(caps, list):
                caps = []
            out.append({
                "node_id": str(row["node_id"]),
                "capabilities": sorted({str(c) for c in caps if isinstance(c, str) and c}),
                "max_concurrency": max(1, int(row["max_concurrency"] or 1)),
                "updated_at": float(row["updated_at"] or 0.0),
            })
        return out

    def worker_snapshot(self) -> list[dict]:
        """registered_nodes + 当前 running 任务数 / 可用并发（只读观察快照，不作为物理容量来源）。"""
        active_rows = self.db.all(
            f"SELECT worker_node_id, COUNT(*) AS n FROM {TASKS_TABLE} "
            "WHERE status='running' AND worker_node_id IS NOT NULL GROUP BY worker_node_id"
        )
        active = {str(r["worker_node_id"]): int(r["n"] or 0) for r in active_rows}
        out: list[dict] = []
        for node in self.registered_nodes():
            now_active = active.get(node["node_id"], 0)
            limit = max(1, int(node["max_concurrency"]))
            out.append({
                **node,
                "active": now_active,
                "available": max(0, limit - now_active),
            })
        return out

    def cancel_for_project(self, project_id: str, reason: str = "project_deleted") -> int:
        """项目删除 / 失效时，在一个写事务里取消 payload.project_id 匹配的 queued/running 任务。"""
        if not isinstance(project_id, str) or not project_id:
            raise _bad("project_id", "project_id 要是非空字符串")
        if not isinstance(reason, str):
            raise _bad("reason", "reason 要是字符串")
        reason_text = _clip_text(reason, MAX_ERROR_BYTES)
        now = self._now()
        with self.db.write() as c:
            rows = c.execute(
                f"SELECT * FROM {TASKS_TABLE} WHERE status IN ('queued','running') ORDER BY created_at, rowid"
            ).fetchall()
            cancelled = 0
            for row in rows:
                try:
                    payload = json.loads(row["payload"] or "{}")
                except (TypeError, ValueError):
                    continue
                if not isinstance(payload, dict) or payload.get("project_id") != project_id:
                    continue
                cur = c.execute(
                    f"UPDATE {TASKS_TABLE} SET status='cancelled', fence=fence+1, lease_expires_at=NULL, "
                    "cancel_reason=?, updated_at=?, finished_at=? WHERE task_id=? AND status=? AND attempt=? AND fence=?",
                    (reason_text, now, now, row["task_id"], row["status"], row["attempt"], row["fence"]),
                )
                cancelled += cur.rowcount
            return cancelled

    # ---------------------------------------------------------------- 节点能力登记
    def register_node(self, node_id: str, capabilities: Any, max_concurrency: int = 1) -> dict:
        node_id = _require_text("node_id", node_id)
        if not isinstance(capabilities, (list, tuple, set)):
            raise _bad("capabilities", "capabilities 要是字符串数组")
        clean: list[str] = []
        for cap in capabilities:
            clean.append(_require_text("capabilities", cap, limit=MAX_CAPABILITY_LEN))
        clean = sorted(set(clean))
        if len(clean) > MAX_CAPABILITIES:
            raise _bad("capabilities", f"capabilities 最多 {MAX_CAPABILITIES} 项")
        limit = _require_int("max_concurrency", max_concurrency)
        if limit > MAX_CONCURRENCY:
            raise _bad("max_concurrency", f"max_concurrency 最多 {MAX_CONCURRENCY}")
        now = self._now()
        with self.db.write() as c:
            c.execute(
                f"INSERT INTO {NODES_TABLE}(node_id,capabilities,max_concurrency,updated_at) VALUES(?,?,?,?) "
                "ON CONFLICT(node_id) DO UPDATE SET capabilities=excluded.capabilities, "
                "max_concurrency=excluded.max_concurrency, updated_at=excluded.updated_at",
                (node_id, _json_text(clean, param="capabilities"), limit, now),
            )
        return {"node_id": node_id, "capabilities": clean, "max_concurrency": limit, "updated_at": now}

    # ---------------------------------------------------------------- 节点领取
    def _fallback_profile(self, node_id: str) -> tuple[set[str], int]:
        """未走本模块登记的节点：沿用既有 node.register 的命令表，命令名即能力名；默认并发 1。"""
        nodes = getattr(self.app, "nodes", None)
        describe = getattr(nodes, "describe", None)
        if not callable(describe):
            return set(), 1
        desc = describe(node_id)
        caps: set[str] = set()
        if isinstance(desc, dict):
            for cmd in desc.get("commands") or ():
                if isinstance(cmd, dict) and isinstance(cmd.get("name"), str) and cmd["name"]:
                    caps.add(cmd["name"])
        return caps, 1

    def _profile_tx(self, c: Any, node_id: str, fallback: tuple[set[str], int]) -> tuple[set[str], int]:
        row = c.execute(f"SELECT capabilities, max_concurrency FROM {NODES_TABLE} WHERE node_id=?", (node_id,)).fetchone()
        if row is None:
            return fallback
        try:
            caps = set(json.loads(row["capabilities"] or "[]"))
        except (TypeError, ValueError):
            caps = set()
        return caps, max(1, int(row["max_concurrency"] or 1))

    def _sweep_tx(self, c: Any, now: float) -> None:
        """先把过期租约按 resume_policy 收口，再把过了任务期限的 queued 标 expired；都在同一个写事务里 CAS。"""
        running = c.execute(
            f"SELECT * FROM {TASKS_TABLE} WHERE status='running' AND (lease_expires_at IS NULL OR lease_expires_at<=?)",
            (now,),
        ).fetchall()
        for r in running:
            if r["expires_at"] is not None and float(r["expires_at"]) <= now:
                new_status, error, finished = "expired", "expired", now
            elif r["resume_policy"] == "retry_safe":
                if r["max_attempts"] is not None and int(r["attempt"]) >= int(r["max_attempts"]):
                    new_status, error, finished = "failed", "lease_expired", now
                else:
                    new_status, error, finished = "queued", None, None
            else:
                new_status, error, finished = "unknown", "lease_expired", now
            if new_status == "queued":
                c.execute(
                    f"UPDATE {TASKS_TABLE} SET status='queued', worker_node_id=NULL, lease_expires_at=NULL, "
                    "fence=fence+1, result_json=NULL, error=NULL, cancel_reason=NULL, finished_at=NULL, updated_at=? "
                    "WHERE task_id=? AND status='running' AND attempt=? AND fence=?",
                    (now, r["task_id"], r["attempt"], r["fence"]),
                )
            else:
                c.execute(
                    f"UPDATE {TASKS_TABLE} SET status=?, worker_node_id=?, lease_expires_at=NULL, fence=fence+1, "
                    "error=?, result_json=NULL, cancel_reason=NULL, finished_at=?, updated_at=? "
                    "WHERE task_id=? AND status='running' AND attempt=? AND fence=?",
                    (new_status, r["worker_node_id"], error, finished, now, r["task_id"], r["attempt"], r["fence"]),
                )
        queued = c.execute(
            f"SELECT * FROM {TASKS_TABLE} WHERE status='queued' AND expires_at IS NOT NULL AND expires_at<=?",
            (now,),
        ).fetchall()
        for r in queued:
            self._expire_queued_tx(c, r, now)

    def _expire_queued_tx(self, c: Any, row: Any, now: float) -> None:
        c.execute(
            f"UPDATE {TASKS_TABLE} SET status='expired', lease_expires_at=NULL, fence=fence+1, error='expired', "
            "finished_at=?, updated_at=? WHERE task_id=? AND status='queued' AND attempt=? AND fence=?",
            (now, now, row["task_id"], row["attempt"], row["fence"]),
        )

    def cancel_project_tasks_tx(
        self,
        c: Any,
        project_id: str,
        authorized_node_ids: Any,
        *,
        reason: str = "project_worker_authorization_revoked",
    ) -> int:
        """在项目授权 KV 的同一写事务里撤销不再获准的 queued/running worker task。"""
        if not isinstance(project_id, str) or not project_id:
            raise _bad("project_id", "project_id 要是非空字符串")
        if not isinstance(authorized_node_ids, (list, tuple, set, frozenset)):
            raise _bad("node_ids", "node_ids 要是字符串数组")
        authorized = {node_id for node_id in authorized_node_ids if isinstance(node_id, str) and node_id}
        now = self._now()
        reason_text = _clip_text(reason, MAX_ERROR_BYTES)
        rows = c.execute(
            f"SELECT * FROM {TASKS_TABLE} WHERE status IN ('queued','running') ORDER BY created_at, rowid"
        ).fetchall()
        cancelled = 0
        for row in rows:
            try:
                payload = json.loads(row["payload"] or "{}")
            except (TypeError, ValueError):
                continue
            if not isinstance(payload, dict) or payload.get("project_id") != project_id:
                continue
            if row["target_node_id"] in authorized:
                continue
            cur = c.execute(
                f"UPDATE {TASKS_TABLE} SET status='cancelled', fence=fence+1, lease_expires_at=NULL, "
                "cancel_reason=?, updated_at=?, finished_at=? WHERE task_id=? AND status=? AND attempt=? AND fence=?",
                (reason_text, now, now, row["task_id"], row["status"], row["attempt"], row["fence"]),
            )
            cancelled += cur.rowcount
        return cancelled

    def claim(self, node_id: str, task_id: str | None = None) -> dict | None:  # default-ok: None=认领队列中下一条匹配能力的任务
        """认证节点领取一条匹配 queued 工作：目标节点（若有）必须匹配、能力必须匹配、并发未满；
        写入用 status/attempt/fence 的 CAS，成功才返回带单调 attempt/fence/lease 的任务。"""
        node_id = _require_text("node_id", node_id)
        if task_id is not None:
            task_id = _require_text("task_id", task_id)
        now = self._now()
        fallback = self._fallback_profile(node_id)
        with self.db.write() as c:
            self._sweep_tx(c, now)
            caps, limit = self._profile_tx(c, node_id, fallback)
            active = c.execute(
                f"SELECT COUNT(*) AS n FROM {TASKS_TABLE} WHERE status='running' AND worker_node_id=? AND lease_expires_at>?",
                (node_id, now),
            ).fetchone()["n"]
            if int(active) >= limit:
                return None
            sql = f"SELECT * FROM {TASKS_TABLE} WHERE status='queued'"
            args: list[Any] = []
            if task_id is not None:
                sql += " AND task_id=?"
                args.append(task_id)
            sql += " ORDER BY created_at, rowid"
            for row in c.execute(sql, tuple(args)).fetchall():
                if row["expires_at"] is not None and float(row["expires_at"]) <= now:
                    self._expire_queued_tx(c, row, now)
                    continue
                if row["target_node_id"] is not None and row["target_node_id"] != node_id:
                    continue
                required = row["required_capability"]
                if required != "*" and required not in caps:
                    continue
                try:
                    payload = json.loads(row["payload"] or "{}")
                except (TypeError, ValueError):
                    continue
                project_id = payload.get("project_id") if isinstance(payload, dict) else None
                if isinstance(project_id, str) and project_id:
                    try:
                        from ..project.rpc import project_worker_node_ids

                        if f"agent.computer.dsh.project:{project_id}" not in caps:
                            continue
                        if node_id not in set(project_worker_node_ids(self.app, project_id)):
                            continue
                    except (ImportError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, RpcError):
                        continue
                attempt = int(row["attempt"]) + 1
                fence = int(row["fence"]) + 1
                lease_expires_at = now + float(row["lease_s"])
                cur = c.execute(
                    f"UPDATE {TASKS_TABLE} SET status='running', worker_node_id=?, attempt=?, fence=?, claimed_at=?, "
                    "lease_expires_at=?, progress_json='null', result_json=NULL, error=NULL, cancel_reason=NULL, "
                    "finished_at=NULL, updated_at=? WHERE task_id=? AND status='queued' AND attempt=? AND fence=?",
                    (node_id, attempt, fence, now, lease_expires_at, now, row["task_id"], row["attempt"], row["fence"]),
                )
                if cur.rowcount != 1:
                    continue
                updated = c.execute(f"SELECT * FROM {TASKS_TABLE} WHERE task_id=?", (row["task_id"],)).fetchone()
                return _row_to_task(updated)
        return None

    # ---------------------------------------------------------------- 节点回传
    def _running_row(self, c: Any, task_id: str, node_id: str, attempt: int, fence: int, now: float) -> Any:
        row = c.execute(f"SELECT * FROM {TASKS_TABLE} WHERE task_id=?", (task_id,)).fetchone()
        if row is None:
            raise RpcError("not_found", f"没有任务 {task_id}")
        if row["worker_node_id"] is not None and row["worker_node_id"] != node_id:
            raise RpcError("forbidden", "这件任务不属于这台设备")
        if row["status"] in TERMINAL_STATUSES:
            raise RpcError("conflict", "任务已是终态，不能再写回", reason="terminal")
        if row["status"] != "running":
            raise RpcError("conflict", "任务还没有被领取，不能写回", reason="not_running")
        if int(row["attempt"]) != attempt or int(row["fence"]) != fence:
            raise RpcError("conflict", "attempt / fence 已过期", reason="stale_attempt")
        lease = row["lease_expires_at"]
        if lease is None or float(lease) <= now:
            raise RpcError("conflict", "租约已过期，不能再写回", reason="lease_expired")
        return row

    def progress(self, node_id: str, task_id: str, attempt: int, fence: int, progress: Any = None) -> dict:
        task_id = _require_text("task_id", task_id)
        attempt = _require_int("attempt", attempt)
        fence = _require_int("fence", fence)
        _, progress_text, _ = _bounded_output("progress", progress)
        now = self._now()
        with self.db.write() as c:
            row = self._running_row(c, task_id, node_id, attempt, fence, now)
            lease_expires_at = now + float(row["lease_s"])
            cur = c.execute(
                f"UPDATE {TASKS_TABLE} SET progress_json=?, lease_expires_at=?, updated_at=? "
                "WHERE task_id=? AND status='running' AND worker_node_id=? AND attempt=? AND fence=?",
                (progress_text, lease_expires_at, now, task_id, node_id, attempt, fence),
            )
            if cur.rowcount != 1:
                raise RpcError("conflict", "任务状态刚变了，请重试")
            updated = c.execute(f"SELECT * FROM {TASKS_TABLE} WHERE task_id=?", (task_id,)).fetchone()
            return _row_to_task(updated)

    def heartbeat(self, node_id: str, task_id: str, attempt: int, fence: int) -> dict:
        """节点原子续租；只接受当前 owner/attempt/fence，owner 已撤销时通知原 worker 停止。"""
        task_id = _require_text("task_id", task_id)
        attempt = _require_int("attempt", attempt)
        fence = _require_int("fence", fence)
        node_id = _require_text("node_id", node_id)
        now = self._now()
        with self.db.write() as c:
            row = c.execute(f"SELECT * FROM {TASKS_TABLE} WHERE task_id=?", (task_id,)).fetchone()
            if row is None:
                raise RpcError("not_found", f"没有任务 {task_id}")

            # Owner cancel 先把 fence 加一并清掉租约。只把这个刚撤销的 fencing
            # generation 通知原 worker，防止另一个 worker 或旧 attempt 续租。
            if (
                row["status"] == "cancelled"
                and row["worker_node_id"] == node_id
                and int(row["attempt"]) == attempt
                and int(row["fence"]) == fence + 1
            ):
                return {
                    "cancel_requested": True,
                    "stale": False,
                    "status": "cancelled",
                    "lease_seconds": None,
                    "progress": json.loads(row["progress_json"]) if row["progress_json"] not in (None, "") else None,
                }

            self._sweep_tx(c, now)
            row = c.execute(f"SELECT * FROM {TASKS_TABLE} WHERE task_id=?", (task_id,)).fetchone()
            if row is None:
                raise RpcError("not_found", f"没有任务 {task_id}")
            if row["worker_node_id"] != node_id:
                return {"cancel_requested": False, "stale": True, "status": str(row["status"])}
            if int(row["attempt"]) != attempt or int(row["fence"]) != fence or row["status"] != "running":
                return {"cancel_requested": False, "stale": True, "status": str(row["status"])}
            if row["lease_expires_at"] is None or float(row["lease_expires_at"]) <= now:
                return {"cancel_requested": False, "stale": True, "status": "lease_expired"}
            if row["expires_at"] is not None and float(row["expires_at"]) <= now:
                return {"cancel_requested": False, "stale": True, "status": "expired"}

            lease_expires_at = now + float(row["lease_s"])
            cur = c.execute(
                f"UPDATE {TASKS_TABLE} SET lease_expires_at=?, updated_at=? "
                "WHERE task_id=? AND status='running' AND worker_node_id=? AND attempt=? AND fence=? "
                "AND lease_expires_at>? AND (expires_at IS NULL OR expires_at>?)",
                (lease_expires_at, now, task_id, node_id, attempt, fence, now, now),
            )
            if cur.rowcount != 1:
                fresh = c.execute(f"SELECT status FROM {TASKS_TABLE} WHERE task_id=?", (task_id,)).fetchone()
                return {
                    "cancel_requested": False,
                    "stale": True,
                    "status": str(fresh["status"]) if fresh is not None else "missing",
                }
            fresh = c.execute(f"SELECT * FROM {TASKS_TABLE} WHERE task_id=?", (task_id,)).fetchone()
            return {
                "cancel_requested": False,
                "stale": False,
                "status": "running",
                "lease_seconds": float(fresh["lease_s"]),
                "progress": json.loads(fresh["progress_json"]) if fresh["progress_json"] not in (None, "") else None,
            }

    def _settle(self, node_id: str, task_id: str, attempt: int, fence: int, status: str,
                *, result: Any = None, error: str = "") -> dict:
        task_id = _require_text("task_id", task_id)
        attempt = _require_int("attempt", attempt)
        fence = _require_int("fence", fence)
        if status == "completed":
            _, result_text, _ = _bounded_output("result", result)
            error_text = None
        else:
            if not isinstance(error, str):
                raise _bad("error", "error 要是字符串")
            result_text = None
            error_text = _clip_text(error, MAX_ERROR_BYTES)
        now = self._now()
        with self.db.write() as c:
            row = c.execute(f"SELECT * FROM {TASKS_TABLE} WHERE task_id=?", (task_id,)).fetchone()
            if row is None:
                raise RpcError("not_found", f"没有任务 {task_id}")
            if row["worker_node_id"] is not None and row["worker_node_id"] != node_id:
                raise RpcError("forbidden", "这件任务不属于这台设备")
            if row["status"] in TERMINAL_STATUSES:
                if (row["status"] == status and row["worker_node_id"] == node_id
                        and int(row["attempt"]) == attempt and int(row["fence"]) == fence):
                    return _row_to_task(row)
                raise RpcError("conflict", "任务已是终态，不能覆盖", reason="terminal")
            if row["status"] != "running":
                raise RpcError("conflict", "任务还没有被领取，不能写回", reason="not_running")
            if int(row["attempt"]) != attempt or int(row["fence"]) != fence:
                raise RpcError("conflict", "attempt / fence 已过期", reason="stale_attempt")
            lease = row["lease_expires_at"]
            if lease is None or float(lease) <= now:
                raise RpcError("conflict", "租约已过期，不能再写回", reason="lease_expired")
            if status == "completed":
                cur = c.execute(
                    f"UPDATE {TASKS_TABLE} SET status='completed', result_json=?, error=NULL, lease_expires_at=NULL, "
                    "finished_at=?, updated_at=? WHERE task_id=? AND status='running' AND worker_node_id=? "
                    "AND attempt=? AND fence=?",
                    (result_text, now, now, task_id, node_id, attempt, fence),
                )
            else:
                cur = c.execute(
                    f"UPDATE {TASKS_TABLE} SET status=?, result_json=NULL, error=?, lease_expires_at=NULL, "
                    "finished_at=?, updated_at=? WHERE task_id=? AND status='running' AND worker_node_id=? "
                    "AND attempt=? AND fence=?",
                    (status, error_text, now, now, task_id, node_id, attempt, fence),
                )
            if cur.rowcount != 1:
                raise RpcError("conflict", "任务状态刚变了，请重试")
            updated = c.execute(f"SELECT * FROM {TASKS_TABLE} WHERE task_id=?", (task_id,)).fetchone()
            return _row_to_task(updated)

    def complete(self, node_id: str, task_id: str, attempt: int, fence: int, result: Any = None) -> dict:
        return self._settle(node_id, task_id, attempt, fence, "completed", result=result)

    def fail(self, node_id: str, task_id: str, attempt: int, fence: int, error: str = "") -> dict:
        return self._settle(node_id, task_id, attempt, fence, "failed", error=error)

    def unknown(self, node_id: str, task_id: str, attempt: int, fence: int, error: str = "") -> dict:
        return self._settle(node_id, task_id, attempt, fence, "unknown", error=error)

    def cancel(self, task_id: str, *, reason: str = "", node_id: str | None = None,  # default-ok: None=owner Core 取消，非 None 时强制校验 node_id/attempt/fence
               attempt: int | None = None, fence: int | None = None) -> dict:  # default-ok: 同上，节点取消分支必经 _require_int 校验
        """owner Core 可取消 queued/running（终态原样返回）；节点只能取消自己当前有效 attempt。"""
        task_id = _require_text("task_id", task_id)
        if not isinstance(reason, str):
            raise _bad("reason", "reason 要是字符串")
        reason_text = _clip_text(reason, MAX_ERROR_BYTES)
        now = self._now()
        if node_id is not None:
            node_id = _require_text("node_id", node_id)
            attempt = _require_int("attempt", attempt)
            fence = _require_int("fence", fence)
        with self.db.write() as c:
            row = c.execute(f"SELECT * FROM {TASKS_TABLE} WHERE task_id=?", (task_id,)).fetchone()
            if row is None:
                raise RpcError("not_found", f"没有任务 {task_id}")
            if node_id is None:
                if row["status"] in TERMINAL_STATUSES:
                    return _row_to_task(row)
                cur = c.execute(
                    f"UPDATE {TASKS_TABLE} SET status='cancelled', fence=fence+1, lease_expires_at=NULL, "
                    "cancel_reason=?, updated_at=?, finished_at=? WHERE task_id=? AND status=? AND attempt=? AND fence=?",
                    (reason_text, now, now, task_id, row["status"], row["attempt"], row["fence"]),
                )
                if cur.rowcount != 1:
                    raise RpcError("conflict", "任务状态刚变了，请重试")
                updated = c.execute(f"SELECT * FROM {TASKS_TABLE} WHERE task_id=?", (task_id,)).fetchone()
                return _row_to_task(updated)
            if row["worker_node_id"] is not None and row["worker_node_id"] != node_id:
                raise RpcError("forbidden", "这件任务不属于这台设备")
            if row["status"] in TERMINAL_STATUSES:
                raise RpcError("conflict", "任务已是终态，不能再取消", reason="terminal")
            if row["status"] != "running":
                raise RpcError("conflict", "任务还没有被领取，不能由节点取消", reason="not_running")
            if int(row["attempt"]) != attempt or int(row["fence"]) != fence:
                raise RpcError("conflict", "attempt / fence 已过期", reason="stale_attempt")
            lease = row["lease_expires_at"]
            if lease is None or float(lease) <= now:
                raise RpcError("conflict", "租约已过期，不能再取消", reason="lease_expired")
            cur = c.execute(
                f"UPDATE {TASKS_TABLE} SET status='cancelled', fence=fence+1, lease_expires_at=NULL, cancel_reason=?, "
                "updated_at=?, finished_at=? WHERE task_id=? AND status='running' AND worker_node_id=? "
                "AND attempt=? AND fence=?",
                (reason_text, now, now, task_id, node_id, attempt, fence),
            )
            if cur.rowcount != 1:
                raise RpcError("conflict", "任务状态刚变了，请重试")
            updated = c.execute(f"SELECT * FROM {TASKS_TABLE} WHERE task_id=?", (task_id,)).fetchone()
            return _row_to_task(updated)


_ENQUEUE_SCHEMA = Schema(fields={
    "task_id": Field("str", required=True),
    "parent_session_id": Field("str", required=True),
    "task_type": Field("str", required=True),
    "payload": Field("dict", required=True),
    "required_capability": Field("str", required=True),
    "target_node_id": Field("str", nullable=True),
    "expires_at": Field("float", nullable=True),
    "ttl_s": Field("float", nullable=True),
    "resume_policy": Field("str"),
    "lease_s": Field("float", nullable=True),
    "max_attempts": Field("int", nullable=True),
})
_REGISTER_SCHEMA = Schema(fields={"capabilities": Field("list", required=True), "max_concurrency": Field("int")})
_CLAIM_SCHEMA = Schema(fields={"task_id": Field("str", nullable=True)})
_PROGRESS_SCHEMA = Schema(fields={
    "task_id": Field("str", required=True),
    "attempt": Field("int", required=True),
    "fence": Field("int", required=True),
    "progress": Field("json"),
})
_HEARTBEAT_SCHEMA = Schema(fields={
    "task_id": Field("str", required=True),
    "attempt": Field("int", required=True),
    "fence": Field("int", required=True),
})
_COMPLETE_SCHEMA = Schema(fields={
    "task_id": Field("str", required=True),
    "attempt": Field("int", required=True),
    "fence": Field("int", required=True),
    "result": Field("json"),
})
_ERROR_SCHEMA = Schema(fields={
    "task_id": Field("str", required=True),
    "attempt": Field("int", required=True),
    "fence": Field("int", required=True),
    "error": Field("str"),
})
_CANCEL_SCHEMA = Schema(fields={
    "task_id": Field("str", required=True),
    "attempt": Field("int"),
    "fence": Field("int"),
    "reason": Field("str"),
})


def routes(app: Any) -> list[Route]:
    """node 方法只认认证主体；audience="node" 只是契约标注（网关不执法），实际鉴权在 _require_node。"""
    async def enqueue(p: dict, conn: Any) -> dict:
        if conn is not None:
            raise RpcError("forbidden", "enqueue 只能由本机主进程在进程内调用")
        return {"task": _service(app).enqueue(
            p["task_id"], p["parent_session_id"], p["task_type"], p["payload"], p["required_capability"],
            p.get("target_node_id"), expires_at=p.get("expires_at"), ttl_s=p.get("ttl_s"),
            resume_policy=p.get("resume_policy", "retry_safe"), lease_s=p.get("lease_s"),
            max_attempts=p.get("max_attempts"),
        )}

    async def register(p: dict, conn: Any) -> dict:
        node_id = _require_node(conn)
        return {"node": _service(app).register_node(node_id, p["capabilities"], p.get("max_concurrency", 1))}

    async def claim(p: dict, conn: Any) -> dict:
        node_id = _require_node(conn)
        return {"task": _service(app).claim(node_id, task_id=p.get("task_id"))}

    async def progress(p: dict, conn: Any) -> dict:
        node_id = _require_node(conn)
        return {"task": _service(app).progress(node_id, p["task_id"], p["attempt"], p["fence"], p.get("progress"))}

    async def heartbeat(p: dict, conn: Any) -> dict:
        node_id = _require_node(conn)
        result = _service(app).heartbeat(node_id, p["task_id"], p["attempt"], p["fence"])
        return {
            "cancel_requested": result["cancel_requested"],
            "stale": result["stale"],
            "status": result["status"],
            "lease_seconds": result.get("lease_seconds"),
            "progress": result.get("progress"),
        }

    async def complete(p: dict, conn: Any) -> dict:
        node_id = _require_node(conn)
        return {"task": _service(app).complete(node_id, p["task_id"], p["attempt"], p["fence"], p.get("result"))}

    async def fail(p: dict, conn: Any) -> dict:
        node_id = _require_node(conn)
        return {"task": _service(app).fail(node_id, p["task_id"], p["attempt"], p["fence"], p.get("error") or "")}

    async def unknown(p: dict, conn: Any) -> dict:
        node_id = _require_node(conn)
        return {"task": _service(app).unknown(node_id, p["task_id"], p["attempt"], p["fence"], p.get("error") or "")}

    async def cancel(p: dict, conn: Any) -> dict:
        workers = _service(app)
        if conn is None:
            return {"task": workers.cancel(p["task_id"], reason=p.get("reason") or "")}
        node_id = _require_node(conn)
        if p.get("attempt") is None or p.get("fence") is None:
            raise RpcError("bad_request", "节点取消要带 attempt 和 fence")
        return {"task": workers.cancel(p["task_id"], reason=p.get("reason") or "", node_id=node_id,
                                       attempt=p["attempt"], fence=p["fence"])}

    return [
        Route("agent_worker.enqueue", enqueue, owner=OWNER, kind="write", audience="core",
              params_schema=_ENQUEUE_SCHEMA),
        Route("agent_worker.register", register, owner=OWNER, kind="write", audience="node",
              params_schema=_REGISTER_SCHEMA),
        Route("agent_worker.claim", claim, owner=OWNER, kind="write", audience="node",
              params_schema=_CLAIM_SCHEMA),
        Route("agent_worker.heartbeat", heartbeat, owner=OWNER, kind="write", audience="node",
              params_schema=_HEARTBEAT_SCHEMA),
        Route("agent_worker.progress", progress, owner=OWNER, kind="write", audience="node",
              params_schema=_PROGRESS_SCHEMA),
        Route("agent_worker.complete", complete, owner=OWNER, kind="write", audience="node",
              params_schema=_COMPLETE_SCHEMA),
        Route("agent_worker.fail", fail, owner=OWNER, kind="write", audience="node",
              params_schema=_ERROR_SCHEMA),
        Route("agent_worker.unknown", unknown, owner=OWNER, kind="write", audience="node",
              params_schema=_ERROR_SCHEMA),
        Route("agent_worker.cancel", cancel, owner=OWNER, kind="write", audience="node",
              params_schema=_CANCEL_SCHEMA),
    ]
