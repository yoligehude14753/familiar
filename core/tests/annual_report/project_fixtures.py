"""测试夹具：显式产品项目登记（`.familiar/project.json`）。

只给正例场景造项目身份，不调用产品实现、不靠 cwd / git 根 / basename 猜项目。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path


def register_project(root: str | Path, name: str, *, project_id: str | None = None) -> str:
    base = Path(root)
    base.mkdir(parents=True, exist_ok=True)
    pid = project_id or ("prj_" + hashlib.sha1(str(base.resolve()).encode("utf-8")).hexdigest()[:12])
    path = base / ".familiar" / "project.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema": 1, "project_id": pid, "name": name}, ensure_ascii=False), encoding="utf-8")
    return pid
