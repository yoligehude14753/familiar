# 界面上不露出本机路径：目标分组标题、「从 X 接过来」那一行里的项目名，路径或目录 slug 都换成项目名（K20 冒烟：「/Users/yoligehude › Familiar」「Users-yoligehude-Documents-pam-muse-ref」）。
# 用法：project_label(x) = 项目目录（真路径，或 Cursor 把路径压成 Users-name-Documents-proj 的目录名）→ 项目名；node_label(name) = 大事名字里带路径时换成最后一段。
# 都是纯函数，没有可用的名字时返回空串（调用方不显示这一项）。端上 Android 有同样的函数（ui/ShownPath.kt）给旧 Core 兜底。
from __future__ import annotations

import re

_MEANINGLESS = re.compile(r"^(?:[0-9a-f]{6,}|\d{4}[-_.]?\d{2}[-_.]?\d{2}|\d+|tmp|temp|workspace|project|untitled|new)$", re.I)
_SEP = re.compile(r"[\\/]+")
# Cursor 等工具把目录路径存成一段短横线串：Users-<用户>-Documents-项目、home-<用户>-code-项目、c-Users-<用户>-项目
_SLUG_HOME = re.compile(r"^(?:[A-Za-z]-)?(?:Users|home)-[^-]+-", re.I)
_SLUG_CONTAINER = re.compile(r"^(?:Documents|Desktop|Downloads|Projects?|Code|Dev|Developer|src|work|workspace|GitHub|repos?|git)-", re.I)
_HOME_ONLY = re.compile(r"^(?:/(?:Users|home)/[^/]+|[A-Za-z]:[\\/]Users[\\/][^\\/]+)[\\/]*$", re.I)


def _pathlike(s: str) -> bool:
    return bool(_SEP.search(s) or re.match(r"^[A-Za-z]:", s) or s.startswith("~"))


def _tail(path: str) -> str:
    parts = [p for p in _SEP.split(path.strip()) if p and p != "~" and not re.fullmatch(r"[A-Za-z]:", p)]
    for p in reversed(parts[-2:]):
        if not _MEANINGLESS.match(p):
            return p[:60]
    return ""


def project_label(project: str) -> str:
    """项目目录 → 项目名：真路径取最后一段有意义的目录名；目录 slug 去掉「Users-用户-」和 Documents / Desktop 这类外层目录；都没有返回空串。"""
    p = str(project or "").strip().rstrip("/\\")
    if not p:
        return ""
    if _pathlike(p):
        return _tail(p)
    s = _SLUG_HOME.sub("", p, count=1)
    if s == p:
        return "" if _MEANINGLESS.match(p) else p[:60]
    return (_SLUG_CONTAINER.sub("", s, count=1) or s)[:60]


def node_label(name: str) -> str:
    """大事的名字：带路径的换成最后一段；用户的主目录（/Users/名字）本身就是名字时保留名字那一段，不露「/Users」。"""
    n = str(name or "").strip()
    if not n or not _pathlike(n):
        return n
    if _HOME_ONLY.match(n):
        return _SEP.split(n.rstrip("/\\"))[-1][:60]
    return _tail(n) or n.lstrip("~/\\")[:60]
