# 云电脑页「项目与网页」（MVP T7-8）：列出 Core 所在机器上做过的东西——托管网页 sites/<token>/（create_web / create_app）和工作区 projects/<名字>/（exec.run 里建的项目），
# 每项带最近修改、版本数和手机能直接打开的完整地址（workplace.open_base）；projects.versions 列某一项的各版，网页每版给 @n 只读地址。
# 用法：rpc.py 的 DOMAINS 调 routes(app) 登记。依赖：builders（site_token / versions / version_items）、workplace、工作区 git。
from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

from ..guard import subproc
from ..chat import user_text
from ..base.rpc_base import Route

GIT_TIMEOUT_S = 30  # 读项目提交的 git 只读命令，超时整组结束、按没有输出处理

if TYPE_CHECKING:
    from ..app import App

PROJECTS_DIR = "projects"
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next", "target"}
WALK_CAP = 3000  # 找最近修改时间时最多看这么多个文件，大项目不拖慢列表
NAME = re.compile(r"^[^/\\.][^/\\]{0,127}$")


def _site_items(app: "App") -> list[dict]:
    from .builders import site_key, site_token, versions
    from .workplace import open_base

    base = open_base(app)
    out = []
    for row in app.artifacts.list():
        tok = site_token(row["path"])
        if not tok:
            continue
        vs = versions(app, row)
        info = app.artifacts.file_info(row)
        url = f"/v1/sites/{site_key(app, tok)}/{'/'.join(row['path'].split('/')[2:])}"  # 主人自己的地址，不带指纹：以后再改，打开的也是最新的
        out.append({"id": f"site:{row['artifact_id']}", "type": "site", "kind": row["kind"], "name": user_text.title(row["title"]),
                    "artifact_id": row["artifact_id"], "project_dir": f"sites/{tok}/",
                    "updated_at": (vs[-1]["at"] * 1000 if vs else 0) or info.get("mtime") or int(row["created_at"] * 1000),
                    "versions_total": len(vs), "url": url, **({"open_url": base + url} if base else {})})
    return out


# 项目目录是模型建的，里面的 .git/config 不可信：不跑它配的 fsmonitor / hooks / pager / 外部 diff
GIT_HARDEN = ["-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull, "-c", "core.pager=cat", "-c", "core.sshCommand=false",
              "-c", "diff.external=", "-c", "protocol.ext.allow=never", "-c", "core.quotePath=false"]


def _git(root: Path, *args: str) -> str:
    try:
        r = subproc.run_sync(["git", *GIT_HARDEN, *args], timeout=GIT_TIMEOUT_S, cwd=root, text=True)
    except (OSError, subproc.TimeoutExpired):
        return ""
    return r.stdout if r.returncode == 0 else ""


def _repo_log(app: "App", name: str, n: int) -> tuple[int, list[dict]]:
    """项目的提交（新的在前）：项目自己有 .git 用它，没有就看工作区 git 里动过 projects/<名字>/ 的提交。返回 (总数, 前 n 条)。"""
    root = app.ws.path(f"{PROJECTS_DIR}/{name}")
    if (root / ".git").exists():
        total = _git(root, "rev-list", "--count", "HEAD").strip()
        log = _git(root, "log", f"-{n}", "--format=%H%x1f%ct%x1f%s")
        items = [{"commit": h, "at": int(ct or 0), "message": msg} for h, ct, msg in (ln.split("\x1f", 2) for ln in log.splitlines() if ln.count("\x1f") == 2)]
        return (int(total) if total.isdigit() else len(items)), items
    hs = app.ws.history(f"{PROJECTS_DIR}/{name}", 1000)
    return len(hs), [{"commit": h["commit"], "at": h["at"], "message": h["message"]} for h in hs[:n]]


def _latest_mtime(root: Path) -> float:
    best, seen = 0.0, 0
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS and not x.startswith(".")]
        for f in files:
            try:
                best = max(best, os.stat(os.path.join(d, f)).st_mtime)
            except OSError:
                pass
            seen += 1
            if seen >= WALK_CAP:
                return best
    return best


def _repo_items(app: "App") -> list[dict]:
    try:
        top = app.ws.path(PROJECTS_DIR)
    except ValueError:
        return []
    if not top.is_dir():
        return []
    out = []
    for d in sorted(top.iterdir()):
        if not d.is_dir() or not NAME.match(d.name):
            continue
        total, log = _repo_log(app, d.name, 1)
        at = max(log[0]["at"] if log else 0, _latest_mtime(d)) or d.stat().st_mtime
        out.append({"id": f"project:{d.name}", "type": "project", "name": d.name, "project_dir": f"{PROJECTS_DIR}/{d.name}/",
                    "updated_at": int(at * 1000), "versions_total": total})
    return out


def list_projects(app: "App") -> dict:
    from .workplace import label

    items = sorted(_site_items(app) + _repo_items(app), key=lambda x: x["updated_at"], reverse=True)
    return {"where": label(app), "projects": items}


def project_versions(app: "App", pid: str, limit: int = 50) -> dict | None:
    """{id} 的各版，新的在前：网页同 artifacts.versions 每项（kind / change / file），另带 url（@n 只读）和 open_url；项目是提交 {version, at, message, current?}。"""
    kind, _, key = pid.partition(":")
    if kind == "site":
        from .builders import _version_url, site_token, version_items, versions
        from .workplace import open_base

        row = app.db.one("SELECT * FROM artifacts WHERE artifact_id=? AND deleted=0", (key,))
        if not row or not site_token(row["path"]):
            return None
        vs = versions(app, row)
        base = open_base(app)
        items = []
        for it in version_items(app, row, vs, limit):
            u = _version_url(row, it["version"], app)
            items.append({**it, "url": u, **({"open_url": base + u} if base and u else {})})
        return {"id": pid, "type": "site", "name": user_text.title(row["title"]), "artifact_id": row["artifact_id"], "total": len(vs), "versions": items}
    if kind == "project" and NAME.match(key):
        try:
            root = app.ws.path(f"{PROJECTS_DIR}/{key}")
        except ValueError:
            return None
        if not root.is_dir():
            return None
        total, log = _repo_log(app, key, limit)
        items = [{"version": total - i, "at": h["at"] * 1000, "message": h["message"], **({"current": True} if i == 0 else {})} for i, h in enumerate(log)]
        return {"id": pid, "type": "project", "name": key, "total": total, "versions": items}
    return None


def routes(app) -> "list[Route]":
    from ..base.rpc_base import RpcError, need

    async def projects_list(p: dict, conn) -> dict:
        return await asyncio.to_thread(list_projects, app)

    async def projects_versions(p: dict, conn) -> dict:
        need(p, "id")
        r = await asyncio.to_thread(project_versions, app, str(p["id"]))
        if r is None:
            raise RpcError("not_found", "没有这个项目")
        return r

    async def projects_rekey(p: dict, conn) -> dict:
        """{id: "site:<artifact_id>"} → 给网页换一个新的能改数据的地址，旧地址立刻打不开；只读分享链接不受影响。返回 {id, url, open_url?}。"""
        from .builders import refresh_cards, site_rekey, site_token
        from ..store.events import ARTIFACTS_UPDATED
        from .workplace import open_base

        need(p, "id")
        kind, _, aid = str(p["id"]).partition(":")
        row = app.db.one("SELECT * FROM artifacts WHERE artifact_id=? AND deleted=0", (aid,)) if kind == "site" else None
        tok = site_token(row["path"]) if row else None
        if not tok:
            raise RpcError("not_found", "没有这个网页")
        key = site_rekey(app, tok)
        refresh_cards(app, aid)
        app.bus.emit(ARTIFACTS_UPDATED, {"artifact_id": aid, "change": "updated"})
        url = f"/v1/sites/{key}/{'/'.join(row['path'].split('/')[2:])}"
        base = open_base(app)
        return {"id": p["id"], "url": url, **({"open_url": base + url} if base else {})}

    return [
        Route("projects.list", projects_list, owner="U16-artifacts-office", kind="read"),
        Route("projects.versions", projects_versions, owner="U16-artifacts-office", kind="read"),
        Route("projects.rekey", projects_rekey, owner="U16-artifacts-office", kind="write")]
