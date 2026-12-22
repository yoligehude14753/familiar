# 交付物清单的**唯一**序列化处（D-03）：成员端 `projects.get` 的项目头与访客端 `/v1/shared/<tok>/`
# 的项目头吃同一份函数，不许各写一套（两份口径迟早跑偏：一边列得出来、一边恒空态）。
#
# 口径（与 `review/fixture_entry` 的清单约定同一处）：
#   * 只认账本 `changes[]` 里落在 `交付物/` 目录下的路径；
#   * 每个路径取**最新一版**（`recs` 必须已经是 at 倒序，第一次遇到的就是最新）；
#   * `op=delete` 的不进清单；账本里写了但文件已经不在的也不进清单（点下载只会 404，不如如实不列）；
#   * 越界路径（`../x`、项目外的绝对路径、软链逃逸）一律不算；
#   * 账本里的绝对路径先按项目根归一（`/home/ai/proj/交付物/a.md` → `交付物/a.md`，含项目搬家后的旧前缀），
#     归不回来的才算越界 —— 老账本存的是本机绝对路径，不归一的话换台机器清单就整片空了（L4 P1）。
#
# 用法::
#
#     from pam.project import deliverables
#     items = deliverables.items(row["root"], deliverables.records_newest_first(row["root"]))
#     # → [{"path": "交付物/回复.md", "it_id": "it_0002", "version": "v2", "bytes": 120, ...}]
from __future__ import annotations

from pathlib import Path

from ..group_core.dto import DeliverableItemDTO
from ..iteration import ledger
from ..iteration.project_paths import rel_to_root
from . import service

DELIVERABLE_DIR = "交付物"


def in_deliverable_dir(rel: str) -> bool:
    """这条路径是不是交付物（`交付物/` 下）：项目目录约定，与访客端下载口同一个判断。"""
    prefix = DELIVERABLE_DIR + "/"
    return rel.startswith(prefix) and len(rel) > len(prefix)


def inside(root: Path, rel: str) -> bool:
    """`root/rel` 是不是项目目录里的真文件（越界、绝对路径、软链逃逸、不存在的都算不是）。"""
    try:
        target = (root / rel).resolve()
        target.relative_to(root)
    except (OSError, ValueError):
        return False
    return target.is_file()


def records_newest_first(root: str | Path) -> list[dict]:
    """账本折叠后的各行，**最新在前**（`at` 倒序）：交付物清单按它取「每个路径的最新一版」。"""
    events, _bad = ledger.read_events(service.ledger_path(str(root)))
    return list(reversed(ledger.fold(events)))


def items(root: str | Path, recs: list[dict]) -> list[dict]:
    """交付物清单：账本 `changes[]` 里交付物目录下的路径，每个路径取最新一版（带产出它的 it_id / 版本 / 时间）。

    `recs` 必须是 at 倒序（`records_newest_first` 的产物）。返回的是 `DeliverableItemDTO.to_dict()`
    的列表——成员端与访客端拿到的键与值完全一样（tests/group/test_project_deliverables.py 逐键比对）。
    """
    base = Path(str(root)).resolve()
    seen: dict[str, dict] = {}
    for rec in recs:
        for change in rec.get("changes") or []:
            if not isinstance(change, dict):
                continue
            # 老账本里存的是本机绝对路径（L4 P1）：先归一成相对，否则 `交付物/` 前缀判不过，
            # 项目搬家 / 换机之后交付物清单整片空掉。
            rel = rel_to_root(change.get("path") or "", base)
            if not rel or rel in seen or str(change.get("op") or "") == "delete":
                continue
            if not in_deliverable_dir(rel) or not inside(base, rel):
                continue
            seen[rel] = DeliverableItemDTO(path=rel, it_id=str(rec.get("it_id") or ""),
                                           version=rec.get("version"), bytes=change.get("bytes"),
                                           updated_at=rec.get("at"),
                                           summary=str(change.get("summary") or "")).to_dict()
    return list(seen.values())


__all__ = ["DELIVERABLE_DIR", "in_deliverable_dir", "inside", "items", "records_newest_first"]
