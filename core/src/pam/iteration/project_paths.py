# 项目内的路径口径（唯一一处「记录里怎么存路径」的定义）。
#
# 为什么存在（L4 验收 P1：项目包每次发布都被自己的索引命中脱敏规则）：
#   索引 / 账本 / 检查点 / 会话归档原本照抄**喂进来的那串字符**——真实模型给的是本机绝对路径
#   （`/home/ai/proj/交付物/结论.md`、`/Users/me/proj/底稿/明细.csv`），于是同一个项目自己的文件
#   在账本里变成了绝对路径。后果有三层：
#     ① 打包时的导出脱敏闸（share_sync/export_gate.py 的 `home_dir_path`）每次都命中自己的记录，
#        回执永远是「redacted: N」，真正的**外部**路径泄露反而看不出来；
#     ② 项目搬到别的目录 / 换台机器之后，账本里的绝对路径指向上一台机器的位置，交付物清单直接空掉；
#     ③ 包发到别人机器上，那些路径对接收方毫无用处，只泄漏发件方的目录结构。
#
# 口径（写入侧统一，读取侧认同老数据）：
#   · **项目内**的文件一律记**相对项目根**的 posix 路径（`交付物/结论.md`）；
#   · **外部依赖**（项目外的绝对路径）原样保留——那是真的外部引用，导出闸该拦就拦；
#   · 旧记录里已经存成绝对路径的，读的时候用同一个函数归一（幂等：相对进 → 相对出），
#     项目搬过家（旧前缀在盘上已经不存在）时按「能对上盘的最长尾巴」还原成相对路径；
#   · 不写迁移脚本回写旧库：账本 / 检查点是历史，只在新写入时归一。
#
# 用法：
#   from pam.iteration.project_paths import rel_to_root, relativize_text, relativize_value
#   rel_to_root("/home/ai/proj/交付物/x.md", "/home/ai/proj")   # "交付物/x.md"
#   rel_to_root("/data/别人的底稿.xlsx", "/home/ai/proj")        # 原样（外部依赖）
#   rel_to_root("交付物/x.md", "/home/ai/proj")                  # "交付物/x.md"（幂等）
#   relativize_text("把 /home/ai/proj/底稿/a.csv 改一下", "/home/ai/proj")
#   relativize_value({"path": "/home/ai/proj/a.md"}, "/home/ai/proj")  # {"path": "a.md"}
from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any

from ..base.oscompat import posix

__all__ = ["rel_to_root", "relativize_text", "relativize_value", "root_forms"]


def _clean(text: str) -> str:
    """posix + 去掉开头的 `./`、末尾多余的 `/`（`交付物/x.md/` → `交付物/x.md`）。"""
    out = posix(text)
    while out.startswith("./"):
        out = out[2:]
    if len(out) > 1 and out.endswith("/"):
        out = out.rstrip("/")
    return out


def root_forms(root: str | os.PathLike[str] | None) -> tuple[str, ...]:
    """项目根在文本里可能出现的几种写法（原样 / 真实路径 / 正斜杠）：长串在前，替换时先长后短。"""
    if root is None:
        return ()
    forms: list[str] = []
    raw = str(root)
    for item in (raw, posix(raw)):
        if item and item not in forms:
            forms.append(item)
    try:
        real = str(Path(raw).resolve())
    except OSError:
        real = ""
    if real and real not in forms:
        forms.append(real)
    # 长串先替换：`/a/b` 与 `/a/b/` 同时命中时先动长的，免得留下半截
    return tuple(sorted(forms, key=len, reverse=True))


def _is_inside(target: Path, base: Path) -> str:
    """target 在 base 里面就返回相对 posix 路径，否则空串。软链两种形态都比一遍。"""
    for cand in (target, _resolved(target)):
        for root_cand in (base, _resolved(base)):
            try:
                rel = cand.relative_to(root_cand).as_posix()
            except ValueError:
                continue
            if rel and rel != ".":
                return rel
    return ""


def _resolved(path: Path) -> Path:
    try:
        return path.resolve()
    except OSError:  # 权限 / 坏软链：按原样比
        return path


def rel_to_root(path: Any, root: str | os.PathLike[str] | None) -> str:
    """项目内文件 → 相对项目根的 posix 路径；外部依赖原样返回；旧绝对路径（项目搬过家）按尾巴还原。

    幂等：已经是相对路径的，原样（只做正斜杠与 `./` 归一）。
    """
    text = _clean(str(path or ""))
    if not text or root is None:
        return text
    if not os.path.isabs(text):
        return text
    base = Path(str(root))
    target = Path(text)
    rel = _is_inside(target, base)
    if rel:
        return rel
    # 项目搬过家：旧记录里的前缀在新机器上已经不存在，退到「能对上盘的最长尾巴」
    parts = PurePosixPath(text).parts
    for index in range(1, len(parts)):
        tail = "/".join(parts[index:])
        if not tail or tail == ".." or ".." in tail.split("/"):
            continue
        try:
            if (base / tail).exists():
                return tail
        except OSError:  # 权限 / 坏盘：这一截判不了，继续往下退
            continue
    return text  # 真的是项目外的路径：原样留着，导出闸该拦就拦


def relativize_text(text: str, root: str | os.PathLike[str] | None) -> str:
    """一段自由文本里的项目根前缀换成相对写法（`/home/ai/proj/a.md` → `a.md`，光秃秃的项目根 → `.`）。

    「光秃秃的项目根」只在**后面不是路径续写字符**时才换（`/home/ai/proj。` 换、`/home/ai/proj-另一套/x` 不换）：
    项目根的字符串前缀也出现在隔壁目录名里（`proj-next`、`proj2`），那不是本项目，不能跟着改。
    """
    if not text or root is None:
        return str(text)
    out = str(text)
    for form in root_forms(root):
        for sep in ("/", "\\"):
            out = out.replace(form + sep, "")
    for form in root_forms(root):
        out = re.sub(re.escape(form) + r"(?![\w.~-])", ".", out)
    return out


def relativize_value(value: Any, root: str | os.PathLike[str] | None) -> Any:
    """递归归一：整体是一个项目内绝对路径的字符串换成相对，其余字符串只换掉文本里的项目根前缀。

    会原样保留键名、顺序与类型（`tuple` 还是 `tuple`），只动字符串内容。
    """
    if root is None:
        return value
    if isinstance(value, Mapping):
        return {key: relativize_value(item, root) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        seq = [relativize_value(item, root) for item in value]
        return type(value)(seq) if isinstance(value, tuple) else seq
    if isinstance(value, str):
        text = _clean(value)
        if os.path.isabs(text) and _is_inside(Path(text), Path(str(root))):
            return rel_to_root(value, root)
        return relativize_text(value, root)
    return value
