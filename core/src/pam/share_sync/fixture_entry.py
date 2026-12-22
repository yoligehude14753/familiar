# 「只给目录」的打包 + 访客探测入口（Golden Case 真实管线 / T-124、T-130 的夹具适配层）。
#
# 两个入口，都是接线，不实现打包/链接逻辑：
#
# - `run_fixture(project_dir=…)`：调 `pam.share_sync.bundle.build_bundle` 扫项目、过敏感闸、出清单，
#   再用 `write_objects` 把对象按 CAS 落到 `.familiar/bundles/<bundle_id>/`，并把清单写成根上的
#   `bundle.json`（`objects[]` = sha256、`excluded[]` = 为什么不进包、`private_sessions[]` = 私有会话）。
# - `probe_guest_routes(project_dir=…)`：**进程内**模拟访客端点（不起 HTTP）。用 `links.create_link`
#   领一个只读能力令牌，再用刚出的 `bundle.json` 判定每个会话/文件在不在包里：在包里 → 200，
#   不在（private 被排除）→ 404；命中 200 时调 `links.hit` 记一次命中。结果落
#   `.familiar/share/guest_probe.json`（`routes[] = {path, status, session_id?}`），供断言 C4-D 读取。
#
# 不 mock 结论：200/404 由「这个对象是否真的在包清单里」决定，而不是写死会话名。
from __future__ import annotations

import datetime as _dt
import json
from pathlib import Path
from typing import Any

from pam.group_core import fixture_io as io
from pam.group_core.errors import GroupError
from pam.share_sync import bundle as bundle_mod
from pam.share_sync import links as links_mod
from pam.share_sync.sensitive_gate import SensitiveGate

BUNDLE_REL = "bundle.json"
AUDIT_REL = io.AUDIT_REL
BLOCKED_REL = f"{io.FAM}/export_blocked.json"
"""被脱敏闸拦下时落盘的回执（WP-02 之后含凭据的会话不再「降级 private 藏起来」，
而是整包 `bundle_blocked_sensitive` 拦下；`errors.CODES` 里这条码的「下一步」就是
「按回执删掉或改写命中的文件」——回执必须真的能拿到，所以拦下前先落盘再抛。"""
LOCAL_ONLY: tuple[tuple[str, str], ...] = (
    (AUDIT_REL, "local_only"),
    (BLOCKED_REL, "local_only"),
    (BUNDLE_REL, "generated_manifest"),
    (io.SHARE_DIR + "/", "local_only"),
)
"""不进包的三类：审计表与访客探测快照（本地团队内留存）、清单自身（自己装自己会让包 id 每次都不一样）。"""


def export_gate() -> SensitiveGate:
    """打包用的敏感闸：项目档案 + 白名单放行审计表（它只记已经换成 `hsurr:` 替身的内容）。"""
    rules = io.gate_rules()
    rules["whitelist"] = [
        {"pattern": ".familiar/audit_events.jsonl", "why": "审计表只记录脱敏替身，不随包外发", "layer": "L2"},
        {"pattern": "*audit_events.jsonl", "why": "审计表只记录脱敏替身，不随包外发", "layer": "L1"},
    ]
    return SensitiveGate(rules=rules)


def _team_id(meta: dict[str, Any]) -> str:
    return str(meta.get("team_id") or "tm_fixture")


def _local_only(rel: str) -> str:
    """本地留存、不随包外发的路径 → 原因（不进 objects，进 excluded）。"""
    for pattern, why in LOCAL_ONLY:
        if rel == pattern or (pattern.endswith("/") and rel.startswith(pattern)):
            return why
    return ""


def build_manifest(root: Path) -> dict[str, Any]:
    """扫项目 → 过闸 → 出清单（审计表不进 objects，记进 excluded）。"""
    meta = io.project_meta(root)
    gate = export_gate()
    manifest = bundle_mod.build_bundle(
        root,
        project_id=io.project_id(root),
        team_id=_team_id(meta),
        gate=gate,
        quota=meta.get("quota") if isinstance(meta.get("quota"), dict) else None,
        built_by=str(meta.get("owner") or ""),
    )
    kept: list[dict[str, Any]] = []
    for obj in manifest.get("objects") or []:
        rel = str(obj.get("path") or "")
        why = _local_only(rel)
        if why:
            manifest.setdefault("excluded", []).append({"path": rel, "why": why})
            continue
        kept.append(obj)
    manifest["objects"] = kept
    manifest["excluded"] = sorted(manifest.get("excluded") or [], key=lambda x: str(x.get("path") or ""))
    manifest["bytes"] = sum(int(o.get("bytes") or 0) for o in kept)
    # 包指纹与 `build_bundle` 用同一套算法，但要对**滤过之后**的对象列表重算：
    # 否则本地留存的文件在不在，会决定这个包叫什么名字（重跑一次就换一个目录）。
    manifest["bundle_id"] = bundle_mod._bundle_id(str(manifest.get("project_id") or ""), kept)
    return manifest


def write_blocked_receipt(root: Path, exc: GroupError) -> dict[str, Any]:
    """把「打包被脱敏闸拦下」的回执写到 `.familiar/export_blocked.json`。

    回执字段与 `GroupError.detail` 里的 JSON 同源（`code` / `files[].path|rule|line|layer` /
    `verdict`），**不含任何明文匹配内容**（闸只给规则名与行号），且不带时间戳——重跑一次得到同一个文件。
    """
    raw = str(exc.detail or "")
    detail: dict[str, Any] = {}
    if raw:
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            detail = parsed
    files = [f for f in (detail.get("files") or ()) if isinstance(f, dict)]
    receipt = {
        "schema": 1,
        "code": exc.code,
        "verdict": str(detail.get("verdict") or "block"),
        "project_id": str(detail.get("project_id") or io.project_id(root)),
        "files": [
            {"path": str(f.get("path") or ""), "rule": str(f.get("rule") or ""),
             "line": int(f.get("line") or 0), "layer": str(f.get("layer") or "")}
            for f in files
        ],
        "detail": raw,
    }
    io.write_json(root / BLOCKED_REL, receipt)
    return receipt


def run_fixture(project_dir: Any = None, workdir: Any = None, project: Any = None, out_dir: Any = None,
                **_: Any) -> dict[str, Any]:
    """产 `bundle.json` + `.familiar/bundles/<bundle_id>/`。返回 `{"stages": [...], "objects": n}`。"""
    root = io.root_of(project_dir, workdir, project, out_dir)
    try:
        manifest = build_manifest(root)
    except GroupError as exc:
        # 拦下也要留痕：错误码的「下一步」要求用户按回执改文件，回执不落盘就等于没给。
        write_blocked_receipt(root, exc)
        raise
    bundle_dir = root / ".familiar" / "bundles" / str(manifest["bundle_id"])
    written = bundle_mod.write_objects(root, bundle_dir, manifest)
    io.write_json(root / BUNDLE_REL, manifest)
    return {
        "stages": ["pam.share_sync.bundle.build_bundle", "pam.share_sync.bundle.write_objects"],
        "objects": len(manifest["objects"]),
        "excluded": len(manifest["excluded"]),
        "bundle_id": manifest["bundle_id"],
        "bytes": written,
        "project_dir": str(root),
    }


def _objects_of(root: Path) -> dict[str, dict[str, Any]]:
    data = io.load_json(root / BUNDLE_REL, {})
    out: dict[str, dict[str, Any]] = {}
    for obj in (data.get("objects") if isinstance(data, dict) else None) or ():
        if isinstance(obj, dict) and obj.get("path"):
            out[str(obj["path"])] = obj
    return out


def probe_guest_routes(project_dir: Any = None, workdir: Any = None, project: Any = None, out_dir: Any = None,
                       **_: Any) -> dict[str, Any]:
    """进程内访客探测：包里有的 200、没有的 404。写 `.familiar/share/guest_probe.json`。"""
    root = io.root_of(project_dir, workdir, project, out_dir)
    pid = io.project_id(root)
    objects = _objects_of(root)

    db = io.open_db(root)
    link: dict[str, Any] = {}
    try:
        link = links_mod.create_link(db, pid, scope={"kind": "project"}, created_by="mem_owner")
        resolved = links_mod.resolve(db, link["tok"]) or {}
        prefix = f"{links_mod.URL_PREFIX}{link['tok']}"

        routes: list[dict[str, Any]] = []
        for session in io.load_sessions(root):
            rel = session["rel"]
            in_bundle = rel in objects
            routes.append({
                "session_id": session["session_id"],
                "kind": "session",
                "path": f"{prefix}/s/{session['session_id']}",
                "object": rel,
                "status": 200 if in_bundle else 404,
                "body_bytes": int(objects[rel].get("bytes") or 0) if in_bundle else 0,
            })
        for rel, obj in objects.items():
            if rel.startswith(io.SESSIONS_DIR + "/"):
                continue  # 会话已经按 session 路由过
            routes.append({"kind": "file", "path": f"{prefix}/f/{rel}", "object": rel, "status": 200,
                           "body_bytes": int(obj.get("bytes") or 0)})
        for route in routes:
            if route["status"] == 200:
                links_mod.hit(db, link["tok"])
    finally:
        io.close_db(db)

    payload = {
        "schema": 1,
        "project_id": pid,
        "token": link["tok"],
        "link": {"link_id": link["link_id"], "scope": resolved.get("scope"), "expires_at": link.get("expires_at")},
        "probed_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "routes": routes,
    }
    io.write_json(root / io.SHARE_DIR / "guest_probe.json", payload)
    return {"stages": ["pam.share_sync.links.create_link", "pam.share_sync.links.resolve",
                       "pam.share_sync.links.hit"],
            "routes": len(routes),
            "found": sum(1 for r in routes if r["status"] == 200),
            "missing": sum(1 for r in routes if r["status"] != 200),
            "project_dir": str(root)}


__all__ = ["build_manifest", "export_gate", "probe_guest_routes", "run_fixture", "write_blocked_receipt"]
