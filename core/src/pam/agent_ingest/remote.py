# Core 不在 agent 那台机器上（Core 在服务器，Claude Code / Codex / Cursor 在用户的 Mac / Windows 上）：客户端读、Core 解析。
# 客户端只做三件事：按 Core 下发的发现表找会话文件、按 Core 给的偏移读新增的整行（按 parse.line_rules 裁剪、raw deflate 压缩后上传）、
#   SQLite 来源只读打开后原样执行 Core 给的 SELECT 把结果行传回。解析、分段、去重、水位全在 Core（Scanner 带 prefix 的那份）。
# RPC（proto/CONTRACT.md「其他 agent 会话摄取」）：
#   agents.ingest.plan  {device_id, platform, home, env?}      → 这台机器的根目录、文件谓词、裁剪规则、SQLite 下一批、上传上限、节奏
#   agents.ingest.diff  {device_id, files:[{source, path, size, mtime}], totals?} → want:[{path, offset | whole | query}]（没变的不回）
#   agents.ingest.push  {device_id, files:[…], db:[…]}         → 每份读到哪、SQLite 下一批、新增条数、节奏
# 节奏和别的来源的历史回读一致（ingest/history.py 的 advice：每批之间歇 wait_ms，用户在前台时 yield、等更久），各端照做。
# 进度文字（数据源页每个 AI 工具一行、下面每台电脑一行）：progress_text，由 Core 按「已读几个会话、读到哪一天、还剩多少」拼好。
# 每台电脑各有开关（sources.set 带 device_id，T-358）：关掉的那台 plan 不下发这个工具、diff / push 不收。
# 同一段会话只读一遍：别的设备（同一家目录的两个节点、同步过来的会话）已按会话号读到同样大小的，diff 不再要，
#   这台记一行 dup（照抄读到哪和解析状态），进度照常算这台的、合计里不重复。
from __future__ import annotations

import base64
import json
import sys
import time
import zlib
from datetime import datetime
from pathlib import PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING, Any

from . import parse, sqlite_child
from .scanner import Receipt, Scanner, is_archive
from .scanner import limit as scanner_limit
from .sources import BY_ID, SOURCES, Source, _mac_path_alias, home as local_home, roots

if TYPE_CHECKING:
    from . import AgentIngest

DEVICES_KEY = "agent_ingest.devices"  # {设备: {platform, home, env, at}}
TOTALS_KEY = "agent_ingest.totals"  # {设备: {source_id: {files, oldest, at}}}：客户端一轮发现报的总数，算「还剩多少」
# 客户端的 platform → 路径模板（sources.Source.mac / .win）：Linux 与 Mac 同一套 POSIX 路径（~/.claude、XDG_*）
PLATFORMS = {"macos": "mac", "windows": "win", "linux": "mac"}
ENV_KEYS = sorted({v for s in SOURCES for v, _ in s.env} | {"XDG_DATA_HOME", "APPDATA", "LOCALAPPDATA"})
LIMITS = {
    "chunk_bytes": 4 * 1024 * 1024,  # 一份文件一次最多读这么多原始字节（读到最后一个换行为止）
    "push_bytes": 2 * 1024 * 1024,  # 一次 push 压缩后最多这么多
    "push_files": 40,  # 一次 push 最多几份文件
    "diff_page": 500,  # 一次 diff 最多报几份
    "sql_limit": 300,  # SQLite 一批多少行
    "whole_bytes": 32 * 1024 * 1024,  # 整份上传的 .json 会话（一个文档，切不开）原始大小上限：deflate 后放得进一条 16MB 的 WS 消息；超过的记 too_large 不读
}
# .jsonl.zst / .jsonl.zstd 归档和 .jsonl 一样按偏移分段（两者同一个判据：scanner.is_archive）：偏移是解压后的字节数，客户端边解压边读（跳过已读的、读到这一块最后一个换行），
#   push 带 eof 表示解压到底了（压缩文件的大小和解压后的偏移没法比，读完与否只能由客户端说）
MAX_INFLATE = 64 * 1024 * 1024


def _ack(path: str, rc: Receipt, done: bool) -> dict:
    """一份文件的提交回执：offset 只报 Core 已提交到的位置（不是客户端请求里的 end），done 只表示这个版本的数据
    已按现行策略消费到尾（不代表新增数大于零，也不代表已经摘要）。没受理时 done=False 并带 deferred，端上不得据此写完成缓存。"""
    cp = rc.checkpoint or {}
    out: dict[str, Any] = {"path": path, "offset": int(cp.get("offset") or 0), "done": bool(done and rc.committed)}
    if rc.status == "deferred":  # 只有真的没受理才多这个字段：stale 的偏移本身就说明客户端落后了
        out["deferred"] = rc.reason or rc.status
    return out


def _advice(app) -> dict:
    """下一批的节奏：和 ingest 历史回读同一套（policies/ingest.toml [history]）；用户在前台 / 后台总暂停时让路"""
    try:
        from ..ingest import history  # type: ignore[attr-defined]

        return history.advice(app)
    except (ImportError, AttributeError):
        bg = getattr(app, "background", None)
        busy = bool(bg is not None and (bg.paused() or bg.foreground()))
        return {"batch": 100, "wait_ms": 60_000 if busy else 5_000, "yield": busy}


def _norm(p: str, win: bool) -> str:
    p = p.replace("\\", "/")
    return p.lower() if win else p


def _inflate(b64: str) -> bytes:
    d = zlib.decompressobj(-15)
    out = d.decompress(base64.b64decode(b64), MAX_INFLATE)
    if d.unconsumed_tail:
        raise ValueError("too_large")
    return out


class Remote:
    def __init__(self, ai: "AgentIngest"):
        self.ai, self.app, self.db = ai, ai.app, ai.db
        self.agent_db = getattr(ai, "agent_db", None) or ai.db
        self._scanners: dict[str, Scanner] = {}
        ing = getattr(self.app, "ingest", None)
        if ing is not None and hasattr(ing, "device_hooks"):
            ing.device_hooks["agent"] = self.device_ids

    def device_ids(self, source: str) -> list[str]:
        """这个工具（agent.<x>）在哪几台电脑上找到过会话：数据源页每台一行"""
        from . import agent_of

        agent = agent_of(source)
        return [nid for nid, mine in self._dict(self.db.kv_get(TOTALS_KEY)).items()
                if any(int((v or {}).get("files") or 0) > 0 for sid, v in (mine or {}).items() if (BY_ID.get(sid) and BY_ID[sid].agent == agent))]

    def on_for(self, agent: str, nid: str) -> bool:
        """这个工具在这台电脑上读不读：工具总开关 + 数据源页这台那一行的开关。受理依赖 ingest 服务是明确的启动依赖，
        缺服务不能解释成「这台机器已受理」。"""
        if not self.ai.agent_on(agent):
            return False
        ing = getattr(self.app, "ingest", None)
        if ing is None or not hasattr(ing, "device_on"):
            raise RuntimeError("agent_ingest 需要 ingest 服务（app.ingest）才能判断这台设备收不收")
        from . import source_id

        return bool(ing.device_on(source_id(f"agent:{agent}"), nid))

    # ---------- 设备 ----------
    @staticmethod
    def _dict(raw: str | None) -> dict:
        try:
            v = json.loads(raw or "{}")
        except ValueError:
            v = {}
        return v if isinstance(v, dict) else {}

    def device(self, nid: str) -> dict | None:
        return self._dict(self.db.kv_get(DEVICES_KEY)).get(nid)

    def scanner(self, nid: str) -> Scanner:
        dev = self.device(nid) or {}
        plat = PLATFORMS.get(dev.get("platform") or "", "mac")
        sc = self._scanners.get(nid)
        if sc is None or sc.plat != plat:
            sc = Scanner(self.agent_db, lambda rows, _p=dev.get("platform") or "macos", **kw: self.ai.accept(rows, platform=_p, **kw),
                         plat=plat, device_id=nid, enabled=self.ai.agent_on, prefix=f"node:{nid}:",
                         batch_masker=self.app.redactor.batch_masker, revision_db=self.db)
            self._scanners[nid] = sc
        return sc

    def roots_of(self, src: Source, dev: dict) -> list[str]:
        plat = PLATFORMS.get(dev.get("platform") or "", "mac")
        home = dev.get("home") or ""
        h = PureWindowsPath(home) if plat == "win" else PurePosixPath(home)
        env = {k: str(v) for k, v in (dev.get("env") or {}).items() if k in ENV_KEYS and isinstance(v, str) and v}
        out = []
        for r in roots(src, plat, h, env):  # type: ignore[arg-type]
            out.append(str(PureWindowsPath(str(r))) if plat == "win" else str(PurePosixPath(str(r))))
        return list(dict.fromkeys(out))

    def owns(self, src: Source, dev: dict, path: str) -> bool:
        """这条路径确实是发现表在那台机器上会产出的（不让客户端塞任意路径进水位表）"""
        win = dev.get("platform") == "windows"
        p = _norm(path, win)
        if "/../" in p or "\x00" in p:
            return False
        if not win:
            p = _mac_path_alias(p)
        for r in self.roots_of(src, dev):
            base = _norm(r, win).rstrip("/")
            if not win:
                base = _mac_path_alias(base)
            if src.fmt == "sqlite" and p == base:
                return True
            if src.fmt != "sqlite" and p.startswith(base + "/") and src.accepts(path, include_subagents=src.include_subagents):
                return True
        return False

    # ---------- plan ----------
    def plan(self, p: dict, nid: str) -> dict:
        plat = str(p.get("platform") or "")
        if plat not in PLATFORMS:
            raise ValueError(f"platform 取 {' / '.join(PLATFORMS)}")
        home = str(p.get("home") or "")
        if not home or len(home) > 512:
            raise ValueError("home 是那台机器上用户的家目录")
        env = {k: v for k, v in (p.get("env") or {}).items() if k in ENV_KEYS and isinstance(v, str) and len(v) < 1024}
        devs = self._dict(self.db.kv_get(DEVICES_KEY))
        dev = {"platform": plat, "home": home, "env": env, "at": time.time()}
        devs[nid] = dev
        self.db.kv_set(DEVICES_KEY, json.dumps(devs, ensure_ascii=False))
        self._scanners.pop(nid, None)
        self.forget_cleared()
        base = {"env_keys": ENV_KEYS, "limits": LIMITS, "advice": _advice(self.app)}
        if not self.ai.on():
            return {**base, "on": False, "reason": "module_disabled", "sources": []}
        if not self.ai.switched_on():
            return {**base, "on": False, "reason": "switched_off", "sources": []}
        if self.ai.local() and str(self.ai.h or local_home()) == home and PLATFORMS[plat] == ("win" if sys.platform == "win32" else "mac"):
            return {**base, "on": False, "reason": "core_reads_local", "sources": []}  # Core 就在这台机器上，自己读盘
        sc = self.scanner(nid)
        out = []
        for s in SOURCES:
            if not self.on_for(s.agent, nid):
                continue
            item: dict[str, Any] = {"id": s.id, "agent": s.agent, "name": s.name, "fmt": s.fmt, "roots": self.roots_of(s, dev), "match": s.match()}
            if s.fmt == "sqlite":
                item["sqlite"] = {r: sqlite_child.query(s.id, sc.sqlite_cursor(s, r)[0], LIMITS["sql_limit"]) for r in item["roots"]}
            else:
                item["lines"] = parse.line_rules(s.agent)
            out.append(item)
        return {**base, "on": True, "sources": out}

    # ---------- diff ----------
    def diff(self, p: dict, nid: str) -> dict:
        dev = self.device(nid)
        if dev is None:
            raise LookupError("先调 agents.ingest.plan")
        files = p.get("files") or []
        if not isinstance(files, list) or len(files) > LIMITS["diff_page"]:
            raise ValueError(f"files 是数组，单次最多 {LIMITS['diff_page']} 份")
        if isinstance(p.get("totals"), dict):
            self._totals(nid, dev, p["totals"])
        if not self.ai.switched_on():  # 总开关关着：这一轮什么都不要，也不告诉客户端任何文件已完成
            return {"want": [], "done": [], "advice": _advice(self.app)}
        sc = self.scanner(nid)
        want, done = [], []
        for f in files:
            src, path, size, mtime = self._file(f, dev)
            if src is None or not self.on_for(src.agent, nid):
                continue  # 停源 / 不是这台机器会产出的路径：既不要，也不是「已读完」
            if src.fmt == "sqlite":
                cur, _ = sc.sqlite_cursor(src, path)
                want.append({"source": src.id, "path": path, "query": sqlite_child.query(src.id, cur, LIMITS["sql_limit"])})
                continue
            row = sc._get(sc.prefix + path)
            whole, zst = src.fmt == "json", is_archive(path)  # .jsonl.zst / .jsonl.zstd 同一个判据（与 Core 本机读盘共用）
            st = (row.get("state") or {}) if row else {}
            # 老版本升级后已落盘水位可能缺失 usage_rounds（无 usage_ver 且无 usage_rounds）：放回 want 从头补读一次。
            needs_usage_backfill = bool(
                row
                and not row["error"]
                and not st.get("capped")
                and src.fmt in ("jsonl", "json")
                and parse.tracks_usage(src.agent)
                and not (isinstance(st.get("usage_rounds"), list) and st.get("usage_rounds"))
                and int(st.get("usage_ver") or 0) < parse.USAGE_VER
            )
            if row and row["size"] == size and abs(row["mtime"] - mtime) < 1e-3 and not needs_usage_backfill:
                # 只有 Core 已提交的这个版本才算完成（eof/capped/读完的水位）；错误和停源不算
                if zst and (st.get("eof") or st.get("capped") or (row["error"] and row["error"] != "too_large")):
                    done.append({"source": src.id, "path": path, "offset": row["offset"]})
                    continue
                if not zst and (row["offset"] >= size or (whole and st.get("eof")) or row["error"]):
                    done.append({"source": src.id, "path": path, "offset": row["offset"]})
                    continue
            if zst:
                if row and st.get("capped"):
                    done.append({"source": src.id, "path": path, "offset": row["offset"]})  # 按上限明确跳过，不伪装成已入库
                    continue
                want.append({"source": src.id, "path": path, "offset": 0 if needs_usage_backfill else (row["offset"] if row and row["error"] != "too_large" else 0)})
            elif whole:
                if size > min(LIMITS["whole_bytes"], scanner_limit("json_max_mb", 32)):
                    if not (row and row["error"] == "too_large" and row["size"] == size):
                        sc._diagnose(path, src, "too_large", size, mtime, settled=True)  # 明确策略跳过：不推进水位，但这一版不再重试
                    continue
                item = {"source": src.id, "path": path, "whole": True}
                if needs_usage_backfill:
                    item["offset"] = 0
                want.append(item)
            else:
                want.append({"source": src.id, "path": path, "offset": 0 if needs_usage_backfill else (row["offset"] if row and row["offset"] <= size else 0)})
        return {"want": want, "done": done, "advice": _advice(self.app)}

    def _file(self, f: Any, dev: dict) -> tuple[Source | None, str, int, float]:
        if not isinstance(f, dict):
            return None, "", 0, 0.0
        src, path = BY_ID.get(str(f.get("source") or "")), str(f.get("path") or "")
        try:
            size, mtime = int(f.get("size") or 0), float(f.get("mtime") or 0)
        except (TypeError, ValueError):
            return None, "", 0, 0.0
        if src is None or not path or size < 0 or not self.owns(src, dev, path):
            return None, "", 0, 0.0
        return src, path, size, mtime

    def _totals(self, nid: str, dev: dict, totals: dict) -> None:
        allt = self._dict(self.db.kv_get(TOTALS_KEY))
        mine = allt.get(nid) or {}
        ing = getattr(self.app, "ingest", None)
        from . import source_id

        for sid, v in totals.items():
            src = BY_ID.get(sid)
            if src is None or not isinstance(v, dict):
                continue
            try:
                n, oldest = int(v.get("files") or 0), float(v.get("oldest") or 0) or None
            except (TypeError, ValueError):
                continue
            mine[sid] = {"files": max(0, n), "oldest": oldest, "at": time.time()}
            if n > 0 and ing is not None and hasattr(ing, "register_source"):  # 这台机器上有这个工具：数据源页出这一行
                ing.register_source(source_id(f"agent:{src.agent}"), platform=dev["platform"], origin_kind="agent_runtime")
        allt[nid] = mine
        self.db.kv_set(TOTALS_KEY, json.dumps(allt, ensure_ascii=False))

    # ---------- push ----------
    def push(self, p: dict, nid: str) -> dict:
        dev = self.device(nid)
        if dev is None:
            raise LookupError("先调 agents.ingest.plan")
        files, dbs = p.get("files") or [], p.get("db") or []
        if not isinstance(files, list) or not isinstance(dbs, list) or len(files) > LIMITS["push_files"] or len(dbs) > 8:
            raise ValueError(f"files 最多 {LIMITS['push_files']} 份、db 最多 8 个")
        if not self.ai.switched_on():  # 总开关关着：不收，Core 这边的水位不动，开回来端上从原处重推
            return {"files": [], "db": [], "added": 0, "deferred": "switch_off", "advice": _advice(self.app)}
        sc = self.scanner(nid)
        added, out_f, out_d, touched = 0, [], [], set()
        for f in files:
            src, path, size, mtime = self._file(f, dev)
            if src is None or src.fmt == "sqlite" or not self.on_for(src.agent, nid):
                continue
            n, res, ok = self._push_file(sc, src, path, size, mtime, f)
            added += n
            out_f.append(res)
            if ok:  # 只有真提交了的才算这台机器有这个工具的摄取状态
                touched.add(src.agent)
        for d in dbs:
            src, path, size, mtime = self._file(d, dev)
            if src is None or src.fmt != "sqlite" or not self.on_for(src.agent, nid):
                continue
            n, res, ok = self._push_db(sc, src, path, size, mtime, d)
            added += n
            out_d.append(res)
            if ok:
                touched.add(src.agent)
        added += sc.close_idle()
        self._mark(touched, dev)
        return {"files": out_f, "db": out_d, "added": added, "advice": _advice(self.app)}

    def _push_file(self, sc: Scanner, src: Source, path: str, size: int, mtime: float, f: dict) -> tuple[int, dict, bool]:
        """一份文件：解析出的观察、解析状态、offset/size/mtime/closed 同一批提交，回执只报已提交到的进度。
        回 (新增条数, 回执, 这次是否已提交)。"""
        expected = sc.checkpoint(path)  # 解析前读到的已提交水位：并发比对按它，解析在副本上做
        cp = expected
        zst = is_archive(path)  # .jsonl.zst / .jsonl.zstd 同一个判据（与 Core 本机读盘共用）
        try:
            if src.fmt == "json":
                raw = _inflate(str(f.get("z") or ""))
                row0 = sc._get(sc.prefix + path)
                st0 = (row0.get("state") or {}) if row0 else {}
                if (row0 and not row0.get("error") and not st0.get("capped") and parse.tracks_usage(src.agent)
                        and not (isinstance(st0.get("usage_rounds"), list) and st0.get("usage_rounds"))
                        and int(st0.get("usage_ver") or 0) < parse.USAGE_VER):
                    # 整份 JSON 补读旧 usage_ver 水位：整份重新当新文档解析（重置 offset/state），
                    # 否则 consume_doc 会按旧 offset 跳过已有消息、usage_rounds 永远补不回来。
                    cp = {**expected, "offset": 0, "state": {}, "closed": False}
                rc = sc.consume_doc(src, path, json.loads(raw.decode("utf-8", "replace")), size, mtime, cp, expected=expected)
                return rc.added, _ack(path, rc, True), rc.committed
            start, end = int(f.get("offset") or 0), int(f.get("end") or 0)
            if start != cp["offset"]:
                if start != 0:  # 客户端按旧偏移读的：告诉它 Core 已提交到哪，从那里重读；不覆盖较新的状态
                    return 0, _ack(path, Receipt("stale", 0, cp), False), False
                cp = {**expected, "offset": 0, "state": {}, "closed": False}  # 客户端从头读（文件被重写 / 截短）：Core 也从头来
            if end < start or (not zst and end > size):
                raise ValueError("bad_range")
            eof = bool(f.get("eof")) if zst else None
            if zst and cp["offset"] >= scanner_limit("zst_inflate_max_mb", 1024):  # 解压后读到上限：按策略跳过，已提交到哪报哪
                st_next = {**cp["state"], "eof": True, "capped": True}
                rc = sc.commit_chunk(src, path, expected, [], {"size": size, "mtime": mtime, "offset": cp["offset"], "state": st_next, "closed": False},
                                     error="too_large")
                return rc.added, _ack(path, rc, True), rc.committed
            st_next = {**cp["state"], "eof": eof} if zst else cp["state"]
            rc = sc.consume_lines(src, path, _inflate(str(f.get("z") or "")) if f.get("z") else b"", end, size, mtime,
                                  {**cp, "state": st_next}, at_end=eof, expected=expected)
            return rc.added, _ack(path, rc, eof if zst else end >= size), rc.committed
        except (ValueError, zlib.error, UnicodeDecodeError) as e:
            sc._diagnose(path, src, f"{type(e).__name__}: {e}"[:300], size, mtime)  # 坏负载：只记错误，水位不动
            return 0, {"path": path, "offset": cp["offset"], "done": True, "error": "bad_payload"}, False

    def _push_db(self, sc: Scanner, src: Source, path: str, size: int, mtime: float, d: dict) -> tuple[int, dict, bool]:
        cur, skip = sc.sqlite_cursor(src, path)
        rows = d.get("rows")
        if d.get("error"):  # 客户端打不开 / 查询报错（锁、坏库、版本不认识）：记下，不推进
            rc, _ = sc.consume_rows(src, path, {"error": str(d["error"])[:300]}, size, mtime, cur)
            return 0, {"path": path, "more": False, "error": str(d["error"])[:120]}, False
        if not isinstance(rows, list) or len(rows) > LIMITS["sql_limit"] or (d.get("cursor") or {}) != cur:  # 按旧游标查的：给它新的这一批
            return 0, {"path": path, "more": True, "query": sqlite_child.query(src.id, cur, LIMITS["sql_limit"]), "deferred": "stale_cursor"}, False
        try:
            res = sqlite_child.convert(src.id, [r for r in rows if isinstance(r, list)], cur, LIMITS["sql_limit"], set(skip))
        except (TypeError, ValueError) as e:
            res = {"error": f"{type(e).__name__}: {e}"}
        rc, more = sc.consume_rows(src, path, res, size, mtime, cur)
        if not rc.committed:  # 停源 / stale：这一页没提交，别让端上以为还有下一批可读
            return 0, {"path": path, "more": False, "deferred": rc.reason or rc.status}, False
        nxt, _ = sc.sqlite_cursor(src, path)
        return rc.added, {"path": path, "more": more, "query": sqlite_child.query(src.id, nxt, LIMITS["sql_limit"])}, rc.committed

    def _mark(self, agents: set[str], dev: dict) -> None:
        """推过的工具在 ingest 水位里留个记号：水位为空（换了 Core、数据被重置）时 plan 据此把这台机器的读取进度也清掉、从头再读；整源删除（sources.forget）不清水位"""
        ing = getattr(self.app, "ingest", None)
        if ing is None or not hasattr(ing, "set_cursor"):
            return
        from . import source_id

        for a in agents:
            sid = source_id(f"agent:{a}")
            if ing.get_source(sid) is None:
                ing.register_source(sid, platform=dev["platform"], origin_kind="agent_runtime")
            if ing.get_source(sid)["cursor"] is None:
                ing.set_cursor(sid, {"remote": "1"})

    def forget_cleared(self) -> None:
        ing = getattr(self.app, "ingest", None)
        if ing is None or not hasattr(ing, "get_source"):
            return
        from .scanner import bump_data_revision
        from . import source_id

        removed_any = False
        for r in self.agent_db.all("SELECT DISTINCT agent FROM agent_ingest_files WHERE path LIKE 'node:%'"):
            row = ing.get_source(source_id(f"agent:{r['agent']}"))
            if row is not None and row["cursor"] is None:
                with self.agent_db.write() as c:
                    removed = c.execute(
                        "DELETE FROM agent_ingest_files WHERE agent=? AND path LIKE 'node:%'",
                        (r["agent"],)).rowcount
                    if removed:
                        removed_any = True
        if removed_any:
            bump_data_revision(self.db)

    # ---------- 进度 ----------
    def progress(self, agent: str, nid: str | None = None) -> dict:
        """nid 给了：只算这台电脑的；不给：所有设备合计——同一会话在几台电脑上各有一行（各读各的，不再照抄别的设备的进度），
        所以合计按会话号去重算一次，不翻倍"""
        return self.progress_many({(agent, nid)})[agent, nid]

    def progress_many(self, keys: set[tuple[str, str | None]]) -> dict:
        """每个范围（合计 / 一台设备）按 agent 一起查。合计和设备行共用各台剩余数。
        进度查询只走覆盖索引 ix_agent_ingest_files_progress，不扫含大 state JSON 的表页；
        节点前缀按字面区间 [node:<id>:, node:<id>;) 限定，设备 id 里的 % _ 不当通配符。"""
        sqlite_ids = tuple(src.id for src in SOURCES if src.fmt == "sqlite")
        marks = ",".join("?" * len(sqlite_ids)) or "''"
        sid = "CASE WHEN json_valid(state) THEN json_extract(state, '$.sid') END"
        first_ts = "CASE WHEN json_valid(state) THEN json_extract(state, '$.first_ts') END"
        more = "CASE WHEN json_valid(state) THEN state ->> '$.more' END"
        scopes: dict[str | None, list[str]] = {}
        out = {}
        for agent, nid in keys:
            scopes.setdefault(nid, []).append(agent)
            out[agent, nid] = {"sessions": 0, "oldest_at": None, "left": None, "reading": False}
        for nid, agents in scopes.items():
            count = "COUNT(*)" if nid else f"COUNT(DISTINCT COALESCE({sid}, path))"
            where = f"agent IN ({','.join('?' * len(agents))})" + (" AND path >= ? AND path < ?" if nid else "")
            node_args = ((f"node:{nid}:", f"node:{nid};") if nid else ())
            args = (*agents, *node_args, *sqlite_ids)
            for row in self.agent_db.all(f"SELECT agent, {count} AS n, MIN(COALESCE({first_ts}, mtime)) AS oldest "
                                   f"FROM agent_ingest_files WHERE {where} AND (observations > 0 OR closed = 1) "
                                   f"AND NOT (source_id IN ({marks}) AND path NOT LIKE '%#%') GROUP BY agent", args):
                out[row["agent"], nid].update(sessions=row["n"], oldest_at=float(row["oldest"]) if row["oldest"] else None)
            for row in self.agent_db.all(f"SELECT agent, {more} AS more FROM agent_ingest_files WHERE {where} AND path NOT LIKE '%#%' "
                                   f"AND source_id IN ({marks})", args):
                item = out[row["agent"], nid]
                item["reading"] = item["reading"] or bool(row["more"])

        for nid, mine in self._dict(self.db.kv_get(TOTALS_KEY)).items():
            totals: dict[str, int] = {}
            for sid_key, value in (mine or {}).items():
                src = BY_ID.get(sid_key)
                if src and src.fmt != "sqlite" and isinstance(value, dict) and ((src.agent, nid) in keys or (src.agent, None) in keys):
                    totals[src.agent] = totals.get(src.agent, 0) + int(value.get("files") or 0)
            if not any(totals.values()):
                continue
            files = {row["agent"]: row["n"] for row in self.agent_db.all(
                f"SELECT agent, COUNT(*) AS n FROM agent_ingest_files WHERE agent IN ({','.join('?' * len(totals))}) "
                f"AND path >= ? AND path < ? AND path NOT LIKE '%#%' "
                f"AND source_id NOT IN ({marks}) GROUP BY agent",
                (*tuple(totals), f"node:{nid}:", f"node:{nid};", *sqlite_ids))}
            for agent, total in totals.items():
                left = total - files.get(agent, 0)
                for scope in (nid, None):  # 同一家目录的两个节点剩下的是同一批会话，合计取最多的那台
                    item = out.get((agent, scope))
                    if item and left > (item["left"] or 0):
                        item.update(left=left, reading=True)
        return out

    def text(self, agent: str, nid: str | None = None) -> str | None:
        return self.progress_text(self.progress(agent, nid))

    def progress_text(self, p: dict) -> str | None:
        from ..base import locale

        en = locale.effective(self.app) == "en"
        n, left = p["sessions"], p["left"]
        day = self._day(p["oldest_at"], en) if p["oldest_at"] else None
        if not n:
            if left:
                return f"Found {left:,} sessions, reading from the newest" if en else f"找到 {left:,} 个会话，正在从最近的读起"
            return None
        if p["reading"]:
            tail = (f", about {left:,} left" if en else f"，还剩约 {left:,} 个") if left else ""
            return (f"Reading from newest to oldest: {n:,} sessions so far, back to {day}{tail}" if en
                    else f"正在从新往旧读：已读 {n:,} 个会话，读到 {day}{tail}")
        return f"Read {n:,} sessions, back to {day}" if en else f"已读 {n:,} 个会话，最早到 {day}"

    def _day(self, ts: float, en: bool) -> str:
        tz = getattr(getattr(self.app, "tasks", None), "tz", None)
        d = datetime.fromtimestamp(ts, tz)
        return f"{d:%b} {d.day}, {d.year}" if en else f"{d.year}年{d.month}月{d.day}日"


def session_of(path: str) -> str:
    """会话号：和 Scanner._fill_meta 同一条规则（文件名，通用文件名用上一级目录名）"""
    p = PurePosixPath(path.replace("\\", "/"))
    return p.parent.name if p.name in ("session.jsonl", "chat_history.jsonl", "wire.jsonl", "transcript.jsonl") else p.name.split(".")[0]


__all__ = ["Remote", "session_of", "LIMITS", "ENV_KEYS", "PLATFORMS"]
