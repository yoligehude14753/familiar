# 共享目录 / 项目交接（WP-12）：把一棵项目目录原样挪给另一个人（或另一个共享根），并留下可核对的账。
#
# 最小实现但每步都可核对：
#   ① plan()  先算清单（相对路径 + 字节 + sha256）和整份清单的 sha256——先看清楚要搬什么；
#   ② apply() 审计链上先记一条（写不进去就不搬，Fail-Closed），再复制，复制完逐文件比对哈希；
#   ③ 落地后写 <目标>/.familiar/handover.json（谁在什么时候从哪搬到哪、清单哈希），项目主人一打开就看得见来历。
# move=True 时校验通过后才删源目录（走 oscompat.rmtree，Windows 上只读对象也删得掉）。
# import 时只定义常量；不读文件、不开 socket。
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from ..base import oscompat
from . import audit_chain, break_glass, policy_loader
from .errors import BAD_REQUEST, POLICY_LOCKED, GovError, rpc_guard

SKIP_DIRS = frozenset({".git", "node_modules", ".venv", "__pycache__", ".mypy_cache", ".pytest_cache"})
HANDOVER_DIR = ".familiar"
HANDOVER_NAME = "handover.json"


def assert_within_bundle_cap(total_bytes: int, policy: policy_loader.EnterprisePolicy | None = None) -> None:  # default-ok: None = 按全局策略文件现读上限（不传不等于不限）
    """整份交接不许超过全局策略的 max_bundle_bytes（全局策略优先于任何本地选择，超了就是 403 policy_locked）。

    放在 plan() 与 apply() 两处：plan 只算清单，越早拒绝越省事；apply 再查一次，防止清单是调用方手搓的。
    """
    limit = policy_loader.max_bundle_bytes(policy)
    if int(total_bytes) > int(limit):
        raise GovError(POLICY_LOCKED, f"整份交接 {int(total_bytes)} 字节，超过全局策略上限 {int(limit)} 字节",
                       setting="max_bundle_bytes", total_bytes=int(total_bytes), max_bundle_bytes=int(limit))


@dataclass(frozen=True)
class HandoverPlan:
    source: Path
    target: Path
    entries: tuple[dict[str, Any], ...] = ()
    total_bytes: int = 0
    manifest_sha256: str = ""
    skipped: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": str(self.source),
            "target": str(self.target),
            "files": len(self.entries),
            "total_bytes": self.total_bytes,
            "manifest_sha256": self.manifest_sha256,
            "skipped": list(self.skipped),
        }


def _sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _manifest_digest(entries: tuple[dict[str, Any], ...]) -> str:
    body = json.dumps(list(entries), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def plan(source: Path | str, target: Path | str, *, policy: policy_loader.EnterprisePolicy | None = None) -> HandoverPlan:  # default-ok: None = 按全局策略文件现读上限（不传不等于不限）
    """算出要搬什么。源不存在 / 目标已存在 / 目标在源里面 / 整份超过策略上限，都直接拒。"""
    src = Path(source).expanduser().resolve()
    dst = Path(target).expanduser().resolve()
    if not src.is_dir():
        raise GovError(BAD_REQUEST, "没有这个项目目录", source=str(src))
    if dst.exists():
        raise GovError(BAD_REQUEST, "目标位置已经有东西了，先挪走", target=str(dst))
    try:
        dst.relative_to(src)
    except ValueError:
        pass
    else:
        raise GovError(BAD_REQUEST, "目标不能在源目录里面", target=str(dst))
    entries: list[dict[str, Any]] = []
    skipped: list[str] = []
    total = 0
    for current, dirs, files in os.walk(src):
        here = Path(current)
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(files):
            full = here / name
            if full.is_symlink():
                skipped.append(full.relative_to(src).as_posix())
                continue
            try:
                size = full.stat().st_size
                digest = _sha256_of(full)
            except OSError as error:
                raise GovError(BAD_REQUEST, f"清单算不出来（{error.strerror or error}）", path=str(full)) from None
            entries.append({"path": full.relative_to(src).as_posix(), "size": size, "sha256": digest})
            total += size
            assert_within_bundle_cap(total, policy)  # 一路上限一超就停手，不把整棵大树先哈希一遍
    frozen = tuple(entries)
    return HandoverPlan(source=src, target=dst, entries=frozen, total_bytes=total,
                        manifest_sha256=_manifest_digest(frozen), skipped=tuple(skipped))


def verify_copy(item: HandoverPlan) -> list[str]:
    """逐文件比对目标与清单的哈希；返回不一致的相对路径（空 = 完全一致）。"""
    bad: list[str] = []
    for row in item.entries:
        full = item.target / row["path"]
        try:
            if _sha256_of(full) != row["sha256"]:
                bad.append(row["path"])
        except OSError:
            bad.append(row["path"])
    return bad


def apply(
    item: HandoverPlan,
    *,
    actor: str,
    reason: str = "",
    audit_path: Path | str | None = None,
    move: bool = False,
    clock: break_glass.Clock | None = None,
    policy: policy_loader.EnterprisePolicy | None = None,  # default-ok: None = 按全局策略文件现读上限（不传不等于不限）
) -> dict[str, Any]:
    """执行交接。先过管理员模式、再查体积上限、再落审计（写不进去就不搬），然后才复制校验。"""
    who = str(actor or "").strip()
    if not who:
        raise GovError(BAD_REQUEST, "谁在交接（actor 不能空）", param="actor")
    # ① 管理员模式：搬别人的项目（move=True 还会删源）是治理动作，没有令牌一个字节都不动。
    token = break_glass.require_active(clock=clock)
    # ② 全局策略的体积上限
    assert_within_bundle_cap(item.total_bytes, policy)
    # ③ 审计是必须的：治理动作没有审计就不执行（不靠调用方自觉传路径）
    if audit_path is None:
        raise GovError(BAD_REQUEST, "交接必须留审计（audit_path 不能空）", param="audit_path")
    now = time.time() if clock is None else float(clock())
    record = {
        "kind": "project_handover",
        "actor": who,
        "admin_id": token.admin_id,
        "break_glass_id": token.token_id,
        "reason": reason or token.reason,
        "source": str(item.source),
        "target": str(item.target),
        "files": len(item.entries),
        "total_bytes": item.total_bytes,
        "manifest_sha256": item.manifest_sha256,
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now)),
    }
    audit_chain.append(record, path=audit_path)  # 写不进去：503，不搬
    try:
        shutil.copytree(item.source, item.target, symlinks=True,
                        ignore=shutil.ignore_patterns(*SKIP_DIRS))
    except OSError as error:
        raise GovError(BAD_REQUEST, f"复制不过去（{error.strerror or error}）", target=str(item.target)) from None
    bad = verify_copy(item)
    if bad:
        raise GovError(BAD_REQUEST, "复制完对不上，交接中止（目标目录留作现场）", mismatched=bad[:20])
    marker_dir = item.target / HANDOVER_DIR
    marker_dir.mkdir(parents=True, exist_ok=True)
    (marker_dir / HANDOVER_NAME).write_text(json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    if move:
        oscompat.rmtree(item.source)
    return dict(record, moved=bool(move), verified=True)


def handover(
    source: Path | str,
    target: Path | str,
    *,
    actor: str,
    reason: str = "",
    audit_path: Path | str | None = None,
    move: bool = False,
    clock: break_glass.Clock | None = None,
    policy: policy_loader.EnterprisePolicy | None = None,  # default-ok: None = 按全局策略文件现读上限（不传不等于不限）
) -> dict[str, Any]:
    """plan + apply 一把做完。"""
    # 先要令牌：没有管理员模式时，连「这棵目录有多大」都不该先算给你看（401 优先于体积超限的 403）
    break_glass.require_active(clock=clock)
    return apply(plan(source, target, policy=policy), actor=actor, reason=reason, audit_path=audit_path,
                 move=move, clock=clock, policy=policy)


def history(project_root: Path | str) -> Mapping[str, Any] | None:
    """项目自己的交接记录（没有就 None）。"""
    path = Path(project_root) / HANDOVER_DIR / HANDOVER_NAME
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return None


def routes(app: Any) -> "list[Any]":
    """交接动作走 RPC：admin.handover.run / admin.handover.plan（只在管理面装配）。"""
    from ..base.rpc_base import Route

    async def handover_plan(params: dict, conn: Any) -> dict[str, Any]:
        p = params or {}
        # 清单里是别人项目的文件名与哈希：这也是跨用户信息，没有管理员模式不给（401，不是 403）
        break_glass.require_active()
        return plan(str(p.get("source") or ""), str(p.get("target") or "")).to_dict()

    async def handover_run(params: dict, conn: Any) -> dict[str, Any]:
        p = params or {}
        # 审计路径默认落在管理链上：调用方给不给都得留痕（不给也不会变成「不审计」）
        audit_path = p.get("audit_path") or break_glass.audit_log_path(
            getattr(app, "state_dir", None) if hasattr(app, "state_dir") else None)
        return handover(
            str(p.get("source") or ""),
            str(p.get("target") or ""),
            actor=str(p.get("actor") or ""),
            reason=str(p.get("reason") or ""),
            audit_path=audit_path,
            move=bool(p.get("move")),
        )

    return [
        Route("admin.handover.plan", rpc_guard(handover_plan), owner="U27-enterprise-governance", kind="read"),
        Route("admin.handover.run", rpc_guard(handover_run), owner="U27-enterprise-governance", kind="write"),
    ]
