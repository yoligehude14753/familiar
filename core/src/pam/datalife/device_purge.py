# 按设备删除它传来的数据：devices.purge_data {node_id, confirm?, expect?}。先预览（每类要删几条、样本），confirm 才删；已移除的设备也能删。
# 只删能确定来自这台设备的：它上传的观察（device_id）和原始文件、它的 AI 会话入库记录（agent_ingest_files 的 node:<id>: 路径）、
# 由这些会话理出来的项目现状、候选和拉进来的目标（目标里用户说过话或有产物的不删，只列出）、还没整理进记忆、来源全是它的观察的记忆条目。
# 来源混着用户自己数据的、已经整理进长期记忆的，只列不删。删之前先做一份自动备份（先查空间），分批删、每批短事务，再跑一遍什么也不删（幂等）。
# 用法：rpc.py 的 DOMAINS 调 routes(app) 登记；预览 / 执行也可直接调 plan(app, node) / preview(p) / execute(app, p)。
from __future__ import annotations

import json
import logging
import shutil
import sqlite3
from typing import TYPE_CHECKING, Any

from ..store.db import now
from ..base.rpc_base import Route

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.device_purge")

SAMPLES = 5
DISK_MARGIN = 1 << 30  # 做备份前除了库大小的两倍再留 1GB


def _adb(app: "App"):
    return getattr(app, "agent_db", None)


def _has_table(app: "App", t: str) -> bool:
    dbx = _adb(app) if t in ("agent_ingest_files", "agent_observations", "agent_observation_bodies", "agent_ingest_sources") else None
    if dbx is not None and dbx.one("SELECT 1 AS x FROM sqlite_master WHERE type='table' AND name=?", (t,)):
        return True
    return bool(app.db.one("SELECT 1 AS x FROM sqlite_master WHERE type='table' AND name=?", (t,)))


def _refs(ref: str | None) -> list[str]:
    return [x.strip() for x in (ref or "").split(",") if x.strip().startswith("obs:")]


def _cwds(app: "App", where: str, args: tuple) -> set[str]:
    out = set()
    dbx = _adb(app) or app.db
    for r in dbx.all(f"SELECT state FROM agent_ingest_files WHERE {where}", args):
        try:
            cwd = str((json.loads(r["state"] or "{}") or {}).get("cwd") or "").rstrip("/\\")
        except ValueError:
            continue
        if cwd:
            out.add(cwd)
    return out


def plan(app: "App", node: str) -> dict:
    """算出要删 / 只列的东西（id 清单），不改任何数据。"""
    from ..mem import history_loop as hl

    p: dict[str, Any] = {"node_id": node}
    obs = list(app.db.all("SELECT o.id, o.source, o.kind, o.raw_ref, COALESCE(substr(b.text, 1, 80), '') AS t FROM observations o LEFT JOIN observation_bodies b ON b.obs_id=o.id WHERE o.device_id=?", (node,)))
    adb = _adb(app)
    if adb is not None:
        try:
            obs += list(adb.all("SELECT o.id, o.source, o.kind, o.raw_ref, COALESCE(substr(b.text, 1, 80), '') AS t FROM agent_observations o LEFT JOIN agent_observation_bodies b ON b.obs_id=o.id WHERE o.device_id=?", (node,)))
        except sqlite3.OperationalError as e:
            from ..store.db import missing_table
            if not missing_table(e):
                raise
    ids = {o["id"] for o in obs}
    p["observations"] = [o["id"] for o in obs]
    by_src: dict[str, int] = {}
    for o in obs:
        by_src[o["source"]] = by_src.get(o["source"], 0) + 1
    p["observations_by_source"] = dict(sorted(by_src.items(), key=lambda kv: -kv[1]))
    p["observation_samples"] = [f"{o['source']}：{o['t']}" for o in obs[:SAMPLES]]
    raws = {(o["raw_ref"] or "").split("#", 1)[0] for o in obs if (o["raw_ref"] or "").startswith("raw:")}
    if raws:
        others = {(r["raw_ref"] or "").split("#", 1)[0] for r in app.db.all(
            "SELECT DISTINCT raw_ref FROM observations WHERE raw_ref LIKE 'raw:%' AND (device_id IS NULL OR device_id<>?)", (node,))}
        if adb is not None:
            try:
                others |= {(r["raw_ref"] or "").split("#", 1)[0] for r in adb.all(
                    "SELECT DISTINCT raw_ref FROM agent_observations WHERE raw_ref LIKE 'raw:%' AND (device_id IS NULL OR device_id<>?)", (node,))}
            except sqlite3.OperationalError as e:
                from ..store.db import missing_table
                if not missing_table(e):
                    raise
        raws -= others
    p["raw_files"] = sorted(raws)

    prefix = f"node:{node}:"
    files = [r["path"] for r in (_adb(app) or app.db).all("SELECT path FROM agent_ingest_files WHERE path LIKE ?", (prefix + "%",))] if _has_table(app, "agent_ingest_files") else []
    p["agent_ingest_files"] = files
    from ..agent_ingest import aggregate
    agg_keys = aggregate.device_keys(app.db, node)
    p["agent_aggregate"] = [{"key": k, "title": "年度用量统计"} for k in agg_keys]
    p["_agent_aggregate_keys"] = agg_keys
    mine = _cwds(app, "path LIKE ?", (prefix + "%",)) if files else set()
    theirs = _cwds(app, "path NOT LIKE ?", (prefix + "%",)) if files else set()
    only = mine - theirs  # 只在这台设备的会话里出现过的项目目录：老数据没记设备时靠它认

    def from_node(device: str, path: str) -> bool:
        if device:
            return device == node
        return bool(path) and (path.startswith(prefix) or path.rstrip("/\\") in only)

    items, mixed, merged = [], [], []
    for it in app.db.all("SELECT item_id, text, consolidated, source_ref FROM memory_items WHERE source_ref LIKE '%obs:%'"):
        refs = _refs(it["source_ref"])
        hit = [r for r in refs if r[4:] in ids]
        if not hit:
            continue
        row = {"item_id": it["item_id"], "text": (it["text"] or "")[:80]}
        if it["consolidated"]:
            merged.append(row)
        elif len(hit) == len(refs):
            items.append(row)
        else:
            mixed.append(row)
    p["memory_items"], p["memory_items_mixed"], p["memory_items_merged"] = items, mixed, merged

    claims: dict[str, str] = {}
    for c in app.db.all("SELECT claim_id, text, source_ref FROM memory_claims WHERE source_ref LIKE '%obs:%'"):
        if any(r[4:] in ids for r in _refs(c["source_ref"])):
            claims[c["claim_id"]] = (c["text"] or "")[:80]
    if _has_table(app, "memory_evidence"):
        for e in app.db.all("SELECT claim_id, source_ref FROM memory_evidence WHERE source_ref LIKE 'obs:%'"):
            if e["source_ref"][4:] in ids and e["claim_id"] not in claims:
                r = app.db.one("SELECT text FROM memory_claims WHERE claim_id=?", (e["claim_id"],))
                claims[e["claim_id"]] = ((r or {}).get("text") or "")[:80]
    p["memory_claims_listed"] = [{"claim_id": k, "text": v} for k, v in claims.items()]

    projects = []
    if _has_table(app, "history_projects"):
        cols = {r["name"] for r in app.db.all("PRAGMA table_info(history_projects)")}
        for r in app.db.all("SELECT project, name" + (", device" if "device" in cols else ", '' AS device") + " FROM history_projects"):
            if from_node(r["device"] or "", r["project"] or ""):
                projects.append({"project": r["project"], "name": r["name"]})
    p["history_projects"] = projects
    p["history_candidates"] = ([{"cand_id": r["cand_id"], "name": r["name"]} for r in app.db.all(
        "SELECT cand_id, name FROM history_candidates WHERE device=? OR project LIKE ?", (node, prefix + "%"))]
        if _has_table(app, "history_candidates") else [])

    goals, kept = [], []
    for g in app.db.all("SELECT * FROM goals WHERE loop_cfg LIKE ?", (f"%{hl.ORIGIN}%",)):
        cfg = json.loads(g["loop_cfg"] or "{}") or {}
        if cfg.get("origin") != hl.ORIGIN:
            continue
        path, device = hl._where(app, g, cfg)
        if not from_node(device, path):
            continue
        row = {"goal_id": g["goal_id"], "title": g["title"]}
        (kept if hl._spoke(app, g) or hl._made(app, g) else goals).append(row)
    p["goals"], p["goals_kept"] = goals, kept
    return p


DELETES = ("observations", "raw_files", "agent_ingest_files", "agent_aggregate", "memory_items", "history_projects", "history_candidates", "goals")
LISTED = ("memory_items_mixed", "memory_items_merged", "memory_claims_listed", "goals_kept")


def _title(cat: str, x: Any) -> str:
    if isinstance(x, str):
        return x
    return str(x.get("title") or x.get("name") or x.get("text") or x.get("project") or "")


def preview(p: dict) -> dict:
    """给界面和核对用：每类要删几条 + 样本；只列不删的几类单独给。"""
    out = {"node_id": p["node_id"], "delete": {}, "keep": {}, "observations_by_source": p["observations_by_source"]}
    for cat in DELETES:
        xs = p[cat]
        samples = p["observation_samples"] if cat == "observations" else [_title(cat, x) for x in xs[:SAMPLES]]
        out["delete"][cat] = {"count": len(xs), "samples": samples}
    for cat in LISTED:
        out["keep"][cat] = {"count": len(p[cat]), "samples": [_title(cat, x) for x in p[cat][:SAMPLES]]}
    out["total"] = sum(v["count"] for v in out["delete"].values())
    return out


def _backup(app: "App") -> dict:
    from . import data_controls as dc

    db = app.cfg.data_dir / "pam.db"
    adb = app.cfg.data_dir / "agent_sessions.db"
    need = ((db.stat().st_size if db.exists() else 0) + (adb.stat().st_size if adb.exists() else 0)) * 2 + DISK_MARGIN
    free = shutil.disk_usage(app.cfg.data_dir).free
    if free < need:
        raise OSError(f"磁盘剩余 {free >> 20} MB，做删除前的备份至少要 {need >> 20} MB")
    return dc.make_backup(app, "purge_device")


def execute(app: "App", p: dict, pause: float = 0.0, goals: bool = True) -> dict:
    """按 plan 删（分批、短事务）。plan 之后才出现的行不在清单里，不会被删；删过的再删是 0。
    goals=False 时不删目标（删目标会发事件，要回事件循环线程做：drop_goals）。"""
    from ..mem import forget_run

    node, done = p["node_id"], {k: 0 for k in DELETES}
    if goals:  # 先删拉进来的目标：它们的归属行最后由 work_graph 的钩子一起收拾
        done["goals"] = drop_goals(app, p)
    texts = [r["text"] for r in p["memory_items"]] + [r["name"] for r in p["history_projects"] if r["name"]]
    # 各表的清法在属主那里（登记表 on_device）：只删 plan 点名的行（plan 之后才出现的行不在清单里，不会被删；删过的再删是 0），分批、短事务
    scope = forget_run.ForgetScope(device=node, pause=pause, keys={
        "observations": tuple(p["observations"]), "agent_observations": tuple(p["observations"]),
        "agent_ingest_files": tuple(p["agent_ingest_files"]),
        "memory_items": tuple(r["item_id"] for r in p["memory_items"]), "history_projects": tuple(r["project"] for r in p["history_projects"]),
        "history_candidates": tuple(r["cand_id"] for r in p["history_candidates"])})
    reports = forget_run.run(app, scope)
    by = {r.name: sum(r.layers.values()) for r in reports}
    done["observations"] = forget_run.layers(reports).get("observations", 0)
    done["raw_files"] = scope.result.get("raw_files", 0)
    done["memory_items"] = scope.result.get("items", 0)
    for name in ("agent_ingest_files", "history_projects", "history_candidates"):
        done[name] = by.get(name, 0)
    agg_keys = list(p.get("_agent_aggregate_keys") or [])
    if not agg_keys and isinstance(p.get("agent_aggregate"), list):
        agg_keys = [k if isinstance(k, str) else k.get("key") for k in p["agent_aggregate"] if isinstance(k, (str, dict))]
        agg_keys = [k for k in agg_keys if isinstance(k, str)]
    if agg_keys:
        from ..agent_ingest import aggregate
        done["agent_aggregate"] = aggregate.purge_device_keys(app.db, agg_keys)
    if done["memory_items"]:
        try:
            app.memory.reindex()
        except Exception:
            log.exception("按设备删除后重建记忆索引失败")
    out: dict[str, Any] = {"node_id": node, "deleted": done, "backups": _archive(app, texts)}
    log.info("devices.purge_data %s: %s", node, done)
    return out


def drop_goals(app: "App", p: dict) -> int:
    return sum(1 for g in p["goals"] if _drop_goal(app, g["goal_id"]))


def _drop_goal(app: "App", gid: str) -> bool:
    """拉进来的目标：连同每圈的内部会话和目标工作区一起删（同 forget 删拉进来的目标）。"""
    from ..mem import history_loop

    g = app.db.one("SELECT * FROM goals WHERE goal_id=?", (gid,))
    return bool(g) and history_loop.drop_pulled_goal(app, g)


def _archive(app: "App", texts: list[str]) -> dict:
    """自动备份和导出包里的同样内容：备份包不再重写，照实报还剩几份包含它（恢复时按禁用表再删，见 forget_block.reapply）。"""
    from . import data_controls as dc

    return {"queued": False, "count": len(dc.list_backups(app))}


def routes(app) -> "list[Route]":
    from . import data_controls as dc
    from ..identity.auth import INTERNAL_NODES
    from ..store.events import DEVICES_UPDATED
    from ..base.rpc_base import RpcError, need

    async def purge(p: dict, conn) -> dict:
        """{node_id} → 预览；{node_id, confirm: true, expect?: {类: 条数}} → 先备份再删。expect 给了且和现在算出来的对不上就不删（预览之后数据变了）。"""
        from ..identity import trust

        trust.require_owner(conn, "只有你自己登录的设备能清除某台设备的数据")
        need(p, "node_id")
        node = str(p["node_id"])
        if node in INTERNAL_NODES:
            raise RpcError("bad_request", "内部节点不能这样删")
        known = app.db.one("SELECT 1 AS x FROM devices WHERE node_id=?", (node,)) or app.db.one("SELECT 1 AS x FROM observations WHERE device_id=? LIMIT 1", (node,))
        if not known:
            adb = _adb(app)
            if adb is not None:
                try:
                    known = adb.one("SELECT 1 AS x FROM agent_observations WHERE device_id=? LIMIT 1", (node,)) or adb.one("SELECT 1 AS x FROM agent_ingest_files WHERE path LIKE ? LIMIT 1", (f"node:{node}:%",))
                except sqlite3.OperationalError as e:
                    from ..store.db import missing_table
                    if not missing_table(e):
                        raise
        if not known:
            raise RpcError("not_found", "没有这台设备")
        pl = await app.job_manager.thread(plan, app, node, kind="device_purge")
        pv = preview(pl)
        if p.get("confirm") is not True:
            return {"preview": pv}
        expect = p.get("expect")
        if isinstance(expect, dict):
            diff = {k: [v, pv["delete"].get(k, {}).get("count")] for k, v in expect.items() if pv["delete"].get(k, {}).get("count") != v}
            if diff:
                raise RpcError("changed", f"和预览时对不上，没删：{json.dumps(diff, ensure_ascii=False)}")
        if dc._lock.locked():
            raise RpcError("busy", "正在处理另一项数据操作")
        async with dc._lock:
            if pv["total"] == 0:
                return {"preview": pv, "deleted": {k: 0 for k in DELETES}, "backup": None}
            try:
                bak = await app.job_manager.thread(_backup, app, kind="device_purge")
            except (OSError, dc.NoSpace) as e:  # make_backup 的空间不够抛 NoSpace（不是 OSError）：一样按「空间不够」回，数据没动
                raise RpcError("no_space", str(e)) from e
            except dc.BackupBad as e:
                log.exception("Automatic backup failed before device data removal")
                raise RpcError("backup_failed", "Automatic backup failed. No data was deleted." if app.cfg.language == "en"
                               else "自动备份失败，未删除任何数据。") from e
            out = await app.job_manager.thread(execute, app, pl, 0.01, False, kind="device_purge")
            out["deleted"]["goals"] = drop_goals(app, pl)
        app.bus.emit(DEVICES_UPDATED, {"change": "purged", "node_id": node})
        return {"preview": pv, **out, "backup": bak, "at": int(now() * 1000)}

    async def removed(p: dict, conn) -> dict:
        return {"devices": await app.job_manager.thread(removed_with_data, app, kind="device_purge")}

    return [
        Route("devices.purge_data", purge, owner="U12-data-lifecycle", kind="write"),
        Route("devices.removed", removed, owner="U12-data-lifecycle", kind="read")]


def removed_with_data(app: "App") -> list[dict]:
    """已移除、但还留着它传来的观察或 AI 会话记录的设备（devices.list 不列已移除的，设备页靠这个找到它们来删）。"""
    from ..identity.auth import INTERNAL_NODES

    obs = {r["device_id"]: r["n"] for r in app.db.all("SELECT device_id, COUNT(*) AS n FROM observations WHERE device_id IS NOT NULL GROUP BY device_id")}
    adb = _adb(app)
    if adb is not None:
        try:
            for r in adb.all("SELECT device_id, COUNT(*) AS n FROM agent_observations WHERE device_id IS NOT NULL GROUP BY device_id"):
                obs[r["device_id"]] = obs.get(r["device_id"], 0) + int(r["n"])
        except sqlite3.OperationalError as e:
            from ..store.db import missing_table
            if not missing_table(e):
                raise
    ing: dict[str, int] = {}
    if _has_table(app, "agent_ingest_files"):
        for r in (_adb(app) or app.db).all("SELECT path FROM agent_ingest_files WHERE path LIKE 'node:%'"):
            nid = r["path"][5:].split(":", 1)[0]
            ing[nid] = ing.get(nid, 0) + 1
    out = []
    for r in app.db.all("SELECT * FROM devices WHERE removed_at IS NOT NULL ORDER BY removed_at DESC"):
        nid = r["node_id"]
        if nid in INTERNAL_NODES or not (obs.get(nid) or ing.get(nid)):
            continue
        name = r["custom_name"] or (r["display_name"] if r["display_name"] != nid else "") or ""
        out.append({"node_id": nid, "name": name, "device_family": r["device_family"] or "computer", "platform": r["platform"],
                    "removed_at": int(r["removed_at"] * 1000), "observations": obs.get(nid, 0), "sessions": ing.get(nid, 0)})
    return out
