# 内容寻址项目包（Group §2.2 抽象 6 / §3.2 bundle.json；T-160 / T-162）。
#
# 一个包 = 一份清单（bundle.json）+ 若干按 sha256 命名的对象。打包这件事只有三步，顺序不能换：
#   1) 过敏感闸（SensitiveGate）：路径命中 L1、正文命中 L2 → 整包拒收，回执带 文件 + 规则 + 行号；
#      L3 工具参数在归档阶段就已经换成 `hsurr:` 替身，打包只看 L1/L2（不重复替换）。
#   2) 排除永不进包的东西：`ITERATION.md`（派生视图，接收端自己渲染）、`.familiar/bundles/`（上传中间物）、
#      `.familiar/index.json`（**本机索引**：`path -> project_id` 映射，键是这台机器上的绝对目录，
#       发出去对接收方毫无用处、只会泄漏本机目录结构 —— 接收方落地后按自己的目录重建，见 project/service.py `_index_register`）、
#      （WP-02 之后没有「按可见性排除」这一类：单会话 Private 已下线，共享项目 100% 全共享；
#       真要限制传播用「导出和打包前的敏感内容检查」ExportRedactionGate，而不是把会话藏起来。）排除项写进 excluded[]，带 why。
#   3) 内容寻址：objects[] 每条 = 相对路径 + sha256 + 字节数；大文件按固定块切开（chunked/chunks）；
#      账本只给 offset 之后的行（mode="append"），增量靠它。
#
# 配额（T-162）：单包 2GB → 超了抛 `bundle_too_large`；单文件按 500MB 分块（不是拒收）；
#               有磁盘剩余量时先比一遍，不够抛 `disk_full`（与 base/diskspace.py 三档低水位同一口径）。
#
# 幂等：`apply_bundle` 按 it_id 去重、按 sha 跳过已一致的文件，重复应用第二次什么也不写（返回 idempotent=True）。
#
# 用法：
#   from pam.share_sync import SensitiveGate, build_bundle, diff_bundle, apply_bundle
#   gate = SensitiveGate()
#   manifest = build_bundle(root, project_id="prj_7f3c1a", team_id="tm_2a91", gate=gate,
#                           quota={"bundle_max_bytes": 2 << 30}, out_dir=".familiar/bundles/bnd_x")
#   todo = diff_bundle(remote_manifest, local_manifest)   # 只给缺的 sha 与账本偏移之后的行
#   apply_bundle(target_root, bundle_dir, manifest)       # 落地；再调一次是空操作
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..group_core.errors import GroupError
from ..group_core.schemas import SCHEMA_VERSION
from .export_gate import ExportRedactionGate, export_error
from .sensitive_gate import Hit, SensitiveGate

BULK_BYTES = 8 << 20
"""超过这个大小走 bulk 流通道（transport.plan_chunks 判定，与分包无关）。"""

FILE_CHUNK_BYTES = 500 << 20
"""单文件按 500MB 切块（T-162）；块数记在 objects[].chunks。"""

BUNDLE_MAX_BYTES = 2 << 30
"""单包上限 2GB（T-162）；超了抛 bundle_too_large，不静默截断。"""

MAX_OBJECTS = 200_000
LEDGER_REL = ".familiar/iterations.jsonl"
"""账本的相对路径：唯一需要 append 语义的对象。"""

BUNDLES_DIR = ".familiar/bundles/"
INDEX_REL = ".familiar/index.json"
"""**本机**索引（不是 `.familiar/sessions/index.json` 那份会话索引）：path -> project_id，键是本机绝对目录。"""

MD_NAME = "ITERATION.md"
SKIP_DIRS = frozenset({".git", "__pycache__"})
"""从不进包的目录：版本库元数据与解释器缓存，跟交付物无关。"""

EXCLUDE_DERIVED = "ignored"
"""派生视图与无关目录用 why="ignored"（BUNDLE_EXCLUDE_REASONS 里的已知取值）。"""

EXCLUDE_LOCAL_INDEX = "local_index"
"""本机索引（`.familiar/index.json`）的排除理由：写的是本机绝对目录，不该离开这台机器。"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str | Path, *, chunk: int = 1 << 20) -> str:
    """流式哈希：大文件不整块读进内存。"""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def _quota(quota: Mapping[str, Any] | None) -> dict[str, Any]:
    q = dict(quota or {})
    chunk = q.get("chunk_bytes") or q.get("file_max_bytes") or FILE_CHUNK_BYTES
    return {
        "bundle_max_bytes": int(q.get("bundle_max_bytes") or BUNDLE_MAX_BYTES),
        "chunk_bytes": int(chunk),
        "max_objects": int(q.get("max_objects") or MAX_OBJECTS),
        "disk_free_bytes": q.get("disk_free_bytes"),
        "disk_reserve_bytes": int(q.get("disk_reserve_bytes") or 0),
        "check_disk": bool(q.get("check_disk", False)),
    }


def _json_detail(payload: Mapping[str, Any]) -> str:
    """错误回执挂在 GroupError.detail 上：JSON 字符串，调用方 json.loads 就能拿到 文件 + 规则。"""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


# ---------------------------------------------------------------------------
# 打包
# ---------------------------------------------------------------------------


def build_bundle(project_root: str | Path, *, project_id: str, team_id: str, gate: SensitiveGate | None = None,
                 quota: Mapping[str, Any] | None = None, since_offset: int = 0, chunk_bytes: int | None = None,
                 out_dir: str | Path | None = None, built_by: str = "",
                 export_gate: ExportRedactionGate | None = None) -> dict[str, Any]:
    """扫项目、过闸、做清单；`out_dir` 给了就同时把对象按 CAS 落盘（不写就只出清单）。

    `gate` 是三条流共用的敏感闸（L1/L2 命中 → bundle_blocked_sensitive）；
    `sync.publish` 传入用户和组织共同决定的导出策略，工具未指定策略时仍使用严格模式。"""
    root = Path(project_root).expanduser()
    if not root.is_dir():
        raise GroupError("project_not_found", str(root))
    g = gate or SensitiveGate()
    q = _quota(quota)
    size_cap = int(chunk_bytes or q["chunk_bytes"])
    since = max(0, int(since_offset))

    objects: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    hits: list[Hit] = []
    total = 0

    for path, rel in _walk(root):
        why = _exclude_reason(rel)
        if why:
            excluded.append({"path": rel, "why": why})
            continue
        hit = g.scan_path(rel)
        if hit is not None:
            hits.append(hit)
            continue
        hits.extend(g.scan_file(path, rel))
        try:
            size = path.stat().st_size
        except OSError:
            excluded.append({"path": rel, "why": "ignored"})
            continue
        entry: dict[str, Any] = {"path": rel, "sha256": sha256_file(path), "bytes": size}
        if rel == LEDGER_REL:
            entry["mode"] = "append"
            entry["offset"] = since
        if size > size_cap:
            entry["chunked"] = True
            entry["chunks"] = max(1, -(-size // size_cap))
        objects.append(entry)
        total += size

    receipt = g.receipt()
    if hits:
        raise GroupError("bundle_blocked_sensitive", _json_detail({
            "project_id": str(project_id), "verdict": "block",
            "files": [{"path": h.path, "rule": h.rule, "line": h.line, "layer": h.layer}
                      for h in hits if h.layer in ("L1", "L2")],
        }))

    # 导出和打包前的敏感内容检查（WP-06 ⑥ / share_sync/export_gate.py）：SensitiveGate 判的是「能不能留在本机」，
    # 这一道判的是「能不能发出去」。放在敏感闸之后（原来的错误码与口径一个字都不变），在配额与落盘之前
    # （block 档命中时一个对象都不写）。block 档抛 export_blocked_sensitive，redact 档换替身并重算 sha。
    eg = export_gate if export_gate is not None else ExportRedactionGate()
    exported = eg.enforce(root, {"objects": objects, "project_id": str(project_id)})
    if eg.mode == "redact" and exported.get("export_redactions"):
        objects = list(exported["objects"])
        total = sum(int(o.get("bytes") or 0) for o in objects)
        for obj in objects:
            if not obj.get("redacted"):
                continue
            if obj["bytes"] > size_cap:
                obj.update(chunked=True, chunks=-(-obj["bytes"] // size_cap))
            else:
                obj.pop("chunked", None)
                obj.pop("chunks", None)
            if obj.get("mode") == "append":
                # 原始账本字节偏移在替换后不再对齐。重发完整副本，由接收方按迭代编号去重。
                obj["offset"] = 0

    if total > q["bundle_max_bytes"]:
        raise GroupError("bundle_too_large", _json_detail({
            "project_id": str(project_id), "bytes": total, "limit": q["bundle_max_bytes"], "why": "bundle"}))
    if len(objects) > q["max_objects"]:
        raise GroupError("bundle_too_large", _json_detail({
            "project_id": str(project_id), "objects": len(objects), "limit": q["max_objects"], "why": "objects"}))
    _check_room(root, total, q)

    ledger_upto, rows_sha = _ledger_anchor(root, since)
    if LEDGER_REL in eg.redacted_bytes:
        rows_sha = _sha256(eg.redacted_bytes[LEDGER_REL])
    manifest: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "bundle_id": _bundle_id(str(project_id), objects),
        "project_id": str(project_id),
        "team_id": str(team_id),
        "built_at": _now_iso(),
        "built_by": str(built_by or ""),
        "ledger_upto": ledger_upto,
        "ledger_rows_sha": rows_sha,
        "objects": objects,
        "excluded": sorted(excluded, key=lambda x: x["path"]),
        "private_sessions": [],  # 已下线（WP-02）：字段留着是为了包格式不破坏老接收端，恒为空
        "bytes": total,
        "mode": "incremental" if since else "full",
        "signature": "",  # 同机直连不签名；跨核（Phase 3）由项目密钥封这一栏
    }
    if eg.mode == "redact" and exported.get("export_redactions"):
        manifest["export_redactions"] = exported["export_redactions"]
        manifest["export_verdict"] = exported.get("export_verdict") or "redact"
    by_rule = eg.receipt()["by_rule"]
    for hit in receipt["hits"]:
        if hit["layer"] == "L3":
            by_rule[hit["rule"]] = by_rule.get(hit["rule"], 0) + 1
    count = sum(by_rule.values())
    if count:
        manifest["redacted"] = count
    manifest["export_summary"] = {"mode": eg.mode, "verdict": "redact" if count else "clean",
                                  "redacted": count, "by_rule": by_rule}
    if out_dir is not None:
        metadata = _json_detail(manifest)
        if eg.scan_text(metadata):
            raise export_error("无法隐藏文件清单中的敏感内容，已停止导出。", "Export stopped because sensitive information in the file list could not be hidden.")
        write_objects(root, out_dir, manifest, chunk_bytes=size_cap, export_gate=eg)
        # CAS 目录可供多个任务共用，清单按包分开，发件方可独立读取替换摘要。
        manifest_path = Path(out_dir) / str(manifest["bundle_id"]) / "bundle.json"
        _write_atomic(manifest_path, metadata.encode("utf-8"))
    return manifest


def _walk(root: Path) -> list[tuple[Path, str]]:
    """项目内所有文件（相对路径用 /），跳过版本库目录、越界的符号链接，顺序稳定。"""
    base = root.resolve()
    out: list[tuple[Path, str]] = []
    # rglob 不能剪枝，所以按相对路径的目录段再筛一次（.git / __pycache__ 整棵跳过）
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if any(part in SKIP_DIRS for part in rel.split("/")[:-1]):
            continue
        if path.is_symlink():
            try:
                if not str(path.resolve()).startswith(str(base) + os.sep):
                    continue  # 符号链接指到项目外：不进包
            except OSError:
                continue
        out.append((path, rel))
    return out


def _exclude_reason(rel: str) -> str:
    """永不进包的三类（+ 无关目录）：返回 why，空串 = 可以进包。

    第三类是**本机索引** `.familiar/index.json`：它的键是这台机器上的绝对目录（`/home/ai/…`），
    是给「目录 → 项目」认身份用的本机状态，不是项目内容。发出去既没用（接收方的目录不是这些），
    又让每次发布都被导出闸的 `home_dir_path` 规则命中自己的清单（L4 验收 P1）。
    接收方落地后由 `project/service.py` 的 `_index_register` 按自己的路径重建。

    WP-02：「私有会话」这一类随单会话 Private 一起下线（共享项目 100% 全共享）。"""
    name = rel.rsplit("/", 1)[-1]
    if name == MD_NAME:
        return EXCLUDE_DERIVED  # 派生视图：接收端用同一渲染器本地生成（§8.2）
    if rel.startswith(BUNDLES_DIR):
        return "sync_intermediate"
    if rel == INDEX_REL:
        return EXCLUDE_LOCAL_INDEX
    return ""


def _check_room(root: Path, need: int, q: Mapping[str, Any]) -> None:
    """配额里的磁盘那一档：给了剩余量就用它，要求现场量就走 base/diskspace 的三档线。"""
    free = q.get("disk_free_bytes")
    if free is None and q.get("check_disk"):
        from ..base import diskspace

        free = diskspace.free_bytes(root)
    if free is None:
        return
    keep = int(q.get("disk_reserve_bytes") or 0)
    if int(free) - keep < int(need):
        raise GroupError("disk_full", _json_detail({
            "need": int(need), "free": int(free), "reserve": keep, "why": "bundle"}))


def _ledger_anchor(root: Path, since: int) -> tuple[str, str]:
    """(ledger_upto, ledger_rows_sha)：账本最后一条的 it_id + offset 之后那段字节的 sha256。"""
    path = root / LEDGER_REL
    try:
        data = path.read_bytes()
    except OSError:
        return "it_none", _sha256(b"")
    tail = data[min(since, len(data)):]
    return _last_it_id(tail) or _last_it_id(data) or "it_none", _sha256(tail)


def _last_it_id(data: bytes) -> str:
    """账本尾部最后一个能解析的 it_id（patch 行认 target_it_id，它指向被改的那一条）。"""
    for line in reversed(data.splitlines()):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, Mapping):
            continue
        it_id = row.get("target_it_id") or row.get("it_id")
        if it_id:
            return str(it_id)
    return ""


def _bundle_id(project_id: str, objects: list[dict[str, Any]]) -> str:
    """清单指纹：同一批对象重复发布得到同一个 id（离线队列靠它做幂等键）。"""
    h = hashlib.sha256(project_id.encode("utf-8"))
    for obj in objects:
        h.update(obj["path"].encode("utf-8"))
        h.update(str(obj.get("sha256") or "").encode("utf-8"))
    return "bnd_" + h.hexdigest()[:16]


# ---------------------------------------------------------------------------
# CAS 落盘
# ---------------------------------------------------------------------------


def object_dir(bundle_dir: str | Path) -> Path:
    return Path(bundle_dir) / "objects"


def blob_path(bundle_dir: str | Path, obj: Mapping[str, Any], index: int | None = None) -> Path:
    """对象在包目录里的位置：分块的是 `objects/<sha>/part_00000`，不分块的是 `objects/<sha>`。"""
    base = object_dir(bundle_dir) / str(obj["sha256"])
    if not obj.get("chunked"):
        return base
    return base / f"part_{int(index or 0):05d}"


def write_objects(project_root: str | Path, bundle_dir: str | Path, manifest: Mapping[str, Any],
                  *, chunk_bytes: int = FILE_CHUNK_BYTES, export_gate: ExportRedactionGate | None = None) -> int:
    """只写最终字节。在临时目录复核整份对象的摘要并复扫，全部通过才并入 CAS。"""
    root = Path(project_root)
    out = object_dir(bundle_dir)
    gate = export_gate if export_gate is not None else ExportRedactionGate()
    out.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".export-") as staging:
        ready: dict[Path, Path] = {}
        for index, obj in enumerate(manifest.get("objects") or ()):
            rel = str(obj["path"])
            tmp = Path(staging) / str(index)
            if obj.get("redacted"):
                data = gate.redacted_bytes.get(rel)
                if data is None:
                    raise export_error("找不到已隐藏敏感内容的副本，已停止导出。", "Export stopped because the copy with sensitive information hidden is missing.")
                tmp.write_bytes(data)
            else:
                shutil.copyfile(root / rel, tmp)
            if sha256_file(tmp) != obj["sha256"] or gate.scan_file(tmp, rel):
                raise export_error("副本已更改或仍有敏感内容，请重新导出。", "The copy changed or still contains sensitive information. Export again.")
            written += tmp.stat().st_size
            if not obj.get("chunked"):
                ready[blob_path(bundle_dir, obj)] = tmp
                continue
            with tmp.open("rb") as source:
                for i in range(int(obj["chunks"])):
                    part = tmp.with_suffix(f".{i}")
                    with part.open("wb") as target:
                        left = chunk_bytes
                        while left > 0 and (block := source.read(min(left, 1 << 20))):
                            target.write(block)
                            left -= len(block)
                    ready[blob_path(bundle_dir, obj, i)] = part
            tmp.unlink()
        for dst, tmp in ready.items():
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.replace(tmp, dst)
    return written


def read_object(bundle_dir: str | Path, obj: Mapping[str, Any]) -> bytes:
    """取回对象字节（分块的按 part 顺序拼）；缺块抛 sync_partial，缺对象抛 project_not_found。"""
    if not obj.get("chunked"):
        path = blob_path(bundle_dir, obj)
        try:
            return path.read_bytes()
        except OSError as exc:
            raise GroupError("project_not_found", f"包内缺少对象 {obj.get('path')}") from exc
    parts = int(obj.get("chunks") or 0)
    buf = bytearray()
    for i in range(parts):
        path = blob_path(bundle_dir, obj, i)
        try:
            buf += path.read_bytes()
        except OSError as exc:
            raise GroupError("sync_partial", _json_detail({
                "path": str(obj.get("path")), "chunk": i, "chunks": parts})) from exc
    return bytes(buf)


# ---------------------------------------------------------------------------
# 增量与落地
# ---------------------------------------------------------------------------


def diff_bundle(remote_manifest: Mapping[str, Any], local_manifest: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """增量：只给接收端缺的对象；账本只给 `offset` 之后的行（接收端已有字节数就是它的偏移）。"""
    local = {str(o.get("path")): o for o in (local_manifest or {}).get("objects") or ()}
    out: list[dict[str, Any]] = []
    for obj in remote_manifest.get("objects") or ():
        cur = local.get(str(obj.get("path")))
        if (obj.get("mode") or "") == "append":
            if obj.get("redacted") or (cur and cur.get("redacted")):
                if not cur or cur.get("sha256") != obj.get("sha256"):
                    out.append({**obj, "offset": 0})
                continue
            have = int(cur.get("bytes") or 0) if cur else 0
            start = max(have, int(obj.get("offset") or 0))
            total = int(obj.get("bytes") or 0)
            if total <= start:
                continue  # 接收端已经到这一行了，没什么可给的
            item = dict(obj)
            item["offset"] = start
            item["bytes"] = total - start
            item["incremental"] = True
            out.append(item)
            continue
        if cur and cur.get("sha256") == obj.get("sha256"):
            continue
        out.append(dict(obj))
    return out


def apply_bundle(target_root: str | Path, bundle_dir: str | Path, manifest: Mapping[str, Any]) -> dict[str, Any]:
    """把包落地到 target_root：整文件按 sha 跳过、账本按 it_id 去重追加。重复应用是空操作。"""
    root = Path(target_root)
    root.mkdir(parents=True, exist_ok=True)
    applied = skipped = rows = 0
    iterations: list[str] = []
    for obj in manifest.get("objects") or ():
        rel = str(obj["path"])
        data = read_object(bundle_dir, obj)
        _verify(obj, data)
        target = root / rel
        if (obj.get("mode") or "") == "append":
            added, ids = append_rows(target, data, int(obj.get("offset") or 0))
            rows += added
            iterations.extend(ids)
            if not added:
                skipped += 1
            else:
                applied += 1
            continue
        if target.exists() and target.stat().st_size == len(data) and sha256_file(target) == obj.get("sha256"):
            skipped += 1
            continue
        _write_atomic(target, data)
        applied += 1
    return {"applied": applied, "skipped": skipped, "rows": rows, "iterations": iterations,
            "bytes": sum(int(o.get("bytes") or 0) for o in manifest.get("objects") or ()),
            "idempotent": applied == 0, "project_id": manifest.get("project_id", ""),
            "bundle_id": manifest.get("bundle_id", "")}


def _verify(obj: Mapping[str, Any], data: bytes) -> None:
    """整文件校验 sha；增量账本切片对不上整文件 sha 是正常的，只在 offset=0 时校验。"""
    if (obj.get("mode") or "") == "append" and int(obj.get("offset") or 0) > 0:
        return
    want = str(obj.get("sha256") or "")
    got = _sha256(data)
    if want and got != want:
        raise GroupError("sync_partial", _json_detail({
            "path": str(obj.get("path")), "expect": want, "got": got}))


def append_rows(target: Path, data: bytes, offset: int) -> tuple[int, list[str]]:
    """把 data 从 offset 起的账本行追加进 target，按 (it_id, op) 去重。返回 (新增行数, it_id 列表)。"""
    existing = _existing_keys(target)
    new_lines: list[str] = []
    ids: list[str] = []
    for line in data[min(offset, len(data)):].splitlines():
        text = line.decode("utf-8", "ignore") if isinstance(line, bytes) else str(line)
        if not text.strip():
            continue
        try:
            row = json.loads(text)
        except ValueError:
            continue  # 坏行不搬：账本读取侧自己会报 ledger_corrupt
        if not isinstance(row, Mapping):
            continue
        it_id = str(row.get("it_id") or "")
        key = (it_id, str(row.get("op") or "add"))
        if not it_id or key in existing:
            continue
        existing.add(key)
        new_lines.append(json.dumps(row, ensure_ascii=False, sort_keys=True))
        ids.append(it_id)
    if new_lines:
        target.parent.mkdir(parents=True, exist_ok=True)
        prefix = b""
        if target.exists() and target.stat().st_size:
            with open(target, "rb") as fh:
                fh.seek(-1, os.SEEK_END)
                if fh.read(1) != b"\n":
                    prefix = b"\n"  # 上一个写者没留换行，先补一个，免得两行粘一起
        body = prefix + ("\n".join(new_lines) + "\n").encode("utf-8")
        with open(target, "ab") as fh:
            fh.write(body)
            fh.flush()
            os.fsync(fh.fileno())
    return len(new_lines), ids


def _existing_keys(target: Path) -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    try:
        raw = target.read_bytes()
    except OSError:
        return out
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, Mapping) and row.get("it_id"):
            out.add((str(row["it_id"]), str(row.get("op") or "add")))
    return out


def _write_atomic(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".part")
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, target)


__all__ = [
    "BULK_BYTES", "BUNDLE_MAX_BYTES", "EXCLUDE_LOCAL_INDEX", "FILE_CHUNK_BYTES", "INDEX_REL", "LEDGER_REL",
    "MAX_OBJECTS", "apply_bundle",
    "append_rows", "blob_path", "build_bundle", "diff_bundle", "object_dir", "read_object", "sha256_file",
    "write_objects",
]
