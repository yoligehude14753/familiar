# 唯一「逻辑 Agent 读取策略」。
#
# 为什么要有它：历史上读取权限分散在 `ingest_sources.read_enabled`（数据源页）与
# `agent_ingest.settings.agents.<agent>`（AI 会话设置）两处，而且同一逻辑 Agent 可能对应多个物理 parser
# （Cursor：jsonl transcript = `cursor`，IDE 聊天库 = `cursor_db`）。两边各读各的就会出现关掉一个入口、
# 另一个入口或年报仍放行，或者两处矛盾时靠 updated_at / 默认值猜优先级。
#
# 本模块只做四件事：
#   1. 把两处旧输入按确定性规则归一成一个逻辑决定：显式 canonical 决定优先（授权直读 / 关闭不读）；
#      旧输入之间内部状态不一致或读取失败时保守排除（read=false），不再制造需要用户确认的冲突状态；
#   2. 可确定旧配置在 AgentIngest 装配时迁移进 kv `agent_ingest.read_policy`，迁移幂等；新装没有显式输入时不写条目
#      （逻辑默认仍为读，保持 D5）；
#   3. 显式设置（sources.set / agents.ingest.set / enable）一次性写入策略 + 旧 settings 镜像 + 所有已有物理
#      parser 行；不删历史观察、原始文件或扫描游标；
#   4. 纯函数评估供年报读取：不写库（familiar_context 的只读约束不能破）。
from __future__ import annotations

import json
import sqlite3
import time
from typing import Any, Iterable

from .sources import AGENTS, AGENT_PARSERS, BY_ID, SOURCE_ALIAS

SETTINGS_KEY = "agent_ingest.settings"
POLICY_KEY = "agent_ingest.read_policy"
POLICY_VERSION = 1

_RESOLVED = ("resolved", "migrated")
_UNRESOLVED_STATUSES = ("conflict", "needs_confirmation", "unresolved")
_BLOCKED = ("blocked",)


def ingest_source_ids(agent: str) -> tuple[str, ...]:
    """逻辑 Agent 在旧 ingest_sources 表里可能出现的所有 source id（含历史裸行、别名与每个物理 parser）。"""
    names = {f"agent.{agent}", agent}
    alias = SOURCE_ALIAS.get(agent)
    if alias:
        names.update((f"agent.{alias}", alias))
    for parser_id in AGENT_PARSERS.get(agent, ()):
        names.update((f"agent.{parser_id}", parser_id))
    return tuple(sorted(names))


def agent_for_source(source: str) -> str | None:
    """ingest_sources.source → 逻辑 Agent；不是 agent 来源返回 None。"""
    if not isinstance(source, str) or not source.strip():
        return None
    raw = source.strip()
    x = raw.split(".", 1)[1] if raw.startswith("agent.") else raw
    if x in AGENTS:
        return x
    for logical, alias in SOURCE_ALIAS.items():
        if x == alias:
            return logical
    src = BY_ID.get(x)
    if src is not None and src.agent in AGENTS:
        return src.agent
    return None


def _entry(read: bool, status: str, reason: str, inputs: dict[str, Any]) -> dict[str, Any]:
    return {"read": bool(read), "status": status, "reason": reason, "inputs": inputs}


def _public(decision: dict[str, Any]) -> dict[str, Any]:
    return dict(decision)


def _blocked(agent: str, reason: str, inputs: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"agent": agent, "read": False, "status": "blocked", "reason": reason,
            "inputs": inputs if isinstance(inputs, dict) else {"ingest_sources": {}, "agent_settings": None}}


def _read_policy_doc(raw: str | None) -> tuple[dict[str, Any] | None, str | None]:
    """KV 原文 → 策略文档；不存在返回 (None, None)，损坏返回 (None, reason)。"""
    if raw is None or raw == "":
        return None, None
    try:
        doc = json.loads(raw)
    except (TypeError, ValueError):
        return None, "policy_unreadable"
    if not isinstance(doc, dict) or doc.get("version") != POLICY_VERSION or not isinstance(doc.get("agents"), dict):
        return None, "policy_unreadable"
    return doc, None


def _settings_signal(raw: str | None, agent: str) -> tuple[bool | None, str | None]:
    """旧 `agent_ingest.settings` 原文 → (这个 agent 的显式布尔值或 None, 错误原因)。"""
    if raw is None or raw == "":
        return None, None
    try:
        doc = json.loads(raw)
    except (TypeError, ValueError):
        return None, "agent_settings_unreadable"
    if not isinstance(doc, dict):
        return None, "agent_settings_unreadable"
    if "agents" not in doc or doc.get("agents") is None:
        return None, None
    agents = doc.get("agents")
    if not isinstance(agents, dict):
        return None, "agent_settings_unreadable"
    if agent not in agents:
        return None, None
    value = agents[agent]
    if isinstance(value, bool):
        return value, None
    if isinstance(value, int) and value in (0, 1):
        return bool(value), None
    return None, "agent_settings_unreadable"


def _source_rows(agent: str, rows: Iterable[dict]) -> tuple[dict[str, bool], str | None]:
    wanted = set(ingest_source_ids(agent))
    found: dict[str, bool] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        sid = str(row.get("source") or "")
        if sid not in wanted:
            continue
        value = row.get("read_enabled")
        if isinstance(value, bool):
            found[sid] = value
        elif isinstance(value, int) and value in (0, 1):
            found[sid] = bool(value)
        else:
            return {}, "ingest_source_unreadable"
    return dict(sorted(found.items())), None


def _decide(agent: str, canonical_raw: str | None, settings_raw: str | None,
            rows: Iterable[dict]) -> dict[str, Any]:
    doc, policy_problem = _read_policy_doc(canonical_raw)
    if policy_problem:
        return _blocked(agent, policy_problem)
    rows = list(rows)
    explicit = doc is not None and agent in doc["agents"]
    if explicit:
        raw_entry = doc["agents"][agent]
        if not isinstance(raw_entry, dict):
            return _blocked(agent, "policy_entry_unreadable")
        canonical_status = str(raw_entry.get("status") or "")
        canonical_reason = str(raw_entry.get("reason") or "")
        value = raw_entry.get("read")
        stored_inputs = raw_entry.get("inputs") if isinstance(raw_entry.get("inputs"), dict) else None
        if canonical_status in _RESOLVED:
            if not isinstance(value, bool):
                return _blocked(agent, "policy_entry_unreadable", stored_inputs)
            # 用户经既有设置入口留下的明确决定是唯一真源：旧镜像 / 异常历史行不能反过来要求确认。
            return {"agent": agent, "read": value, "status": canonical_status,
                    "reason": canonical_reason or canonical_status,
                    "inputs": _mirror_inputs(agent, settings_raw, rows)}
        if canonical_status in _BLOCKED:
            return _blocked(agent, canonical_reason or "policy_blocked", stored_inputs)
        if canonical_status in _UNRESOLVED_STATUSES:
            reason = canonical_reason if canonical_reason and canonical_reason != "needs_confirmation" else "policy_state_unresolved"
            return _blocked(agent, reason, _mirror_inputs(agent, settings_raw, rows))
        return _blocked(agent, "policy_entry_unreadable", stored_inputs)
    new_sig, settings_problem = _settings_signal(settings_raw, agent)
    if settings_problem:
        return _blocked(agent, settings_problem, {"ingest_sources": {}, "agent_settings": None})
    row_map, row_problem = _source_rows(agent, rows)
    if row_problem:
        return _blocked(agent, row_problem, {"ingest_sources": {}, "agent_settings": new_sig})
    inputs = {"ingest_sources": row_map, "agent_settings": new_sig}
    row_values = set(row_map.values())
    if len(row_values) > 1:
        return _blocked(agent, "sources_disagree", inputs)
    row_sig = next(iter(row_values)) if row_values else None

    signals: set[bool] = set()
    if row_sig is not None:
        signals.add(row_sig)
    if new_sig is not None:
        signals.add(new_sig)
    if len(signals) > 1:
        return _blocked(agent, "source_signals_disagree", inputs)
    if not signals:
        return {"agent": agent, "read": True, "status": "default", "reason": "default_enabled", "inputs": inputs}
    value = next(iter(signals))
    return {"agent": agent, "read": value, "status": "migrated", "reason": "unified_value", "inputs": inputs}


def _mirror_inputs(agent: str, settings_raw: str | None, rows: Iterable[dict]) -> dict[str, Any]:
    """显式 canonical 决定优先时，旧镜像即使损坏或互相矛盾也只用于诊断，不能推翻用户明确设置。"""
    try:
        new_sig, _ = _settings_signal(settings_raw, agent)
    except (TypeError, ValueError):
        new_sig = None
    try:
        row_map, _ = _source_rows(agent, rows)
    except (TypeError, ValueError):
        row_map = {}
    return {"ingest_sources": row_map, "agent_settings": new_sig}


def evaluate_all(canonical_raw: str | None, settings_raw: str | None,
                 rows: Iterable[dict]) -> dict[str, dict[str, Any]]:
    rows = list(rows)
    return {agent: _decide(agent, canonical_raw, settings_raw, rows) for agent in AGENTS}


def _kv_raw(db: Any, key: str) -> str | None:
    getter = getattr(db, "kv_get", None)
    if callable(getter):
        return getter(key)
    fn = getattr(db, "all", None)
    if not callable(fn):
        return None
    try:
        rows = fn("SELECT value FROM kv WHERE key=?", (key,))
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return None
        raise
    return str(rows[0]["value"]) if rows and isinstance(rows[0], dict) and rows[0].get("value") is not None else None


def _source_table(db: Any) -> str:
    try:
        have = {r.get("name") for r in (getattr(db, "all", lambda *a, **k: [])("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('ingest_sources','agent_ingest_sources')") or [])}
        if isinstance(have, set) and "agent_ingest_sources" in have and "ingest_sources" not in have:
            return "agent_ingest_sources"
    except (sqlite3.DatabaseError, AttributeError, TypeError):
        pass
    return "ingest_sources"


def _ingest_rows(db: Any, sources_db: Any = None) -> list[dict]:
    out: dict[str, dict] = {}
    for d in ([db] if sources_db is None or sources_db is db else [db, sources_db]):
        fn = getattr(d, "all", None)
        if not callable(fn):
            continue
        table = _source_table(d)
        try:
            rows = fn(f"SELECT source, read_enabled FROM {table} ORDER BY source")
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                continue
            raise
        for r in rows or []:
            if isinstance(r, dict) and r.get("source") is not None:
                out[str(r["source"])] = dict(r)
    return [out[k] for k in sorted(out)]


def _ingest_rows_for(db: Any, agent: str, sources_db: Any = None) -> list[dict]:
    """单 agent 的旧行快照（采集 / 模型输入热路径用，不整表扫）。"""
    wanted = ingest_source_ids(agent)
    marks = ",".join("?" * len(wanted))
    out: dict[str, dict] = {}
    for d in ([db] if sources_db is None or sources_db is db else [db, sources_db]):
        fn = getattr(d, "all", None)
        if not callable(fn):
            continue
        table = _source_table(d)
        try:
            rows = fn(f"SELECT source, read_enabled FROM {table} WHERE source IN ({marks}) ORDER BY source", wanted)
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                continue
            raise
        for r in rows or []:
            if isinstance(r, dict) and r.get("source") is not None:
                out[str(r["source"])] = dict(r)
    return [out[k] for k in sorted(out)]


def evaluate_db(db: Any, rows: Iterable[dict] | None = None, *, sources_db: Any = None) -> dict[str, dict[str, Any]]:
    """纯读取评估（不写库）：供年报 / 设置状态 / 采集运行时共同使用。sources_db：agent 源行所在的 agent_sessions.db。"""
    canonical_raw = _kv_raw(db, POLICY_KEY)
    settings_raw = _kv_raw(db, SETTINGS_KEY)
    if rows is None:
        source_rows = _ingest_rows(db, sources_db)
    else:
        source_rows = list(rows)
        # app.ingest.sources() 把 read_enabled 归一成 bool；异常历史行若原值不是 0/1，年报需用原始值判坏并保守排除，
        # 不能因为上游的 bool(...) 把坏行当成明确授权。
        malformed: dict[str, Any] = {}
        for raw in _ingest_rows(db, sources_db):
            value = raw.get("read_enabled")
            if not isinstance(value, bool) and not (isinstance(value, int) and value in (0, 1)):
                malformed[str(raw.get("source") or "")] = value
        if malformed:
            source_rows = [{**r, "read_enabled": malformed[str(r.get("source") or "")]}
                           if str(r.get("source") or "") in malformed else r for r in source_rows]
    return evaluate_all(canonical_raw, settings_raw, source_rows)


def safe_evaluate_agent(db: Any, agent: str, *, sources_db: Any = None) -> dict[str, Any]:
    try:
        canonical_raw = _kv_raw(db, POLICY_KEY)
        settings_raw = _kv_raw(db, SETTINGS_KEY)
        return _decide(agent, canonical_raw, settings_raw, _ingest_rows_for(db, agent, sources_db))
    except (sqlite3.DatabaseError, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        return _blocked(agent, "policy_unreadable")


def safe_evaluate_db(db: Any, rows: Iterable[dict] | None = None, *, sources_db: Any = None) -> dict[str, dict[str, Any]]:
    """采集运行时用：读不到就整批 fail-closed，不因策略表损坏放行。"""
    try:
        return evaluate_db(db, rows, sources_db=sources_db)
    except (sqlite3.DatabaseError, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        return {agent: _blocked(agent, "policy_unreadable") for agent in AGENTS}


def public_decision(db: Any, agent: str, *, sources_db: Any = None) -> dict[str, Any]:
    return _public(safe_evaluate_agent(db, agent, sources_db=sources_db))


def effective_read(db: Any, agent: str, *, sources_db: Any = None) -> bool:
    return bool(safe_evaluate_agent(db, agent, sources_db=sources_db)["read"])


def migrate(db: Any, *, sources_db: Any = None) -> int:
    """把可确定配置幂等迁进唯一策略；历史上未决/冲突条目规范成保守排除的 blocked。
    已经是 canonical 且决定未变的条目一个字节都不改。返回实际改动的 agent 数。"""
    canonical_raw = _kv_raw(db, POLICY_KEY)
    settings_raw = _kv_raw(db, SETTINGS_KEY)
    source_rows = _ingest_rows(db, sources_db)
    doc, problem = _read_policy_doc(canonical_raw)
    if problem:
        return 0  # 保留损坏原文，评估侧 fail-closed；显式设置才会修复
    if doc is None:
        doc = {"version": POLICY_VERSION, "agents": {}}
    agents = dict(doc["agents"])
    policy_changed = 0
    decisions = evaluate_all(canonical_raw, settings_raw, source_rows)
    for agent, decision in decisions.items():
        existing = agents.get(agent)
        if isinstance(existing, dict):
            old_status = existing.get("status")
            if old_status in _UNRESOLVED_STATUSES:
                reason = decision.get("reason") or "policy_state_unresolved"
                if reason == "needs_confirmation":
                    reason = "policy_state_unresolved"
                proposed = _entry(False, "blocked", reason, decision.get("inputs") or {})
                if existing != proposed:
                    agents[agent] = proposed
                    policy_changed += 1
                continue
            if decision["status"] != "migrated":
                continue
            if old_status in ("resolved", "migrated") and decision["status"] in ("resolved", "migrated") \
                    and existing.get("read") is decision["read"]:
                continue  # 决定未变：运行期新登记的同值镜像行不触发重写，保证迁移幂等
        elif decision["status"] != "migrated":
            continue
        proposed = _entry(decision["read"], decision["status"], decision["reason"], decision["inputs"])
        if existing != proposed:
            agents[agent] = proposed
            policy_changed += 1

    row_updates: list[tuple[int, str]] = []
    settings_doc: dict[str, Any] | None = None
    settings_dirty = False
    if settings_raw is None or settings_raw == "":
        settings_doc = {"agents": {}}
    else:
        try:
            parsed = json.loads(settings_raw)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, dict):
            settings_doc = dict(parsed)
            amap = settings_doc.get("agents")
            settings_doc["agents"] = dict(amap) if isinstance(amap, dict) else {}

    for agent, decision in decisions.items():
        if decision.get("status") not in _RESOLVED or not isinstance(decision.get("read"), bool):
            continue
        target = int(decision["read"])
        wanted = set(ingest_source_ids(agent))
        for row in source_rows:
            sid = str(row.get("source") or "")
            if sid not in wanted:
                continue
            old = row.get("read_enabled")
            try:
                same = int(old) == target
            except (TypeError, ValueError):
                same = False
            if not same:
                row_updates.append((target, sid))
        if settings_doc is not None:
            m = settings_doc["agents"]
            old = m.get(agent)
            same = isinstance(old, bool) and old == decision["read"]
            if not same:
                m[agent] = decision["read"]
                settings_dirty = True

    if not policy_changed and not row_updates and not settings_dirty:
        return 0
    _write_source_updates(db, sources_db, row_updates)
    with db.write() as c:
        if settings_dirty and settings_doc is not None:
            db.kv_set_tx(c, SETTINGS_KEY, json.dumps(settings_doc, ensure_ascii=False))
        if policy_changed:
            db.kv_set_tx(c, POLICY_KEY, json.dumps({"version": POLICY_VERSION, "agents": agents}, ensure_ascii=False, sort_keys=True))
    return policy_changed


def _write_source_updates(db: Any, sources_db: Any, updates: list[tuple[int, str]], sync: list[tuple[int, str]] | None = None,
                          sync_enabled: int | None = None, touched: list[str] | None = None) -> list[str]:
    """把 read_enabled（以及可选的 sync_enabled）更新写到 pam.db / agent_sessions.db 对应的来源表；返回碰到的 source 列表。"""
    stamp = time.time()
    touched_out: list[str] = []
    agent_updates = [(t, sid) for t, sid in updates if str(sid).startswith("agent.") or str(sid) in AGENTS or agent_for_source(sid) is not None]
    family = [(t, sid) for t, sid in updates if (t, sid) not in agent_updates]
    if agent_updates and sources_db is not None and sources_db is not db:
        table = _source_table(sources_db)
        with sources_db.write() as c:
            for target, sid in agent_updates:
                if table == "agent_ingest_sources":
                    rc = c.execute("UPDATE agent_ingest_sources SET read_enabled=?, updated_at=? WHERE source=?", (target, stamp, sid)).rowcount or 0
                else:
                    rc = c.execute("UPDATE ingest_sources SET read_enabled=?, updated_at=? WHERE source=?", (target, stamp, sid)).rowcount or 0
                if rc:
                    touched_out.append(sid)
    else:
        family = updates
    if family:
        table = _source_table(db)
        with db.write() as c:
            for target, sid in family:
                if table == "agent_ingest_sources":
                    rc = c.execute("UPDATE agent_ingest_sources SET read_enabled=?, updated_at=? WHERE source=?", (target, stamp, sid)).rowcount or 0
                else:
                    rc = c.execute("UPDATE ingest_sources SET read_enabled=?, updated_at=? WHERE source=?", (target, stamp, sid)).rowcount or 0
                if rc:
                    touched_out.append(sid)
    return touched_out


def set_user_decision(db: Any, agent: str, read: bool, *, sync_enabled: bool | None = None, sources_db: Any = None) -> dict[str, Any]:
    """用户经既有设置入口显式纳入 / 排除：一次事务写策略、旧 settings 镜像与所有已有物理 parser 行。
    不新增或删除 ingest_sources 行，不动 cursor / observations / agent_ingest_files。"""
    if agent not in AGENTS:
        raise ValueError(f"不认识的 agent：{agent}")
    if not isinstance(read, bool):
        raise ValueError("read 必须是布尔值")
    if sync_enabled is not None and not isinstance(sync_enabled, bool):
        raise ValueError("sync_enabled 必须是布尔值")
    canonical_raw = _kv_raw(db, POLICY_KEY)
    settings_raw = _kv_raw(db, SETTINGS_KEY)
    doc, problem = _read_policy_doc(canonical_raw)
    if problem:
        doc = {"version": POLICY_VERSION, "agents": {}}
    elif doc is None:
        doc = {"version": POLICY_VERSION, "agents": {}}
    try:
        settings = json.loads(settings_raw) if settings_raw else {}
    except (TypeError, ValueError):
        settings = {}
    if not isinstance(settings, dict):
        settings = {}
    agents_settings = settings.get("agents") if isinstance(settings.get("agents"), dict) else {}
    agents_settings = {**agents_settings, agent: read}
    settings = {**settings, "agents": agents_settings}

    sources = ingest_source_ids(agent)
    placeholders = ",".join("?" * len(sources))
    stamp = time.time()
    dbs = [db] if sources_db is None or sources_db is db else [db, sources_db]
    touched: list[str] = []
    for dx in dbs:
        table = _source_table(dx)
        with dx.write() as c:
            got = [str(r["source"]) for r in c.execute(
                f"SELECT source FROM {table} WHERE source IN ({placeholders}) ORDER BY source", sources).fetchall()]
            if got:
                marks = ",".join("?" * len(got))
                if table == "agent_ingest_sources":
                    if sync_enabled is None:
                        c.execute(f"UPDATE agent_ingest_sources SET read_enabled=?, updated_at=? WHERE source IN ({marks})",
                                  (int(read), stamp, *got))
                    else:
                        c.execute(f"UPDATE agent_ingest_sources SET read_enabled=?, sync_enabled=?, updated_at=? WHERE source IN ({marks})",
                                  (int(read), int(sync_enabled), stamp, *got))
                else:
                    if sync_enabled is None:
                        c.execute(f"UPDATE ingest_sources SET read_enabled=?, updated_at=? WHERE source IN ({marks})",
                                  (int(read), stamp, *got))
                    else:
                        c.execute(f"UPDATE ingest_sources SET read_enabled=?, sync_enabled=?, updated_at=? WHERE source IN ({marks})",
                                  (int(read), int(sync_enabled), stamp, *got))
                touched += got
    touched = sorted(set(touched))
    entry = _entry(read, "resolved", "user_selected",
                   {"ingest_sources": {sid: read for sid in touched}, "agent_settings": read})
    agents = dict(doc.get("agents") or {})
    agents[agent] = entry
    with db.write() as c:
        db.kv_set_tx(c, POLICY_KEY, json.dumps({"version": POLICY_VERSION, "agents": agents}, ensure_ascii=False, sort_keys=True))
        db.kv_set_tx(c, SETTINGS_KEY, json.dumps(settings, ensure_ascii=False))
    return {"agent": agent, "read": read, "touched": touched, "changed": True}


__all__ = ["SETTINGS_KEY", "POLICY_KEY", "POLICY_VERSION", "ingest_source_ids", "agent_for_source",
           "evaluate_all", "evaluate_db", "safe_evaluate_agent", "safe_evaluate_db", "public_decision", "effective_read",
           "migrate", "set_user_decision"]
