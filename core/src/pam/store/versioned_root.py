# 参数化版本库（Group §2.2 抽象 2 / §4.2 T-105）：从 store/workspace.py 抽出来的「一个工作根 + 旁边挂一个 git 目录」。
# 这是什么：把个人工作区那套 `--git-dir=<root>.git --work-tree=<root>`、只提交给出的路径、后台单线程串行提交、
#   跳过 tmp/ 与附件与单个超过 bulk_bytes 的文件、闲时每周 gc 抽成一个可实例化的类；每个根一个实例，互不干扰（R-05）。
#   提交信息末尾可以带 it_id（账本条目的归属），版本库目录可以旁挂到 Core 元数据目录（共享项目不污染用户已有的 .git）。
# 用法：
#   vr = VersionedRoot(project_dir)                       # git 目录缺省 = <project_dir>.git（与个人工作区同一约定）
#   vr = VersionedRoot(project_dir, git_dir=meta / "projects" / pid / ".git")
#     # 自定义 git_dir：项目根自带的业务 .git 不碰（那是业务仓库，不是老布局的工作区库），元数据库建在这里
#   vr.init(); vr.flush()                                 # 收拾版本库（搬旧库、建库、首次提交、清残留索引）在后台线程排队，不拦调用方
#   vr.commit_files(["notes/a.md"], "改写", it_id="it_7").result()   # 只提交给出的路径；返回 Future，结果 None = 记上了或没有改动
#   vr.versions("notes/a.md")                             # [{commit, at, message, files}]，新的在前
#   vr.gc().result()                                      # 距上次超过 GC_EVERY_S 才真做 git gc --auto
# 依赖：系统 git（标准库之外无依赖）。没装 git、建库失败、磁盘低水位时降级成「只写文件、不记版本」，不抛给调用方。
# 策略口子（bind）：git 调用口 / 磁盘守卫 / 临时索引属主 / 残留索引时限 / 大文件上限默认取本模块的值，
#   调用方可以在提交前用 bind(...) 换成自己的（store/workspace.py 就是这么做：把口子接到它那边的模块全局和实例方法上，
#   既有的单测照旧能按 `pam.store.workspace.X` 或 `ws._git` 打补丁）。
from __future__ import annotations

import errno
import logging
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from ..base import oscompat
from ..base.diskspace import DiskLow, ensure
from ..guard import subproc

log = logging.getLogger("pam.versioned_root")

TMP_SUFFIX = ".pam-tmp"
# 不进版本库的（版本库 info/exclude，不改工作根里的文件）：用户发来的附件（相册一批视频动辄上 GB）、视频、tmp/。
# 记进去会让每次提交都慢、库按份数翻倍；视频产物的上一版靠另存新文件留着，不靠 git。
BULK_EXCLUDE = ("/uploads/", "/phone/", "/tmp/", f"*{TMP_SUFFIX}", "*.mp4", "*.mov", "*.m4v", "*.mkv", "*.webm", "*.avi")
BULK_BYTES = 20 << 20  # 单个文件超过这么大就不再进版本历史（每次 add 都要整份算哈希、库按份数翻倍）；同 misc T-416
GC_EVERY_S = 7 * 86400
GIT_TIMEOUT_S = 120  # 单个 git 命令最多跑这么久，超时整组结束（超时当错误交回，不把提交线程一直挂着）
GIT_ID = ["-c", "user.name=pam", "-c", "user.email=pam@localhost", "-c", "commit.gpgsign=false"]


def _env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}  # 不跟着环境里的 GIT_DIR / GIT_INDEX_FILE 跑到别的库


def _glob_escape(rel: str) -> str:
    """exclude 里按字面匹配这个路径（gitignore 的通配符和末尾空格要转义）。"""
    s = re.sub(r"([\\*?\[])", r"\\\1", rel)
    return s[:-1] + "\\ " if s.endswith(" ") else s


def _tree_bytes(root: Path, skip: tuple[str, ...] = (), bulk_bytes: int = BULK_BYTES) -> int:
    """root 下会进版本库的文件大约多大（跳过顶层的 skip 目录、视频和超过 bulk_bytes 的）。"""
    suffixes = tuple(x[1:] for x in BULK_EXCLUDE if x.startswith("*"))
    n = 0
    for d, dirs, files in os.walk(root):
        if d == str(root):
            dirs[:] = [x for x in dirs if x not in skip]
        for f in files:
            if f.endswith(suffixes):
                continue
            try:
                s = os.lstat(os.path.join(d, f)).st_size
            except OSError:
                continue
            n += s if s <= bulk_bytes else 0
    return n


class Blob:
    """git cat-file 的输出流；close 时没读完的进程直接结束。
    起进程的那一步留在 store/workspace.py（同步流式读，见 test_subprocess_whitelist 的白名单理由）；本类只包着那个句柄。"""

    def __init__(self, pr: subprocess.Popen):
        self.pr = pr

    def read(self, n: int = -1) -> bytes:
        return self.pr.stdout.read(n)

    def close(self) -> None:
        self.pr.stdout.close()
        if self.pr.poll() is None:
            oscompat.stop_tree(self.pr.pid)  # 停进程统一走 oscompat（SIGTERM → 宽限 → SIGKILL，含整棵树），不自己 kill()
        self.pr.wait()


REGULAR_MODE, EXECUTABLE_MODE, GITLINK_MODE = "100644", "100755", "160000"
ZERO_ID = "0" * 40  # --index-info 里配模式 0 表示「删掉这个路径」
SCRATCH_INDEX_PREFIX = "pam-index-"
# 一次按内容提交要连跑 read-tree / update-index / write-tree，每条最多 GIT_TIMEOUT_S；放了这么久还在的临时索引必定没人用了
SCRATCH_STALE_S = 4 * GIT_TIMEOUT_S
REF_ATTEMPTS = 3  # 别的进程（pam serve 与 pam daemon 对同一个工作根）同时推进了 HEAD：在新的 HEAD 上重拼，最多试这么多次
_SCRATCH_OWNER = re.compile(rf"^{re.escape(SCRATCH_INDEX_PREFIX)}(\d+)-")
INDEX_DRIFT_PREFIX = "这一版已记上，但主索引没跟上："
IT_ID_LABEL = "it_id"  # 提交信息末尾附带的账本条目号：单独一行，git log --format=%B 末尾能看到


def _scratch_owner_tag() -> str:
    """临时索引名里的属主：进程号 + 线程号（线程号只在进程内唯一，单用它两个进程会撞名、互删对方的锁和索引）。"""
    return f"{os.getpid()}-{threading.get_ident()}"


def commit_message(message: str, it_id: str | None = None) -> str:  # default-ok: 提交信息里附带的迭代号：缺省=不附
    """提交信息：给了 it_id 就在末尾另起一行附上（没给就原样，历史格式不变）。"""
    return f"{message}\n\n{IT_ID_LABEL}: {it_id}" if it_id else message


class UseDiskPath(Exception):
    """这一版按内容拼不了（路径落在子模块上或它下面），交回读盘的老路（git add + commit）。"""


class GitStepFailed(Exception):
    def __init__(self, result: subprocess.CompletedProcess):
        super().__init__(f"git 退出码 {result.returncode}")
        self.result = result


@dataclass(frozen=True)
class TreeEntry:
    mode: str
    object_type: str
    object_id: str
    name: str


class ContentCommit:
    """按给定内容拼一版提交：输入 parent 和 {路径: 字节}，输出 tree / commit，不读盘、不碰主索引。
    这条路重做了 git add 的一部分语义，全部集中在这里，每一项都对着 git add 的行为：
      文件模式  choose_mode：信得过磁盘权限位（core.fileMode）时按磁盘上的可执行位，信不过时沿用版本库里原来的模式，新文件 100644；
      大小写    core.ignorecase 时按版本库里已有的大小写记（不另起一个只差大小写的条目）；
      文件 / 目录互换  update-index --replace 换掉旧条目；
      子模块    路径落在 gitlink 上或它下面时不处理，抛 UseDiskPath 交回老路；
      行尾 / 过滤器  hash-object --path 按该路径的 .gitattributes 走 clean 过滤；
      临时索引  每次一个唯一名（进程号 + 线程号 + 随机串），只删自己建的。
    被忽略路径、大文件、还没有首个提交的库由调用方先挡掉（同样交回老路）。"""

    def __init__(self, git_dir: Path, run_git: Callable[..., subprocess.CompletedProcess], ignore_case: bool, trust_file_mode: bool,
                 owner_tag: str | None = None):  # default-ok: 属主标记：缺省=不标（版本库按默认属主）
        self.git_dir = git_dir
        self.run_git = run_git
        self.ignore_case = ignore_case
        self.trust_file_mode = trust_file_mode
        self.owner_tag = owner_tag or _scratch_owner_tag()
        self._listings: dict[str, list[TreeEntry]] = {}

    def _step(self, *args: str, input: str | bytes | None = None, env: dict[str, str] | None = None) -> str:
        result = self.run_git(*args, check=False, input=input, env=env)
        if result.returncode != 0:
            raise GitStepFailed(result)
        return result.stdout

    def head(self) -> str:
        return self._step("rev-parse", "-q", "--verify", "HEAD^{commit}").strip()

    def tree_of(self, commit_id: str) -> str:
        return self._step("rev-parse", f"{commit_id}^{{tree}}").strip()

    def _list_tree(self, tree_id: str) -> list[TreeEntry]:
        if tree_id not in self._listings:
            entries = []
            for record in self._step("ls-tree", "-z", tree_id).split("\0"):
                if not record:
                    continue
                meta, _, name = record.partition("\t")
                mode, object_type, object_id = meta.split()
                entries.append(TreeEntry(mode, object_type, object_id, name))
            self._listings[tree_id] = entries
        return self._listings[tree_id]

    def _find(self, tree_id: str, name: str) -> TreeEntry | None:
        entries = self._list_tree(tree_id)
        exact = next((entry for entry in entries if entry.name == name), None)
        if exact is not None or not self.ignore_case:
            return exact
        folded = name.casefold()
        return next((entry for entry in entries if entry.name.casefold() == folded), None)

    def existing(self, parent: str, rel: str) -> tuple[str, TreeEntry | None]:
        """parent 里 rel 现在是什么：(按版本库已有大小写改正后的路径, rel 本身的条目；没有为 None)。
        上级在版本库里是普通文件（文件改成了目录）时，后面几段照给的名字新建。"""
        tree_id: str | None = self.tree_of(parent)
        parts = rel.split("/")
        canonical_parts: list[str] = []
        entry: TreeEntry | None = None
        for part in parts:
            entry = self._find(tree_id, part) if tree_id else None
            if entry is not None and entry.mode == GITLINK_MODE:
                raise UseDiskPath(f"{rel} 落在子模块 {'/'.join([*canonical_parts, entry.name])} 上")
            canonical_parts.append(entry.name if entry is not None else part)
            tree_id = entry.object_id if entry is not None and entry.object_type == "tree" else None
        return "/".join(canonical_parts), entry

    def choose_mode(self, existing: TreeEntry | None, executable_on_disk: bool | None) -> str:
        recorded = existing.mode if existing is not None and existing.mode in (REGULAR_MODE, EXECUTABLE_MODE) else None
        if self.trust_file_mode and executable_on_disk is not None:
            return EXECUTABLE_MODE if executable_on_disk else REGULAR_MODE
        return recorded or REGULAR_MODE

    def store_blobs(self, contents: dict[str, bytes]) -> dict[str, str]:
        return {rel: self._step("hash-object", "-w", "--stdin", "--path", rel, input=data).strip() for rel, data in contents.items()}

    def index_records(self, parent: str, blob_ids: dict[str, str], executable_on_disk: dict[str, bool | None]) -> list[tuple[str, str, str]]:
        """[(模式, blob, 路径)]：路径按 parent 里已有的大小写改正，模式见 choose_mode。"""
        records = []
        for rel, blob_id in blob_ids.items():
            canonical_rel, existing = self.existing(parent, rel)
            records.append((self.choose_mode(existing, executable_on_disk.get(rel)), blob_id, canonical_rel))
        return records

    @staticmethod
    def index_info(records: list[tuple[str, str, str]]) -> str:
        return "".join(f"{mode} {blob_id}\t{rel}\x00" for mode, blob_id, rel in records)

    def drop_paths(self, parent: str, removed: list[str]) -> list[str]:
        """要删的路径：按 parent 里已有的大小写改正，父提交里本来就没有的（删过两遍、被忽略的）不算。
        落在子模块上的照样交回读盘老路（同 index_records）。"""
        out = []
        for rel in removed:
            canonical_rel, existing = self.existing(parent, rel)
            if existing is not None:
                out.append(canonical_rel)
        return out

    @staticmethod
    def remove_info(rels: list[str]) -> str:
        """update-index --index-info 的删除格式：模式 0 + 全零对象名，这个路径从索引里拿掉（git add 记一次删除走的就是这条路）。"""
        return "".join(f"0 {ZERO_ID}\t{rel}\x00" for rel in rels)

    @contextmanager
    def scratch_index(self) -> Iterator[dict[str, str]]:
        index_path = self.git_dir / f"{SCRATCH_INDEX_PREFIX}{self.owner_tag}-{secrets.token_hex(4)}"
        try:
            yield {**_env(), "GIT_INDEX_FILE": str(index_path)}
        finally:  # 只删自己这一份（git 被强杀时可能把它的锁留下）
            for own_file in (index_path, index_path.with_name(index_path.name + ".lock")):
                own_file.unlink(missing_ok=True)

    def build_tree(self, parent: str, records: list[tuple[str, str, str]], removed: list[str] = ()) -> str:
        """按「这一版的字节 + 这一版删掉的路径」拼 tree：read-tree 父提交，写上这些 blob，再把删掉的路径从索引里拿掉。
        删除不写成空内容：空文件是「有一页、内容是空的」，删掉是「这页没有了」，回退到前一版才是把原文找回来。"""
        with self.scratch_index() as index_env:
            self._step("read-tree", parent, env=index_env)
            if records:
                self._step("update-index", "--add", "--replace", "-z", "--index-info", input=self.index_info(records), env=index_env)
            if removed:
                self._step("update-index", "--add", "--replace", "-z", "--index-info", input=self.remove_info(removed), env=index_env)
            return self._step("write-tree", env=index_env).strip()

    def create_commit(self, tree_id: str, parent: str, message: str) -> str:
        return self._step("commit-tree", tree_id, "-p", parent, "-m", message).strip()

    def advance_head(self, commit_id: str, expected_parent: str, message: str) -> bool:
        """比较交换推进 HEAD。别的进程先推进了 HEAD 返回 False（调用方在新 HEAD 上重拼）；其它失败抛 GitStepFailed。"""
        moved = self.run_git("update-ref", "-m", f"commit: {message[:60]}", "HEAD", commit_id, expected_parent, check=False)
        if moved.returncode == 0:
            return True
        if self.head() != expected_parent:
            return False
        raise GitStepFailed(moved)


class VersionedRoot:
    """一个工作根 + 一个独立 git 目录的版本库。每个根一个实例：个人工作区、每个共享项目各一个，除文件系统外无共享状态。
    没装 git（或建库失败 / 磁盘不够）时只写文件、不记版本：commit_files 返回的 Future 结果是 None，不抛。"""

    def __init__(self, root: Path, git_dir: Path | None = None, bulk_bytes: int = BULK_BYTES):
        self.root = Path(root)
        default_git_dir = self.root.with_name(self.root.name + ".git")  # 与个人工作区同一约定：旁挂在工作根旁边
        self.git_dir = Path(git_dir) if git_dir is not None else default_git_dir
        # 只有缺省 sibling（<root>.git）这一种布局，工作根里的 .git 才是「老布局放在工作区里的版本库」；
        # 给了自定义 git_dir（Core 元数据目录）时，项目根自带的是**业务仓库**，不归这里管（见 _move_old_repo）。
        self._moves_historic_repo = self.git_dir.resolve() == default_git_dir.resolve()
        self.bulk_bytes = bulk_bytes
        self.timeout_s: float = GIT_TIMEOUT_S
        self.stale_s: float = SCRATCH_STALE_S
        self.disk_ensure: Callable[..., None] = ensure  # 建库 / 搬库 / gc 前的空间检查（调用方可换）
        self.owner_tag: Callable[[], str] = _scratch_owner_tag  # 临时索引名里的属主（调用方可换）
        self.runner: Callable[..., subprocess.CompletedProcess] | None = None  # git 调用口：None = 本实例的 raw_git
        self._pool: ThreadPoolExecutor | None = None
        self._pool_lock = threading.Lock()
        self.last_error: str | None = None  # 最近一次提交失败的原因（成功后清掉）
        self._ready = threading.Event()  # 版本库收拾好了（搬迁、建库、首次提交做完或跳过）
        self._git_flags: tuple[bool, bool] | None = None  # (core.ignorecase, core.filemode)，第一次按内容提交时读
        self._index_unsynced: set[str] = set()  # 已记进版本、主索引还没跟上的路径（只在提交线程里读写）

    def bind(self, *, git: Callable[..., subprocess.CompletedProcess] | None = None, disk_ensure: Callable[..., None] | None = None,
             owner_tag: Callable[[], str] | None = None, stale_s: float | None = None, bulk_bytes: int | None = None,  # default-ok: 属主标记：缺省=不标（版本库按默认属主）
             timeout_s: float | None = None) -> "VersionedRoot":
        """换上调用方的策略口子（只换给了的），返回 self 便于链式。个人工作区用它把口子接到 store/workspace.py 那边。"""
        if git is not None:
            self.runner = git
        if disk_ensure is not None:
            self.disk_ensure = disk_ensure
        if owner_tag is not None:
            self.owner_tag = owner_tag
        if stale_s is not None:
            self.stale_s = stale_s
        if bulk_bytes is not None:
            self.bulk_bytes = bulk_bytes
        if timeout_s is not None:
            self.timeout_s = timeout_s
        return self

    # ---- 生命周期 -------------------------------------------------------------------------------------------------
    def has_git(self) -> bool:
        return self.git_dir.is_dir()

    def init(self, *, first_commit: bool = True) -> None:
        """收拾版本库（搬旧库、建库、首次提交、清残留索引）排到提交线程第一个，立即返回；要等它做完用 flush()。

        `first_commit=False`：只把库建出来（`git init` + 排除规则），**不**给当前工作树补一版「init workspace」。
        补建场景（project.service.ensure_version_store）要的就是这个口径：库在，版本历史仍然是空的 ——
        fork / compare 一看没有 `it_id:` 提交就走账本清单那条路，而下一笔真实迭代记的仍是**根提交**，
        变更集口径（build_changes 的 `len(versions) < 2` 退磁盘现状）与「这个项目从来没有库」时完全一致。
        """
        self._submit(self.setup, first_commit)

    def setup(self, first_commit: bool = True) -> None:
        """版本库自身的一次性收拾；在提交线程里跑（不要在调用方线程直接调）。"""
        try:
            self.root.mkdir(parents=True, exist_ok=True)  # 工作根先建出来：建库失败（没装 git）时文件照样写得进去
            self._move_old_repo()
            if not self.has_git():
                if not shutil.which("git"):
                    return
                try:
                    self.git_dir.parent.mkdir(parents=True, exist_ok=True)  # 自定义 git_dir 的上级目录（<meta>/projects/<pid>）可能还没建
                    self.disk_ensure(self.git_dir.parent, _tree_bytes(self.root, skip=("uploads", "tmp", ".git"), bulk_bytes=self.bulk_bytes))
                except DiskLow as e:  # 下次启动再试；文件照写，只是先不记版本
                    self._failed("init workspace", None, str(e))
                    return
                if self._git("init", "-q", check=False).returncode != 0:
                    return
                self.exclude_bulk()
                if first_commit:  # 补建（first_commit=False）时留空历史：第一版由真正的迭代自己记
                    self.commit_blocking("init workspace", None, None, None, None)
                return
            self._sweep_scratch_files()
            self.exclude_bulk()
            if self._git("ls-files", "--", "tmp", check=False).stdout.strip():  # 老布局记进去的 tmp/：从版本库拿掉（文件不动，历史照留）
                self._git("rm", "-r", "--cached", "-q", "--ignore-unmatch", "--", "tmp", check=False)
                self._git("commit", "-q", "-m", "tmp/ 不再记版本", check=False)
        except (OSError, subprocess.SubprocessError):
            log.exception("版本库收拾失败，这次照旧不记版本")
        finally:
            self._ready.set()

    def close(self) -> None:
        """排着的提交做完再停掉记版本的线程（Core 退出、用例收尾）。"""
        with self._pool_lock:
            pool, self._pool = self._pool, None
        if pool is not None:
            pool.shutdown(wait=True)

    def flush(self) -> None:
        """等排着的提交做完（读版本历史之前）。"""
        if self._pool is not None:
            self._pool.submit(lambda: None).result()

    async def aflush(self) -> None:
        """协程里等排着的提交做完，不占事件循环。紧接着要改同一个文件时先调它：排着的那一版要记的是改之前的内容，
        不然它会把这次的改动一起记走，这次自己的提交就成了「没有改动」。"""
        if self._pool is not None:
            import asyncio

            await asyncio.wrap_future(self._submit(lambda: None))

    def forget_memo(self) -> None:
        """整份替换过工作根之后由属主调用：旧 revision 上算出来的缓存不再可信。清缓存放进提交线程（_index_unsynced 只在那里读写）。"""
        self._index_unsynced.clear()
        self._git_flags = None
        self.last_error = None

    def _submit(self, fn, *args) -> Future:
        with self._pool_lock:
            if self._pool is None:
                self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ws-git")
            return self._pool.submit(fn, *args)

    # ---- 路径与提交 -----------------------------------------------------------------------------------------------
    def path(self, rel: str) -> Path:
        p = (self.root / rel).resolve()
        if p != self.root.resolve() and self.root.resolve() not in p.parents:
            raise ValueError(f"路径越出工作区：{rel}")
        return p

    def commit_files(self, paths: list[str] | None, message: str, it_id: str | None = None, *, since: float | None = None,  # default-ok: 提交信息里附带的迭代号：缺省=不附
                     contents: dict[str, bytes] | None = None, executable: dict[str, bool] | None = None,
                     removed: list[str] | None = None) -> Future:
        """记一版，在后台线程里依次做，立即返回 Future（结果：None = 记上了或没有改动；字符串 = 没记上的原因）。
        paths：只提交这些文件；since：只提交这个时刻之后改过的；都不给 = 整个工作根（后台整理用）。
        contents：{路径: 写入的字节}，这一版按交来的内容记、不读盘；executable：{路径: 写入时是否可执行}；
        removed：这一版删掉的路径（工作区里已经真的删了），删除作为这一版的一部分记进 tree，不回头读盘。
        it_id：账本条目号，附在提交信息末尾。"""
        return self._submit(self.commit_blocking, commit_message(message, it_id), paths, since, contents, executable, removed)

    def commit_blocking(self, msg: str, paths: list[str] | None, since: float | None, contents: dict[str, bytes] | None = None,
                        executable: dict[str, bool] | None = None, removed: list[str] | None = None) -> str | None:
        """同步记一版（调用方已经在线程里、或者只要结果）：结果同 commit_files 的 Future——None = 记上了或没有改动；
        字符串 = 没记上的原因。个人工作区（store/workspace.py）走这条。"""
        if not self.has_git():
            return None
        if contents or removed:
            handled, outcome = self._commit_written(msg, contents or {}, executable, removed)
            if handled:
                return outcome
        try:
            self._realign_index()
            if since is not None:
                paths = self._changed_since(since)
                if not paths:
                    return None
            dropped: set[str] = set()
            if paths is not None:
                tracked = set(self._git("ls-files", "-z", "--", *paths, check=False).stdout.split("\0"))
                paths = [x for x in dict.fromkeys(paths) if x and ((self.root / x).exists() or x in tracked)]
                if not paths:
                    return None
                dropped = self.skip_bulk(paths)
                ign = self._git("-c", "core.quotePath=false", "check-ignore", "-z", "--stdin", check=False, input="\0".join(paths) + "\0")
                ignored = set(ign.stdout.split("\0"))  # tmp/、附件、视频、刚写进 exclude 的大文件：add 会报错，直接不带
                paths = [x for x in paths if x not in ignored]
                if not paths and not dropped:
                    return None
            else:
                self.skip_bulk()
            spec = ["--", *paths] if paths is not None else []
            if paths != []:
                r = self._git("add", "-A", *spec, check=False)
                if r.returncode != 0:  # index.lock 残留等：文件已写好，只是这次不记版本
                    return self._failed(msg, r)
            only = paths is not None and not dropped  # 大文件从索引拿掉时整份索引一起提交（--only 会把它按工作区内容加回去）
            if self._git("diff", "--cached", "--quiet", *(spec if only else []), check=False).returncode == 0:
                return None
            r = self._git("commit", "-q", "-m", msg, *(["--only", *spec] if only else []), check=False)
            if r.returncode != 0:
                return self._failed(msg, r)
        except (OSError, subprocess.SubprocessError) as e:
            return self._failed(msg, None, str(e))
        self.last_error = None
        return None

    def _commit_written(self, msg: str, contents: dict[str, bytes], executable: dict[str, bool] | None = None,
                        removed: list[str] | None = None) -> tuple[bool, str | None]:
        """按交来的字节 / 删除名单记一版，不读盘：提交在后台排队，轮到它时文件可能已被后面的写入改掉；读盘会把后面的内容记进这一版、
        后面那一版就成了「没有改动」，历史里每版的说明和内容对不上。删除也在这里拼进 tree：这一笔删了哪些页由调用方交来（removed），
        不去猜盘上少了什么。拼树的 git 语义都在 ContentCommit 里；这里管交不交回老路、别的进程同时推进 HEAD 时重拼、记上之后把主索引对齐。
        返回 (是否已处理, 结果)；大文件、被排除的、还没有首个提交的库、落在子模块里的路径交回 commit_blocking 走读盘的老路。"""
        contents = contents or {}
        removed = list(removed or [])
        if any(len(data) > self.bulk_bytes for data in contents.values()):
            return False, None
        try:
            self._realign_index()
            builder = self._content_commit()
            try:
                parent = builder.head()
            except GitStepFailed:
                return False, None
            names = [*contents, *removed]
            if names:
                ignore_check = self._git("-c", "core.quotePath=false", "check-ignore", "-z", "--stdin", check=False,
                                         input="\0".join(names) + "\0")
                ignored = set(ignore_check.stdout.split("\0")) - {""}
                if ignored:
                    if any(rel in ignored for rel in contents):  # 要写的路径被排除：整笔交回读盘老路（与修复前一致）
                        return False, None
                    removed = [rel for rel in removed if rel not in ignored]  # 被排除的路径本来就进不了版本库，没有可删的条目
            blob_ids = builder.store_blobs(contents) if contents else {}
            for _attempt in range(REF_ATTEMPTS):
                records = builder.index_records(parent, blob_ids, executable or {}) if blob_ids else []
                gone = builder.drop_paths(parent, removed) if removed else []
                tree_id = builder.build_tree(parent, records, gone)
                if tree_id == builder.tree_of(parent):
                    self.last_error = None
                    return True, None
                if builder.advance_head(builder.create_commit(tree_id, parent, msg), parent, msg):
                    break
                parent = builder.head()
            else:
                return True, self._failed(msg, None, f"版本库的 HEAD 被别的进程连着改了 {REF_ATTEMPTS} 次，这一版没记上")
        except UseDiskPath as reason:
            log.info("这一版改走读盘提交：%s", reason)
            return False, None
        except GitStepFailed as failure:
            return True, self._failed(msg, failure.result)
        except (OSError, subprocess.SubprocessError) as e:  # 文件已写好，只是没记上版本；_failed 记日志并留在 last_error，与 commit_blocking 同档
            return True, self._failed(msg, None, str(e))
        self.last_error = None
        self._align_index(msg, records, gone)
        return True, None

    def _content_commit(self) -> ContentCommit:
        if self._git_flags is None:
            self._git_flags = (self._git_bool("core.ignorecase", False), self._git_bool("core.filemode", True))
        ignore_case, trust_file_mode = self._git_flags
        return ContentCommit(self.git_dir, self._git, ignore_case=ignore_case, trust_file_mode=trust_file_mode, owner_tag=self.owner_tag())

    def _git_bool(self, key: str, default: bool) -> bool:
        result = self._git("config", "--bool", "--get", key, check=False)
        value = result.stdout.strip()
        return value == "true" if result.returncode == 0 and value else default

    def _align_index(self, msg: str, records: list[tuple[str, str, str]], removed: list[str] = ()) -> None:
        """主索引里这几个路径跟上刚记的一版（删掉的从索引里拿掉），status 不会把它们显示成没提交的改动。对不上（别的 git 正占着 index.lock 等）时
        这一版照样算记上，原因记日志、留在 last_error，路径留给下次记版本前的 _realign_index 再对齐。"""
        info = ContentCommit.index_info(records) + ContentCommit.remove_info(list(removed))
        aligned = self._git("update-index", "--add", "--replace", "-z", "--index-info", check=False, input=info)
        if aligned.returncode == 0:
            return
        self._index_unsynced.update(rel for _mode, _blob_id, rel in records)
        self._index_unsynced.update(removed)
        why = ((aligned.stderr or aligned.stdout or "").strip().splitlines() or [f"git 退出码 {aligned.returncode}"])[-1][:200]
        log.warning("这一版已记上（%s），但主索引没跟上：%s；下次记版本前再对齐", msg[:60], why)
        self.last_error = f"{INDEX_DRIFT_PREFIX}{why}"

    def _realign_index(self) -> None:
        """上次没对齐的路径按 HEAD 重设主索引（只动这几个路径）；还对不上就留着下次再试。"""
        if not self._index_unsynced:
            return
        pending = sorted(self._index_unsynced)
        reset = self._git("--literal-pathspecs", "reset", "-q", "HEAD", "--", *pending, check=False)
        if reset.returncode != 0:
            log.warning("主索引还没对齐（%d 个路径）：%s", len(pending), (reset.stderr or "").strip()[-200:])
            return
        self._index_unsynced.clear()
        if self.last_error and self.last_error.startswith(INDEX_DRIFT_PREFIX):
            self.last_error = None

    def _failed(self, msg: str, r: subprocess.CompletedProcess | None, why: str = "") -> str:
        why = why or ((r.stderr or r.stdout or "").strip().splitlines() or [f"git 退出码 {r.returncode}"])[-1][:200]
        log.warning("这次没记上版本（%s）：%s", msg[:60], why)
        self.last_error = why
        return why

    def _changed_since(self, t: float) -> list[str]:
        """工作根里还没提交、且在 t 之后改过（或被删掉）的文件。"""
        r = self._git("-c", "core.quotePath=false", "status", "--porcelain", "-z", "--untracked-files=all", check=False)
        out, items = [], r.stdout.split("\0")
        i = 0
        while i < len(items):
            ent = items[i]
            i += 1
            if len(ent) < 4:
                continue
            code, name = ent[:2], ent[3:]
            if code[0] in "RC":  # 改名：下一项是原名
                i += 1
            p = self.root / name
            try:
                if p.lstat().st_mtime >= t - 1:
                    out.append(name)
            except FileNotFoundError:
                out.append(name)
        return out

    # ---- 不进版本库的 ---------------------------------------------------------------------------------------------
    def exclude_bulk(self) -> None:
        """不进版本历史的（版本库 info/exclude，不改工作根里的文件）：附件、视频、tmp/。"""
        self._exclude(list(BULK_EXCLUDE))

    def _exclude(self, pats: list[str]) -> None:
        p = self.git_dir / "info" / "exclude"
        try:
            have = p.read_text(encoding="utf-8").splitlines() if p.exists() else []
            add = [x for x in dict.fromkeys(pats) if x not in have]
            if add:
                p.parent.mkdir(parents=True, exist_ok=True)
                oscompat.write_atomic(p, "\n".join([*have, *add]) + "\n")
        except OSError:
            pass

    def skip_bulk(self, paths: list[str] | None = None) -> set[str]:
        """记版本前把 paths（不给 = 这次所有改动）里超过 bulk_bytes 的文件写进 exclude：新文件不进库；记过的从索引里拿掉，
        之前的提交照旧留在历史里，之后不再跟。返回这些文件里原来记过、这次从索引拿掉的。同 misc T-416。"""
        if paths is None:
            r = self._git("-c", "core.quotePath=false", "ls-files", "-z", "-o", "-m", "--exclude-standard", check=False)
            if r.returncode != 0:
                return set()
            paths = [x for x in r.stdout.split("\0") if x]
        big = []
        for rel in dict.fromkeys(paths):
            try:
                if (self.root / rel).stat().st_size > self.bulk_bytes:
                    big.append(rel)
            except OSError:
                continue
        if not big:
            return set()
        self._exclude(["/" + _glob_escape(b) for b in big])
        tracked = [x for x in self._git("-c", "core.quotePath=false", "ls-files", "-z", "--", *big, check=False).stdout.split("\0") if x]
        if tracked:
            self._git("rm", "--cached", "-q", "--", *tracked, check=False)
        return set(tracked)

    def bulk(self, rel: str) -> bool:
        """这个文件不留历史版本：在 exclude 里（视频、附件、tmp/、超过 bulk_bytes 的），或者已经超过 bulk_bytes、下次记版本就会拿掉。"""
        try:
            if self.path(rel).stat().st_size > self.bulk_bytes:
                return True
        except (OSError, ValueError):
            return False
        if not self.has_git():
            return False
        return self._git("check-ignore", "-q", "--", rel, check=False).returncode == 0

    # ---- 维护 ----------------------------------------------------------------------------------------------------
    def gc(self) -> Future:
        """闲时整理版本库：距上次超过 GC_EVERY_S 才做 git gc --auto（在提交线程里，不和提交抢锁）；先查空间，不够就跳过。"""
        return self._submit(self._gc)

    def _gc(self) -> str | None:
        stamp = self.git_dir / "pam-gc-at"
        if not self.has_git() or (stamp.exists() and time.time() - stamp.stat().st_mtime < GC_EVERY_S):
            return None
        try:
            self.disk_ensure(self.git_dir, sum(f.stat().st_size for f in (self.git_dir / "objects" / "pack").glob("*.pack")))
        except DiskLow as e:
            log.warning("版本库这次不整理：%s", e)
            return str(e)
        r = self._git("gc", "--auto", "--quiet", check=False)
        stamp.touch()
        if r.returncode != 0:
            why = ((r.stderr or "").strip().splitlines() or [f"git 退出码 {r.returncode}"])[-1][:200]
            log.warning("版本库整理失败：%s", why)
            return why
        return None

    def _move_old_repo(self) -> None:
        """老布局放在工作根里的版本库（<root>/.git）：搬到 git_dir，历史照留。同一块盘上是改名；跨盘（工作根是挂载点）先查空间再拷。

        只对缺省 sibling（git_dir == <root>.git，个人工作区那套约定）成立：那时 <root>/.git 确实是「老布局放在工作区里的库」。
        给了自定义 git_dir（共享项目的元数据库 <meta>/projects/<pid>/.git）时，项目根里的 .git 是**业务仓库**——
        搬它要么因为父目录不存在抛 FileNotFoundError（被 setup() 吞掉，元数据库永远建不出来、版本记录静默失效），
        要么真把业务 .git 挪走（数据损坏）。所以自定义 git_dir 时这里一律不碰它，元数据库建在自己的位置。"""
        if not self._moves_historic_repo:
            return
        old = self.root / ".git"
        if self.has_git() or not (old.is_dir() and (old / "HEAD").is_file()):
            return
        try:
            os.rename(old, self.git_dir)
            return
        except OSError as e:
            if e.errno != errno.EXDEV:
                raise
        try:
            self.disk_ensure(self.git_dir.parent, sum(f.stat().st_size for f in old.rglob("*") if f.is_file()))
        except DiskLow as e:
            self._failed("move repo", None, str(e))
            return
        tmp = self.git_dir.with_name(self.git_dir.name + ".moving")  # 先拷到临时名再改名：拷到一半失败（盘满、被杀）不会留下缺对象的半个版本库顶着正式名字
        oscompat.rmtree(tmp, ignore_errors=True)
        try:
            shutil.copytree(old, tmp, symlinks=True)
        except BaseException:
            oscompat.rmtree(tmp, ignore_errors=True)
            raise
        os.rename(tmp, self.git_dir)
        oscompat.rmtree(old, ignore_errors=True)

    def _sweep_scratch_files(self) -> list[str]:
        """清一次按内容提交留下的临时索引和它的锁（git 被强杀、断电）。只清属主进程已不在的、或放了超过 stale_s 的；
        别的进程（pam serve / pam daemon）正在用的不动。返回清掉的文件名。"""
        removed = []
        now = time.time()
        for leftover in self.git_dir.glob(f"{SCRATCH_INDEX_PREFIX}*"):
            owner = _SCRATCH_OWNER.match(leftover.name)
            owner_pid = int(owner.group(1)) if owner else None
            try:
                age_s = now - leftover.lstat().st_mtime
                owner_gone = owner_pid is not None and owner_pid != os.getpid() and not oscompat.pid_alive(owner_pid)
                if owner_gone or age_s >= self.stale_s:
                    leftover.unlink()
                    removed.append(leftover.name)
            except OSError as e:  # 清不掉不挡启动：新的一版用的是新名字，不会被它卡住
                log.info("临时索引 %s 这次没清掉：%s", leftover.name, e)
        if removed:
            log.info("清掉了 %d 个残留的临时索引：%s", len(removed), ", ".join(removed))
        return removed

    # ---- 读版本 --------------------------------------------------------------------------------------------------
    def log(self, n: int = 10) -> list[str]:
        if not self.has_git():
            return []
        self.flush()
        r = self._git("log", f"-{n}", "--format=%h %ad %s", "--date=short", check=False)
        return r.stdout.splitlines()

    def versions(self, path: str | tuple[str, ...], n: int = 200) -> list[dict]:
        """动过 path（文件或目录，可给几个）的提交，新的在前：[{commit, at（秒）, message, files:[相对路径]}]。没有 git 时 []。"""
        if not self.has_git():
            return []
        self.flush()
        paths = (path,) if isinstance(path, str) else path
        r = self._git("-c", "core.quotePath=false", "log", f"-{n}", "--format=%x1e%H%x1f%ct%x1f%s", "--name-only", "--", *paths, check=False)
        out = []
        for block in r.stdout.split("\x1e")[1:]:
            head, _, names = block.partition("\n")
            h, ct, msg = (head.split("\x1f") + ["", ""])[:3]
            out.append({"commit": h, "at": int(ct or 0), "message": msg, "files": [x for x in names.splitlines() if x.strip()]})
        return out

    def show(self, commit: str, path: str) -> bytes | None:
        """某次提交里 path 的内容；不存在时 None。"""
        if not self.has_git():
            return None
        self.flush()
        try:
            r = subproc.run_sync(["git", *self._where(), *GIT_ID, "show", f"{commit}:{path}"], timeout=self.timeout_s, cwd=self.root, env=_env())
        except subprocess.TimeoutExpired:
            return None
        return r.stdout if r.returncode == 0 else None

    def diff_stat(self, a: str, b: str, path: str) -> list[dict]:
        """两次提交之间 path 下改了的文件：[{file, change: added|deleted|modified, added?, removed?}]（二进制文件没有行数）。"""
        if not self.has_git():
            return []
        self.flush()
        q = ("-c", "core.quotePath=false", "diff", "--no-renames")
        st = self._git(*q, "--name-status", a, b, "--", path, check=False).stdout.splitlines()
        nums = {}
        for ln in self._git(*q, "--numstat", a, b, "--", path, check=False).stdout.splitlines():
            add, rem, name = (ln.split("\t", 2) + ["", ""])[:3]
            nums[name] = (add, rem)
        out = []
        for ln in st:
            code, _, name = ln.partition("\t")
            d = {"file": name, "change": {"A": "added", "D": "deleted"}.get(code[:1], "modified")}
            add, rem = nums.get(name, ("-", "-"))
            if add.isdigit() and rem.isdigit():
                d.update(added=int(add), removed=int(rem))
            out.append(d)
        return out

    def size(self, commit: str, path: str) -> int | None:
        """某次提交里 path 的字节数；不存在时 None。"""
        if not self.has_git():
            return None
        self.flush()
        r = self._git("cat-file", "-s", f"{commit}:{path}", check=False)
        return int(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip().isdigit() else None

    def tree_sizes(self, commit: str, path: str) -> dict[str, int]:
        """某次提交里 path 目录下每个文件的大小（相对工作根 → 字节）。"""
        if not self.has_git():
            return {}
        self.flush()
        r = self._git("-c", "core.quotePath=false", "ls-tree", "-r", "-l", commit, "--", path.rstrip("/") + "/", check=False)
        out = {}
        for ln in r.stdout.splitlines():
            meta, _, name = ln.partition("\t")
            size = meta.split()[-1] if meta else "-"
            if size.isdigit():
                out[name] = int(size)
        return out

    def tree(self, commit: str, path: str) -> list[str]:
        """某次提交里 path 目录下的全部文件（相对工作根）。"""
        if not self.has_git():
            return []
        self.flush()
        r = self._git("-c", "core.quotePath=false", "ls-tree", "-r", "--name-only", commit, "--", path.rstrip("/") + "/", check=False)
        return r.stdout.splitlines() if r.returncode == 0 else []

    # ---- git 调用 ------------------------------------------------------------------------------------------------
    def _where(self) -> list[str]:
        return [f"--git-dir={self.git_dir}", f"--work-tree={self.root}"]

    def _git(self, *args: str, check: bool = True, input: str | bytes | None = None, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        """所有 git 调用的唯一出口：走 runner（调用方 bind 进来的调用口），默认就是本实例的 raw_git。"""
        run = self.runner or self.raw_git
        return run(*args, check=check, input=input, env=env)

    def raw_git(self, *args: str, check: bool = True, input: str | bytes | None = None, env: dict[str, str] | None = None,
                timeout_s: float | None = None) -> subprocess.CompletedProcess:
        """真正起 git 进程：--git-dir + --work-tree，超时整组结束。"""
        return subproc.run_sync(["git", *self._where(), *GIT_ID, *args], timeout=self.timeout_s if timeout_s is None else timeout_s,
                                cwd=self.root, text=True, check=check, env=env if env is not None else _env(), input=input)
