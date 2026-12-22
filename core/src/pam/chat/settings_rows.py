# 设置根页的行（settings.rows，proto/CONTRACT.md「设置」）：有哪些行、分在哪一组、挂在哪个功能模块上，三端设置页都读这一份。
# 组就是 SECTION_IDS 这五组（主功能 / 模型与设备 / 提醒与偏好 / 数据与权限 / 关于）；组的显示名和行的显示名、图标都在端上按 key 映射，Core 只下发 key。
# 数据在 modules/settings_rows.toml；行名和图标留在端上（按 key 取自己的文案表），本机才知道的显示条件（Mac 壳、应用锁、功能是否已在主栏）也留在端上。
from __future__ import annotations

import tomllib
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from ..base import respath
from ..base.rpc_base import Route

if TYPE_CHECKING:
    from ..app import App

PATH = respath.pkg_file("modules", "settings_rows.toml")
SECTION_IDS = ("main", "models", "preferences", "security", "about")


@lru_cache(maxsize=1)
def load(path: Path = PATH) -> dict:
    """读登记文件：{sections: [{id, rows: [{key, section, module?, native_only?, own_page?}]}], subpages: [{key, module}]}。格式不对直接抛（启动时就报）。"""
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    seen: set[str] = set()
    sections = []
    for sec in raw.get("section", []):
        rows = []
        for r in sec["rows"]:
            if r["key"] in seen:
                raise ValueError(f"设置行重复：{r['key']}")
            seen.add(r["key"])
            row = {"key": r["key"], "section": sec["id"]}
            if r.get("module"):
                row["module"] = r["module"]
            if r.get("native_only"):
                row["native_only"] = True
            if r.get("own_page"):
                row["own_page"] = True
            rows.append(row)
        sections.append({"id": sec["id"], "rows": rows})
    subpages = [{"key": s["key"], "module": s["module"]} for s in raw.get("subpage", [])]
    return {"sections": sections, "subpages": subpages}


def rows(app: "App | None" = None) -> dict:
    d = load()
    return {"sections": [{"id": s["id"], "rows": [dict(r) for r in s["rows"]]} for s in d["sections"]], "subpages": [dict(s) for s in d["subpages"]]}


def routes(app) -> "list[Route]":
    async def settings_rows(p, conn):
        return rows(app)

    return [Route("settings.rows", settings_rows, owner="U14-session-persona", kind="read")]
