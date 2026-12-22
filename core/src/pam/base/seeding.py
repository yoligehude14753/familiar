# 工作区种子与检索的通用小工具：pam/seeds/<kind>/ 拷进工作区并按哈希清单升级、目录哈希、关键词打分。
# skills（技能）和 connectors（连接器）各自用，互不依赖（docs/design/modules.md 解耦规则 1）；skills.py 照旧导出这些名字。
# 用法：seed_tree("connectors", root, upgrade=True); tree_hash(dir); score(terms, heads, body)
from __future__ import annotations

import hashlib
import os
import json
import shutil
from pathlib import Path
from . import oscompat
from . import respath

SEEDS_MANIFEST = ".seeds.json"


def score(terms: list[str], heads: list[str], body: str) -> float:
    """head 字段命中权重 3，正文命中 1（按出现与否计，不按次数）。"""
    h = " ".join(heads).lower()
    b = (body or "").lower()
    s = 0.0
    for t in terms:
        tl = t.lower()
        if tl in h:
            s += 3
        elif tl in b:
            s += 1
    return s


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else ""


def tree_hash(d: Path) -> str:
    """目录内容哈希：按相对路径排序，路径和内容一起进哈希。"""
    h = hashlib.sha256()
    for f in sorted(p for p in d.rglob("*") if p.is_symlink() or p.is_file()):
        rel = f.relative_to(d).as_posix().encode()
        if f.is_symlink():  # 符号链接只记它指向哪，不读它指到的文件（可能在目录外）
            h.update(rel + b"\0->" + os.readlink(f).encode(errors="surrogateescape") + b"\0")
        else:
            h.update(rel + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()


def _copy_seed(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst)
    for f in dst.rglob("*"):
        if f.is_file() and f.parent.name == "bin":
            f.chmod(0o755)


def _keep_local(dest: Path, target: Path, cur: str) -> str:
    keep = dest / "_local" / f"{target.name}-{cur[:8]}"
    if not keep.exists():
        keep.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(target, keep)
    return keep.name


def seed_tree(kind: str, dest: Path, upgrade: bool = False, report: dict | None = None, own: bool = False) -> list[str]:
    """把 pam/seeds/<kind>/<x>/ 拷进 dest/<x>/。upgrade=False：已存在的目录不动。
    upgrade=True（skills，R-SK-05）：按 dest/.seeds.json 记的种子哈希判断，种子变了就整份替换；
    工作区副本和上次装的种子对不上（被人改过）时，先挪到 dest/_local/<x>-<哈希前 8 位>/ 再替换。返回新拷入或升级的名字。
    own=True 且有清单时（skills，T-420）：新版新加的种子和工作区里已有的同名目录（用户自己的）撞名，留着用户那份、这个种子不装、不进清单；
    清单里有、新版去掉的种子跟着下线（没改过的删掉，改过的挪进 _local）。report 给了就记下 kept_local [(名字, _local 目录名)]、
    removed、skipped，调用方据此写「最近变化」。"""
    src = respath.pkg_file("seeds", kind)
    out = []
    rep = report if report is not None else {}
    for k in ("kept_local", "removed", "skipped"):
        rep.setdefault(k, [])
    dest.mkdir(parents=True, exist_ok=True)
    mpath = dest / SEEDS_MANIFEST
    had_manifest = upgrade and mpath.exists()
    try:
        manifest = json.loads(mpath.read_text(encoding="utf-8")) if had_manifest else {}
    except ValueError:
        manifest, had_manifest = {}, False
    changed = False
    seeds = sorted(d for d in src.iterdir() if d.is_dir())
    for d in seeds:
        target = dest / d.name
        want = tree_hash(d) if upgrade else ""
        if not target.exists():
            _copy_seed(d, target)
            out.append(d.name)
        elif own and had_manifest and d.name not in manifest and tree_hash(target) != want:
            rep["skipped"].append(d.name)  # 用户先有的同名技能：不挪走，也不当自带的管
            continue
        elif upgrade and manifest.get(d.name) != want:
            cur = tree_hash(target)
            if cur != want:
                if manifest.get(d.name) != cur:  # 不是上次装的那份：保留一份本地副本
                    rep["kept_local"].append((d.name, _keep_local(dest, target, cur)))
                oscompat.rmtree(target)
                _copy_seed(d, target)
                out.append(d.name)
        if upgrade and manifest.get(d.name) != want:
            manifest[d.name] = want
            changed = True
    if own and had_manifest:
        names = {d.name for d in seeds}
        for gone in sorted(set(manifest) - names):
            target = dest / gone
            if target.is_dir():
                cur = tree_hash(target)
                if cur != manifest[gone]:
                    rep["kept_local"].append((gone, _keep_local(dest, target, cur)))
                oscompat.rmtree(target)
                rep["removed"].append(gone)
            del manifest[gone]
            changed = True
    if upgrade and changed:
        mpath.write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return out
