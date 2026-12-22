# FIX-09（Familiar Group Review §3 FIX-09 / §4.2 第 5 条）：store/workspace.py 里那套自带版本库（588 行）整体委托给
# store/versioned_root.py 之后的**边界等价性**核验。test_versioned_root.py 测的是新实现自己的行为，这里测的是「与老实现一致」。
#
# 真相来源（两边都读过，注释里写的是老代码在这些边界上到底怎么做的）：
#   老实现：git show 7acc8511^:core/src/pam/store/workspace.py（代码就在 Workspace 类里）
#   新实现：git show 7acc8511:core/src/pam/store/versioned_root.py（搬到 VersionedRoot / ContentCommit，Workspace 变成默认实例包装）
# 每条用例只断言「老语义原样保留」，不按新实现调整口径；新实现真的不等价时用例就该红。
#
# 不 skip 任何一条：这些语义本身就依赖系统 git 和一个写得进去的工作根，缺了就该失败，不该被藏起来。
# 跨平台那一条（边界 7）用静态扫描表达，不要求真跑 Windows——口径同 tests/test_windows_compat_scan.py（扫语法树，不扫字符串）。
#
# 跑：cd core && PYTHONPATH=src <venv>/bin/python -m pytest tests/group/test_workspace_equivalence.py -q

from __future__ import annotations

import ast
import errno
import hashlib
import os
import subprocess
from pathlib import Path

# 磁盘护栏不看跑测试那台机器的剩余空间（口径同 tests/conftest.py：这两个变量要在 import pam 之前到位）
os.environ.setdefault("PAM_MIN_DISK_GB", "0")
os.environ.setdefault("PAM_DISK_TIERS", "0")

from pam.store import workspace as wsmod  # noqa: E402
from pam.store.workspace import BULK_BYTES, Workspace  # noqa: E402

_GIT_ID = list(wsmod.GIT_ID)


def _clean_env() -> dict[str, str]:
    """不带 GIT_* 的环境（老实现的 _env() 就是这条口径：不让外面的 GIT_DIR / GIT_INDEX_FILE 把库指到别处）。"""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _ws(tmp_path: Path, name: str = "ws") -> Workspace:
    ws = Workspace(tmp_path / name)
    ws.init()  # 模板文件同步补；版本库的收拾（搬旧库 / 建库 / 首次提交）排在提交线程第一个
    ws.flush()
    return ws


def _ls_files(ws: Workspace) -> list[str]:
    """版本库里记着的路径。-z：git 不加引号、不转义，名字里有空格 / 通配符 / 中文时能逐条对上。"""
    return sorted(x for x in ws._git("-c", "core.quotePath=false", "ls-files", "-z").stdout.split("\0") if x)


def _exclude_lines(ws: Workspace) -> list[str]:
    return (ws.git_dir / "info" / "exclude").read_text(encoding="utf-8").splitlines()


def _raw(ws: Workspace, *args: str, input: bytes | None = None) -> subprocess.CompletedProcess:
    """绕开 _git 直接起 git：造非 UTF-8 路径这种只能走字节的场合用（普通断言一律走 ws._git）。"""
    return subprocess.run(["git", f"--git-dir={ws.git_dir}", f"--work-tree={ws.root}", *_GIT_ID, *args],
                          cwd=ws.root, input=input, capture_output=True, env=_clean_env())


def _tree_hash(root: Path) -> str:
    """一个目录下所有内容（路径 + 字节）的哈希：判断「一字节都没变」用，比逐个文件比对更难糊弄过去。"""
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        h.update(p.relative_to(root).as_posix().encode("utf-8", "surrogateescape"))
        h.update(b"\0")
        if p.is_file() and not p.is_symlink():
            h.update(p.read_bytes())
    return h.hexdigest()


def _git_init_and_commit(path: Path, message: str) -> None:
    """在 path 里建一个真正的业务版本库（用它自己的 git，不经过 Workspace）。"""
    for argv in (["git", "init", "-q"], ["git", *_GIT_ID, "add", "-A"], ["git", *_GIT_ID, "commit", "-q", "-m", message]):
        subprocess.run(argv, cwd=path, check=True, capture_output=True, env=_clean_env())


# =====================================================================================================================
# 边界 1：含空格与通配符的文件名 —— `*` `[` `?` 只能当普通字符
# =====================================================================================================================
def test_boundary1_space_and_wildcard_names_are_literal(tmp_path):
    """老代码怎么做的（7acc8511^:workspace.py）：
    写：`p = self.path(rel)` → `Path(root / rel)`，`.resolve()` 之后 `.relative_to(...).as_posix()`，全程字面字符串，
        没有任何 glob 展开（`p.parent.mkdir` 也是字面目录名）。
    提交：`paths` 原样交给 `git add -A -- <paths>` / `git commit --only -- <paths>`。git 对「正好是一个存在的路径」的
        pathspec 按字面匹配（先试字面、再试 glob），所以 `a [1]*.md` 这种名字原样入库。
    转义：只有**写进 info/exclude 的大文件路径**过一遍 `_glob_escape`（把 `\\` `*` `?` `[` 各补一个反斜杠，
        末尾空格再补一个反斜杠）——那是 gitignore 语法要求，不是工作路径的规则。
    委派之后 `_glob_escape` 从 workspace 消失（搬进 versioned_root），但上面三条语义必须一模一样。"""
    ws = _ws(tmp_path)
    literal = ["a [1]*.md", "b?c.txt", "d*.log"]
    twins = ["a 1x.md", "bxc.txt", "dx.log"]  # 名字正好是「字面名字被当通配符展开」的结果
    for name in literal:
        ws.write(name, "字面 " + name + "\n", commit_msg="写 " + name)
    for name in twins:
        ws.write(name, "兄弟 " + name + "\n", commit_msg="写 " + name)
    ws.flush()

    tracked = _ls_files(ws)
    for name in [*literal, *twins]:
        assert name in tracked, (name, tracked)  # 一个都不能变成别的拼法、也不能互相顶掉

    # 盘上也是字面名字：没有被「展开」成一个新文件
    for name in literal:
        assert (ws.root / name).is_file() and (ws.root / name).read_text(encoding="utf-8") == "字面 " + name + "\n"
    for name in twins:
        assert (ws.root / name).read_text(encoding="utf-8") == "兄弟 " + name + "\n"

    # 版本历史按字面名字取得回来。注意读侧（history / show）的 path 参数走的是 git pathspec 语义：
    # 带通配符的名字会同时命中「展开结果」那些兄弟（老实现就是这样，`git log -- <pathspec>`），
    # 所以这里断言的是「字面名字自己那一条在，且记的就是它自己的内容」。
    for name in literal:
        commits = ws.history(name)
        assert any(h["message"] == "写 " + name and h["files"] == [name] for h in commits), (name, commits)
        mine = next(h for h in commits if h["message"] == "写 " + name)
        assert ws.show(mine["commit"], name) == ("字面 " + name + "\n").encode("utf-8")
    assert ws.tree("HEAD", ".") == sorted(["AGENTS.md", "HEARTBEAT.md", "IDENTITY.md", "MEMORY.md",
                                           "PROACTIVE_PREFERENCES.md", "SOUL.md", "TOOLS.md", "USER.md", *literal, *twins])
    ws.close()


def test_boundary1_bulk_exclude_escapes_wildcards_so_twins_survive(tmp_path):
    """老代码怎么做的：`skip_bulk` 把超过 BULK_BYTES 的路径写成 exclude 的一行：`"/" + _glob_escape(rel)`。
    转义丢了的话 `/d*.log` 会把兄弟 `dx.log` 一起挡在版本库外、`/a [1]*.md` 会把 `a 1x.md` 挡掉——
    这一条就是 `_glob_escape` 从 workspace 搬走之后最容易被弄丢的那点语义。"""
    ws = _ws(tmp_path)
    pairs = [("a [1]*.md", "a 1x.md"), ("b?c.txt", "bxc.txt"), ("d*.log", "dx.log")]
    for big, twin in pairs:
        with open(ws.path(big), "wb") as f:  # 稀疏文件：只改大小，不真占 20MB
            f.truncate(BULK_BYTES + 1)
        ws.path(twin).parent.mkdir(parents=True, exist_ok=True)
        ws.path(twin).write_text("兄弟 " + twin + "\n", encoding="utf-8")

    assert ws.commit("一版带大文件", paths=[n for pair in pairs for n in pair]).result() is None
    ws.flush()
    assert ws.last_error is None

    tracked = _ls_files(ws)
    for big, twin in pairs:
        assert twin in tracked, (twin, tracked)  # 兄弟照记：转义还在
        assert big not in tracked, (big, tracked)
        assert ws.path(big).stat().st_size > BULK_BYTES  # 大文件本身留在盘上，只是不进历史
        assert ws.bulk(big) is True and ws.bulk(twin) is False

    excluded = _exclude_lines(ws)
    assert "/a \\[1]\\*.md" in excluded, excluded
    assert "/b\\?c.txt" in excluded, excluded
    assert "/d\\*.log" in excluded, excluded
    ws.close()


# =====================================================================================================================
# 边界 2：中文路径与中文文件名（UTF-8）
# =====================================================================================================================
def test_boundary2_chinese_paths_roundtrip_utf8(tmp_path):
    """老代码怎么做的：路径从头到尾是 str（UTF-8），凡是**读 git 输出**的地方都显式关了 quotePath：
        `_commit_written` / `skip_bulk` / `_changed_since` 里的 `-c core.quotePath=false`、`versions()` 的同一开关。
    不开的话 git 会把中文名写成 `"\\350\\256\\260..."`（八进制 + 引号），按路径比对（`check-ignore`、`--name-only`、
    status 解析）就会错位。写盘那一侧 `oscompat.write_atomic` 用 UTF-8，读回走 `textread.decode`。"""
    ws = _ws(tmp_path)
    rel = "记忆/日记/第 1 天.md"
    ws.write(rel, "今天很好\n", commit_msg="中文日记")
    ws.flush()
    assert ws.last_error is None

    assert rel in _ls_files(ws)
    assert ws.read(rel) == "今天很好\n"
    assert ws.show("HEAD", rel) == "今天很好\n".encode("utf-8")
    hist = ws.history(rel)
    assert hist and hist[0]["message"] == "中文日记" and hist[0]["files"] == [rel]
    assert ws.tree("HEAD", "记忆") == [rel]
    # 补齐目录层：`记忆` 是目录、不进 `ls-tree -r --name-only` 的逐文件列表
    assert "记忆/日记" not in _ls_files(ws)

    # 不开 quotePath 的样子（对照）：默认 git 会把中文名写成八进制转义，所以「关掉 quotePath」不是装饰
    quoted = ws._git("ls-tree", "-r", "--name-only", "HEAD").stdout.splitlines()
    assert rel not in quoted and any(x.startswith('"') for x in quoted), quoted

    # since 那条路（`status --porcelain -z` 解析相对路径）同样要过中文名
    ws.path("记忆/日记/第 2 天.md").write_text("又一天\n", encoding="utf-8")
    assert ws.commit("补一版", since=0).result() is None
    ws.flush()
    assert ws.show("HEAD", "记忆/日记/第 2 天.md") == "又一天\n".encode("utf-8")
    assert ws.history("记忆/日记/第 2 天.md")[0]["message"] == "补一版"
    ws.close()


# =====================================================================================================================
# 边界 3：非 UTF-8 文件名（surrogateescape 的 \udcff 一类）
# =====================================================================================================================
def test_boundary3_non_utf8_name(tmp_path):
    """老代码怎么做的（两边各一段，别混在一起看）：
    写侧：`_write` → `oscompat.write_atomic(p, ...)` → `tempfile.mkstemp(dir=p.parent, prefix=f".{p.name}.")`。
        macOS 的 APFS 只接受合法 UTF-8 文件名，非法字节会 EILSEQ(92)，所以老代码在这一步就 OSError，
        盘上不留半成品，也根本走不到 git（`oscompat.write_atomic` 是共用的，委派前后是同一份实现）。
    读侧：版本库可能是在 Linux 上建的、里面已经有非 UTF-8 路径。老代码所有 git 调用都是 `text=True`，
        `subproc.run_sync` 按 `utf-8 + "replace"` 解码（guard/subproc.py:228-230），所以文本接口不崩，
        但非法字节变成 U+FFFD（不可逆，`tree()` 交出来的名字不能再拿去 `show()`）。这是老口径，新实现必须一致。
    """
    rel = b"notes/bad\xffname.md".decode("utf-8", "surrogateescape")
    assert os.fsencode(rel) == b"notes/bad\xffname.md"  # 先确认代理字符一进一出没被吃掉

    ws = _ws(tmp_path)
    # 纯字符串的路径处理（老实现 `_write` 里 written_rel 就是这两行算出来的）：字面保留，不归一到 U+FFFD
    assert ws.path(rel).relative_to(ws.root).as_posix() == rel
    assert ws.bulk(rel) is False  # 文件不存在 → stat 抛 OSError → 老实现的 (OSError, ValueError) 分支给 False

    try:
        ws.write(rel, "非 UTF-8 名字\n", commit_msg="坏名字")
    except OSError as exc:
        # APFS 这条：老代码同样在这里抛 EILSEQ，而且不留半成品（mkstemp 起不来就没有临时文件）
        assert exc.errno == errno.EILSEQ, exc
        notes = ws.root / "notes"
        assert notes.is_dir() and list(notes.iterdir()) == []
        assert not (ws.root / rel).exists()
        ws.flush()
        assert ws.history(rel) == []  # 没记上就没有历史，也不该报个「版本库出错」
    else:
        # 能建这种名字的盘（Linux ext4）：整条链路往返，名字按字节原样留在版本库里
        ws.flush()
        assert ws.last_error is None
        # 「按字节原样」这件事只能走字节通道看：ws._git 全是 text=True（utf-8 + replace，见本用例 docstring 里读侧的老口径），
        # 索引里的 \xff 在文本接口里已经变成 U+FFFD，拿代理字符去比必然对不上。_raw 就是为这种场合留的（见它的注释）。
        assert os.fsencode(rel) in _raw(ws, "-c", "core.quotePath=false", "ls-files", "-z").stdout.split(b"\0")
        # 文本接口看同一个名字：按 replace 解码（和下面读侧的 lossy 口径一致，不是这次新加的）
        assert os.fsencode(rel).decode("utf-8", "replace") in _ls_files(ws)
        assert ws.show("HEAD", rel) == "非 UTF-8 名字\n".encode("utf-8")
        assert ws.read(rel) == "非 UTF-8 名字\n"
        assert ws.history(rel)[0]["message"] == "坏名字"
    ws.close()

    # 读侧：用字节级 index-info 造一条「Linux 上建的库」才有的提交，再走文本接口
    ws2 = _ws(tmp_path, "ws2")
    blob = _raw(ws2, "hash-object", "-w", "--stdin", input=b"x\n").stdout.strip()
    info = b"100644 " + blob + b"\tnotes/bad\xffname.md\x00"
    assert _raw(ws2, "update-index", "--add", "--replace", "-z", "--index-info", input=info).returncode == 0, info
    assert _raw(ws2, "commit", "-q", "-m", "二进制名字").returncode == 0
    lossy = "notes/bad\ufffdname.md"  # utf-8 + "replace" 之后的样子：老口径就是这样，不是这次新加的
    assert ws2.tree("HEAD", "notes") == [lossy]
    assert [h["files"] for h in ws2.history("notes")] == [[lossy]]
    assert ws2.log(3)[0].endswith("二进制名字")  # 不崩
    assert isinstance(ws2.size("HEAD", "notes"), int)
    ws2.close()


# =====================================================================================================================
# 边界 4：超过 BULK_BYTES 的附件被跳过（阈值取代码常量）
# =====================================================================================================================
def test_boundary4_bulk_threshold_is_strictly_greater_than_bulk_bytes(tmp_path):
    """老代码怎么做的：同一个 BULK_BYTES 三个地方，口径都是「**超过**才跳过，正好等于照样记」：
        `_write`：`contents = {...} if len(written_bytes) <= BULK_BYTES else None`（等于 → 仍走按内容提交）；
        `skip_bulk`：`if (self.root / rel).stat().st_size > BULK_BYTES`（等于 → 不进 exclude）；
        `bulk()`：同样的 `>`。
    跳过的含义是「只写文件、不进版本历史」，文件本身留在盘上；已经记过的文件长到超过阈值则从索引里拿掉，
    旧版留在历史里（同 misc T-416）。阈值从代码 import，不在这写 20 << 20。"""
    from pam.store import versioned_root

    assert BULK_BYTES == wsmod.BULK_BYTES == versioned_root.BULK_BYTES  # 委派没把常量改大改小

    ws = _ws(tmp_path)
    exact = "outputs/" + "正好.md"
    over = "outputs/" + "超了.bin"
    ws.write(exact, "a" * BULK_BYTES, commit_msg="正好等于阈值")  # 1 字节/字符，正好等于
    ws.write(over, "a" * (BULK_BYTES + 1), commit_msg="超过一个字节")  # 超过 1 字节
    ws.flush()
    assert ws.last_error is None

    tracked = _ls_files(ws)
    assert exact in tracked, tracked  # 正好等于：照记
    assert over not in tracked, tracked  # 超过：不进历史
    assert ws.path(over).stat().st_size == BULK_BYTES + 1  # 文件本身还在
    assert ws.bulk(exact) is False and ws.bulk(over) is True
    assert "/" + over in _exclude_lines(ws), _exclude_lines(ws)
    assert ws.show("HEAD", exact) == ("a" * BULK_BYTES).encode("utf-8")

    # 已经记过的文件长过阈值：从索引里拿掉，旧版留在历史里
    grow = ws.path("outputs/长起来.bin")
    grow.parent.mkdir(parents=True, exist_ok=True)
    grow.write_bytes(b"v1")
    assert ws.commit("v1", paths=["outputs/长起来.bin"]).result() is None
    with open(grow, "wb") as f:
        f.truncate(BULK_BYTES + 1)
    assert ws.commit("v2", paths=["outputs/长起来.bin"]).result() is None
    ws.flush()
    assert "outputs/长起来.bin" not in _ls_files(ws)
    assert ws.show("HEAD~1", "outputs/长起来.bin") == b"v1"
    ws.close()


# =====================================================================================================================
# 边界 5：项目里已有的业务 .git 不被篡改
# =====================================================================================================================
def test_boundary5_nested_business_repo_is_untouched(tmp_path):
    """老代码怎么做的：`_move_old_repo` 只认 `old = self.root / ".git"` 这一个位置，别的 .git 一概不碰；
    提交只经 `git --git-dir=<root>.git --work-tree=<root> add/commit`，也不会写进业务子目录。
    子目录里的 .git 由 git 自己当嵌套仓库处理（父库记一条 gitlink），里面每个文件都不进父库。
    所以「提交前后 .git 内容哈希一致」是老实现就成立的语义，委派之后必须照样成立。"""
    proj = tmp_path / "proj"
    biz = proj / "业务代码"
    biz.mkdir(parents=True)
    (biz / "main.py").write_text("print(1)\n", encoding="utf-8")
    _git_init_and_commit(biz, "业务一版")
    before = _tree_hash(biz / ".git")

    ws = Workspace(proj)
    ws.init()
    ws.flush()
    ws.write("交付物.md", "交付\n", commit_msg="项目一版")
    assert ws.commit("整份一版").result() is None  # 整棵树的提交：最容易把业务 .git 卷进来的一条路
    ws.flush()
    assert ws.last_error is None

    assert (biz / ".git").is_dir() and _tree_hash(biz / ".git") == before  # 一字节没变
    own = subprocess.run(["git", "log", "--format=%s"], cwd=biz, capture_output=True, text=True, env=_clean_env())
    assert own.stdout.strip() == "业务一版"  # 业务库自己照旧能用

    tracked = _ls_files(ws)
    assert "交付物.md" in tracked
    assert "业务代码" in tracked and not [n for n in tracked if n.startswith("业务代码/")]  # 只有一条 gitlink
    ws.close()


def test_boundary5_root_git_is_moved_as_before(tmp_path):
    """边界 5 的另一半（老语义，不是篡改）：工作根自己的 `.git` 是「旧版放在工作区里的版本库」，
    `_move_old_repo` 把它**搬到旁边**（`<root>/​.git` → `<root>.git`，历史照留）——老实现就是这么迁移的，
    委派之后位置、历史、`.git` 在不在原处都必须一模一样。
    注意（见报告「规格与老行为冲突」）：这条老语义对**项目根**一样生效——把「目录即项目」指向一个本身是 git 仓库的
    目录时，它的 .git 会被搬走。这是老实现就有的行为，本次委托没有改它，也没有偷偷放宽。"""
    root = tmp_path / "wsroot"
    root.mkdir()
    (root / "USER.md").write_text("旧\n", encoding="utf-8")
    _git_init_and_commit(root, "旧的一版")
    old_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, env=_clean_env()).stdout.strip()

    ws = Workspace(root)
    ws.init()
    ws.flush()
    assert not (root / ".git").exists()  # 搬走了
    assert ws.has_git() and ws.git_dir == root.with_name(root.name + ".git")  # 搬到旁边（与老实现同一约定）
    assert ws._git("rev-parse", "HEAD").stdout.strip() == old_head  # 历史照留
    assert any("旧的一版" in line for line in ws.log(5))
    ws.close()


# =====================================================================================================================
# 边界 6：嵌套子目录 + 同一个文件在两个项目根下互不污染
# =====================================================================================================================
def test_boundary6_nested_dirs_and_two_roots_stay_isolated(tmp_path):
    """老代码怎么做的：一个工作根一个实例、一个 git 目录（`<root>.git`）、一条提交线程；所有相对路径都相对自己的根，
    读历史（`versions` / `show` / `tree`）只在自己的库里跑。所以两个根下同名的深层文件在历史、内容、索引上都不互相串。"""
    a = _ws(tmp_path, "proj-a")
    b = _ws(tmp_path, "proj-b")
    assert a.git_dir == tmp_path / "proj-a.git" and b.git_dir == tmp_path / "proj-b.git"
    assert not (a.root / ".git").exists() and not (b.root / ".git").exists()

    deep = "交付/一期/报告/总结.md"
    a.write(deep, "A 的总结\n", commit_msg="A 写总结")
    b.write(deep, "B 的总结\n", commit_msg="B 写总结")
    a.write("交付/一期/共享.md", "A 的共享\n", commit_msg="A 写共享")
    b.write("交付/一期/共享.md", "B 的共享\n", commit_msg="B 写共享")
    a.write("别的/README.md", "只在 A\n", commit_msg="A 的别的")
    a.flush()
    b.flush()

    assert a.last_error is None and b.last_error is None
    assert a.show("HEAD", deep) == "A 的总结\n".encode("utf-8")
    assert b.show("HEAD", deep) == "B 的总结\n".encode("utf-8")
    assert [h["message"] for h in a.history(deep)] == ["A 写总结"]
    assert [h["message"] for h in b.history(deep)] == ["B 写总结"]
    assert [h["message"] for h in a.history("交付/一期/共享.md")] == ["A 写共享"]
    assert [h["message"] for h in b.history("交付/一期/共享.md")] == ["B 写共享"]

    # tree() 的顺序是 git 树里的字节序（老实现同上），这里只断言集合
    assert sorted(a.tree("HEAD", "交付")) == sorted(["交付/一期/报告/总结.md", "交付/一期/共享.md"])
    assert "别的/README.md" in _ls_files(a) and "别的/README.md" not in _ls_files(b)
    assert deep in _ls_files(a) and deep in _ls_files(b)
    assert a.read(deep) == "A 的总结\n" and b.read(deep) == "B 的总结\n"
    a.close()
    b.close()


# =====================================================================================================================
# 边界 7：Windows 路径分隔符 —— 静态扫描（口径同 tests/test_windows_compat_scan.py）
# =====================================================================================================================
# 扫的是这次真正 import 进来的那份源码（等价性对照时把 PYTHONPATH 指向老实现，扫的就是老实现的那个文件）
_SRC = Path(wsmod.__file__).resolve().parents[2]
_MODULES = (_SRC / "pam/store/versioned_root.py", _SRC / "pam/store/workspace.py")


def _parse(path: Path) -> tuple[str, ast.Module]:
    text = path.read_text(encoding="utf-8")
    return text, ast.parse(text, str(path))


def _enclosing_funcs(tree: ast.Module) -> list[tuple[ast.AST, str]]:
    out = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for sub in ast.walk(node):
                out.append((sub, node.name))
    return out


def test_boundary7_no_backslash_path_assumptions(tmp_path, monkeypatch):
    """老代码怎么做的：交给 git 的相对路径一律 "/" 分隔，从来不用本机的 os.sep：
        `ContentCommit.existing` 把 rel `split("/")` 再 `"/".join(canonical_parts)`；
        `index_records` / `index_info` 拼索引记录用 `"\\t"` 与 `"\\x00"`（git 的 -z 契约）；
        `Workspace._write` 用 `p.relative_to(root.resolve()).as_posix()`；
        整个老文件里唯一的 `os.path.join` 在 `_tree_bytes` 里，拼的是 `os.walk` 给的本机文件系统路径，不交给 git。
    委派之后这两条都不能变——用语法树扫（同 tests/test_windows_compat_scan.py 的口径，不要求真跑 Windows），
    再在运行时把真正交给 git 的 argv 录下来，确认里面没有反斜杠分隔的相对路径。"""
    for path in _MODULES:
        text, tree = _parse(path)
        assert "os.sep" not in text and "os.altsep" not in text, path  # 裸分隔符假设
        assert ".joinpath(" not in text, path
        for node, func in _enclosing_funcs(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "join":
                owner = node.func.value
                if isinstance(owner, ast.Attribute) and isinstance(owner.value, ast.Name) and (owner.value.id, owner.attr) == ("os", "path"):
                    assert func == "_tree_bytes", f"{path}:{getattr(node, 'lineno', 0)} os.path.join 出现在 {func} 里——只有本机文件系统路径能这么拼"

    # ContentCommit.existing 的返回必须是 "/".join(...)（返回的是 (canonical_rel, entry) 二元组）
    _, tree = _parse(_MODULES[0])
    existing = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "existing")
    returns = [n.value for n in ast.walk(existing) if isinstance(n, ast.Return)]
    heads = [e for r in returns for e in (r.elts if isinstance(r, ast.Tuple) else [r])]
    assert any(isinstance(e, ast.Call) and isinstance(e.func, ast.Attribute) and e.func.attr == "join"
               and isinstance(e.func.value, ast.Constant) and e.func.value.value == "/" for e in heads), \
        "ContentCommit.existing 必须用 \"/\".join 拼相对路径（老实现同上）"

    # index_info 用 git 的 -z /// 记录契约，不跟平台分隔符走
    index_info = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "index_info")
    consts = {n.value for n in ast.walk(index_info) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    assert {"\t", "\x00"} <= consts, consts

    # 运行时：把真正交给 git 的 argv 录下来
    ws = _ws(tmp_path)
    seen: list[tuple[str, ...]] = []
    orig = ws._git

    def spy(*args, **kwargs):
        seen.append(tuple(args))
        return orig(*args, **kwargs)

    monkeypatch.setattr(ws, "_git", spy)
    rel = "交付/一期/总结.md"
    ws.write(rel, "正文\n", commit_msg="嵌套一版")
    ws.flush()
    assert seen, "提交没有走 ws._git —— 录不到 argv 说明调用口被别的东西绕过了"
    flat = [arg for argv in seen for arg in argv]
    assert rel in flat, [a for a in flat if "总结" in a]  # 相对路径以 "/" 分隔的形式交给 git
    assert not [a for a in flat if "\\" in a], [a for a in flat if "\\" in a]
    assert ws.show("HEAD", rel) == "正文\n".encode("utf-8")
    ws.close()


# =====================================================================================================================
# 委托化本身：workspace 里消失的私有名搬到了 versioned_root，语义不变
# =====================================================================================================================
def test_delegation_moved_private_names_without_changing_meaning():
    """commit 7acc8511 把 `_glob_escape` / `_tree_bytes` / `subproc` 这些私有名从 workspace 拿走了（净删 588 行）。
    用例按 `pam.store.workspace.X` 打补丁的那批名字必须还在（重新导出），搬走的两个函数行为必须一字不差。"""
    from pam.store import versioned_root

    for name in ("BULK_BYTES", "BULK_EXCLUDE", "GC_EVERY_S", "GIT_ID", "GIT_TIMEOUT_S", "INDEX_DRIFT_PREFIX",
                 "REF_ATTEMPTS", "SCRATCH_INDEX_PREFIX", "SCRATCH_STALE_S", "TMP_SUFFIX"):
        assert getattr(wsmod, name) == getattr(versioned_root, name), name
    assert wsmod._scratch_owner_tag is versioned_root._scratch_owner_tag  # 临时索引属主：打补丁要打到同一处

    assert not hasattr(wsmod, "_glob_escape") and not hasattr(wsmod, "_tree_bytes")  # 私有名确实搬走了
    # 起进程的口子不再长在 workspace 里（模块级不持有 subproc）：open_blob 的流式句柄走 guard/subproc.open_stream，
    # 那一步在函数里 import，就是为了不把这个名字挂回模块上（按 wsmod.subproc 打补丁的老用法不该复活）
    assert not hasattr(wsmod, "subproc")

    # 老实现（7acc8511^:workspace.py）的 _glob_escape 结果，逐条对照
    escape = versioned_root._glob_escape
    assert escape("a [1]*.md") == "a \\[1]\\*.md"
    assert escape("b?c.txt") == "b\\?c.txt"
    assert escape("d*.log") == "d\\*.log"
    assert escape("末尾有空格 ") == "末尾有空格\\ "  # gitignore：末尾空格要反斜杠转义
    assert escape("普通/路径.md") == "普通/路径.md"  # 其余原样，中文不转
