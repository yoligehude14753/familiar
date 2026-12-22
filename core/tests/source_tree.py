# 扫树根用例的统一口径：**什么算「源码里真实存在的路径」**。test_endpoint_guard（全仓扫官方域名）与
# test_core_tunnel（扫「以 internal 身份登录」的脚本）都要「把树扫一遍」，两处共用这一份判据。
#
# 为什么要它（现场见 _verify_evidence/DEFECTS-PHASE2.md D-ENV-3 / D-ENV-5）：原来两处各写一组目录名挡构建产物
# （test_endpoint_guard 的 SKIP_DIRS、test_core_tunnel 兜底分支只看 node_modules）。只要有人在源码树里做过一次构建——
# web 产物 rsync 成树根的 web-dist-v1*/、windows 打包把 core/web 拷进 windows/resources/、linux 打包落 out-*/——
# 产物里带着这些字符串，用例就假红；每个 git archive 出来的 RC 树（没有 .git）都会踩一遍，人工逐条排除。
# 名单还会两头出错：漏一项红一次，凭手感加一项就可能把真源码整目录放过。
#
# 口径：**一份源码 = git 认得的路径**（已入库的 + 工作区里新增但没被 .gitignore 的）；.gitignore 命中的一律不算。
#   判据只有一处真源——仓库自己的 .gitignore，本模块不另立名单：一个目录该不该算源码，仓库早就用一个文件说明白了。
#   构建产物要新增（比如某次打包换了输出名），就补一行 .gitignore，用例不动；补漏/乱排也会被 git status 看见。
# 没有 .git 的树（git archive / rsync 出来的 RC）走同一个匹配器：临时 git 目录 + core.worktree 指到目标树、--no-index，
#   让 git 自己去解释树里的 .gitignore。于是「开发机上有 .git 的整树」和「分片机上拷出来的树」给同一个答案，
#   不会出现「Mac 绿、daheng 红」这种各红各的。
# 语义没有放松：被排除的只是 .gitignore 命中的东西。真源码——包括工作区里还没 git add 的新文件（--others）——
#   照旧扫；想靠 .gitignore 把真源码藏起来，就得改那个显眼的文件，也要过 code review，藏不住。
# 只用标准库 + PATH 里的 git（仓库本来就依赖 git；git 整个不可用时退化成本模块的 Python 匹配器，见 _ignored_by_patterns）。
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterator, Sequence
from fnmatch import fnmatch
from pathlib import Path

GIT = "git"
# 版本库元数据 / 依赖安装目录 / 缓存：不是源码也不是产物，走树时直接剪掉（这不算「排除口径」，只是别往里走；
# 它们照样在 .gitignore 里，真被 git 枚举时也不会出现）。判据本身仍然只有 .gitignore 一处。
NEVER_SOURCE = (".git", ".hg", ".svn", ".pytest_cache", ".ruff_cache", "__pycache__", "node_modules", ".venv", "venv")


def _env() -> dict[str, str]:
    """不改调用方的 git 状态：GIT_* 一概不传；系统级 / 用户级配置清掉，
    免得某台机器上的 core.excludesFile（~/.config/git/ignore）替仓库存一份「哪些文件不算源码」的私货。"""
    e = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    e["GIT_CONFIG_NOSYSTEM"] = "1"
    e["GIT_CONFIG_GLOBAL"] = os.devnull
    return e


def _git(args: Sequence[str], cwd: Path, stdin: bytes | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([GIT, *args], cwd=str(cwd), env=_env(), input=stdin,
                          capture_output=True, check=False)


def own_work_tree(root: Path) -> bool:
    """root 自己是不是一个 git 工作树的顶（不是「在某个仓库里面」：拷出来的子目录不该按别人的 .git 算）。"""
    r = _git(["-c", "core.excludesFile=", "rev-parse", "--show-toplevel"], root)
    return r.returncode == 0 and Path(os.fsdecode(r.stdout.strip())).resolve() == Path(root).resolve()


def _walk(root: Path, tops: Sequence[str]) -> Iterator[str]:
    """root 下的文件（给了 tops 就只看这些顶层，可以是 a/b 这种嵌套路径），跳过 NEVER_SOURCE。
    返回相对 root 的 posix 路径；符号链接目录不跟（跟进去可能自己套自己）。"""
    for top in tops or ("",):
        base = root / top if top else root
        if not base.is_dir():
            continue
        for d, dirs, files in os.walk(base):
            dirs[:] = [x for x in dirs if x not in NEVER_SOURCE]
            for f in files:
                yield (Path(d) / f).relative_to(root).as_posix()


def ignored(root: Path, rels: Sequence[str]) -> set[str]:
    """rels（相对 root 的 posix 路径）里被 .gitignore 命中的那一批。
    有 git 就用 git 自己的匹配器（临时 git 目录 + core.worktree，--no-index 所以不需要树里有 .git、也不看索引）；
    连 git 都没有时退化成本模块的匹配器。"""
    if not rels:
        return set()
    if shutil.which(GIT):
        return _ignored_by_git(root, rels)
    return _ignored_by_patterns(root, rels)


def _ignored_by_git(root: Path, rels: Sequence[str]) -> set[str]:
    d = tempfile.mkdtemp(prefix="pam-source-tree-")
    try:
        if _git(["init", "-q", "."], Path(d)).returncode != 0:
            return _ignored_by_patterns(root, rels)
        if _git(["config", "core.worktree", str(Path(root).resolve())], Path(d)).returncode != 0:
            return _ignored_by_patterns(root, rels)
        # -z：路径按 NUL 分隔，中文 / 空格文件名都不会被拆错；-c core.excludesFile= ：只用树里的 .gitignore
        r = _git(["-c", "core.excludesFile=", "check-ignore", "-z", "--stdin", "--no-index"], Path(d),
                 stdin=b"\0".join(os.fsencode(x) for x in rels) + b"\0")
        if r.returncode not in (0, 1):  # 1 = 一条都没命中，不是错
            return _ignored_by_patterns(root, rels)
        return {os.fsdecode(x) for x in r.stdout.split(b"\0") if x}
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _rules(root: Path) -> list[tuple[str, str, bool, bool]]:
    """把树里所有 .gitignore 摊平成 (所在目录, 模式, 是否取反, 是否只匹配目录)。"""
    out = []
    for gi in sorted(root.rglob(".gitignore")):
        base = gi.parent.relative_to(root).as_posix()
        try:
            lines = gi.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for ln in lines:
            s = ln.strip()
            if not s or s.startswith("#"):
                continue
            neg = s.startswith("!")
            pat = s[1:] if neg else s
            dir_only = pat.endswith("/")
            out.append((base, pat.rstrip("/"), neg, dir_only))
    return out


def _match(rel: str, base: str, pat: str, dir_only: bool) -> bool:
    """gitignore 的常用语义：带 / 的模式锚在 .gitignore 所在目录；不带 / 的按任一层名字匹配；
    `**` 用 fnmatch 的通配近似；目录模式命中目录本身或它下面的东西。"""
    if base != ".":
        if not rel.startswith(base + "/"):
            return False
        rel = rel[len(base) + 1:]
    if "/" in pat:  # 带 / 的：锚在这一层，不再按「任一层名字」匹配
        return (fnmatch(rel, pat) or rel.startswith(pat + "/") or fnmatch(rel, pat + "/**"))
    parts = rel.split("/")
    for i, name in enumerate(parts):
        if fnmatch(name, pat) and (i < len(parts) - 1 or not dir_only):
            return True
    return False


def _ignored_by_patterns(root: Path, rels: Sequence[str]) -> set[str]:
    """git 不可用时的兜底：按树里的 .gitignore 自己匹配（后写的规则覆盖前面的，`!` 取反）。"""
    rules = _rules(root)
    out = set()
    for rel in rels:
        hit = False
        for base, pat, neg, dir_only in rules:
            if _match(rel, base, pat, dir_only):
                hit = not neg
        if hit:
            out.add(rel)
    return out


def source_files(root: Path, tops: Sequence[str] = (), *, tracked_only: bool = False) -> list[str]:
    """root 下（给了 tops 就只看这些顶层）算作源码的相对路径（posix）。**构建产物 / .gitignore 命中的都不在结果里。**

    tracked_only=True：只要 git 已入库的（口径 = 原来 `git ls-files`：工作区里还没 add 的文件不扫）。
        没有 .git 的树分不清入库与否，按「全部未忽略的」给（兜底分支本来就是整目录扫）。
    tracked_only=False：已入库的 + 工作区里新增且没被忽略的（口径 = 原来直接 rglob 整棵树：新写的源码立刻算数）。
    """
    root = Path(root)
    if own_work_tree(root):
        args = ["-c", "core.excludesFile=", "ls-files", "-z", "--cached"]  # --cached 要显式写：只给 --others 时 git 只列未入库的
        if not tracked_only:
            args += ["--others", "--exclude-standard"]  # 新增但没被 .gitignore 的：照旧算源码
        if tops:
            args += ["--", *tops]
        r = _git(args, root)
        if r.returncode == 0:
            return [os.fsdecode(x) for x in r.stdout.split(b"\0") if x]
        # git 说不清（索引损坏之类）：走兜底，别把整棵树当成「没有源码」
    rels = sorted(set(_walk(root, tops)))
    drop = ignored(root, rels)
    return [r for r in rels if r not in drop]


# 仓库里声明「什么不入库」的那批文件；临时树要跟真仓库同一个口径，就得带上同一批（测试不另写一份目录名单）
GITIGNORE_FILES = (".gitignore", "core/.gitignore", "e2e/.gitignore", "ios/.gitignore", "macos/.gitignore",
                   "relay/.gitignore", "web/.gitignore", "windows/.gitignore")


def copy_gitignores(dst: Path, src: Path) -> None:
    """把 src 树里的 .gitignore 抄到 dst 的同名位置（src 里没有的跳过）。"""
    for rel in GITIGNORE_FILES:
        s = Path(src) / rel
        if s.is_file():
            d = Path(dst) / rel
            d.parent.mkdir(parents=True, exist_ok=True)
            d.write_text(s.read_text(encoding="utf-8"), encoding="utf-8")
