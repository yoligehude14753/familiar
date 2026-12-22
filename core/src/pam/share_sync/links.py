# 只读链接（Group §1.2 D-07 / §3.4 访客路由；T-130）。
#
# 语义（与 `works/artifacts.py` 的 `.share/.unshare/.shares` 和 `/v1/shared/<tok>` 对齐，不另起一套）：
#   tok 是能力凭据——拿到就能看，不用登录；库里只存 sha256(tok)，明文只在创建那一刻返回一次。
#   默认 7 天（D-07）；可续期（rotate 顺带换地址）、可即时撤销（revoke）、有命中计数（hit）。
#   过期与撤销都靠时间戳判定，不删行：撤销后立刻解析失败（1 秒内 404 是实现层的事，判定在这里）。
#
# 表归谁：`share_links` 登记在 `store/tables.py`，建表与 DDL 在属主模块 `team/store.py` 的 `_GROUP_DDL` 里,
# 本文件**不建表、不改表**（建表位置与「绕开迁移的改库」由 tests/test_table_owners.py 守）。Core 启动时由
# `team.store.ensure_schema(db)` 建好；这里只在每次调用前确认表在，缺了就报一句能照做的错。
# 命中计数存在 `scope_json` 的 `_hits` 键里：那几列已经冻结在列的基线里，为了一个计数去改别人的表结构
# 不划算；读取时把 `_hits` 从 `scope` 里剥掉，对外只给 `hits`。
#
# 用法：
#   link = create_link(db, "prj_7f3c1a", scope="project", created_by="mem_owner")
#   link["url"]        # "/v1/shared/<tok>"；入口层按 share_base 补上主机
#   resolve(db, tok)   # dict | None（过期 / 撤销 / 不存在都是 None）
#   revoke(db, tok)    # {"revoked": True, ...}；再用同一个 tok 访问 → resolve 返回 None
#   rotate(db, "prj_7f3c1a")  # 换地址：旧 tok 当场失效，新 tok 立即可用
#   hit(db, tok)       # -> 3（命中数，顺带更新 last_seen_at）
from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
from collections.abc import Mapping
from typing import Any, Callable
from uuid import uuid4

LINK_TTL_S = 7 * 86400
"""默认 7 天（D-07）。"""

TOKEN_BYTES = 24
"""`secrets.token_urlsafe(24)` → 32 个 URL 安全字符。"""

URL_PREFIX = "/v1/shared/"
"""与产物分享同一个前缀（`works/artifacts.py` 的 share_url）：访客路由不需要第二套入口。"""

SCOPES = ("project", "timeline", "iteration", "session", "file")
"""scope.kind 的已知取值：整项目 / 时间线 / 单条迭代 / 单段会话 / 单个交付物。"""

HITS_KEY = "_hits"
"""命中计数在 scope_json 里的键（不是范围语义，读取时剥掉）。"""

TABLE = "share_links"
DEFAULT_SCOPE = {"kind": "project"}

clock: Callable[[], float] = time.time


def token_sha(tok: str) -> str:
    """库里存的东西：sha256 十六进制。tok 本身不落盘、不写日志。"""
    return hashlib.sha256((tok or "").encode("utf-8")).hexdigest()


def _conn(db: Any) -> sqlite3.Connection:
    """接受裸 sqlite3.Connection，也接受 pam 的库封装（有 .conn 的那种）。"""
    conn = getattr(db, "conn", db)
    if not isinstance(conn, sqlite3.Connection):
        raise TypeError(f"需要一个 sqlite3 连接，收到 {type(db).__name__}")
    _ready(conn)
    return conn


def _ready(conn: sqlite3.Connection) -> None:
    """表在不在：缺表时说清楚该调谁（本文件不建表，属主是 team 模块）。"""
    try:
        conn.execute(f"SELECT 1 FROM {TABLE} LIMIT 1")
    except sqlite3.OperationalError as exc:
        raise RuntimeError(f"{TABLE} 表还没建：Familiar 启动时调 team.store.ensure_schema(db) 建它（建表不在本模块）") from exc


def ensure_schema(db: Any) -> None:
    """建表交给属主：给了 pam 的库封装就调 team 模块的 ensure_schema；裸连接请调用方自己建表。"""
    if hasattr(db, "ensure"):
        from ..team.store import ensure_schema as owner_ensure

        owner_ensure(db)
        return
    _ready(_conn(db))


def _run(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> sqlite3.Cursor:  # default-ok: SQL 绑定参数：缺省=不带参数（不是权限）
    cur = conn.execute(sql, params)
    try:
        conn.commit()
    except sqlite3.Error:  # isolation_level=None 是自动提交，commit 只是空转
        pass
    return cur


def _rows(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict[str, Any]]:  # default-ok: SQL 绑定参数：缺省=不带参数（不是权限）
    """按 cursor.description 自己拼 dict：不依赖调用方有没有把 row_factory 设成 sqlite3.Row。"""
    cur = conn.execute(sql, params)
    names = [d[0] for d in (cur.description or ())]
    return [dict(zip(names, row)) for row in cur.fetchall()]


def _row(conn: sqlite3.Connection, tok: str) -> dict[str, Any] | None:
    found = _rows(conn, f"SELECT * FROM {TABLE} WHERE token_sha = ?", (token_sha(tok),))
    return found[0] if found else None


def _scope(scope: Any) -> dict[str, Any]:
    """scope 统一成 dict：字符串按 kind 收，dict 原样（补一个 kind）。"""
    if scope is None:
        body: dict[str, Any] = dict(DEFAULT_SCOPE)
    elif isinstance(scope, str):
        body = {"kind": scope}
    elif isinstance(scope, Mapping):
        body = dict(scope)
    else:
        raise TypeError(f"scope 要么是字符串要么是对象，收到 {type(scope).__name__}")
    body.setdefault("kind", "project")
    if body["kind"] not in SCOPES:
        raise ValueError(f"scope.kind 必须是 {'/'.join(SCOPES)} 之一，收到 {body['kind']!r}")
    body.pop(HITS_KEY, None)
    return body


def _loads(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    try:
        body = json.loads(raw or "{}")
    except (TypeError, ValueError):
        body = {}
    return body if isinstance(body, dict) else {}


def _hits_of(row: Mapping[str, Any]) -> int:
    return int(_loads(row.get("scope_json")).get(HITS_KEY) or 0)


def _expiry(ttl_s: float | None, now: float) -> float | None:
    """ttl_s > 0 → 到期时刻；None → 不过期；<= 0 → 立刻到期（等价于当场失效，测试与「先发后撤」都用得上）。"""
    if ttl_s is None:
        return None
    ttl = float(ttl_s)
    return now + ttl if ttl > 0 else now


def _iso(ts: float | None) -> str | None:
    """回执里给人类看的时间：UTC ISO，秒级。库里的时间戳保持 REAL（与 team/store.py 一致）。"""
    if ts is None:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(float(ts)))


def _live(row: Mapping[str, Any] | None, now: float | None = None) -> bool:
    """还在有效期内且没被撤销：过期 / 撤销都不删行，解析时判。"""
    if not row:
        return False
    now = clock() if now is None else now
    if row.get("revoked_at") is not None:
        return False
    expires = row.get("expires_at")
    return expires is None or float(expires) > now


def create_link(db: Any, project_id: str, *, scope: Any = "project", ttl_s: float | None = LINK_TTL_S,
                created_by: str = "") -> dict[str, Any]:
    """生成一条只读链接。明文 tok 只在这次返回；库里只有 sha256。"""
    conn = _conn(db)
    now = clock()
    tok = secrets.token_urlsafe(TOKEN_BYTES)
    body = _scope(scope)
    link_id = f"lnk_{uuid4().hex[:12]}"
    expires = _expiry(ttl_s, now)
    _run(conn, f"INSERT INTO {TABLE} (link_id, project_id, token_sha, scope_json, created_by, created_at,"
               " expires_at, revoked_at, last_seen_at) VALUES (?,?,?,?,?,?,?,NULL,NULL)",
         (link_id, str(project_id), token_sha(tok), json.dumps(body, ensure_ascii=False), str(created_by or ""),
          now, expires))
    return {"tok": tok, "url": URL_PREFIX + tok, "expires_at": _iso(expires), "expires_ts": expires,
            "link_id": link_id, "project_id": str(project_id), "scope": body,
            "created_by": str(created_by or ""), "created_at": _iso(now),
            "ttl_s": None if ttl_s is None else float(ttl_s)}


def resolve(db: Any, tok: str) -> dict[str, Any] | None:
    """tok → 链接记录；不存在 / 过期 / 已撤销一律 None（调用方回 404，不区分原因）。"""
    if not tok:
        return None
    row = _row(_conn(db), tok)
    if not _live(row):
        return None
    return _public(row)


def _public(row: Mapping[str, Any]) -> dict[str, Any]:
    body = _loads(row.get("scope_json"))
    body.pop(HITS_KEY, None)
    return {"link_id": row.get("link_id"), "project_id": row.get("project_id"), "scope": body,
            "created_by": row.get("created_by"), "created_at": _iso(row.get("created_at")),
            "expires_at": _iso(row.get("expires_at")),
            "revoked_at": _iso(row.get("revoked_at")), "hits": _hits_of(row),
            "token_sha": row.get("token_sha")}


def revoke(db: Any, tok: str) -> dict[str, Any]:
    """即时撤销。重复撤销返回 revoked=False（但状态仍是不可用）。"""
    conn = _conn(db)
    row = _row(conn, tok)
    if row is None:
        return {"revoked": False, "reason": "not_found", "project_id": "", "link_id": ""}
    return revoke_link(db, row["project_id"], link_id=row["link_id"])


def exactly_one(*values: str) -> bool:
    """「恰好给了一个」判据：去空白后非空才算给了（多给、都空都不合格）。

    只作用于 link_id / tok 这类二选一参数。契约留在这里一处：RPC 层不复制这条判断（传
    `{link_id: "lnk_x", tok: ""}` 与 `{link_id: "lnk_x"}` 是同一件事——默认「撤销链接」时端上会
    把没选的那个字段序列化成空串）。
    """
    return sum(1 for v in values if v.strip()) == 1


def revoke_link(db: Any, project_id: str, *,
                link_id: str | None = None, tok: str | None = None) -> dict[str, Any]:  # default-ok: 二选一的两个键：None = 这一半没给（exactly_one 判「恰好一个」）
    """项目内按管理编号或原链接撤销，列表无需保存或返回明文链接。"""
    link_id, tok = (link_id or "").strip(), (tok or "").strip()  # 规范化在这里：调用方不必先 strip，也不必自己判互斥
    if not project_id.strip() or not exactly_one(link_id, tok):
        raise ValueError("需要项目和唯一的链接标识（link_id 与 tok 恰好给一个）")
    conn = _conn(db)
    col, key = ("link_id", link_id) if link_id else ("token_sha", token_sha(tok))
    found = _rows(conn, f"SELECT link_id, project_id FROM {TABLE} WHERE {col} = ?", (key,))
    if not found:
        return {"revoked": False, "reason": "not_found", "project_id": "", "link_id": ""}
    row = found[0]
    if row["project_id"] != project_id:
        return {"revoked": False, "reason": "wrong_project", "project_id": "", "link_id": ""}
    now = clock()
    result = _run(conn, f"UPDATE {TABLE} SET revoked_at = ? WHERE project_id = ? AND link_id = ? AND revoked_at IS NULL",
                  (now, project_id, row["link_id"]))
    if not result.rowcount:
        return {**row, "revoked": False, "reason": "already_revoked"}
    return {**row, "revoked": True, "reason": "", "revoked_at": _iso(now)}


def revoke_project(db: Any, project_id: str) -> int:
    """撤销某项目所有还用着的链接（换地址 / 成员被移除时用）。返回撤销条数。"""
    conn = _conn(db)
    cur = _run(conn, f"UPDATE {TABLE} SET revoked_at = ? WHERE project_id = ? AND revoked_at IS NULL",
               (clock(), str(project_id)))
    return int(cur.rowcount or 0)


def rotate(db: Any, project_id: str, *, scope: Any = None, ttl_s: float | None = None,  # default-ok: 缺省=沿用上一条链接的 scope，没有上一条才落 project（函数体里显式处理）
           created_by: str | None = None) -> dict[str, Any]:
    """换地址：同项目现有链接全部当场失效，再发一条新的（沿用最近一条的 scope/ttl/创建人）。

    旧的 tok 立刻不可解析（浏览器里那条链接变 404），新的 tok 当场可用。
    """
    conn = _conn(db)
    found = _rows(conn, f"SELECT * FROM {TABLE} WHERE project_id = ? ORDER BY created_at DESC LIMIT 1",
                  (str(project_id),))
    prev = found[0] if found else None
    if scope is None:
        scope = _loads(prev.get("scope_json")) if prev else "project"
    if ttl_s is None:
        if prev is not None and prev.get("expires_at") is not None and prev.get("created_at") is not None:
            ttl_s = float(prev["expires_at"]) - float(prev["created_at"])
        else:
            ttl_s = LINK_TTL_S
    if created_by is None:
        created_by = (prev or {}).get("created_by") or ""
    revoked = revoke_project(db, project_id)
    link = create_link(db, project_id, scope=scope, ttl_s=ttl_s, created_by=created_by)
    link["rotated"] = revoked
    return link


def hit(db: Any, tok: str) -> int:
    """记一次命中，返回累计命中数；无效 tok 返回 0（不建行、不抛）。"""
    if not tok:
        return 0
    conn = _conn(db)
    row = _row(conn, tok)
    if not _live(row):
        return 0
    body = _loads(row.get("scope_json"))
    count = int(body.get(HITS_KEY) or 0) + 1
    body[HITS_KEY] = count
    _run(conn, f"UPDATE {TABLE} SET scope_json = ?, last_seen_at = ? WHERE token_sha = ?",
         (json.dumps(body, ensure_ascii=False), clock(), token_sha(tok)))
    return count


def list_links(db: Any, project_id: str, *, live_only: bool = True) -> list[dict[str, Any]]:
    """某项目的链接（设置页「发出去的只读链接」）。默认只列还能用的。"""
    conn = _conn(db)
    out = []
    for rec in _rows(conn, f"SELECT * FROM {TABLE} WHERE project_id = ? ORDER BY created_at DESC",
                     (str(project_id),)):
        if live_only and not _live(rec):
            continue
        out.append(_public(rec))
    return out


__all__ = [
    "DEFAULT_SCOPE", "HITS_KEY", "LINK_TTL_S", "SCOPES", "TABLE", "TOKEN_BYTES", "URL_PREFIX", "create_link",
    "ensure_schema", "hit", "list_links", "resolve", "revoke", "revoke_link", "revoke_project", "rotate", "token_sha",
]
