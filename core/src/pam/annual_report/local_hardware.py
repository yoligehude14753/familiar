"""只读汇总本机实际执行的推理任务，供年报硬件卡使用。
宿主调用 collect_local_hardware，离线读取调用 collect_from_data_dir。
只依赖硬件快照、已配置的来源和 usage，不读取密钥文件。
"""
from __future__ import annotations

import json
import logging
import sqlite3
import tomllib
from collections import Counter
from contextlib import closing, nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote

from ..model import compute_kind
from ..model.compute_kind import is_verified_local_platform_provider as _is_verified_local_platform_provider
from ..runtime import capabilities
from . import census, hardware_v3

log = logging.getLogger(__name__)
_LOCAL_ENGINES = {"strata", "llamacpp", "llama.cpp", "ollama", "vllm", "sglang", "lmstudio", "tgi"}


def _machine(root: Path) -> dict | None:
    hardware = capabilities.host_hardware(root)
    if not hardware:
        return None
    gpus = hardware.get("gpus") or []
    if gpus:
        names = Counter(hardware_v3._clean_model(gpu.get("name")) for gpu in gpus)
        model = " + ".join(f"{n}× {name}" if n > 1 else name for name, n in names.items() if name)
    else:
        model = hardware_v3._clean_model(hardware.get("chip"), chip=True)
    if not model or hardware_v3._mentions_machine(model, hardware):
        return None
    machine = {
        "device_model": model,
        "gpu_count": len(gpus),
        "vram_total_gb": sum(hardware_v3._as_float(gpu.get("vram_total_gb")) for gpu in gpus),
        "ram_total_gb": hardware_v3._as_float(hardware.get("ram_total_gb")),
        "unified_memory": bool(hardware.get("unified_memory")),
    }
    machine["device_form"] = hardware_v3._device_form(machine)
    return machine


def _source_items(db: Any) -> list:
    if isinstance(db, sqlite3.Connection):
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='kv'").fetchone():
            return []
        row = db.execute("SELECT value FROM kv WHERE key=?", ("models.sources",)).fetchone()
        raw = row[0] if row else None
    else:
        try:
            raw = db.kv_get("models.sources") if callable(getattr(db, "kv_get", None)) else None
        except sqlite3.OperationalError as exc:
            if str(exc) != "no such table: kv":
                raise
            return []
    if raw is None:
        return []
    doc = json.loads(raw)
    if not isinstance(doc, dict) or not isinstance(doc.get("items", []), list):
        raise ValueError("invalid models.sources")
    return doc.get("items", [])


def _platform_match(model: str, names: set[str], wildcard: bool) -> bool:
    # 与 Provider.serves 一致，平台通配符不覆盖用户来源的专属别名。
    return model in names or (wildcard and bool(model) and not model.startswith("src:"))


def _sources(providers: list | tuple, db: Any) -> tuple[set[str], bool, dict[str, set[str]], dict[str, float]]:
    platform_local_models, remote_platform_models = set(), set()
    verified_local_platform_names: dict[str, set[str]] = {}
    local_wildcard = remote_platform_wildcard = has_non_local_platform = False
    own_min_ts: dict[str, float] = {}
    items = [item for item in _source_items(db) if isinstance(item, dict)]
    # 运行时 Provider 是保存记录的投影，没有归属变更时间，不能覆盖原记录的限制。
    saved_ids = {item.get("id") or item.get("source_id") for item in items}
    candidates = [(p, False) for p in providers]
    candidates.extend((item, True) for item in items)
    for index, (raw, saved) in enumerate(candidates):
        if isinstance(raw, dict):
            prov = SimpleNamespace(**raw)
            prov.token_file = raw.get("token_file") or None
            if not saved and not raw.get("name"):
                prov.name = f"p{index}"  # 与 config.load_config 生成的来源名一致
        else:
            prov = raw
        models = getattr(prov, "models", None) or []
        if saved or getattr(prov, "user", False):
            endpoint = compute_kind.direct_local_endpoint(prov)
            if endpoint is None:
                continue
            url, _ = endpoint
            kind = str(getattr(prov, "engine_kind", "") or getattr(prov, "engine", "")).strip().lower()
            engine = kind in _LOCAL_ENGINES and (
                getattr(prov, "engine_confirmed", False) or compute_kind._engine_facts_evidence(prov))
            if not (engine or compute_kind._managed_local_marker(url)):
                continue
            # 显式 0 表示从未变更归属。只有缺少该字段的旧编辑记录才以测试时间为界。
            changed_at = hardware_v3._as_float(getattr(prov, "attribution_changed_at", 0))
            if not hasattr(prov, "attribution_changed_at") and hardware_v3._as_int(getattr(prov, "rev", None)) > 1:
                changed_at = hardware_v3._as_float(getattr(prov, "tested_at", None))
                if changed_at <= 0:
                    continue
            min_ts = max(0.0, changed_at) / 1000.0
            sid = getattr(prov, "id", None) or getattr(prov, "source_id", None)
            ids = {sid} if sid else set()
            if not saved:
                ids.update(m[4:] for m in models if isinstance(m, str) and m.startswith("src:") and m[4:])
                name = getattr(prov, "name", "")
                if name.startswith("user:") and "#" in name:
                    ids.add(name.rsplit("#", 1)[1])
                ids -= saved_ids
            own_min_ts.update(dict.fromkeys(ids, min_ts))
            continue

        # 旧平台账本只保留模型名。别名或上游名有歧义时，不能据此认定本机执行。
        upstream = getattr(prov, "upstream", None) or {}
        if not isinstance(upstream, dict) or not isinstance(models, (list, tuple, set)):
            raise ValueError("invalid provider model mapping")
        names = set(models)
        if isinstance(raw, dict) and not models:  # 与配置加载时省略 models 的默认值一致
            names.add("*")
        if _is_verified_local_platform_provider(prov):
            local_wildcard |= "*" in names
            served = names | {model for alias, model in upstream.items() if _platform_match(alias, names, "*" in names)}
            platform_local_models.update(served - {"*"})
            if name := str(getattr(prov, "name", "") or "").strip():
                verified_local_platform_names[name] = served
        else:
            has_non_local_platform = True
            names.update(upstream.values())
            remote_platform_wildcard |= "*" in names
            remote_platform_models.update(names)
    if remote_platform_wildcard:
        return set(), False, verified_local_platform_names, own_min_ts
    platform_local_models -= remote_platform_models
    return platform_local_models, local_wildcard and not has_non_local_platform, verified_local_platform_names, own_min_ts


def _collect(db: Any, providers: list | tuple, root: Path, year: int | None, timezone_name: str | None) -> dict | None:
    platform, wildcard, verified_local_platform_names, own_min_ts = _sources(providers, db)
    if not (platform or wildcard or verified_local_platform_names or own_min_ts):
        return None
    zone, _ = census._zone(timezone_name)
    # 旧版只读库尚无明细列。仅在名字可能被本机配置重新使用时读取记账时的判定。
    if isinstance(db, sqlite3.Connection):
        columns = {r[1] for r in db.execute("PRAGMA table_info(usage)")}
    else:
        columns = db.table_columns("usage") if hasattr(db, "table_columns") else ()
    details = "CASE WHEN source_id LIKE 'platform:%' THEN usage_details_json END" if "usage_details_json" in columns else "NULL"
    sql = (f"SELECT ts, dur_ms, kind, source, source_id, model, {details} AS details FROM usage "
           "WHERE dur_ms > 0 AND ts IS NOT NULL AND source IN ('platform', 'own') "
           "AND (status IS NULL OR status != 'failed') "
           "AND (kind IS NULL OR kind NOT LIKE 'annual_report.%')")
    args: tuple = ()
    if year is not None:
        year_lo, year_hi = census._year_bounds(year, zone)
        sql += " AND ts > ? AND (ts - dur_ms / 1000.0) < ?"
        args = (year_lo, year_hi)
    if isinstance(db, sqlite3.Connection):
        cursor = db.cursor()
        cursor.row_factory = sqlite3.Row
        rows = cursor.execute(sql, args)
    else:
        rows = db.all(sql, args)

    intervals = []
    counts = Counter()
    for row in rows:
        model = row["model"]
        # ts 是完成时间，执行来源在请求开始时已经选定，跨越修改时刻的旧调用不能算到新来源。
        end = row["ts"]
        start = end - row["dur_ms"] / 1000.0
        if row["source"] == "platform":
            sid = row["source_id"]
            if sid in (None, "", "platform"):
                if not _platform_match(model, platform, wildcard):
                    continue
            elif isinstance(sid, str) and sid.startswith("platform:"):
                served = verified_local_platform_names.get(sid.removeprefix("platform:"))
                if not served or not _platform_match(model, served, "*" in served):
                    continue
                if row["details"]:
                    recorded = json.loads(row["details"])
                    if not isinstance(recorded, dict) or recorded.get("platform_local") is False:
                        continue
            else:
                continue
        elif row["source"] == "own":
            sid = row["source_id"]
            if not sid and isinstance(model, str) and model.startswith("src:"):
                sid = model[4:]
            if sid not in own_min_ts or start < own_min_ts[sid]:
                continue
        else:
            continue
        if year is not None:
            start, end = max(start, year_lo), min(end, year_hi)
        if end <= start:
            continue
        intervals.append((start, end))
        counts[hardware_v3._task_bucket(row["kind"])] += 1

    hours, merged = hardware_v3._interval_hours(intervals)
    if not merged:
        return None
    dates = hardware_v3._interval_days(merged, zone)
    first, last = min(dates), max(dates)
    span = first if first == last else f"{first} ~ {last}"
    machine = _machine(root)
    if not machine:
        return None
    kind, count = hardware_v3._top_task(counts)
    zh, en = hardware_v3._TASK_LABELS[kind]
    return {
        "verified": True, "device_model": machine["device_model"], "device_form": machine["device_form"],
        "stats_range": span, "active_days": len(dates), "dedup_gpu_hours": hours,
        "task_count": len(intervals), "top_task_kind": kind, "top_task_label": zh,
        "top_task_label_en": en, "top_task_count": count, "merged_intervals": len(merged),
        "detected_machine": machine,
    }


def collect_from_data_dir(data_dir: Path | str, *, cfg: Any = None, db: Any = None,
                          year: int | None = None, timezone_name: str | None = None,
                          lang: str = "zh") -> dict | None:
    """读取已有配置和使用记录。调用方传入的连接由调用方管理，摘要同时带中英文标签。"""
    root = Path(data_dir)
    if db is not None and not isinstance(db, sqlite3.Connection) and not callable(getattr(db, "all", None)):
        return None
    try:
        if cfg is None:
            path = root / "config.toml"
            cfg = tomllib.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        providers = cfg.get("providers", []) if isinstance(cfg, dict) else getattr(cfg, "providers", None)
        if not isinstance(providers, (list, tuple)):
            raise ValueError("invalid providers")
        if db is None:
            path = root / "pam.db"
            if not path.is_file():
                return None
            uri = f"file:{quote(path.absolute().as_posix(), safe='/:')}?mode=ro"
            # 已关闭的 WAL 库以静态快照打开，避免 SQLite 为只读查询新建日志和共享内存。
            if not (root / "pam.db-wal").is_file():
                uri += "&immutable=1"
            elif not (root / "pam.db-shm").is_file():
                return None
            source = closing(sqlite3.connect(uri, uri=True))
        else:
            source = nullcontext(db)
        with source as reader:
            return _collect(reader, providers, root, year, timezone_name)
    except FileNotFoundError:
        return None
    except (OSError, sqlite3.DatabaseError, sqlite3.InterfaceError, RuntimeError, ValueError, TypeError, OverflowError) as exc:
        if isinstance(exc, sqlite3.OperationalError) and str(exc) == "no such table: usage":
            return None
        log.warning("年报读取本机推理记录失败（%s）", type(exc).__name__)
        return None


def collect_local_hardware(app: Any, *, year: int | None = None, timezone_name: str | None = None,
                           lang: str = "zh") -> dict | None:
    cfg = getattr(app, "cfg", None)
    root = getattr(cfg, "data_dir", None)
    db = getattr(app, "db", None)
    if not root or getattr(cfg, "providers", None) is None or db is None:
        return None
    return collect_from_data_dir(root, cfg=cfg, db=db,
                                 year=year, timezone_name=timezone_name, lang=lang)
