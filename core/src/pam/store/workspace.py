# 工作区：SOUL/IDENTITY/USER/AGENTS/TOOLS/MEMORY/HEARTBEAT/PROACTIVE_PREFERENCES.md（模板在 prompts/persona/templates/<语言>/） + memory/ 日记 + artifacts/，用独立 git 仓库记版本。
# 用法：ws = Workspace(path); ws.init(); ws.read("USER.md"); ws.write("x.md", text, commit_msg="...")
# 依赖：系统 git（缺失时只写文件、不记版本）
# 版本记录的机器在 store/versioned_root.py 的 VersionedRoot（Group §4.2 T-105）：本模块的 Workspace 是它的默认实例包装——
# 持有 self._vroot，把 git 调用口 / 磁盘守卫 / 临时索引属主 / 残留索引时限 / 大文件上限接到本模块的全局与实例方法上，
# 所以既有按 pam.store.workspace.X 或 ws._git / ws._setup 打补丁的用例照旧生效；共享项目各自用 VersionedRoot 的独立实例（R-05）。
# 版本库放在工作区旁边（<工作区>.git，--git-dir + --work-tree），不在工作区里：模型在工作区里跑 git 碰不到 Core 的版本记录；
# 提交在后台一个线程里依次做（不卡 Core 主线程），只提交给出的路径（本会话写的文件）；失败记日志并把原因交回调用方（T-162）。
# 不进版本库的：附件、视频、tmp/、单个超过 BULK_BYTES 的文件。第一次启动搬旧库、建库、首次提交也在那个线程里做，先查空间，不拦 Core 启动；
# 闲时（db_maint 的深夜窗口）每周 git gc --auto 一次。
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil  # noqa: F401  用例按 wsmod.shutil.copytree 打补丁：与 store/versioned_root.py 共用同一个模块对象
import stat
import subprocess
import threading
from concurrent.futures import Future
from pathlib import Path

from ..base import respath, oscompat
from . import admission
from .versioned_root import (  # 版本库机器在 store/versioned_root.py。这些名字历史上就长在本模块里，用例按 pam.store.workspace.X 引用，照旧从这里取
    BULK_BYTES,
    BULK_EXCLUDE,
    GC_EVERY_S,
    GIT_ID,
    GIT_TIMEOUT_S,
    INDEX_DRIFT_PREFIX,
    REF_ATTEMPTS,
    SCRATCH_INDEX_PREFIX,
    SCRATCH_STALE_S,
    TMP_SUFFIX,
    Blob,
    ContentCommit,
    GitStepFailed,
    TreeEntry,
    UseDiskPath,
    VersionedRoot,
    _env,
    _scratch_owner_tag,
)

log = logging.getLogger("pam.workspace")

from ..base.diskspace import DiskLow, ensure as disk_ensure  # noqa: E402  沿用原来的位置：用例 monkeypatch wsmod.disk_ensure / wsmod.DiskLow
TEMPLATES = respath.pkg_file("prompts", "persona", "templates")  # {zh,en}/<文件>.md（B:persona，模板说明写在 HTML 注释里）
CORE_NAMES = ("SOUL.md", "IDENTITY.md", "USER.md", "AGENTS.md", "TOOLS.md", "MEMORY.md", "HEARTBEAT.md", "PROACTIVE_PREFERENCES.md")


def remove_path(path: Path) -> None:
    """删数据目录下的一个文件或整个子目录（目录走 oscompat.rmtree：Windows 上只读文件也删得掉）。库升级清空观察原始文件时用。"""
    oscompat.rmtree(path) if path.is_dir() else path.unlink()


def template_dir(lang: str = "zh") -> Path:
    """实例语言对应的模板目录；没有该语言就用中文。"""
    return TEMPLATES / (lang if lang and (TEMPLATES / lang).is_dir() else "zh")


def core_files(lang: str = "zh") -> dict[str, str]:
    """按实例语言取默认模板（P-LOC-1）；没有该语言就用中文。"""
    d = template_dir(lang)
    return {n: (d / n).read_text(encoding="utf-8") for n in CORE_NAMES}


CORE_FILES = core_files("zh")  # 名字保留（design.py 按它查人设模板是否登记）
# IDENTITY.md 字段（P-ID-2）：键 -> 认的标签（中英文，不分大小写）
IDENTITY_LABELS = {
    "name": ("名字", "Name"), "creature": ("形态", "是什么", "Creature"), "description": ("描述", "性格", "Description", "Character"), "vibe": ("气质", "Vibe"),
    "emoji": ("签名 emoji", "签名", "Signature emoji", "Emoji"), "tagline": ("一句话", "Tagline"), "avatar": ("头像", "Avatar"),
}
DEFAULT_NAME = "mili"
_PLACEHOLDER = re.compile(r"^[（(\[【].*[）)\]】]$")
_COMMENT = re.compile(r"<!--.*?-->", re.S)


def strip_comments(text: str) -> str:
    """去掉 HTML 注释和因此留下的多余空行（P-FILE-5）。"""
    out = _COMMENT.sub("", text)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(ln.rstrip() for ln in out.splitlines())).strip()


def _first_grapheme(s: str) -> str:
    """取第一个字素簇：基字符 + 变体选择符 / 肤色 / ZWJ 连接的后续字符 / 国旗对。"""
    if not s:
        return ""
    out, i = s[0], 1
    while i < len(s):
        c, o = s[i], ord(s[i])
        if o in (0xFE0F, 0xFE0E, 0x20E3) or 0x1F3FB <= o <= 0x1F3FF or 0xE0020 <= o <= 0xE007F:
            out += c
        elif o == 0x200D and i + 1 < len(s):
            out += c + s[i + 1]
            i += 1
        elif 0x1F1E6 <= o <= 0x1F1FF and len(out) == 1 and 0x1F1E6 <= ord(out[0]) <= 0x1F1FF:
            out += c
        else:
            break
        i += 1
    return out


DIAL_KEYS = ("warmth", "playfulness", "directness", "verbosity", "initiative")


def split_identity(text: str) -> tuple[dict, str]:
    """IDENTITY.md -> (frontmatter, 正文)。没有 frontmatter（旧格式）返回 ({}, 原文)。"""
    from ..base import yamlish

    return yamlish.split_frontmatter(text or "")


def identity_body(text: str) -> str:
    """去掉 frontmatter 的正文：注入常驻文件和改动通知时用，旋钮数字不给模型看（陪伴层 design §1.2）。"""
    return split_identity(text)[1].lstrip("\n")


def identity_fields(text: str) -> dict:
    """解析 IDENTITY.md：正文每行 "<标签>：值"；空值或整段括号占位算未设（None）；emoji 只取第一个字素簇；名字缺省 mili。
    开头 frontmatter（陪伴层）：name / creature / emoji 在正文没写时补位；preset 原样；dials 只留五个数字旋钮（没有就是 {}，旧格式兼容）。"""
    meta, rest = split_identity(text)
    out: dict = {k: None for k in IDENTITY_LABELS}
    body = _COMMENT.sub("", rest)
    for key, labels in IDENTITY_LABELS.items():
        pat = re.compile(rf"^[ \t]*(?:[-*][ \t]*)?\**(?:{'|'.join(re.escape(x) for x in labels)})[ \t]*\**[ \t]*[：:][ \t]*\**[ \t]*(.*)$", re.I | re.M)
        for m in pat.finditer(body):
            v = m.group(1).strip().strip("*").strip()
            if v and not _PLACEHOLDER.match(v):
                out[key] = _first_grapheme(v) if key == "emoji" else v
                break
    for k in ("name", "creature", "emoji"):
        v = meta.get(k)
        if out[k] is None and isinstance(v, str) and v.strip():
            out[k] = _first_grapheme(v.strip()) if k == "emoji" else v.strip()
    out["name"] = out["name"] or DEFAULT_NAME
    out["preset"] = meta.get("preset") if isinstance(meta.get("preset"), str) else None
    d = meta.get("dials") if isinstance(meta.get("dials"), dict) else {}
    out["dials"] = {k: float(d[k]) for k in DIAL_KEYS if isinstance(d.get(k), (int, float)) and not isinstance(d.get(k), bool)}
    return out


def _upgrade_default_identity(text: str) -> str:
    """只识别旧模板相邻的名字和形态两行。保留用户取的名字、其他字段、注释和性格旋钮。"""
    for lang, name_key, creature_key, old in (
        ("zh", "名字：", "形态：", "一团会发光的小东西，住在你的设备里。"),
        ("en", "Name: ", "Creature: ", "a small glowing thing that lives in your devices."),
    ):
        if old not in text:
            continue
        f = identity_fields(text)
        if f["creature"] != old:
            continue
        name = f["name"]
        # 只改正文里的完整行。注释中也可能留有模板示例，按原长度遮掉，保留偏移和文件换行。
        body = identity_body(text)
        visible = _COMMENT.sub(lambda m: " " * len(m[0]), body)
        pair = re.search(rf"^{re.escape(name_key + name)}(\r?\n){re.escape(creature_key + old)}(?=\r?$)", visible, re.M)
        if not pair:
            continue
        previous = json.loads(respath.pkg_file("data", "pre_rename_identity.json").read_text(encoding="utf-8"))
        if name == "Familiar" or name in previous["product_names"]:
            name = DEFAULT_NAME
        current = (template_dir(lang) / "IDENTITY.md").read_text(encoding="utf-8")
        updated = f"{name_key}{name}{pair[1]}{creature_key}{identity_fields(current)['creature']}"
        offset = len(text) - len(body)
        return text[:offset + pair.start()] + updated + text[offset + pair.end():]
    return text


def identity_lines(text: str) -> str:
    """IDENTITY.md 的已设字段，一行一项"标签：值"（不带注释和模板说明），给后台写作提示用（studying 简报等）。"""
    f = identity_fields(text)
    return "\n".join(f"{IDENTITY_LABELS[k][0]}：{f[k]}" for k in IDENTITY_LABELS if f[k])


# 派生文件（逆向 H5）：人物关系页索引、alignment 合成；由后台管线写，主聊天每轮注入
PEOPLE_DIR, GROUPS_DIR = "memory/people", "memory/groups"
PEOPLE_INDEX, GROUPS_INDEX = f"{PEOPLE_DIR}/INDEX.md", f"{GROUPS_DIR}/INDEX.md"
ALIGNMENT_DIR = "dreams/alignment/derived"
ALIGNMENT_SYNTHESIS = f"{ALIGNMENT_DIR}/ALIGNMENT_SYNTHESIS.md"


async def version_note(fut) -> dict:
    """等工作区提交的结果：没记上就给模型一句（文件已经写好，只是这一版以后不能从历史里找回）。"""
    try:
        err = await asyncio.wrap_future(fut)
    except Exception as e:  # noqa: BLE001
        err = str(e)
    return {"version_note": f"文件已经写好，但这次改动没记进版本历史（{err}），以后不能从历史里找回这一版；不用重写"} if err else {}


def write_atomic(p: Path, text: str) -> None:
    """先写同目录的临时文件并刷到盘，再整体换上：磁盘满、进程被杀时旧文件原样留着，不会变成空的或半截。"""
    oscompat.write_atomic(p, text, suffix=TMP_SUFFIX)


class Workspace:
    """个人工作区：模板文件、日记、artifacts 的读写，加一份版本记录。版本记录的机器在 VersionedRoot（本类是它的默认实例包装）。"""

    def __init__(self, root: Path, lang: str = "zh"):
        self.root = Path(root)
        self.lang = lang
        self._vroot = VersionedRoot(self.root)  # git 目录缺省 = <工作区>.git（与以前一致）；共享项目各用各的实例
        self._serve()

    # ---- 交给版本库机器的口子 --------------------------------------------------------------------------------------
    def _serve(self) -> VersionedRoot:
        """每次落到版本库之前把口子接到本类这边：git 调用走 self._git（用例按实例打补丁照样拦得住），
        磁盘守卫 / 临时索引属主 / 残留索引时限 / 大文件上限 / 超时取本模块当前的值（用例 monkeypatch 模块属性照样生效）。"""
        return self._vroot.bind(git=self._git, disk_ensure=disk_ensure, owner_tag=_scratch_owner_tag, stale_s=SCRATCH_STALE_S,
                                bulk_bytes=BULK_BYTES, timeout_s=GIT_TIMEOUT_S)

    def _job(self, fn, *args) -> Future:
        """交给提交线程：任务里先把口子接好再跑（bind 只在线程内做，不和在跑的那一版抢）。"""
        def run():
            self._serve()
            return fn(*args)

        return self._submit(run)

    @property
    def git_dir(self) -> Path:
        return self._vroot.git_dir

    @property
    def last_error(self) -> str | None:  # 最近一次提交失败的原因（成功后清掉）
        return self._vroot.last_error

    @last_error.setter
    def last_error(self, why: str | None) -> None:
        self._vroot.last_error = why

    @property
    def _ready(self) -> threading.Event:  # 版本库收拾好了（搬迁、建库、首次提交做完或跳过）
        return self._vroot._ready

    def has_git(self) -> bool:
        return self._vroot.has_git()

    def init(self) -> None:
        """补模板文件（很快，同步做）；版本库的事放进提交线程排第一个，立即返回，不拦 Core 启动。要等它做完用 flush()。"""
        (self.root / "artifacts").mkdir(parents=True, exist_ok=True)
        (self.root / "memory").mkdir(parents=True, exist_ok=True)
        for name, text in core_files(self.lang).items():
            p = self.root / name
            if not p.exists():
                write_atomic(p, text)
        self._job(self._setup)
        identity = self.root / "IDENTITY.md"
        if identity.is_file() and not identity.is_symlink():
            # 混合模式下本机和副本各自初始化，只处理本目录的模板，不接管另一侧的自定义内容。
            raw = identity.read_bytes()
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                return  # 非模板编码的文件由用户维护
            updated = _upgrade_default_identity(text)
            if updated != text and identity.read_bytes() == raw:
                self._write("IDENTITY.md", updated, "Update built-in assistant identity")

    def _setup(self) -> None:
        """版本库的一次性收拾（搬旧库、建库、首次提交、清残留索引）；由 _job 在提交线程里调用。"""
        self._vroot.setup()

    def _move_old_repo(self) -> None:
        self._serve()
        self._vroot._move_old_repo()

    def exclude_bulk(self) -> None:
        self._serve()
        self._vroot.exclude_bulk()

    def skip_bulk(self, paths: list[str] | None = None) -> set[str]:
        self._serve()
        return self._vroot.skip_bulk(paths)

    def bulk(self, rel: str) -> bool:
        self._serve()
        return self._vroot.bulk(rel)

    def gc(self) -> Future:
        """闲时整理版本库：距上次超过 GC_EVERY_S 才做 git gc --auto（在提交线程里，不和提交抢锁）；先查空间，不够就跳过。"""
        return self._job(self._vroot._gc)

    def _sweep_scratch_files(self) -> list[str]:
        self._serve()
        return self._vroot._sweep_scratch_files()

    def path(self, rel: str) -> Path:
        return self._vroot.path(rel)

    # ---- 读写 ----------------------------------------------------------------------------------------------------
    def read(self, rel: str) -> str:
        from ..base.textread import decode

        p = self.path(rel)
        return decode(p.read_bytes()).replace("\r\n", "\n").replace("\r", "\n") if p.exists() else ""  # 换行同 read_text 的通用换行

    def write(self, rel: str, text: str, commit_msg: str | None = None) -> Path:
        """写一个文件（可选记一版）。这块盘此时正被数据操作整份替换时当场拒绝（admission.MaintenanceBusy）：
        等开门再写就是把自己的旧内容写进新数据，所以不排队。"""
        with admission.writer(admission.WORKSPACE, None):  # 新写入没有先前意图，不比对代；换库期间仍被 MaintenanceBusy 挡
            return self._write(rel, text, commit_msg)

    def _write(self, rel: str, text: str, commit_msg: str | None = None) -> Path:
        p = self.path(rel)  # 符号链接已解开：写的是它指向的文件，版本里链接本身照旧是链接
        p.parent.mkdir(parents=True, exist_ok=True)
        try:  # 换文件时沿用原来的权限位（临时文件默认 0600，不沿用的话可执行脚本写一次就不能执行了）
            kept_mode: int | None = stat.S_IMODE(os.stat(p).st_mode)
        except FileNotFoundError:
            kept_mode = None
        oscompat.write_atomic(p, text, suffix=TMP_SUFFIX, mode=kept_mode)
        if commit_msg:
            written_rel = p.relative_to(self.root.resolve()).as_posix()
            written_bytes = text.encode("utf-8")
            # 超过 BULK_BYTES 的不进版本历史（_commit_written 也会交回读盘老路），不必让一份整拷贝在提交队列里一直挂着
            contents = {written_rel: written_bytes} if len(written_bytes) <= BULK_BYTES else None
            executable = {written_rel: bool(kept_mode is not None and kept_mode & stat.S_IXUSR)}
            fut = self.commit(commit_msg, paths=[written_rel], contents=contents, executable=executable)
            if self._ready.is_set():  # 第一次启动还在建库、做首次提交时不等（不拦启动），这一版排在后面照样记
                self.settle(fut)
        return p

    # ---- 记版本 --------------------------------------------------------------------------------------------------
    def settle(self, fut: Future) -> str | None:
        """等一版记完。在事件循环线程里不阻塞（等 0.5–1 s 期间心跳发不出去、别的请求全排着）：这一版仍在提交线程里按到达顺序记，
        记不上的原因照样记日志、记在 last_error，只是调用方不再停下来等；返回 None。别的线程里照旧等到做完，返回 commit 的结果。
        需要「记完了再往下」的协程用 acommit。"""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return fut.result()
        fut.add_done_callback(self._settled)
        return None

    @staticmethod
    def _settled(fut: Future) -> None:
        if not fut.cancelled() and (e := fut.exception()) is not None:
            log.error("工作区记版本时出错：%r", e, exc_info=e)

    def invalidate(self) -> None:
        """整份替换过工作区之后由数据操作属主调用：旧 revision 上算出来的缓存不再可信。
        清缓存放进提交线程（_index_unsynced 只在那里读写）：换库时在途提交已经排空，这一条排在它们后面。"""
        self._job(self._vroot.forget_memo)

    def commit_wait(self, msg: str, paths: list[str] | None = None, since: float | None = None,
                    contents: dict[str, bytes] | None = None, removed: list[str] | None = None) -> str | None:
        """同步代码里记一版并等结果（同 commit().result()），在事件循环线程里调用时不阻塞（见 settle）。"""
        return self.settle(self.commit(msg, paths, since, contents, removed=removed))

    def commit(self, msg: str, paths: list[str] | None = None, since: float | None = None,
               contents: dict[str, bytes] | None = None, executable: dict[str, bool] | None = None,
               removed: list[str] | None = None) -> Future:
        """记一版，在后台线程里依次做，立即返回 Future（结果：None = 记上了或没有改动；字符串 = 没记上的原因）。
        paths：只提交这些文件（本会话写的）；since：只提交这个时刻之后改过的（命令跑完时用，不带上别的会话同时留下的改动）；都不给 = 整个工作区（后台整理用）。
        contents：{路径: 写入的字节}，这一版按交来的内容记、不读盘（write 用，见 _commit_written）；
        removed：这一版删掉的路径（工作区里已经真的删了），删除作为这一版的一部分记进 tree，不回头读盘；
        executable：{路径: 写入时是否可执行}，不给的路径沿用版本库里原来的模式。"""
        return self._job(self._commit, msg, paths, since, contents, executable, removed)

    def _commit(self, msg: str, paths: list[str] | None, since: float | None, contents: dict[str, bytes] | None = None,
                executable: dict[str, bool] | None = None, removed: list[str] | None = None) -> str | None:
        """交给版本库机器（只提交给出的路径、跳过大文件与被排除的路径、后台串行）。"""
        self._serve()
        return self._vroot.commit_blocking(msg, paths, since, contents, executable, removed)

    def version(self, msg: str, paths: list[str] | None = None) -> str | None:
        """产物记一版，等结果（同 commit）。记不上返回给人看的原因；记上了、没有改动、没装 git 返回 None。协程里用 aversion。"""
        return self._version_note(self.commit(msg, paths).result())

    async def aversion(self, msg: str, paths: list[str] | None = None) -> str | None:
        return self._version_note(await self.acommit(msg, paths))

    @staticmethod
    def _version_note(why: str | None) -> str | None:
        if not why:
            return None
        return "磁盘满了或版本库出错，这一版没记进历史版本" if "space" in why.lower() else "版本库正忙或出错，这一版没记进历史版本"

    def _submit(self, fn, *args) -> Future:
        return self._vroot._submit(fn, *args)

    async def acommit(self, msg: str, paths: list[str] | None = None, since: float | None = None,
                      contents: dict[str, bytes] | None = None, removed: list[str] | None = None) -> str | None:
        """在协程里记一版：不占事件循环，但等它做完再往下走（后面接着改同一批文件时，这一版记的是改之前的内容）。"""
        return await asyncio.wrap_future(self.commit(msg, paths, since, contents, removed=removed))

    def close(self) -> None:
        """排着的提交做完再停掉记版本的线程（Core 退出、用例收尾）。"""
        self._vroot.close()

    def flush(self) -> None:
        """等排着的提交做完（读版本历史之前）。"""
        self._vroot.flush()

    async def aflush(self) -> None:
        """协程里等排着的提交做完，不占事件循环。紧接着要改同一个文件时先调它：排着的那一版要记的是改之前的内容，
        不然它会把这次的改动一起记走，这次自己的提交就成了「没有改动」。"""
        await self._vroot.aflush()


    def log(self, n: int = 10) -> list[str]:
        self._serve()
        return self._vroot.log(n)

    def history(self, path: str | tuple[str, ...], n: int = 200) -> list[dict]:
        """动过 path（文件或目录，可给几个）的提交，新的在前：[{commit, at（秒）, message, files:[相对路径]}]。没有 git 时 []。"""
        self._serve()
        return self._vroot.versions(path, n)

    def show(self, commit: str, path: str) -> bytes | None:
        """某次提交里 path 的内容；不存在时 None。"""
        self._serve()
        return self._vroot.show(commit, path)

    def open_blob(self, commit: str, path: str, offset: int = 0) -> Blob:
        """某一版文件的读流（git cat-file：边读边给，历史版本里的大文件不整份进内存），从 offset 起；read / close 同文件。
        entry/files_http.py 的历史版本文件下载（send_ranged）在线程里按 Range 边读边发，要的就是一个同步句柄：
        起进程走 guard/subproc.open_stream（起进程只在那一个入口），这里只负责从 offset 起读。
        在函数里 import：本模块不持有 subproc 这个口子（用例按 wsmod.subproc 打补丁的老用法不该复活，见
        tests/group/test_workspace_equivalence.py 的委派守卫），全模块就这一处需要它。"""
        from ..guard import subproc
        b = Blob(subproc.open_stream(["git", *self._vroot._where(), *GIT_ID, "cat-file", "blob", f"{commit}:{path}"],
                                     allow_vars=(), cwd=self.root, env=_env()))
        left = offset
        while left > 0 and (chunk := b.read(min(1 << 20, left))):
            left -= len(chunk)
        return b

    def diff_stat(self, a: str, b: str, path: str) -> list[dict]:
        """两次提交之间 path 下改了的文件：[{file, change: added|deleted|modified, added?, removed?}]（二进制文件没有行数）。"""
        self._serve()
        return self._vroot.diff_stat(a, b, path)

    def size(self, commit: str, path: str) -> int | None:
        """某次提交里 path 的字节数；不存在时 None。"""
        self._serve()
        return self._vroot.size(commit, path)

    def tree_sizes(self, commit: str, path: str) -> dict[str, int]:
        """某次提交里 path 目录下每个文件的大小（相对工作区根 → 字节）。"""
        self._serve()
        return self._vroot.tree_sizes(commit, path)

    def tree(self, commit: str, path: str) -> list[str]:
        """某次提交里 path 目录下的全部文件（相对工作区根）。"""
        self._serve()
        return self._vroot.tree(commit, path)

    # ---- git 调用口 -----------------------------------------------------------------------------------------------
    def _git(self, *args: str, check: bool = True, input: str | bytes | None = None, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        """本工作区的 git 调用口：版本库机器走的也是它（用例按实例 monkeypatch 就能拦到）；超时取本模块的 GIT_TIMEOUT_S。"""
        return self._vroot.raw_git(*args, check=check, input=input, env=env, timeout_s=GIT_TIMEOUT_S)
