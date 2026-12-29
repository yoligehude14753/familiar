# 持续摄取：按发现表找会话文件，(path, size, mtime) 没变就跳过（stat 缓存），变了从已读 offset 往后读新行；按 mtime 倒序回填，不设时间窗口（全量、从新到旧，
# 每轮有 budget_s，没读完下轮接着读，见 AgentIngest.run 的历史回读节奏）。
# 一段结束（下一条用户消息 / 会话结束 hook / 闲置够久）才出 observation；sink 写成功后才推进 offset 和状态（失败下轮重读，content_hash 去重）。
# 同步代码，由 AgentIngest 放进线程跑；外部 SQLite 走 sqlite_child 子进程 + 超时。
# Core 不在那台机器上时（remote.py）：同一个 Scanner 带 prefix="node:<设备>:" 和 device_id，客户端传上来的新增整行 / 整份文档 / 查询结果
#   走 consume_lines / consume_doc / consume_rows，和本机读盘共用后半段（解析、分段、出 observation、推进水位）；水位表里的键是 prefix + 那台机器上的路径。
from __future__ import annotations

import contextlib
import copy
import json
import logging
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path, PureWindowsPath
from typing import Any, Callable, Iterable, NamedTuple

from ..guard import subproc
from ..ingest import Accept
from ..mem.privacy_scope import SESSION_ENTITY, mask_entity
from . import obs, parse
from .sources import BY_ID, SOURCES, WALK_SKIP, Source, owner, roots

log = logging.getLogger("pam.agent_ingest")
from ..store.agent_sessions import AGENT_SCHEMA as SCHEMA
IDLE_S = 30 * 60  # 文件这么久没变、段还开着 → 当会话结束收尾
ZST_SUFFIXES = (".zst", ".zstd")  # 压缩会话归档的后缀：Codex 用 .jsonl.zst，DSH 用 .jsonl.zstd，同一个解压流读法
QUICK_DAYS = 7  # 极速首拍的时间窗：只看最近 7 天动过的会话
QUICK_SESSIONS = 15  # 极速首拍最多读这么多会话（最新写过的那几个）；整库留给常规回填
CHUNK = 8 * 1024 * 1024  # 一次最多读这么多新字节，大文件分几轮读完
MB = 1024 * 1024
SQLITE_TIMEOUT_S = 20
SQLITE_LIMIT = 2000
SQLITE_BATCHES = 5
NO_BUDGET: float | None = None
"""`scan` / `process` / `_sqlite` 的 budget_s 默认值：值就是 None —— 本层不加墙钟上限，截止时间只由调用方给。
单独起个名字是为了让「这一趟没有时间上限」在签名上看得见，而不是一个看不出含义的裸 None。"""
Sink = Callable[..., Accept]
DATA_REVISION_KEY = "agent_ingest.data_revision"


def bump_data_revision(db: Any) -> None:
    """单调递增远端数据版本号（与摄取写在同一事务家族里；没有 kv 表的测试库安全忽略）。"""
    if db is None:
        return
    incr = getattr(db, "kv_incr", None)
    if not callable(incr):
        return
    try:
        incr(DATA_REVISION_KEY)
    except (sqlite3.OperationalError, sqlite3.DatabaseError, AttributeError, TypeError, ValueError,
            OSError, RuntimeError):
        log.debug("agent_ingest：data_revision 自增跳过", exc_info=True)


def _revision_db(db: Any, sink: Any, revision_db: Any = None) -> Any:
    """Scanner 的写库可能是 agent_sessions.db（无 kv 表）：优先用调用方显式传的 pam.db（锁序：pam -> agent），
    旧调用没有显式传参时再从 sink 的宿主对象取 pam.db；测试桩无则 None。"""
    host = getattr(sink, "__self__", None)
    candidates: list[Any] = []
    if revision_db is not None:
        candidates.append(revision_db)
    if host is not None:
        candidates.append(getattr(host, "db", None))
        candidates.append(getattr(getattr(host, "app", None), "db", None))
    candidates.append(db)
    for cand in candidates:
        if cand is None or not callable(getattr(cand, "kv_incr", None)):
            continue
        try:
            one = getattr(cand, "one", None)
            if callable(one) and not one("SELECT 1 AS x FROM sqlite_master WHERE type='table' AND name='kv'"):
                continue
            return cand
        except (sqlite3.OperationalError, sqlite3.DatabaseError, AttributeError, TypeError, ValueError,
                OSError, RuntimeError):
            continue
    return None


class Receipt(NamedTuple):
    """一批的提交回执：committed 表示观察、解析状态、offset/size/mtime/closed 已经在同一个事务里提交；
    deferred 表示来源 / 设备 / 模块这一批关着，什么都没写（旧水位必须保持）；stale 表示解析期间水位已被别的批次推进，
    本批作废，checkpoint 是库里的当前水位，调用方按它重新解析，绝不覆盖较新的状态。"""
    status: str
    added: int = 0
    checkpoint: dict | None = None
    reason: str | None = None

    @property
    def committed(self) -> bool:
        return self.status == "committed"


class _PageDeferred(Exception):
    """commit_page 中途某个会话被拒收：抛出以回滚同页已写部分，再由外层转成 deferred 回执。"""

    def __init__(self, reason: str | None):
        super().__init__(reason)
        self.reason = reason


def _ckpt(row: dict | None) -> dict:
    """agent_ingest_files 的一行 → 水位快照（解析前读它，提交时拿它比对）"""
    if not row:
        return {"size": 0, "mtime": 0.0, "offset": 0, "state": {}, "closed": False}
    st = row["state"]
    return {"size": int(row["size"] or 0), "mtime": float(row["mtime"] or 0), "offset": int(row["offset"] or 0),
            "state": st if isinstance(st, dict) else json.loads(st or "{}"), "closed": bool(row["closed"])}


def _moved(cur: dict, expected: dict) -> bool:
    """库里的水位和解析前的快照比，是不是已经被别的批次推进过（只看解析相关的：offset / 解析状态 / closed）"""
    return (cur["offset"], cur["closed"], cur["state"]) != (expected["offset"], expected["closed"], expected["state"])


def limit(key: str, default_mb: float) -> int:
    """单份上限（字节）：policies/ingest.toml [agent_ingest]，改了下一轮生效"""
    try:
        from ..base import design

        return max(1, int(float(design.policy("ingest").get(f"agent_ingest.{key}", default_mb)) * MB))
    except (ImportError, TypeError, ValueError):
        return int(default_mb * MB)


def is_archive(path: str) -> bool:
    """这份会话是压缩归档（`.jsonl.zst` / `.jsonl.zstd` 都算）。
    Core 本机读盘、远端 plan/diff/push 三处必须用同一个判据（remote.py 直接 import 本函数），别各写一遍后缀。"""
    return path.endswith(ZST_SUFFIXES)


@contextlib.contextmanager
def _zst_stream(path: str, *, check_exit: bool = False):
    """边解压边读的流（有 read(n)），没有解压器时给 None。不整份读进内存，也不整份解压"""
    try:
        import zstandard  # 可选依赖
    except ImportError:
        zstandard = None
    if zstandard is not None:
        with open(path, "rb") as fh, zstandard.ZstdDecompressor().stream_reader(fh, read_across_frames=True) as r:
            yield r
        return
    exe = shutil.which("zstd")
    if not exe:
        yield None
        return
    p = subprocess.Popen([exe, "-dc", path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)  # 同步生成器里边读边用：留作同步流式读（白名单理由见 test_subprocess_whitelist）
    try:
        yield p.stdout
        if check_exit:
            p.stdout.close()  # type: ignore[union-attr]
            code = p.wait(timeout=10)
            if code:
                raise subprocess.CalledProcessError(code, [exe, "-dc", path])
    finally:
        if p.poll() is None:
            p.kill()
        if p.stdout is not None and not p.stdout.closed:
            p.stdout.close()
        if p.poll() is None:
            p.wait(timeout=10)


def _skip(r, n: int) -> int:
    got = 0
    while got < n:
        b = r.read(min(MB, n - got))
        if not b:
            break
        got += len(b)
    return got


def _line_end(f, start: int) -> int:
    """从 start 起这一行到哪里结束（含换行符，返回相对 start 的长度）。一直读到文件尾都没有换行：这行还在写，返回 0，水位先不动。
    超大的行本身不解析（调用方传空 buf），只让水位越过去。"""
    f.seek(start)
    got = 0
    while True:
        b = f.read(MB)
        if not b:
            return 0
        i = b.find(b"\n")
        if i >= 0:
            log.warning("agent_ingest：有一行超过 %d MB，这一行不读，从下一行接着读", CHUNK // MB)
            return got + i + 1
        got += len(b)


def _read_full(r, n: int) -> bytes:
    out = bytearray()
    while len(out) < n:
        b = r.read(n - len(out))
        if not b:
            break
        out += b
    return bytes(out)


def _lines(buf: bytes) -> list[dict]:
    out = []
    for raw in buf.split(b"\n"):
        raw = raw.strip()
        if not raw:
            continue
        try:
            o = json.loads(raw)
        except ValueError:
            continue
        if isinstance(o, dict):
            out.append(o)
    return out


class Scanner:
    def __init__(self, db, sink: Sink, *, h: Path | None = None, plat: str | None = None, device_id: str | None = None,
                 now: Callable[[], float] = time.time, enabled: Callable[[str], bool] | None = None, prefix: str = "",
                 batch_masker: Callable[[], Callable[[Any], Any]] | None = None, revision_db: Any = None):
        self.db, self.sink, self.h, self.plat, self.device_id, self.now = db, sink, h, plat, device_id, now
        self.batch_masker = batch_masker
        self.enabled = enabled or (lambda agent: True)
        self.prefix = prefix  # 本机读盘为空；客户端推来的是 node:<设备>:
        self._revision_db = _revision_db(db, sink, revision_db)
        db.ensure(SCHEMA)

    def _bump_revision(self) -> None:
        bump_data_revision(self._revision_db)

    # ---------- 状态 ----------
    def _get(self, path: str) -> dict | None:
        r = self.db.one("SELECT * FROM agent_ingest_files WHERE path=?", (path,))
        if r:
            r["state"] = json.loads(r["state"] or "{}")
        return r

    def _row(self, c, path: str) -> dict | None:
        """同一个写事务里读当前行（读池的连接看不到没提交的写）"""
        r = c.execute("SELECT * FROM agent_ingest_files WHERE path=?", (path,)).fetchone()
        if not r:
            return None
        return {**dict(r), "state": json.loads(r["state"] or "{}")}

    def checkpoint(self, path: str) -> dict:
        """这份文件已提交到的水位（offset / 解析状态 / closed）：解析前后都用它，stale 也按它判"""
        return _ckpt(self._get(self.prefix + path))

    def _write(self, c, key: str, src: Source, nxt: dict, added: int, error: str | None = None) -> None:
        """只在提交事务里写：观察、解析状态、offset/size/mtime/closed 同一批落库"""
        t = self.now()
        c.execute("INSERT INTO agent_ingest_files(path, source_id, agent, size, mtime, offset, state, closed, observations, error, seen_at, updated_at) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET size=excluded.size, mtime=excluded.mtime, "
                  "offset=excluded.offset, state=excluded.state, closed=excluded.closed, observations=observations+excluded.observations, "
                  "error=excluded.error, seen_at=excluded.seen_at, updated_at=excluded.updated_at",
                  (key, src.id, src.agent, int(nxt["size"]), float(nxt["mtime"]), int(nxt["offset"]),
                   json.dumps(nxt["state"], ensure_ascii=False), int(bool(nxt["closed"])), int(added), error, t, t))

    def _diagnose(self, path: str, src: Source, error: str, size: int = 0, mtime: float = 0.0, *, settled: bool = False) -> None:
        """只写诊断字段（出了什么错），不动已提交的 offset / 解析状态 / closed，也不用这次没处理成的 size/mtime
        去盖掉完成标记：错误与摄取进度分开。水位没提交，下一轮从原处重读。
        settled=True 只给「按现行策略明确跳过」（整份太大、没有解压器）用：那是关于这一版的决定，连 closed 一起记；
        解析失败、被停源不能这么写，否则就是把没入库的数据记成已处理。"""
        t = self.now()
        with self.db.write() as c:
            c.execute("INSERT INTO agent_ingest_files(path, source_id, agent, size, mtime, offset, state, closed, observations, error, seen_at, updated_at) "
                      "VALUES(?,?,?,?,?,0,'{}',?,0,?,?,?) ON CONFLICT(path) DO UPDATE SET error=excluded.error, "
                      + ("closed=excluded.closed, " if settled else "") + "seen_at=excluded.seen_at, updated_at=excluded.updated_at",
                      (self.prefix + path, src.id, src.agent, int(size), float(mtime), int(settled), error, t, t))
        self._bump_revision()

    def _put(self, path: str, src: Source, size: int, mtime: float, offset: int, st: dict, closed: bool, added: int, error: str | None = None) -> None:
        """直接写一行水位：只给历史数据修复和造历史记录的测试用（线上旧版本留下的 too_large / 没有 capped 的行）。
        正常路径一律走 commit_chunk / commit_page / _diagnose，不经过这里。"""
        with self.db.write() as c:
            self._write(c, path, src, {"size": size, "mtime": mtime, "offset": offset, "state": st, "closed": closed}, added, error)
        self._bump_revision()

    # ---------- 批次提交 ----------
    def _sync_session_meta(self, c: Any, src: Source, path: str, st: dict, *, added: int = 0) -> None:
        """晚到的工具读文件会扩充整会话隐私文件集：同事务回写先前批次的 privacy_session.files，
        让尚未摘要的早期 intent/project/transcript 观察也按最终会话文件集整体拦截。"""
        sid = str(st.get("sid") or "")
        if not sid or st.get("masked_session_file"):
            return
        new_meta = obs._session_meta(src.agent, st, path, self.device_id)
        def like_pattern(raw: str) -> str:
            return raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "#%"

        # ingest 入账统一为 "file://" + 路径正斜杠（POSIX => file:///h/...，Windows => file://C:/...）；
        # 分段观察带 #seg...，而 agent.project 是整会话观察无 #，两种 raw_ref 都要覆盖。
        normalized = "file://" + path.replace("\\", "/")
        from . import policy as agent_policy
        sources = sorted(set(agent_policy.ingest_source_ids(src.agent)) | {f"agent:{src.agent}", f"agent.{src.agent}"})
        marks = ",".join("?" * len(sources))
        # SQLite 各会话共用一个库路径，obs._row 把 privacy_session 放在 entities 首位。
        # 先在 ix_observations_agent_sid 按来源、sid 定位，再核对路径和设备，不能按整座外部库回扫。
        if src.fmt == "sqlite":
            rows = c.execute(
                f"SELECT id, device_id, entities FROM agent_observations WHERE source IN ({marks}) "
                "AND kind GLOB 'agent.*' AND raw_ref IS NOT NULL "
                "AND CASE WHEN json_valid(entities) THEN json_extract(entities,'$[0].sid') END = ? "
                "AND (raw_ref IN (?,?) OR raw_ref LIKE ? ESCAPE '\\' OR raw_ref LIKE ? ESCAPE '\\')",
                (*sources, sid, path, normalized, like_pattern(path), like_pattern(normalized)),
            ).fetchall()
        else:
            # '$' 紧跟 '#'。NOCASE 区间只缩小候选，整路径仍精确匹配，分段仍按转义后的 LIKE 判定。
            rows = []
            for base in dict.fromkeys((path, normalized)):
                rows.extend(c.execute(
                    f"SELECT id, device_id, entities FROM agent_observations WHERE source IN ({marks}) "
                    "AND raw_ref COLLATE NOCASE >= ? AND raw_ref COLLATE NOCASE < ? "
                    "AND (raw_ref = ? OR raw_ref LIKE ? ESCAPE '\\')",
                    (*sources, base, base + "$", base, like_pattern(base)),
                ))
        if not rows and added and self.batch_masker:
            # 文件名本身含密钥时，已遮盖的 raw_ref 不再匹配原路径。只在同一水位内沿用遮盖后的文件名。
            masked_path = self.batch_masker()(path)
            if masked_path != path:
                st["masked_session_file"] = masked_path
            return
        targets = []
        restricted = None
        for row in rows:
            if str(row[1] or "") != str(self.device_id or ""):
                continue
            try:
                ents = json.loads(row[2] or "[]")
            except (TypeError, ValueError):
                continue
            if not isinstance(ents, list):
                continue
            indices = [i for i, ent in enumerate(ents) if isinstance(ent, dict) and ent.get("type") == SESSION_ENTITY
                       and str(ent.get("sid") or "") == sid]
            if indices:
                targets.append((row[0], ents, indices))
                for i in indices:
                    if ents[i].get("paths_redacted"):
                        restricted = ents[i]
        # 同一会话已有路径被遮盖，后续密钥轮换也不能把解析状态里的明文补回。
        if restricted is not None:
            new_meta = restricted
        elif self.batch_masker and any(ents[i] != new_meta for _, ents, indices in targets for i in indices):
            new_meta = mask_entity(new_meta, self.batch_masker())
        for oid, ents, indices in targets:
            if any(ents[i] != new_meta for i in indices):
                for i in indices:
                    ents[i] = new_meta
                c.execute("UPDATE agent_observations SET entities=? WHERE id=?", (json.dumps(ents, ensure_ascii=False), oid))

    def commit_chunk(self, src: Source, path: str, expected: dict, rows: list[dict], nxt: dict, *, error: str | None = None) -> Receipt:
        """一份文件的一批：观察写入、解析状态、offset/size/mtime/closed 在同一个 SQLite 写事务里完成或一起不写。
        expected 是解析前读到的 checkpoint；事务里发现已被别的批次推进（并发远端 push / hook）就整批作废并回当前水位。
        来源 / 设备 / 模块关着时 deferred：不写任何东西，旧 checkpoint 保持不变（不能拿「返回 0」当已消费）。
        空 rows 的批次也走这里：只有 pending 变了、暂未产出观察的批次同样要过受理判断。"""
        key = self.prefix + path
        subagent_only = "/subagents/" in path.replace("\\", "/")
        if subagent_only:
            rows = []
        if error is None and isinstance(nxt.get("state"), dict):
            nxt["state"]["usage_ver"] = parse.USAGE_VER
            if subagent_only:
                nxt["state"]["subagent_file"] = True
        with self.db.write() as c:
            cur = _ckpt(self._row(c, key))
            if _moved(cur, expected):
                return Receipt("stale", 0, cur)
            res = self.sink(rows, source=f"agent:{src.agent}", device_id=self.device_id, conn=c)
            if not res.committed:
                return Receipt("deferred", 0, expected, res.reason)
            sync_path = path.split("#", 1)[0] if src.fmt == "sqlite" else path
            self._sync_session_meta(c, src, sync_path, nxt.get("state") or {}, added=res.added)
            self._write(c, key, src, nxt, res.added, error)
        self._bump_revision()
        return Receipt("committed", res.added, nxt)

    def commit_page(self, src: Source, head: str, expected: dict, parts: list[tuple[str, dict, list[dict], dict]], nxt_head: dict) -> Receipt:
        """SQLite 的一页查询结果是一个原子提交单元：每个会话的解析状态、观察和库的 cursor/more 同一个事务。
        任一会话的 checkpoint 已被推进、或任一插入失败，整页都不变；重试旧 cursor 时不会把已推进的会话再加工一遍。"""
        head_key = self.prefix + head
        added = 0
        try:
            with self.db.write() as c:
                cur = _ckpt(self._row(c, head_key))
                if _moved(cur, expected):
                    return Receipt("stale", 0, cur)
                for key, exp, _rows, _nxt in parts:
                    now_cp = _ckpt(self._row(c, key))
                    if _moved(now_cp, exp):
                        return Receipt("stale", 0, now_cp)
                verdict = self.sink([], source=f"agent:{src.agent}", device_id=self.device_id, conn=c)
                if not verdict.committed:  # 受理判断只做一次，拒绝就整页不写
                    raise _PageDeferred(verdict.reason)
                for key, _exp, rows, nxt in parts:
                    res = self.sink(rows, source=f"agent:{src.agent}", device_id=self.device_id, conn=c)
                    if not res.committed:  # 同一事务里同一来源：上面已经受理过，这里只可能是别的来源
                        raise _PageDeferred(res.reason)  # 抛出才能回滚同页先前会话的写入
                    added += res.added
                    st_part = nxt.get("state") if isinstance(nxt, dict) else None
                    if isinstance(st_part, dict):
                        self._sync_session_meta(c, src, head, st_part, added=res.added)
                    self._write(c, key, src, nxt, res.added)
                self._write(c, head_key, src, nxt_head, 0)  # 库的 cursor / more 与这一页一起提交：半页不会让游标先跑
        except _PageDeferred as exc:
            return Receipt("deferred", 0, expected, exc.reason)
        self._bump_revision()
        return Receipt("committed", added, nxt_head)

    # ---------- 发现 ----------
    def discover(self, src: Source) -> list[tuple[str, int, float]]:
        """这一条下的会话文件 (path, size, mtime)，mtime 倒序"""
        out: list[tuple[str, int, float]] = []
        for root in roots(src, self.plat, self.h):
            if src.fmt == "sqlite":
                try:
                    s = root.stat()
                    out.append((str(root), s.st_size, s.st_mtime))
                except OSError:
                    pass
                continue
            if not root.is_dir():
                continue
            for dp, dirs, files in os.walk(root, followlinks=False):
                dirs[:] = [d for d in dirs if d not in WALK_SKIP and d.lower() not in src.exclude_dirs]
                for f in files:
                    p = os.path.join(dp, f)
                    if not src.accepts(p):
                        continue
                    try:
                        s = os.stat(p)
                    except OSError:
                        continue
                    out.append((p, s.st_size, s.st_mtime))
        out.sort(key=lambda t: -t[2])
        return out

    def candidates(self, ids: Iterable[str] | None = None) -> list[tuple[Source, str, int, float]]:
        srcs = [BY_ID[i] for i in ids] if ids else list(SOURCES)
        rows = [(s, p, size, m) for s in srcs if self.enabled(s.agent) for p, size, m in self.discover(s)]
        rows.sort(key=lambda t: -t[3])
        return rows

    def recent_paths(self, days: float = 7, limit: int = 15, budget_s: float = 1.5) -> list[str]:
        """极速首拍（AgentIngest.hot_quick_scan）用：最近 days 天动过的会话文件，新的在前，最多 limit 个；
        整趟最多花 budget_s 秒，到点就把已经找到的按 mtime 交出去（宁可少几份，也不让首屏等）。
        为什么不走 agent_ingest_files 的水位表：全新 Core 第一次启动时那张表是空的，而「第一次启动」正是最需要
        真实计数的时刻；这里直接按发现表扫根目录，只用 stat 判时间窗口，不解压、不解析。"""
        cutoff = self.now() - float(days) * 86400
        deadline = time.monotonic() + float(budget_s)
        found: list[tuple[float, str]] = []
        for src in SOURCES:
            if not self.enabled(src.agent):
                continue
            for root in roots(src, self.plat, self.h):
                if src.fmt == "sqlite":  # 库文件本身（Cursor / OpenCode / Devin …）：直接看它的 mtime
                    try:
                        mtime = root.stat().st_mtime
                    except OSError:
                        continue
                    if mtime >= cutoff:
                        found.append((mtime, str(root)))
                    continue
                if not root.is_dir():
                    continue
                for dp, dirs, files in os.walk(root, followlinks=False):
                    dirs[:] = [d for d in dirs if d not in WALK_SKIP and d.lower() not in src.exclude_dirs]
                    for f in files:
                        p = os.path.join(dp, f)
                        if not src.accepts(p):
                            continue
                        try:
                            mtime = os.stat(p).st_mtime
                        except OSError:
                            continue
                        if mtime >= cutoff:
                            found.append((mtime, p))
                    if time.monotonic() > deadline and found:
                        return [p for _, p in sorted(found, reverse=True)[:limit]]
        return [p for _, p in sorted(found, reverse=True)[:limit]]

    # ---------- 一轮 ----------
    def scan(self, ids: Iterable[str] | None = None, budget_s: float | None = NO_BUDGET, paths: Iterable[str] | None = None,
             quick: bool = False) -> dict:
        """回填 + 增量一轮：变了的文件按 mtime 倒序读（不设时间窗口）；最后收尾闲置会话。返回统计。
        quick=True：冷启动极速首拍那一趟——外部 SQLite 只按「最近 QUICK_DAYS 天 + 最多 QUICK_SESSIONS 个会话」读
        （窗口下推到 SQL 里，见 sqlite_child.run 的 window），整库留给 START_DELAY_S 之后的常规回填。"""
        t0, now = time.monotonic(), self.now()
        stats = {"files": 0, "changed": 0, "observations": 0, "errors": 0, "partial": False}
        if paths is not None:  # 只看这些文件（监听 / 热文件），不走整树
            want = set(ids) if ids else None
            cands = []
            for p in set(paths):
                src = owner(p, self.plat, self.h)
                if src is None or (want and src.id not in want) or not self.enabled(src.agent):
                    continue
                try:
                    s = os.stat(p)
                except OSError:
                    continue
                cands.append((src, p, s.st_size, s.st_mtime))
            cands.sort(key=lambda t: -t[3])
        else:
            cands = self.candidates(ids)
        stats["files"] = len(cands)
        # 会话文件先、SQLite 库后：Cursor 的库要跳过已从 agent-transcripts 读过的会话
        files = [c for c in cands if c[0].fmt != "sqlite"]
        dbs = [c for c in cands if c[0].fmt == "sqlite"]
        for src, path, size, mtime in files + dbs:
            if src.fmt != "sqlite" and self._done(src, path, self._get(path), size, mtime):
                continue
            stats["changed"] += 1
            try:
                stats["observations"] += self.process(src, path, size, mtime, quick=quick, budget_s=budget_s)
            except Exception as e:  # 一个坏文件不拖累整轮  # noqa: BLE001  既有异常边界，吞错数量由 ratchet_swallow 限制
                stats["errors"] += 1
                log.warning("agent_ingest：%s 读失败：%s", src.id, type(e).__name__)
                self._diagnose(path, src, f"{type(e).__name__}: {e}"[:300], size, mtime)  # 只记错误，不碰已提交的水位
            if budget_s is not None and time.monotonic() - t0 > budget_s:
                stats["partial"] = True
                break
        stats["observations"] += self.close_idle()
        return stats

    def state(self, path: str) -> tuple[int, dict, bool]:
        """这份文件已读到的 (offset, 会话状态, 是否已收尾)"""
        row = self._get(self.prefix + path)
        return (row["offset"], row["state"], bool(row["closed"])) if row else (0, {}, False)

    def _done(self, src: Source, path: str, row: dict | None, size: int, mtime: float) -> bool:
        """这个版本已经按现行策略处理完（可以跳过）：只认已提交的水位 / 状态，不拿 size/mtime 相同就推断处理完了——
        停源和失败也会留下 size/mtime，一推断就把还没入库的数据记成读完了。"""
        if not row or row["size"] != size or abs(row["mtime"] - mtime) >= 1e-6:
            return False
        st = row["state"] or {}
        if row["error"] == "too_large" and (row["closed"] or st.get("capped")):
            return True  # 按现行策略明确跳过（整份太大 / 解压到上限）：这一版不再重试，但不是已入库
        if src.fmt == "json":
            return bool(st.get("eof")) and not row["error"]  # 整份文档按这一版读完并提交过
        if is_archive(path):
            return bool(st.get("capped")) or (bool(st.get("eof")) and not row["error"])  # 解压到底，或按上限明确跳过
        return row["offset"] >= size and not row["error"]

    def process(self, src: Source, path: str, size: int, mtime: float, quick: bool = False,
                budget_s: float | None = NO_BUDGET) -> int:
        if src.fmt == "sqlite":
            return self._sqlite(src, path, quick=quick, budget_s=budget_s)
        cp = self.checkpoint(path)  # 解析前读一次已提交的水位：临时状态都从它复制，解析不就地改已提交状态
        if src.fmt == "json":
            return self._json(src, path, size, mtime, cp)
        if is_archive(path):
            return self._zst(src, path, size, mtime, cp)
        offset = cp["offset"]
        origin = cp
        if size < offset:  # 文件被重写 / 截短：从头再来（去重靠 content_hash）；并发比对仍按原 checkpoint
            origin = {**cp, "offset": 0, "state": {}, "closed": False}
            offset = 0
        with open(path, "rb") as f:
            f.seek(offset)
            chunk = f.read(CHUNK)
            end = chunk.rfind(b"\n") + 1
            buf, new_off = chunk[:end], offset + end
            if end == 0 and len(chunk) >= CHUNK:  # 一整块里没有换行：一行就比一块还大（贴进会话的整张图、超长工具输出）。不越过它水位永远不动，这份会话后面的内容再也读不到
                new_off = offset + _line_end(f, offset)
        return self.consume_lines(src, path, buf, new_off, size, mtime, origin, expected=cp).added

    def consume_lines(self, src: Source, path: str, buf: bytes, new_off: int, size: int, mtime: float, cp: dict,
                      at_end: bool | None = None, *, expected: dict | None = None) -> Receipt:
        """buf 是这份会话文件从已读 offset 到 new_off 的整行：解析、出 observation，受理后在一个事务里推进到 new_off。
        at_end：读到底了没有（客户端分段解压的 .zst 由它告诉；不给就按 new_off >= size）。
        cp 是解析起点（截短 / 被重写时可能是重置过的），expected 是解析前读到的库里的 checkpoint（默认同一个）：
        并发比对按 expected，解析在副本上做，deferred / stale 时丢弃副本，已提交状态不被就地改掉。"""
        st = copy.deepcopy(cp["state"])
        st["_fallback_ts"] = float(mtime)
        if src.agent == "grok" and not st.get("cwd"):
            st["cwd"] = parse.grok_cwd(path)
        msgs = [m for o in _lines(buf) for m in parse.parse_line(src.agent, o, st)]
        self._fill_meta(src, path, st)
        segs = parse.segment(st, msgs, seen_at=self.now())
        closing = (self.now() - mtime > IDLE_S) and (new_off >= size if at_end is None else at_end)
        rows = [r for s in segs for r in obs.segment_rows(src.agent, st, s, path, mtime, self.device_id)]
        if closing:
            rows += self._close_rows(src, st, path, mtime)
        nxt = {"size": size, "mtime": mtime, "offset": new_off, "state": st, "closed": closing}
        return self.commit_chunk(src, path, cp if expected is None else expected, rows, nxt)

    def _zst(self, src: Source, path: str, size: int, mtime: float, cp: dict) -> int:
        """.jsonl.zst 归档：一次解压流从水位接着往下，一块块（CHUNK）交给 consume_lines，内存只占一块；
        解压后超过 [agent_ingest] zst_inflate_max_mb 的部分不读（记 too_large）。归档被重写、比水位短：从头读（去重靠 content_hash）。
        偏移只跟着回执走：deferred / stale 立即结束这份文件，不本地 offset += end 继续跑。"""
        cap = limit("zst_inflate_max_mb", 1024)
        added = 0
        committed = cp  # 最后一次已提交的水位：每块提交时的并发比对按它
        origin = cp  # 解析起点（归档被重写时从这里重置，不动已提交的水位）
        for _ in range(2):
            with _zst_stream(path, check_exit=True) as r:
                if r is None:
                    self._diagnose(path, src, "zstd_unavailable", size, mtime)  # 没有解压器：不推进水位
                    return added
                if _skip(r, origin["offset"]) < origin["offset"]:
                    origin = {**committed, "offset": 0, "state": {}, "closed": False}
                    continue
                pending = b""
                while True:
                    offset = origin["offset"]
                    room = cap - offset - len(pending)
                    if room <= 0:  # 按上限明确跳过：这一版读到哪、capped 与 eof 一起提交（不冒充已读完）
                        st_next = {**copy.deepcopy(origin["state"]), "eof": True, "capped": True}
                        rc = self.commit_chunk(src, path, committed, [], {"size": size, "mtime": mtime, "offset": offset, "state": st_next, "closed": False},
                                               error="too_large")
                        return added
                    want = min(CHUNK, room)
                    block = _read_full(r, want)
                    eof = len(block) < want  # 正好读满时下一圈读到 0 字节再收尾
                    data = pending + block
                    end = data.rfind(b"\n") + 1
                    pending = data[end:]
                    rc = self.consume_lines(src, path, data[:end], offset + end, size, mtime,
                                            {**origin, "state": {**copy.deepcopy(origin["state"]), "eof": eof}}, at_end=eof, expected=committed)
                    if not rc.committed:  # deferred / stale：不推进偏移、不继续跑，旧水位留给下一轮
                        return added + rc.added
                    added += rc.added
                    committed = origin = rc.checkpoint
                    if eof:
                        return added
        return added

    def _json(self, src: Source, path: str, size: int, mtime: float, cp: dict) -> int:
        if size > limit("json_max_mb", 32):  # 整份读进内存才解析得了：太大的不读
            self._diagnose(path, src, "too_large", size, mtime, settled=True)  # 明确策略跳过：水位不动，但这一版不再重试
            return 0
        try:
            doc = json.loads(Path(path).read_text("utf-8", errors="replace"))
        except ValueError:
            self._diagnose(path, src, "bad_json", size, mtime)
            return 0
        return self.consume_doc(src, path, doc, size, mtime, cp).added

    def consume_doc(self, src: Source, path: str, doc, size: int, mtime: float, cp: dict, *, expected: dict | None = None) -> Receipt:
        """整份 JSON 的会话：offset 是已出过的消息条数。整份读完的「这一版已处理」跟着状态一起提交（eof），
        不靠 size/mtime 相同去推断。"""
        offset = cp["offset"]
        st = copy.deepcopy(cp["state"])
        st["_fallback_ts"] = float(mtime)
        meta: dict = {}
        msgs = parse.parse_json_doc(src.agent, doc, meta)
        for k, v in meta.items():
            st.setdefault(k, v)
        if len(msgs) < offset:
            offset, st = 0, {**meta}
        self._fill_meta(src, path, st)
        segs = parse.segment(st, msgs[offset:], seen_at=self.now())
        closing = self.now() - mtime > IDLE_S
        rows = [r for s in segs for r in obs.segment_rows(src.agent, st, s, path, mtime, self.device_id)]
        if closing:
            rows += self._close_rows(src, st, path, mtime)
        st["eof"] = True
        nxt = {"size": size, "mtime": mtime, "offset": len(msgs), "state": st, "closed": closing}
        return self.commit_chunk(src, path, cp if expected is None else expected, rows, nxt)

    def _fill_meta(self, src: Source, path: str, st: dict) -> None:
        """会话 id 缺省用文件名；Claude / Cursor 系目录名是工作目录的 slug"""
        p = PureWindowsPath(path) if self.plat == "win" else Path(path)  # 远端 Windows 客户端推来的 C:\ 路径，Linux 上的 Path 当成一整段名字
        if not st.get("sid"):
            st["sid"] = p.parent.name if p.name in ("session.jsonl", "chat_history.jsonl", "wire.jsonl", "transcript.jsonl") else p.name.split(".")[0]
        if not st.get("cwd") and src.agent in ("claude", "qoder", "codebuddy", "cursor"):
            proj = p.parents[2].name if src.agent == "cursor" and "agent-transcripts" in p.parts and p.parent.name != "agent-transcripts" \
                else (p.parents[1].name if src.agent == "cursor" else p.parent.name)
            st["cwd"] = parse.slug_to_path(proj, "win32" if (self.plat == "win") else None)

    def _close_rows(self, src: Source, st: dict, ref: str, mtime: float) -> list[dict]:
        rows = [r for s in parse.flush(st) for r in obs.segment_rows(src.agent, st, s, ref, mtime, self.device_id)]
        pr = obs.project_row(src.agent, st, ref, mtime, self.device_id)
        return rows + ([pr] if pr else [])

    # ---------- 会话结束 ----------
    def close_idle(self) -> int:
        """闲置够久还开着的段：收尾出 observation（含 agent.project）"""
        cutoff = self.now() - IDLE_S
        added = 0
        q, a = ("path LIKE ?", (self.prefix.replace("%", "") + "%",)) if self.prefix else ("path NOT LIKE 'node:%'", ())
        for r in self.db.all(f"SELECT * FROM agent_ingest_files WHERE closed=0 AND {q}", a):
            src = BY_ID.get(r["source_id"])
            if src is None or (src.fmt == "sqlite" and "#" not in r["path"]):
                continue
            st0 = json.loads(r["state"] or "{}")
            if not st0:
                continue  # 只有诊断记录（没解析出任何状态）：没有要收尾的段，别把错误清掉
            if src.fmt == "sqlite":
                head = self._get(r["path"].split("#")[0])
                if _active_at(st0) > cutoff or (head and head["state"].get("more")):
                    continue
            elif r["mtime"] > cutoff or (src.fmt == "jsonl" and (st0.get("eof") is False if is_archive(r["path"])
                                                                 else r["offset"] < r["size"])):
                continue  # 还没读到底（.zst 的 eof 只有客户端分段解压时才有；本机读盘一次解压完）
            added += self._close_path(src, r)
        return added

    def _close_path(self, src: Source, r: dict) -> int:
        """收尾：flush 出的观察已受理、pending 状态一起落库之后才 closed=1；来源关着就保持原 pending 和 closed=0，重开后还能 flush"""
        ref = r["path"][len(self.prefix):] if self.prefix and r["path"].startswith(self.prefix) else r["path"]
        cp = _ckpt({**r, "state": json.loads(r["state"] or "{}") if isinstance(r["state"], str) else r["state"]})
        st = copy.deepcopy(cp["state"])
        rows = self._close_rows(src, st, ref.split("#")[0] if src.fmt == "sqlite" else ref, r["mtime"])
        nxt = {"size": cp["size"], "mtime": cp["mtime"], "offset": cp["offset"], "state": st, "closed": True}
        return self.commit_chunk(src, ref, cp, rows, nxt).added

    def session_end(self, agent: str, path: str | None = None, session_id: str | None = None) -> int:
        """hook 推来「会话结束」：先把这份文件读到最新，再收尾"""
        added = 0
        target = None
        if path:
            try:
                s = os.stat(path)
            except OSError:
                s = None
            src = next((x for x in SOURCES if x.agent == agent and x.fmt != "sqlite" and x.accepts(path)
                        and any(str(path).startswith(str(r)) for r in roots(x, self.plat, self.h))), None)
            if src and s:
                added += self.process(src, path, s.st_size, s.st_mtime)
                target = path
        if target is None and session_id:
            r = self.db.one("SELECT path FROM agent_ingest_files WHERE agent=? AND (state LIKE ? OR path LIKE ?) ORDER BY mtime DESC LIMIT 1",
                            (agent, f'%"sid": "{session_id}"%', f"%{session_id}%"))
            target = r["path"] if r else None
        if target:
            r = self.db.one("SELECT * FROM agent_ingest_files WHERE path=?", (target,))
            src = BY_ID.get(r["source_id"]) if r else None
            if r and src and not r["closed"]:
                added += self._close_path(src, r)
        return added

    # ---------- 外部 SQLite ----------
    def _sqlite(self, src: Source, db_path: str, quick: bool = False, budget_s: float | None = NO_BUDGET) -> int:
        """按游标一批批读（每轮最多 SQLITE_BATCHES 批）；读到库尾、且最后一条消息已闲置够久的会话才收尾。
        quick=True：只读一批，且把「最近 QUICK_DAYS 天 + 最多 QUICK_SESSIONS 个会话」下推给子进程（见 sqlite_child.run）。
        budget_s：每批之后看一眼墙钟，超了就停手（一个大库不该把首拍的 2 秒预算拖成几分钟）。"""
        added, t0 = 0, time.monotonic()
        window = ({"since": self.now() - QUICK_DAYS * 86400, "sessions": QUICK_SESSIONS} if quick else None)
        for _ in range(1 if quick else SQLITE_BATCHES):
            n, more = self._sqlite_batch(src, db_path, window)
            added += n
            if not more:
                break
            if budget_s is not None and time.monotonic() - t0 > budget_s:
                break
        return added

    def _sqlite_batch(self, src: Source, db_path: str, window: dict | None = None) -> tuple[int, bool]:
        cur, skip = self.sqlite_cursor(src, db_path)
        req = {"cursor": cur, "limit": SQLITE_LIMIT, "skip": skip, **({"window": window} if window else {})}
        res = read_sqlite(src.id, db_path, req)
        s = os.stat(db_path)
        rc, more = self.consume_rows(src, db_path, res, s.st_size, s.st_mtime, cur)
        return (rc.added if rc.committed else 0), more

    def sqlite_cursor(self, src: Source, db_path: str) -> tuple[dict, list[str]]:
        """这个库读到哪（游标）和要跳过的会话（Cursor 库里已从 agent-transcripts 读过的）"""
        head = self._get(self.prefix + db_path)
        skip: list[str] = []
        if src.id == "cursor_db":
            skip = [r["sid"] for r in self.db.all("SELECT json_extract(state, '$.sid') AS sid FROM agent_ingest_files WHERE source_id='cursor' AND "
                                                  + ("path LIKE ?" if self.prefix else "path NOT LIKE 'node:%'"),
                                                  (self.prefix + "%",) if self.prefix else ()) if r["sid"]]
        return (head["state"].get("cursor") or {}) if head else {}, skip

    def consume_rows(self, src: Source, db_path: str, res: dict, size: int, mtime: float, cur: dict) -> tuple[Receipt, bool]:
        """一页查询结果（sqlite_child.convert 的形状）：一页是一个原子提交单元——所有会话的解析状态、观察和库的
        cursor/more 在同一个事务里完成或一起不写。一个会话拒收或插入失败，整页保持原样（重试旧 cursor 不会把
        已推进过的会话再加工一遍，分段语义也就不会变）。"""
        head = self.checkpoint(db_path)
        if "error" in res:  # 客户端 / 子进程读不了这个库：记错误，游标和会话状态都不动
            self._diagnose(db_path, src, res["error"][:300])
            return Receipt("error", 0, head, res["error"][:300]), False
        more = bool(res.get("more"))
        by_sid: dict[str, list[dict]] = {}
        meta: dict[str, dict] = {}
        for r in res.get("rows") or []:
            by_sid.setdefault(r["sid"], []).append(r["msg"])
            meta.setdefault(r["sid"], {"cwd": r.get("cwd"), "title": r.get("title")})
        parts: list[tuple[str, dict, list[dict], dict]] = []
        for sid, msgs in by_sid.items():  # 先在临时状态上把每个会话解析完，一次都没写库
            key = f"{self.prefix}{db_path}#{sid}"
            cp = _ckpt(self._get(key))
            st = copy.deepcopy(cp["state"]) if cp["state"] else {"sid": sid}
            if meta[sid].get("cwd"):
                st.setdefault("cwd", meta[sid]["cwd"])
            st["last_seen"] = self.now()
            segs = parse.segment(st, msgs, seen_at=st["last_seen"])
            rows = [x for sg in segs for x in obs.segment_rows(src.agent, st, sg, db_path, mtime, self.device_id)]
            closing = not more and _active_at(st) < self.now() - IDLE_S  # 还没读到库尾的会话先不收尾
            if closing:
                rows += self._close_rows(src, st, db_path, mtime)
            parts.append((key, cp, rows, {"size": 0, "mtime": mtime, "offset": 0, "state": st, "closed": closing}))
        nxt_head = {"size": size, "mtime": mtime, "offset": 0, "state": {"cursor": res.get("cursor") or cur, "more": more}, "closed": True}
        return self.commit_page(src, db_path, head, parts, nxt_head), more

    # ---------- 统计 ----------
    def counts(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for r in self.db.all("SELECT agent, COUNT(*) AS files, SUM(observations) AS obs, MAX(updated_at) AS last FROM agent_ingest_files GROUP BY agent"):
            out[r["agent"]] = {"files": r["files"], "observations": int(r["obs"] or 0), "last_read_at": r["last"]}
        return out

    def forget(self, agent: str) -> int:
        with self.db.write() as c:
            removed = c.execute("DELETE FROM agent_ingest_files WHERE agent=?", (agent,)).rowcount
        if removed:
            self._bump_revision()
        return removed


_INGEST_CONTENT_BLANKS = {"title": "", "files": [], "turns": 0, "tools": {}, "pending": [],
                          "privacy_files": [], "cwd": "", "branch": ""}


def scrub_ingest_state(c: Any) -> None:
    """保留来源时清掉 agent_ingest_files.state 里读到的内容，只留读取进度（offset 列不动）。"""
    have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    if "agent_ingest_files" not in have:
        return
    for path, raw in c.execute("SELECT path, state FROM agent_ingest_files").fetchall():
        try:
            st = json.loads(raw or "{}")
        except (TypeError, ValueError):
            st = {}
        if not isinstance(st, dict):
            st = {}
        for k, blank in _INGEST_CONTENT_BLANKS.items():
            st[k] = blank
        c.execute("UPDATE agent_ingest_files SET state=?, observations=0 WHERE path=?",
                  (json.dumps(st, ensure_ascii=False), path))


def _active_at(st: dict) -> float:
    """库里的会话最后一次有动静：消息时间戳优先（回填的旧会话立即收尾），没有就用最后一次读到它的时间"""
    return float(st.get("last_ts") or st.get("last_seen") or 0)


def read_sqlite(kind: str, db_path: str, req: dict, timeout: float = SQLITE_TIMEOUT_S) -> dict:
    """只读子进程读外部 SQLite；超时 / 崩溃回 {error}"""
    try:
        r = subproc.run_sync([sys.executable, "-X", "utf8", "-m", "pam.agent_ingest.sqlite_child", kind, db_path], timeout=timeout, input=json.dumps(req).encode())
    except subproc.TimeoutExpired:
        return {"error": "timeout"}
    except OSError as e:
        return {"error": str(e)}
    try:
        return json.loads(r.stdout or b"{}") if r.stdout else {"error": (r.stderr or b"no output").decode("utf-8", "replace")[-300:]}
    except ValueError:
        return {"error": "bad_output"}
