# 本地解析 worker 骨架：桌面端用本机 Python 经 stdin/stdout JSON 调用，复用 agent_ingest.parse 与 annual_report.parsers。
# 输出的只有匿名会话计量（HMAC 后的 session_key / replay_key、来源、年度时区、覆盖状态、逐轮用量与证据）；
# 原文、路径、cwd、标题、工具名、原始会话/消息 id 一律留在本机，不进 stdout，也不上传 Core。
# CLI：python -m pam.agent_ingest.local_worker [--schema]；stdin 支持单个 JSON 对象或 JSONL 多条请求。
from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

if __package__:
    from . import parse as ingest_parse
    from .sources import BY_ID
else:  # 直接当脚本执行时补包路径
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from pam.agent_ingest import parse as ingest_parse  # type: ignore[no-redef]
    from pam.agent_ingest.sources import BY_ID  # type: ignore[no-redef]

PROTOCOL_VERSION = 1
DIMS = ("input", "cached_input", "cache_write", "output")
MAX_TOKENS = (1 << 53) - 1
MAX_AGGREGATE_SESSIONS = 500
MAX_SLICES = 1000
SCAN_FIELDS = frozenset({"op", "protocol_version", "identity_secret", "home", "year", "timezone",
                         "sources", "blocked", "parser_version"})
SCHEMA_FIELDS = frozenset({"op", "protocol_version"})


class WorkerError(ValueError):
    """worker 请求 / 环境不合法；CLI 回 ok:false 错误对象。"""


def parser_version() -> str:
    """解析口径版本：annual_report census 口径 + scan_cache schema（只用于聚合版本标记，不是协议版本）。"""
    return _default_parser_version()


def _default_parser_version() -> str:
    try:
        from ..annual_report.census import CENSUS_VERSION
        from ..annual_report.scan_cache import CACHE_SCHEMA
        return f"annual_report-{CENSUS_VERSION}/scan_cache-{CACHE_SCHEMA}/local_worker-{PROTOCOL_VERSION}"
    except ImportError:
        return f"local_worker-{PROTOCOL_VERSION}"


def schema() -> dict:
    """确定 schema：供 Mac/Windows 对齐 stdin/stdout 与 aggregate payload。"""
    return {
        "protocol_version": PROTOCOL_VERSION,
        "transport": "stdin/stdout JSON：单对象或每行一条 JSONL；stdout 每请求回一行 JSON",
        "parser_version": parser_version(),
        "source_ids": sorted(BY_ID),
        "ingest_parse_agents": sorted(ingest_parse.LINE_PARSERS),
        "ops": {
            "scan": {
                "request_fields": {
                    "op": {"type": "str", "required": True, "const": "scan"},
                    "protocol_version": {"type": "int", "required": False, "const": PROTOCOL_VERSION},
                    "identity_secret": {"type": "str", "required": True, "min_len": 16, "max_len": 256},
                    "home": {"type": "str", "required": True, "max_len": 1024},
                    "year": {"type": "int", "required": True, "min": 1970, "max": 9999},
                    "timezone": {"type": "str", "required": True, "max_len": 128, "format": "IANA timezone"},
                    "sources": {"type": "list[str]", "required": False, "items": "source_ids", "default": "all source_ids"},
                    "blocked": {"type": "list[str]", "required": False, "default": []},
                    "parser_version": {"type": "str", "required": False, "max_len": 64},
                },
                "response": {
                    "protocol_version": "1", "ok": "bool", "op": "scan",
                    "result": {
                        "year": "int", "timezone": "str", "parser_version": "str",
                        "coverage": "coverage", "sessions": "list[session]",
                    },
                },
            },
            "schema": {"request_fields": {"op": "schema", "protocol_version": "optional 1"}},
        },
        "aggregate_request_schema": {
            "params": ["device_id", "year", "timezone", "parser_version", "generation", "complete", "coverage", "sessions"],
            "extra_fields": "rejected",
            "limits": {"max_sessions": MAX_AGGREGATE_SESSIONS, "max_request_bytes": 4 * 1024 * 1024},
            "coverage": {
                "required": [], "allowed": ["status", "sources", "files", "sessions", "skipped", "errors",
                                             "started_at", "finished_at", "reason"],
                "status": ["complete", "partial", "failed", "unsupported"],
                "sources": "unique SOURCES ids",
            },
            "session": {
                "required": ["session_key", "source", "started_at", "ended_at", "human", "turns", "model", "slices"],
                "optional": ["estimated", "usage_missing"],
                "fields": {
                    "session_key": "opaque HMAC digest (worker emits 64 hex)",
                    "source": "SOURCES id",
                    "started_at": "epoch seconds number >= 0",
                    "ended_at": "epoch seconds number >= started_at",
                    "human": "bool (false = subtask / spawned)",
                    "turns": "int >= 0",
                    "model": "str <= 128",
                    "slices": "list[slice] <= %d" % MAX_SLICES,
                    "estimated": "bool (default false)",
                    "usage_missing": "int >= 0 (default 0; missing usage receipts)",
                },
            },
            "slice": {
                "required": ["model", "service_tier", "long_context", "usage", "evidence"],
                "optional": ["replay_key"],
                "fields": {
                    "replay_key": "opaque HMAC digest (worker emits 64 hex)",
                    "model": "str <= 128",
                    "service_tier": "str <= 64",
                    "long_context": "bool",
                    "usage": {"required": list(DIMS), "optional": ["reasoning"], "type": "int 0..2^53-1"},
                    "evidence": {"required": ["reported", "derived", "conflicts"], "items": list(DIMS)},
                },
            },
            "session_schema": {
                "fields": {
                    "session_key": "str", "source": "str", "started_at": "number", "ended_at": "number",
                    "human": "bool", "turns": "int", "model": "str", "slices": "list",
                    "estimated": "bool", "usage_missing": "int",
                }
            },
        },
        "session_schema": {
            "fields": {
                "session_key": "str", "source": "str", "started_at": "number", "ended_at": "number",
                "human": "bool", "turns": "int", "model": "str", "slices": "list",
                "estimated": "bool", "usage_missing": "int",
            }
        },
        "limits": {
            "max_slices": MAX_SLICES, "max_tokens": MAX_TOKENS,
            "max_string": 256, "max_key": 128, "max_request_bytes": 4 * 1024 * 1024,
        },
        "forbidden_fields": ["text", "transcript", "path", "cwd", "title", "tool", "raw_session_id",
                             "session_id", "project", "user_texts", "user_times", "activity_cwds"],
    }


def _hmac_hex(secret: str, *parts: Any) -> str:
    msg = "\0".join("" if p is None else str(p) for p in parts).encode("utf-8")
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def _zone(timezone_name: str):
    try:
        return ZoneInfo(timezone_name), timezone_name
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise WorkerError("timezone 不是可识别的 IANA 时区") from None


def _clean_dims(values: Any) -> list[str]:
    if not values:
        return []
    return [d for d in DIMS if d in set(values)]


def _safe_count(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        try:
            value = int(value or 0)
        except (TypeError, ValueError):
            value = 0
    return max(0, min(MAX_TOKENS, int(value)))


def _export_slice(sess, sl, *, secret: str, source: str, year: int, session_key: str, index: int) -> dict:
    usage = sl.usage
    ev = usage.evidence
    evidence = {
        "reported": _clean_dims(getattr(ev, "reported", ()) if ev else ()),
        "derived": _clean_dims(getattr(ev, "derived", ()) if ev else ()),
        "conflicts": _clean_dims(getattr(ev, "conflicts", ()) if ev else ()),
    }
    model = str(getattr(sl, "model", "") or "")
    tier = str(getattr(sl, "service_tier", "") or "")
    long_context = bool(getattr(sl, "long_context", False))
    usage_doc = {
        "input": _safe_count(getattr(usage, "input", 0)),
        "cached_input": _safe_count(getattr(usage, "cached_input", 0)),
        "cache_write": _safe_count(getattr(usage, "cache_write", 0)),
        "output": _safe_count(getattr(usage, "output", 0)),
        "reasoning": _safe_count(getattr(usage, "reasoning", 0)),
    }
    raw_replay = str(getattr(sl, "replay_key", "") or "")
    if raw_replay:
        replay_key = _hmac_hex(secret, "replay", source, year, raw_replay)
    else:
        fallback = json.dumps({"usage": usage_doc, "evidence": evidence, "long_context": long_context},
                              ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        replay_key = _hmac_hex(secret, "replay", source, year, session_key, index, model, tier, fallback)
    return {
        "replay_key": replay_key,
        "model": model[:128],
        "service_tier": tier[:64],
        "long_context": long_context,
        "usage": usage_doc,
        "evidence": evidence,
    }


def scan_local(home: Path | str, *, year: int, timezone: str, identity_secret: str,
               sources: list[str] | None = None, blocked: list[str] | tuple[str, ...] = (),
               parser_version: str | None = None) -> dict:
    """扫描指定合成/本机 home，输出 aggregate-ready 的匿名 payload 片段（year/timezone/parser_version/coverage/sessions）。"""
    if isinstance(year, bool) or not isinstance(year, int) or not 1970 <= year <= 9999:
        raise WorkerError("year 必须是 1970..9999 的整数")
    zone, tz_name = _zone(str(timezone or ""))
    if not isinstance(identity_secret, str) or not 16 <= len(identity_secret) <= 256:
        raise WorkerError("identity_secret 必须是 16..256 字符的字符串")
    base = Path(str(home or "")).expanduser()
    if not str(home or "") or not base.is_dir():
        raise WorkerError("home 必须是存在的目录")
    if sources is None:
        allowed = sorted(BY_ID)
    else:
        if not isinstance(sources, list) or any(not isinstance(s, str) or s not in BY_ID for s in sources):
            raise WorkerError("sources 只能是发现表 SOURCES 的 id 数组")
        if len(set(sources)) != len(sources):
            raise WorkerError("sources 有重复项")
        allowed = sorted(sources)
    if not isinstance(blocked, (list, tuple)) or any(not isinstance(x, str) or not x or len(x) > 1024 for x in blocked):
        raise WorkerError("blocked 必须是路径字符串数组")
    if parser_version is not None:
        if not isinstance(parser_version, str) or not 1 <= len(parser_version) <= 64:
            raise WorkerError("parser_version 必须是 1..64 字符的字符串")
        version = parser_version
    else:
        version = _default_parser_version()

    from ..annual_report.parsers import iter_files, parse_file_with_status
    from ..annual_report.parsers.common import capture_parse_errors

    since = datetime(year, 1, 1, tzinfo=zone).timestamp()
    until = datetime(year + 1, 1, 1, tzinfo=zone).timestamp()
    allowed_ids = frozenset(allowed)
    with capture_parse_errors() as discovery:
        files = list(iter_files(base, since=since, until=until, blocked=tuple(blocked),
                                all_off=False, pin_home=True, only_source_ids=allowed_ids))
    parsed = []
    file_count = 0
    error_count = int(discovery.get("discovery_errors") or 0)
    for src, path in files:
        if getattr(src, "id", "") not in BY_ID or src.id not in allowed:
            continue
        # 发现表和 annual_report.parsers 按 physical Source.id 一一对应。
        file_count += 1
        rows, failed = parse_file_with_status(src, path, year=year, tz=zone)
        if failed:
            error_count += 1
        for sess in rows:
            if getattr(sess, "source", "") in BY_ID and sess.source in allowed:
                parsed.append(sess)
    # 同一 source + 原始会话 id 可能因 cwd 拆分出多条 Session；用确定序号区分而不泄露原始 id。
    groups: dict[tuple[str, str], list] = {}
    for sess in parsed:
        raw_id = str(getattr(sess, "session_id", "") or "") or str(getattr(sess, "path", "") or "")
        groups.setdefault((sess.source, raw_id), []).append(sess)
    exported: dict[str, dict] = {}
    for (source, raw_id), items in sorted(groups.items()):
        items.sort(key=lambda s: (float(getattr(s, "started_at", 0) or 0), float(getattr(s, "ended_at", 0) or 0),
                                  str(getattr(s, "cwd", "") or ""), str(getattr(s, "path", "") or "")))
        multi = len(items) > 1
        for ordinal, sess in enumerate(items):
            suffix = str(ordinal) if multi else ""
            session_key = _hmac_hex(identity_secret, "session", source, year, raw_id, suffix)
            raw_slices = list(getattr(sess, "slices", ()) or ())
            slices = [_export_slice(sess, sl, secret=identity_secret, source=source, year=year,
                                    session_key=session_key, index=i)
                      for i, sl in enumerate(raw_slices)]
            ev_estimated = any(
                getattr(getattr(getattr(sl, "usage", None), "evidence", None), "estimated", False)
                for sl in raw_slices
            )
            kept = slices[:MAX_SLICES]
            dropped = max(0, len(slices) - len(kept))
            missing = max(0, int(getattr(sess, "usage_missing", 0) or 0)) + dropped
            doc = {
                "session_key": session_key,
                "source": source,
                "started_at": float(getattr(sess, "started_at", 0) or 0),
                "ended_at": float(getattr(sess, "ended_at", 0) or 0),
                "human": bool(getattr(sess, "human", True)),
                "turns": max(0, int(getattr(sess, "turns", 0) or 0)),
                "model": str(getattr(sess, "model", "") or "")[:128],
                "slices": kept,
                "estimated": bool(getattr(sess, "estimated", False) or ev_estimated),
                "usage_missing": missing,
            }
            if doc["ended_at"] < doc["started_at"]:
                doc["ended_at"] = doc["started_at"]
            exported[session_key] = doc
    # scan 输出全量匿名会话；客户端按 aggregate 单次请求上限分批上传，coverage.sessions 记录全量计数。
    sessions = [exported[k] for k in sorted(exported, key=lambda k: (exported[k]["source"], k))]
    coverage = {
        "status": "partial" if error_count else "complete",
        "sources": allowed,
        "files": file_count,
        "sessions": len(sessions),
        "skipped": error_count,
        "errors": error_count,
    }
    return {"year": year, "timezone": tz_name, "parser_version": version,
            "coverage": coverage, "sessions": sessions}


def handle_request(req: Any) -> dict:
    """处理一条已解析的 JSON 请求，返回一条响应对象（不向 stdout 打印）。"""
    if not isinstance(req, dict):
        raise WorkerError("请求必须是 JSON 对象")
    op = req.get("op")
    if not isinstance(op, str) or op not in ("scan", "schema"):
        raise WorkerError("op 只能是 scan / schema")
    allowed = SCAN_FIELDS if op == "scan" else SCHEMA_FIELDS
    bad = sorted(k for k in req if not isinstance(k, str) or k not in allowed)
    if bad:
        raise WorkerError(f"请求有额外字段：{'、'.join(map(str, bad))}")
    if "protocol_version" in req and req["protocol_version"] != PROTOCOL_VERSION:
        raise WorkerError(f"protocol_version 只支持 {PROTOCOL_VERSION}")
    if op == "schema":
        return {"protocol_version": PROTOCOL_VERSION, "ok": True, "op": "schema", "result": schema()}
    for field in ("identity_secret", "home", "year", "timezone"):
        if field not in req or req[field] is None:
            raise WorkerError(f"缺少字段：{field}")
    result = scan_local(
        req["home"], year=req["year"], timezone=req["timezone"],
        identity_secret=req["identity_secret"], sources=req.get("sources"),
        blocked=req.get("blocked", ()), parser_version=req.get("parser_version"),
    )
    return {"protocol_version": PROTOCOL_VERSION, "ok": True, "op": "scan", "result": result}


def _dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _error(code: str, message: str) -> dict:
    return {"protocol_version": PROTOCOL_VERSION, "ok": False,
            "error": {"code": code, "message": str(message)[:300]}}


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in ("--schema",):
        sys.stdout.write(json.dumps(schema(), ensure_ascii=False, sort_keys=True, indent=2) + "\n")
        return 0
    if any(a in ("-h", "--help") for a in args):
        sys.stdout.write("usage: python -m pam.agent_ingest.local_worker [--schema]\nstdin: JSON object or JSONL {op: scan, ...}\n")
        return 0
    if args:
        sys.stderr.write(f"未知参数：{' '.join(args)}\n")
        return 2
    text = sys.stdin.read()
    if not text.strip():
        sys.stdout.write(_dump(_error("bad_request", "stdin 为空")) + "\n")
        return 2
    requests: list[Any]
    try:
        single = json.loads(text)
    except ValueError:
        requests = []
        for line in text.splitlines():
            if not line.strip():
                continue
            try:
                requests.append(json.loads(line))
            except ValueError:
                sys.stdout.write(_dump(_error("bad_request", "JSON 解析失败")) + "\n")
                return 2
    else:
        requests = single if isinstance(single, list) else [single]
    rc = 0
    for req in requests:
        try:
            out = handle_request(req)
        except (WorkerError, ValueError, TypeError, OSError) as exc:
            out = _error("bad_request", str(exc))
            rc = 2
        sys.stdout.write(_dump(out) + "\n")
        sys.stdout.flush()
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
