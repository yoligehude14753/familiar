# 端上解析后的匿名会话计量聚合接收（agents.ingest.aggregate）与设备身份 HMAC secret。
# 目标：设备只上报匿名 session_key / 来源 / 年度 / 时间 / 人/子任务 / 回合 / 模型 / 逐轮 slices 与证据；
# 完整 generation 按 设备+来源+年度 原子替换 active 快照，未完成 generation 只暂存不激活；旧 generation 完成后清理。
# 存储走 kv（键前缀 agent_ingest.aggregate.），不新增表结构；同一 Core 的 identity secret 留在本机并只在 plan 中下发给已认证设备。
from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
import time
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .sources import BY_ID

SOURCE_IDS = frozenset(BY_ID)
DIMS = ("input", "cached_input", "cache_write", "output")
MAX_TOKENS = (1 << 53) - 1
MAX_SESSIONS = 500
MAX_SLICES = 1000
MAX_STRING = 256
MAX_KEY = 128
MAX_MODEL = 128
MAX_TIER = 64
MAX_REQUEST_BYTES = 4 * 1024 * 1024
COVERAGE_STATUSES = frozenset({"complete", "partial", "failed", "unsupported"})

SCOPE_PREFIX = "agent_ingest.aggregate.scope:"
GEN_PREFIX = "agent_ingest.aggregate.generation:"
META_PREFIX = "agent_ingest.aggregate.meta:"
SECRET_KEY = "agent_ingest.identity.secret"
TOMBSTONE_LIMIT = 64

# 顶层与嵌套对象的字段白名单：多余字段一律拒绝（正文 / 路径 / cwd / 标题 / 工具 / 原始 id 没有位置）。
TOP_FIELDS = frozenset({"device_id", "year", "timezone", "parser_version", "generation", "complete", "coverage", "sessions"})
COVERAGE_FIELDS = frozenset({"status", "source", "sources", "files", "sessions", "skipped", "errors",
                             "started_at", "finished_at", "reason"})
SESSION_FIELDS = frozenset({"session_key", "source", "started_at", "ended_at", "human", "turns", "model", "slices",
                            "estimated", "usage_missing"})
SLICE_FIELDS = frozenset({"replay_key", "model", "service_tier", "long_context", "usage", "evidence"})
USAGE_FIELDS = frozenset({"input", "cached_input", "cache_write", "output", "reasoning"})
EVIDENCE_FIELDS = frozenset({"reported", "derived", "conflicts"})
_SAFE_TOKEN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_SAFE_GENERATION = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


class ValidationError(ValueError):
    """请求不符合 aggregate contract：调用方转 bad_request。"""


def _is_int(v: Any) -> bool:
    return type(v) is int


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def _text(v: Any, path: str, *, max_len: int = MAX_STRING, allow_empty: bool = False) -> str:
    if not isinstance(v, str):
        raise ValidationError(f"参数 {path} 必须是字符串")
    if not allow_empty and not v:
        raise ValidationError(f"参数 {path} 不能为空")
    if len(v) > max_len:
        raise ValidationError(f"参数 {path} 太长（最多 {max_len} 字符）")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in v):
        raise ValidationError(f"参数 {path} 含控制字符")
    return v


def _keys(obj: Any, allowed: frozenset[str], required: frozenset[str], path: str) -> dict:
    if not isinstance(obj, dict):
        raise ValidationError(f"参数 {path} 必须是对象")
    bad = sorted(k for k in obj if not isinstance(k, str) or k not in allowed)
    if bad:
        raise ValidationError(f"参数 {path} 有额外字段：{'、'.join(map(str, bad))}")
    miss = sorted(k for k in required if k not in obj)
    if miss:
        raise ValidationError(f"参数 {path} 缺少字段：{'、'.join(miss)}")
    return obj


def _int_range(v: Any, path: str, lo: int, hi: int) -> int:
    if not _is_int(v):
        raise ValidationError(f"参数 {path} 必须是整数")
    if v < lo or v > hi:
        raise ValidationError(f"参数 {path} 超出范围 {lo}..{hi}")
    return v


def _num_nonneg(v: Any, path: str) -> float:
    if not _is_num(v) or float(v) < 0:
        raise ValidationError(f"参数 {path} 必须是非负数字")
    return float(v)


def _token(v: Any, path: str) -> int:
    if not _is_int(v):
        raise ValidationError(f"参数 {path} 必须是整数")
    if v < 0 or v > MAX_TOKENS:
        raise ValidationError(f"参数 {path} 超出范围 0..{MAX_TOKENS}")
    return v


def _dims(values: Any, path: str) -> list[str]:
    if not isinstance(values, list):
        raise ValidationError(f"参数 {path} 必须是数组")
    out: list[str] = []
    for item in values:
        if not isinstance(item, str) or item not in DIMS:
            raise ValidationError(f"参数 {path} 的维度只能是 {' / '.join(DIMS)}")
        if item in out:
            raise ValidationError(f"参数 {path} 有重复维度 {item}")
        out.append(item)
    return out


def _coverage(raw: Any, *, complete: bool) -> dict:
    doc = _keys(raw, COVERAGE_FIELDS, frozenset(), "coverage")
    status = doc.get("status", "complete" if complete else "partial")
    if not isinstance(status, str) or status not in COVERAGE_STATUSES:
        raise ValidationError(f"参数 coverage.status 只能是 {' / '.join(sorted(COVERAGE_STATUSES))}")
    if complete and status != "complete":
        raise ValidationError("complete=true 要求 coverage.status=complete")
    sources: list[str] = []
    if "source" in doc:
        single = doc["source"]
        if not isinstance(single, str) or single not in SOURCE_IDS:
            raise ValidationError("参数 coverage.source 只能是发现表 SOURCES 的 source id")
        sources.append(single)
    if "sources" in doc:
        if not isinstance(doc["sources"], list):
            raise ValidationError("参数 coverage.sources 必须是数组")
        seen_sources: set[str] = set()
        for item in doc["sources"]:
            if not isinstance(item, str) or item not in SOURCE_IDS:
                raise ValidationError("参数 coverage.sources 只能使用发现表 SOURCES 的 source id")
            if item in seen_sources:
                raise ValidationError("参数 coverage.sources 有重复 source")
            seen_sources.add(item)
            if item not in sources:
                sources.append(item)
    out: dict[str, Any] = {"status": status, "sources": sources}
    for key in ("files", "sessions", "skipped", "errors"):
        if key in doc:
            out[key] = _int_range(doc[key], f"coverage.{key}", 0, MAX_TOKENS)
    for key in ("started_at", "finished_at"):
        if key in doc:
            out[key] = _num_nonneg(doc[key], f"coverage.{key}")
    if "started_at" in out and "finished_at" in out and out["finished_at"] < out["started_at"]:
        raise ValidationError("参数 coverage.finished_at 不能早于 started_at")
    if "reason" in doc:
        out["reason"] = _text(doc["reason"], "coverage.reason", max_len=500, allow_empty=True)
    return out


def _evidence(raw: Any, path: str) -> dict:
    doc = _keys(raw, EVIDENCE_FIELDS, frozenset(), path)
    out = {}
    for key in ("reported", "derived", "conflicts"):
        out[key] = _dims(doc.get(key, []), f"{path}.{key}")
    return out


def _usage(raw: Any, path: str) -> dict:
    doc = _keys(raw, USAGE_FIELDS, frozenset(DIMS), path)
    out = {key: _token(doc[key], f"{path}.{key}") for key in DIMS}
    out["reasoning"] = _token(doc.get("reasoning", 0), f"{path}.reasoning")
    return out


def _slice(raw: Any, path: str) -> dict:
    doc = _keys(raw, SLICE_FIELDS, frozenset({"model", "service_tier", "long_context", "usage", "evidence"}), path)
    out: dict[str, Any] = {
        "model": _text(doc["model"], f"{path}.model", max_len=MAX_MODEL, allow_empty=True),
        "service_tier": _text(doc["service_tier"], f"{path}.service_tier", max_len=MAX_TIER, allow_empty=True),
        "long_context": doc["long_context"],
        "usage": _usage(doc["usage"], f"{path}.usage"),
        "evidence": _evidence(doc["evidence"], f"{path}.evidence"),
    }
    if type(out["long_context"]) is not bool:
        raise ValidationError(f"参数 {path}.long_context 必须是布尔值")
    if "replay_key" in doc:
        out["replay_key"] = _text(doc["replay_key"], f"{path}.replay_key", max_len=MAX_KEY)
        if not _SAFE_TOKEN.fullmatch(out["replay_key"]):
            raise ValidationError(f"参数 {path}.replay_key 必须是不透明安全标识")
    else:
        out["replay_key"] = ""
    return out


def _session(raw: Any, path: str) -> dict:
    doc = _keys(raw, SESSION_FIELDS, frozenset({"session_key", "source", "started_at", "ended_at", "human", "turns",
                                                "model", "slices"}), path)
    key = _text(doc["session_key"], f"{path}.session_key", max_len=MAX_KEY)
    if not _SAFE_TOKEN.fullmatch(key):
        raise ValidationError(f"参数 {path}.session_key 必须是不透明安全标识")
    source = doc["source"]
    if not isinstance(source, str) or source not in SOURCE_IDS:
        raise ValidationError(f"参数 {path}.source 只能是发现表 SOURCES 的 source id")
    started = _num_nonneg(doc["started_at"], f"{path}.started_at")
    ended = _num_nonneg(doc["ended_at"], f"{path}.ended_at")
    if ended < started:
        raise ValidationError(f"参数 {path}.ended_at 不能早于 started_at")
    if type(doc["human"]) is not bool:
        raise ValidationError(f"参数 {path}.human 必须是布尔值")
    turns = _int_range(doc["turns"], f"{path}.turns", 0, 10_000_000)
    model = _text(doc["model"], f"{path}.model", max_len=MAX_MODEL, allow_empty=True)
    if not isinstance(doc["slices"], list) or len(doc["slices"]) > MAX_SLICES:
        raise ValidationError(f"参数 {path}.slices 必须是数组，单会话最多 {MAX_SLICES} 条")
    slices = [_slice(item, f"{path}.slices[{i}]") for i, item in enumerate(doc["slices"])]
    estimated = doc.get("estimated", False)
    if type(estimated) is not bool:
        raise ValidationError(f"参数 {path}.estimated 必须是布尔值")
    usage_missing = _int_range(doc.get("usage_missing", 0), f"{path}.usage_missing", 0, 10_000_000)
    return {
        "session_key": key,
        "source": source,
        "started_at": started,
        "ended_at": ended,
        "human": doc["human"],
        "turns": turns,
        "model": model,
        "slices": slices,
        "estimated": estimated,
        "usage_missing": usage_missing,
    }


def validate_request(params: Any) -> dict:
    """严格校验并归一化 aggregate params；返回新 dict，不修改调用方对象。"""
    if not isinstance(params, dict):
        raise ValidationError("参数必须是对象")
    _keys(params, TOP_FIELDS, TOP_FIELDS, "params")
    try:
        raw_text = json.dumps(params, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"参数不是可序列化的有限 JSON：{exc}") from None
    if len(raw_text.encode("utf-8")) > MAX_REQUEST_BYTES:
        raise ValidationError(f"请求体太大（最多 {MAX_REQUEST_BYTES} 字节）")
    device_id = _text(params["device_id"], "device_id", max_len=MAX_KEY)
    year = _int_range(params["year"], "year", 1970, 9999)
    timezone_name = _text(params["timezone"], "timezone", max_len=128)
    try:
        ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValidationError("参数 timezone 不是可识别的 IANA 时区") from None
    parser_version = _text(params["parser_version"], "parser_version", max_len=MAX_TIER)
    generation = _text(params["generation"], "generation", max_len=MAX_KEY)
    if not _SAFE_GENERATION.fullmatch(generation):
        raise ValidationError("参数 generation 只能由字母、数字和 . _ : - 组成，最多 128 字符")
    if type(params["complete"]) is not bool:
        raise ValidationError("参数 complete 必须是布尔值")
    complete = params["complete"]
    coverage = _coverage(params["coverage"], complete=complete)
    sessions_raw = params["sessions"]
    if not isinstance(sessions_raw, list):
        raise ValidationError("参数 sessions 必须是数组")
    if len(sessions_raw) > MAX_SESSIONS:
        raise ValidationError(f"参数 sessions 单次最多 {MAX_SESSIONS} 条")
    sessions = [_session(item, f"sessions[{i}]") for i, item in enumerate(sessions_raw)]
    # 同一批里同一 source 的 session_key 不允许重复（重放同一个 key 请用幂等重发，不混成两条）
    seen: set[tuple[str, str]] = set()
    for i, item in enumerate(sessions):
        pair = (item["source"], item["session_key"])
        if pair in seen:
            raise ValidationError(f"参数 sessions[{i}] 与同批另一条 ({item['source']}, session_key) 重复")
        seen.add(pair)
    return {
        "device_id": device_id,
        "year": year,
        "timezone": timezone_name,
        "parser_version": parser_version,
        "generation": generation,
        "complete": complete,
        "coverage": coverage,
        "sessions": sessions,
    }


# ---------------------------------------------------------------- 本机 identity secret

def identity_secret(db) -> str:
    """本 Core 的身份 HMAC secret：首次生成后留在本机 kv，同一 Core 下所有已认证设备一致（跨设备同一会话能得同一匿名键）。"""
    return db.kv_get_or_set(SECRET_KEY, lambda: secrets.token_hex(32))


# ---------------------------------------------------------------- kv 文档存储

def _dump(doc: dict) -> str:
    return json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _load(raw: str | None, default: dict) -> dict:
    if not raw:
        return default
    try:
        doc = json.loads(raw)
    except (TypeError, ValueError):
        return default
    return doc if isinstance(doc, dict) else default


def _scope_key(device_id: str, year: int, source: str) -> str:
    return SCOPE_PREFIX + _key_hash(device_id, year, source)


def _key_hash(device_id: str, year: int, tail: str) -> str:
    return hashlib.sha256(f"{device_id}\0{int(year)}\0{tail}".encode("utf-8")).hexdigest()


def _empty_meta(device_id: str, year: int) -> dict:
    return {"v": 1, "device_id": device_id, "year": int(year), "seq": 0, "tombstones": {}}


def _load_meta(db, device_id: str, year: int) -> dict:
    doc = _load(db.kv_get(META_PREFIX + _key_hash(device_id, year, "meta")), {})
    if not isinstance(doc, dict) or not doc:
        return _empty_meta(device_id, year)
    out = _empty_meta(device_id, year)
    try:
        out["seq"] = max(0, int(doc.get("seq") or 0))
    except (TypeError, ValueError):
        out["seq"] = 0
    tombs = doc.get("tombstones")
    if isinstance(tombs, dict):
        out["tombstones"] = {str(k): v for k, v in tombs.items() if isinstance(v, dict)}
    return out


def _gen_seq(doc: dict | None) -> int:
    try:
        return max(0, int((doc or {}).get("seq") or 0))
    except (TypeError, ValueError):
        return 0


def _trim_tombstones(meta: dict) -> None:
    tombs = meta.get("tombstones")
    if not isinstance(tombs, dict) or len(tombs) <= TOMBSTONE_LIMIT:
        return
    keep = sorted(tombs.items(), key=lambda kv: int((kv[1] or {}).get("seq") or 0))[-TOMBSTONE_LIMIT:]
    meta["tombstones"] = dict(keep)


def _empty_scope(device_id: str, year: int, source: str) -> dict:
    return {
        "v": 1,
        "device_id": device_id,
        "year": int(year),
        "source": source,
        "active": {"generation": None, "parser_version": "", "timezone": "", "completed_at": None,
                   "coverage": {}, "sessions": {}},
        "staged": {},
    }


def _empty_generation(device_id: str, year: int, generation: str, parser_version: str,
                      timezone_name: str, now: float) -> dict:
    return {
        "v": 1,
        "device_id": device_id,
        "year": int(year),
        "generation": generation,
        "parser_version": parser_version,
        "timezone": timezone_name,
        "complete": False,
        "complete_digest": None,
        "coverage": {},
        "sources": [],
        "created_at": now,
        "updated_at": now,
        "completed_at": None,
    }


def _scan_scopes(db, device_id: str | None, year: int | None) -> list[tuple[str, dict]]:
    out = []
    for key, raw in db.kv_scan(SCOPE_PREFIX):
        doc = _load(raw, {})
        if not doc or "source" not in doc:
            continue
        if device_id is not None and doc.get("device_id") != device_id:
            continue
        if year is not None and doc.get("year") != year:
            continue
        out.append((key, doc))
    out.sort(key=lambda item: (str(item[1].get("device_id") or ""), int(item[1].get("year") or 0),
                               str(item[1].get("source") or "")))
    return out


def _scan_generations(db, device_id: str | None, year: int | None) -> list[tuple[str, dict]]:
    out = []
    for key, raw in db.kv_scan(GEN_PREFIX):
        doc = _load(raw, {})
        if not doc or "generation" not in doc:
            continue
        if device_id is not None and doc.get("device_id") != device_id:
            continue
        if year is not None and doc.get("year") != year:
            continue
        out.append((key, doc))
    out.sort(key=lambda item: (str(item[1].get("device_id") or ""), int(item[1].get("year") or 0),
                               str(item[1].get("generation") or "")))
    return out


def _digest(req: dict) -> str:
    canonical = {
        **req,
        "coverage": {**req["coverage"], "sources": sorted(req["coverage"]["sources"])},
        "sessions": sorted(req["sessions"], key=lambda s: (s["source"], s["session_key"])),
    }
    return hashlib.sha256(_dump(canonical).encode("utf-8")).hexdigest()


def _count_active(scopes: list[tuple[str, dict]]) -> int:
    return sum(len(((doc.get("active") or {}).get("sessions") or {})) for _, doc in scopes)


def _count_staged(scopes: list[tuple[str, dict]], generation: str) -> int:
    return sum(len((((doc.get("staged") or {}).get(generation) or {}).get("sessions") or {}))
               for _, doc in scopes)


def _active_generations(scopes: list[tuple[str, dict]]) -> dict[str, str | None]:
    return {str(doc.get("source")): (doc.get("active") or {}).get("generation") for _, doc in scopes}


def apply(db, params: dict, *, now: float | None = None, expected_device: str | None) -> dict:
    """受理一批 aggregate：校验 → 事务内暂存/切换 → 返回计数。完整 generation 按设备+来源+年度原子替换。"""
    from .scanner import bump_data_revision

    req = validate_request(params)
    device_id = req["device_id"]
    if expected_device is not None and device_id != expected_device:
        raise ValidationError("device_id 与当前认证设备不一致")
    year, generation, source_time = req["year"], req["generation"], req["timezone"]
    parser_version = req["parser_version"]
    complete = req["complete"]
    coverage = req["coverage"]
    sessions = req["sessions"]
    now = time.time() if now is None else float(now)
    digest = _digest(req)
    session_sources = {s["source"] for s in sessions}
    coverage_sources = set(coverage["sources"])
    by_source: dict[str, list[dict]] = {}
    for sess in sessions:
        by_source.setdefault(sess["source"], []).append(sess)

    with db.write() as c:
        gen_doc = _load(db.kv_get(GEN_PREFIX + _key_hash(device_id, year, generation)), {}) or None
        meta = _load_meta(db, device_id, year)
        tombstones = meta["tombstones"]
        if gen_doc is None and generation in tombstones:
            tomb = tombstones[generation]
            if tomb.get("complete") and tomb.get("digest") == digest:
                scopes = _scan_scopes(db, device_id, year)
                return {
                    "ok": True, "device_id": device_id, "year": year, "generation": generation,
                    "complete": True, "accepted": len(sessions), "added": 0, "staged": 0,
                    "active": _count_active(scopes), "sources": list(tomb.get("sources") or []),
                    "active_generations": _active_generations(scopes), "idempotent": True,
                }
            raise ValidationError("generation 已被更新的 generation 取代，旧 generation 不能复活")
        if gen_doc is None:
            gen_doc = _empty_generation(device_id, year, generation, parser_version, source_time, now)
            seq = int(meta.get("seq") or 0) + 1
            meta["seq"] = seq
            gen_doc["seq"] = seq
        else:
            seq = _gen_seq(gen_doc)
            if seq <= 0:
                seq = int(meta.get("seq") or 0) + 1
                meta["seq"] = seq
                gen_doc["seq"] = seq
            else:
                meta["seq"] = max(int(meta.get("seq") or 0), seq)
        if gen_doc.get("parser_version") != parser_version or gen_doc.get("timezone") != source_time:
            raise ValidationError("同一 generation 的 parser_version / timezone 必须保持一致")

        if complete:
            if gen_doc.get("complete"):
                if gen_doc.get("complete_digest") != digest:
                    raise ValidationError("generation 已完成，内容不同的重放不能覆盖")
                scopes = _scan_scopes(db, device_id, year)
                return {
                    "ok": True, "device_id": device_id, "year": year, "generation": generation,
                    "complete": True, "accepted": len(sessions), "added": 0, "staged": 0,
                    "active": _count_active(scopes), "sources": list(gen_doc.get("sources") or []),
                    "active_generations": _active_generations(scopes), "idempotent": True,
                }
            target_sources = sorted(set(gen_doc.get("sources") or []) | coverage_sources | session_sources)
            # 先把要改的 scope 全部读进内存；后面只往一个事务里写，任一校验失败整体回滚。
            scope_keys = {source: _scope_key(device_id, year, source) for source in set(target_sources) | session_sources}
            scopes: dict[str, dict] = {}
            for source in sorted(scope_keys):
                scopes[source] = _load(
                    db.kv_get(SCOPE_PREFIX + _key_hash(device_id, year, source)), {},
                ) or _empty_scope(device_id, year, source)
            for source in target_sources:
                old_active = (scopes.get(source) or {}).get("active") or {}
                if (old_active.get("generation") and old_active.get("generation") != generation
                        and int(old_active.get("seq") or 0) > seq):
                    raise ValidationError("旧 generation 不能覆盖更新的 active 快照")
            added = 0
            for source, items in by_source.items():
                scope = scopes[source]
                stage = (scope.get("staged") or {}).get(generation) or {
                    "parser_version": parser_version, "timezone": source_time,
                    "coverage": coverage, "updated_at": now, "sessions": {}}
                if stage.get("parser_version") != parser_version or stage.get("timezone") != source_time:
                    raise ValidationError("同一 generation 的 parser_version / timezone 必须保持一致")
                stored = stage.setdefault("sessions", {})
                for sess in items:
                    old = stored.get(sess["session_key"])
                    if old != sess:
                        added += 1
                    stored[sess["session_key"]] = sess
                stage["updated_at"] = now
                stage["coverage"] = coverage
                stage["seq"] = seq
                scope.setdefault("staged", {})[generation] = stage
            for source in target_sources:
                scope = scopes.get(source) or _empty_scope(device_id, year, source)
                stage = (scope.get("staged") or {}).get(generation) or {"sessions": {}}
                active_sessions = dict(stage.get("sessions") or {})
                scope["active"] = {
                    "generation": generation, "parser_version": parser_version, "timezone": source_time,
                    "completed_at": now, "coverage": coverage, "sessions": active_sessions, "seq": seq,
                }
                # 只清当前及更旧的 staged；比当前更新的暂存保留，不同来源的 scope 也不互相踩踏。
                stage_new: dict = {}
                for old_gen, old_stage in (scope.get("staged") or {}).items():
                    if old_gen == generation:
                        continue
                    if _gen_seq(old_stage if isinstance(old_stage, dict) else {}) > seq:
                        stage_new[old_gen] = old_stage
                scope["staged"] = stage_new
                scopes[source] = scope
            # 旧 generation 文档只删除既比当前旧、又不再被任何来源 active/staged 引用的；被别的来源用着的保留，
            # 更晚的 generation 绝不能被旧 complete 删掉。
            effective = {str(doc.get("source") or ""): doc for _, doc in _scan_scopes(db, device_id, year)}
            effective.update(scopes)
            referenced: set[str] = set()
            for doc in effective.values():
                act = doc.get("active") or {}
                if act.get("generation"):
                    referenced.add(str(act["generation"]))
                referenced.update(str(g) for g in (doc.get("staged") or {}))
            old_gens: list[tuple[str, str, dict]] = []
            for old_key, old_doc in _scan_generations(db, device_id, year):
                old_gen = str(old_doc.get("generation") or "")
                if not old_gen or old_gen == generation:
                    continue
                if _gen_seq(old_doc) >= seq or old_gen in referenced:
                    continue
                old_gens.append((old_key, old_gen, old_doc))
            # ---- 以下全部写库（同一 mem 状态已完整），事务提交即原子切换 ----
            for source, scope in scopes.items():
                db.kv_set_tx(c, _scope_key(device_id, year, source), _dump(scope))
            for old_key, old_gen, old_doc in old_gens:
                db.kv_del_tx(c, old_key)
                tombstones[old_gen] = {
                    "seq": _gen_seq(old_doc), "digest": old_doc.get("complete_digest"),
                    "sources": list(old_doc.get("sources") or []),
                    "complete": bool(old_doc.get("complete")), "completed_at": old_doc.get("completed_at"),
                }
            gen_doc.update({
                "parser_version": parser_version, "timezone": source_time, "complete": True,
                "complete_digest": digest, "coverage": coverage, "sources": target_sources,
                "updated_at": now, "completed_at": now, "seq": seq,
            })
            meta["tombstones"] = tombstones
            _trim_tombstones(meta)
            db.kv_set_tx(c, GEN_PREFIX + _key_hash(device_id, year, generation), _dump(gen_doc))
            db.kv_set_tx(c, META_PREFIX + _key_hash(device_id, year, "meta"), _dump(meta))
            bump_data_revision(db)
            all_scopes = _scan_scopes(db, device_id, year)
            return {
                "ok": True, "device_id": device_id, "year": year, "generation": generation,
                "complete": True, "accepted": len(sessions), "added": added, "staged": 0,
                "active": _count_active(all_scopes), "sources": target_sources,
                "active_generations": _active_generations(all_scopes), "idempotent": False,
            }

        if gen_doc.get("complete"):
            scopes = _scan_scopes(db, device_id, year)
            active = {(doc.get("source"), key): val
                      for _, doc in scopes
                      for key, val in ((doc.get("active") or {}).get("sessions") or {}).items()}
            if all(active.get((sess["source"], sess["session_key"])) == sess for sess in sessions):
                return {
                    "ok": True, "device_id": device_id, "year": year, "generation": generation,
                    "complete": True, "accepted": len(sessions), "added": 0, "staged": 0,
                    "active": _count_active(scopes), "sources": list(gen_doc.get("sources") or []),
                    "active_generations": _active_generations(scopes), "idempotent": True,
                }
            raise ValidationError("generation 已完成，不能再写 partial 批次")
        target_sources = sorted(set(gen_doc.get("sources") or []) | coverage_sources | session_sources)
        scope_keys = {source: _scope_key(device_id, year, source) for source in target_sources}
        scopes = {}
        for source in target_sources:
            scopes[source] = _load(
                db.kv_get(SCOPE_PREFIX + _key_hash(device_id, year, source)), {},
            ) or _empty_scope(device_id, year, source)
            old_active = scopes[source].get("active") or {}
            if (old_active.get("generation") and old_active.get("generation") != generation
                    and int(old_active.get("seq") or 0) > seq):
                raise ValidationError("旧 generation 不能覆盖更新的 active 快照")
        if not sessions:
            # 没有会话的 partial 心跳也要登记 parser/timezone/coverage/sources（覆盖源列表可空）
            gen_doc["sources"] = sorted(set(gen_doc.get("sources") or []) | coverage_sources)
            gen_doc["coverage"] = coverage
            gen_doc["updated_at"] = now
            gen_doc["seq"] = seq
            db.kv_set_tx(c, GEN_PREFIX + _key_hash(device_id, year, generation), _dump(gen_doc))
            db.kv_set_tx(c, META_PREFIX + _key_hash(device_id, year, "meta"), _dump(meta))
            bump_data_revision(db)
            scopes = _scan_scopes(db, device_id, year)
            return {
                "ok": True, "device_id": device_id, "year": year, "generation": generation,
                "complete": False, "accepted": 0, "added": 0,
                "staged": _count_staged(scopes, generation), "active": _count_active(scopes),
                "sources": list(gen_doc.get("sources") or []),
                "active_generations": _active_generations(scopes), "idempotent": False,
            }
        added = 0
        for source, items in by_source.items():
            scope = scopes[source]
            stage = (scope.get("staged") or {}).get(generation) or {
                "parser_version": parser_version, "timezone": source_time,
                "coverage": coverage, "updated_at": now, "sessions": {}}
            if stage.get("parser_version") != parser_version or stage.get("timezone") != source_time:
                raise ValidationError("同一 generation 的 parser_version / timezone 必须保持一致")
            stored = stage.setdefault("sessions", {})
            for sess in items:
                old = stored.get(sess["session_key"])
                if old != sess:
                    added += 1
                stored[sess["session_key"]] = sess
            stage["updated_at"] = now
            stage["coverage"] = coverage
            stage["seq"] = seq
            scope.setdefault("staged", {})[generation] = stage
        gen_doc.update({
            "parser_version": parser_version, "timezone": source_time, "complete": False,
            "complete_digest": None, "coverage": coverage, "sources": target_sources, "updated_at": now,
            "seq": seq,
        })
        for source, scope in scopes.items():
            db.kv_set_tx(c, scope_keys[source], _dump(scope))
        db.kv_set_tx(c, GEN_PREFIX + _key_hash(device_id, year, generation), _dump(gen_doc))
        db.kv_set_tx(c, META_PREFIX + _key_hash(device_id, year, "meta"), _dump(meta))
        bump_data_revision(db)
        all_scopes = _scan_scopes(db, device_id, year)
        return {
            "ok": True, "device_id": device_id, "year": year, "generation": generation,
            "complete": False, "accepted": len(sessions), "added": added,
            "staged": _count_staged(all_scopes, generation), "active": _count_active(all_scopes),
            "sources": target_sources, "active_generations": _active_generations(all_scopes),
            "idempotent": False,
        }


# ---------------------------------------------------------------- 查询辅助（测试 / 汇总）

def device_keys(db, device_id: str) -> list[str]:
    """这台设备相关的 aggregate 键（scope / generation / meta）：设备清除 plan 与 execute 共用，按值里的 device_id 认。"""
    out: list[str] = []
    for key, raw in db.kv_scan("agent_ingest.aggregate."):
        doc = _load(raw, {})
        if doc and str(doc.get("device_id") or "") == device_id:
            out.append(key)
    return sorted(out)


def purge_device_keys(db, keys: list[str]) -> int:
    """删掉 plan 里点名的 aggregate 键，删完把数据版本加一（在释放锁之后调用，pam.db 单库内无 ABBA）。"""
    from .scanner import bump_data_revision

    n = 0
    for k in keys:
        if db.kv_get("agent_ingest.aggregate." + str(k)[len("agent_ingest.aggregate."):]) is not None:
            db.kv_del("agent_ingest.aggregate." + str(k)[len("agent_ingest.aggregate."):])
            n += 1
    if n:
        bump_data_revision(db)
    return n


def purge_device(db, device_id: str) -> int:
    return purge_device_keys(db, device_keys(db, device_id))


def active_sessions(db, *, year: int | None = None, source: str | None,
                    device_id: str | None, dedup: bool = True) -> list[dict]:
    """读取 active 快照。dedup=True 时跨设备按 (year, source, session_key) 取一份，且同会话内按 replay_key 去掉重复切片。"""
    rows: list[tuple[str, dict]] = []
    for _key, doc in _scan_scopes(db, device_id, year):
        if source is not None and doc.get("source") != source:
            continue
        active = doc.get("active") or {}
        if not active.get("generation"):
            continue
        dev = str(doc.get("device_id") or "")
        for item in (active.get("sessions") or {}).values():
            if isinstance(item, dict):
                rows.append((dev, item))
    rows.sort(key=lambda pair: (pair[1].get("source") or "", pair[1].get("session_key") or "", pair[0]))
    if not dedup:
        return [{**dict(row), "device_id": dev} for dev, row in rows]
    chosen: dict[tuple, tuple[str, dict]] = {}
    for dev, row in rows:
        key = (row.get("source"), row.get("session_key"))
        prev = chosen.get(key)
        if prev is None or dev > prev[0]:
            chosen[key] = (dev, row)
    out = []
    seen_slices: set[str] = set()
    for key in sorted(chosen):
        dev, src_row = chosen[key]
        row = dict(src_row)
        row["device_id"] = dev
        kept = []
        for sl in row.get("slices") or []:
            rk = sl.get("replay_key")
            if rk and rk in seen_slices:
                continue
            if rk:
                seen_slices.add(rk)
            kept.append(sl)
        row["slices"] = kept
        out.append(row)
    return out


def active_summary(db, *, year: int | None = None, source: str | None) -> dict:
    rows = active_sessions(db, year=year, source=source, device_id=None, dedup=True)
    tokens = {key: 0 for key in (*DIMS, "reasoning", "total")}
    estimated = missing = 0
    for row in rows:
        if row.get("estimated"):
            estimated += 1
        if int(row.get("usage_missing") or 0) > 0:
            missing += 1
        for sl in row.get("slices") or []:
            usage = sl.get("usage") or {}
            for key in DIMS:
                tokens[key] += int(usage.get(key) or 0)
            tokens["reasoning"] += int(usage.get("reasoning") or 0)
    tokens["total"] = tokens["input"] + tokens["cached_input"] + tokens["cache_write"] + tokens["output"]
    return {"sessions": len(rows), "tokens": tokens,
            "estimated_sessions": estimated, "usage_missing_sessions": missing}


def generations(db, *, device_id: str | None, year: int | None = None) -> list[dict]:
    return [doc for _key, doc in _scan_generations(db, device_id, year)]


def staged_count(db, device_id: str, year: int, generation: str) -> int:
    scopes = [(k, d) for k, d in _scan_scopes(db, device_id, year)
              if ((d.get("staged") or {}).get(generation))]
    return _count_staged(scopes, generation)


def watermark(db, *, year: int) -> str:
    """该年度已生效 active aggregate 的轻量水位指纹（用于年报缓存失效判断，只读不写）。"""
    parts: list[str] = []
    for _key, doc in _scan_scopes(db, None, year):
        active = doc.get("active")
        if not isinstance(active, dict) or not active.get("generation"):
            continue
        dev = str(doc.get("device_id") or "")
        src = str(doc.get("source") or "")
        gen = str(active.get("generation") or "")
        done_at = active.get("completed_at") or 0
        parts.append(f"{dev}:{src}:{gen}:{done_at}")
    parts.sort()
    return "|".join(parts)
