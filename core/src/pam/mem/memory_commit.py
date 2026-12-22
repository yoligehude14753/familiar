# 记忆写回的短提交段（唯一写入口）：决定「这一笔能不能写」和「写下去」在同一段里做完，中间没有 await、没有别的写者。
#
# 为什么要有这一段（原则 28，docs/design/memory.md「写回前核对」）：
# 后台整理先读 hash、核用户代数、await 记版本，然后按旧快照整份写（修复前 memory.py:2085 / 2089 / 2098 / 2099）；用户保存走另一条线程。
# 核对和执行之间隔着一次 await：用户在这中间保存 / 遗忘 / 改称呼，后台的旧结果照样落盘、把人改的盖掉。
# 只在 await 后再查一次 hash 仍是 check-then-act——查完到写之间还有窗口。
#
# 一段里依次做（没有 await，别的写者进不来）：
#   ① 读本次涉及文件的最新内容、核 base hash（CAS；用户改没改过看的就是这个，没有别的「代」）；
#   ② 在最新内容上算后像（整份保存用 after，行级 / 语义编辑用 transform）；③ 核 claim 前态；
#   ④ 先落持久意图（<data_dir>/memory_ops/<op_id>.json：改哪些文件、前 / 后 hash 与后像，写文件前就落盘）；
#   ⑤ 一个 DB 事务：claim 派生、以及「这一笔的派生已提交」标记；⑥ 按后像原子替换文件，再清标记与意图。
# 任何一步不成立：返回 snapshot_changed / claim_changed（claimed 的那几条用户改过了）/ replaced，一个字节都不落。
#
# 提交段之内（只排队，不等）：把这一笔实际落下的后像与删掉的路径按内容交给版本库记一版（Workspace.commit(contents=, removed=)）。
# 交给按内容提交而不是段外再 `git add` 读盘：段外读盘时后一个写者可能已经改过这个文件，前一版会把后一版的内容记走，
# 后一版成了「没有改动」被丢（b7：整理记忆那一次 reconcile 的版本进了 memory: upkeep 那一版，历史里看不到、也回退不到）。
# 一次操作里改了好几处（遗忘要删好几处、人物页一批、复盘写完几个文件 / 删掉几页）用 batch()：段内攒着，收尾凑成一版，
# 同样按字节与删除名单记，不在收尾时回头看盘。删除记成「这页不存在」而不是空内容：回退到删除前的版本才拿得回原文。
# 提交段之外（允许慢、可重放）：等这一版记完、重建检索索引、发 memory.files.updated / memory.updated。
# 索引重建失败不影响已提交的正文：欠账标记由 memory.mark_reindex_pending 那套照旧收敛。
#
# 崩溃恢复：事务里的标记 + 意图文件决定状态。recover() 在启动时、开放记忆读写前跑：
#   文件都已是后像          → completed（只清标记与意图）
#   有标记、文件还是前像    → 按意图里记下的后像往前滚，不重跑模型、不重新推断删除对象 → completed
#   没标记、文件还是前像    → 派生没提交，当这次没发生过 → discarded
#   既不是前像也不是后像    → 不覆盖别人的改动，记 unfinished 并报出来，不宣告完成
#
# 谁必须走这里：整理 / 复核写回、upkeep、边界归位、取代行清理、日记追加、记忆页整文件保存与删行 / 改 / 别再提、
# 遗忘的按行清理、人物页与画像正文 + 引用 sidecar、称呼 / 进门改写 USER.md，以及下面 PROMPT_SURFACES 里那些「每轮注入 prompt」的面。
# 谁执行：memory_ops 的单线程（memory_ops.pool(max_workers=1)）是进程内唯一属主；协程调用方 await acommit() 把这一段交到那条线程上，
# 用户保存与后台写回因此排在同一条队里。同步调用方（人物页 / 关系整理 / 遗忘清理）在同一把门（_GATE）下当场做，与那条线程互斥。
# 不另造第二把「记忆专用锁」，也不碰数据换库那条路（那是数据属主的事）。
from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import json
import logging
import threading
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterator

from ..store import admission
from ..store.db import new_id, now

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.memory_commit")

JOURNAL_DIR = "memory_ops"
MARKER = "memory.commit."  # DB 里的「这一笔的派生已提交」标记；和意图文件一起决定崩溃后的状态
MAX_TEXT = 256 * 1024  # 后像超过这个大小就不进意图文件（恢复时如实报未恢复，不猜）

_GATE = threading.RLock()  # 进程内唯一的短提交门：段内不许有别的写者，段外不许有别的写
_DEPTH = threading.local()


class Refused(Exception):
    """段内核对不成立或留不下意图：这次一个字节都不落。outcome 是给调用方的结果名。"""

    def __init__(self, outcome: str, detail: str = ""):
        super().__init__(f"{outcome}: {detail}" if detail else outcome)
        self.outcome, self.detail = outcome, detail


@dataclass(frozen=True)
class FileIntent:
    """一个文件要变成什么样（意图，不是锁外算好的旧副本）。

    after：确定的整份后像；transform：在段内针对最新内容算后像（行级编辑、派生行、追加日记都走它）；
    expect_hash：当前内容必须还是这个 hash，否则 snapshot_changed（普通保存的 base_hash 校验、后台快照的 CAS）；
    remove：整页删掉。"""
    rel: str
    after: str | None = None
    transform: Callable[[str], str] | None = None
    expect_hash: str | None = None
    remove: bool = False

    def target(self, cur: str) -> str | None:
        if self.remove:
            return None
        return self.transform(cur) if self.transform is not None else (cur if self.after is None else self.after)


@dataclass
class Change:
    """一笔记忆写回：文件后像 + claim 前态 + 同一事务里的派生。不是任意可写 callback——模型调用、索引、Git 都不在这里。"""
    why: str
    files: list[FileIntent] = field(default_factory=list)
    claims: dict[str, tuple[str, ...]] = field(default_factory=dict)  # claim_id → 允许的前态
    derive: Callable[[object, "Section"], None] | None = None  # fn(cx, section)：确定性 claim 派生，不调模型
    durable: bool = True  # 要不要先落持久意图（只读的收尾可以关掉）
    msg: str | None = None  # 版本库提交说明（段外收尾用）
    # 造这一笔时记忆文件的代（admission.token("memory")）。数据操作整份换过这块资源以后，旧代的意图不许落到新数据上。
    epoch: int | None = None


@dataclass
class Section:
    """段内视图：derive 用它读最新内容。只在 commit() 执行期间有效。"""
    app: "App"
    op_id: str
    olds: dict[str, str] = field(default_factory=dict)
    news: dict[str, str | None] = field(default_factory=dict)

    def read(self, rel: str) -> str:
        return self.olds.get(rel, self.app.ws.read(rel))


@dataclass
class Result:
    ok: bool
    outcome: str = "applied"
    applied: int = 0
    op_id: str = ""  # default-ok: 结果里的诊断字段，不参与权限
    files: tuple[str, ...] = ()
    detail: dict = field(default_factory=dict)
    # 这一笔实际落下的后像（rel -> 字节）与整页删掉的路径：段内定下，版本按它记，段外不再读盘。
    # 删除在版本里是「这页不存在」的一个版本点（tree 里没有这一条），不是空内容；回退到前一版就是删除前的原文。
    written: dict[str, bytes] = field(default_factory=dict)
    removed: tuple[str, ...] = ()
    version: Future | None = None  # 段内交出去的这一版（版本线程排队中）；None = 没交出去，由调用方按老路记

    def __bool__(self) -> bool:
        return self.ok


class Batch:
    """一段操作里几次改写凑成的一版（遗忘要删好几处、复盘删行、人物页一批、复盘写完几个文件）：按这一段的字节与删除名单记一版。

    为什么不能收了尾再让版本线程读盘：读发生在排队之后，中间后一笔改写已经落盘，这一版会把后一笔的内容一起记走、
    后一笔成了「没有改动」被丢（b7 的同一个病，只是从单文件挪到了多文件合并提交上）。这里攒的是每次 commit 实际落下的
    后像（Result.written / removed），以及直接 ws.write / unlink 的那几处交给 put / drop 的字节，收尾记版本时不再看盘。"""

    def __init__(self, app: "App") -> None:
        self.app = app
        self.written: dict[str, bytes] = {}
        self.removed: dict[str, None] = {}  # 有序的集合：删掉的路径，同一个路径后写的覆盖前一次

    def take(self, res: "Result") -> "Batch":
        """攒一段提交实际落下的东西（段内就定下了，与盘上后来变成什么样无关）。"""
        for rel, data in res.written.items():
            self.written[rel] = data
            self.removed.pop(rel, None)
        for rel in res.removed:
            self.written.pop(rel, None)
            self.removed[rel] = None
        return self

    def put(self, rel: str, text: str) -> "Batch":
        """这一版要把 rel 写成 text（走 ws.write 不走短提交段的那些属主用）。"""
        return self.put_bytes(rel, (text or "").encode("utf-8"))

    def put_bytes(self, rel: str, data: bytes) -> "Batch":
        self.written[rel] = data
        self.removed.pop(rel, None)
        return self

    def drop(self, rel: str) -> "Batch":
        """这一版把 rel 删掉了（工作区里已经真的 unlink）：版本里这页不存在，回退到前一版才拿得回原文。"""
        self.written.pop(rel, None)
        self.removed[rel] = None
        return self

    def merge(self, other: "Batch") -> "Batch":
        for rel, data in other.written.items():
            self.put_bytes(rel, data)
        for rel in other.removed:
            self.drop(rel)
        return self

    def __bool__(self) -> bool:
        return bool(self.written or self.removed)

    def version(self, msg: str) -> Future | None:
        """把攒下的字节与删除名单交一版出去（段外允许慢：内容已经在这，与盘上此刻是什么无关）。"""
        if not self:
            return None
        return self.app.ws.commit(msg, paths=[*self.written, *self.removed], contents=dict(self.written), removed=list(self.removed))

    def record(self, msg: str) -> str | None:
        """记这一版并等它记完（同 Workspace.commit_wait：在事件循环里不等，别的线程里等到做完）。"""
        fut = self.version(msg)
        return self.app.ws.settle(fut) if fut is not None else None

    async def arecord(self, msg: str) -> str | None:
        """协程里记这一版并等它记完。"""
        fut = self.version(msg)
        return None if fut is None else await asyncio.wrap_future(fut)


_CUR = threading.local()


@contextlib.contextmanager
def batch(app: "App") -> Iterator[Batch]:
    """这一段里的每次 commit 都攒进同一个 Batch：出段前调 ver.record(msg) 记一版（同一次操作只落一版版本点）。
    内层再开一段（比如记忆页删行顺带调遗忘的 cascade）只攒内层的，内层记完外层的版本不重复包含它们。"""
    b = Batch(app)
    stack = getattr(_CUR, "stack", None)
    if stack is None:
        stack = _CUR.stack = []
    stack.append(b)
    try:
        yield b
    finally:
        stack.pop()


def _current() -> Batch | None:
    stack = getattr(_CUR, "stack", None)
    return stack[-1] if stack else None


def capture(rel: str, text: str) -> None:
    """直接 ws.write 的属主用：这一段开着 batch 时，把刚写下去的这份字节也算进那一段的版本（段外读盘会把后一笔一起记走）。
    没有 batch 时什么都不做（这些属主自己的版本仍按老路记）。"""
    b = _current()
    if b is not None:
        b.put(rel, text)


def capture_drop(rel: str) -> None:
    """直接 unlink 的属主用：这一段开着 batch 时，把这个路径记成「这一版里删掉了」（回退到前一版才拿得回原文）。"""
    b = _current()
    if b is not None:
        b.drop(rel)


def text_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def in_section() -> bool:
    """现在是不是正在一段提交里（同线程重入也算）。"""
    return getattr(_DEPTH, "n", 0) > 0


def _ops_thread() -> bool:
    return threading.current_thread().name.startswith("pam-memory")


def _on_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


# ---------- PromptSurface（块 3）：会注入 prompt 的记忆面只有一个写入口 ----------
# 修复前：MEMORY.md / USER.md 还有写入面判定，SOUL.md / IDENTITY.md / ALIGNMENT_SYNTHESIS / dreams/* / portrait.md 都是各自
# ws.write 直接落盘，一道密钥判定都没过（C3-11）：模型把聊天里抄来的 key 写进「相处总结」，就变成每轮都在上下文里、
# 又不是「记忆」所以遗忘也扫不到的东西。现在这些文件集中登记，写入统一从 write_prompt() / commit() 过 guard_prompt()：
# 判定口径还是 memory.secret_hits 那一处（经 memory_guard.new_hits，只认这次新加的行），这里管的是「这些面必须读它」。
PROMPT_SURFACES: dict[str, str] = {  # 文件（或目录）→ mem/memory_guard.py SWEEP_SURFACES 里登记的写入面 id
    "MEMORY.md": "memory.files.put",
    "USER.md": "memory.files.put",
    "SOUL.md": "memory.prompt.soul",
    "IDENTITY.md": "memory.prompt.identity",
    "dreams/alignment/derived/ALIGNMENT_SYNTHESIS.md": "memory.prompt.alignment",
    "memory/portrait.md": "memory.prompt.portrait",
    "dreams/": "memory.prompt.dreams",  # dreams/YYYY-MM-DD.md（目录前缀）
}


def prompt_surface(rel: str) -> str | None:
    """这个文件是不是注入 prompt 的记忆面：是就返回登记的写入面 id，不是返回 None（人物页、日记、索引这些不受这条管）。"""
    rel = (rel or "").replace("\\", "/").lstrip("./")
    if rel.startswith("/"):
        rel = rel[1:]
    for name, surface in PROMPT_SURFACES.items():
        if name.endswith("/") and rel.startswith(name):
            return surface
        if rel == name:
            return surface
    return None


def guard_prompt(rel: str, current: str, after: str) -> None:
    """PromptSurface 的守卫（登记在 memory.prompt.* 的那几格）：只看这次新加的行（文件里原来就有的旧行不挡他保存），
    命中就整份不写（Refused("secret_rejected")），一个字节都不落。判定读的是 memory_guard.new_hits 那一份口径。"""
    from .memory_guard import new_hits

    surface = prompt_surface(rel)
    if surface is None:
        return
    if new_hits(current, after or "", surface=surface):
        raise Refused("secret_rejected", rel)


def write_prompt(app: "App", rel: str, text: str | None, *, why: str, expect_hash: str | None = None,
                 extra: list[FileIntent] | None = None, epoch: int | None = None) -> Result:
    """注入 prompt 的记忆面的唯一写入口（同步）：SOUL.md / IDENTITY.md / ALIGNMENT_SYNTHESIS / memory/portrait.md / dreams/*。
    text=None 表示删掉这个文件。守卫在提交段里对最新内容算（不在锁外拿旧快照判），守卫不过 → secret_rejected，什么都不写。
    extra：同一笔里要一起落的别的文件意图（画像正文 + 引用 sidecar 这类要同生同死的）。"""
    if prompt_surface(rel) is None:
        raise KeyError(f"{rel} 不是登记的 PromptSurface（见 PROMPT_SURFACES）")

    def transform(cur: str) -> str:
        guard_prompt(rel, cur, text or "")
        return text or ""

    intent = FileIntent(rel, remove=True) if text is None else FileIntent(rel, transform=transform, expect_hash=expect_hash)
    return commit(app, Change(why=why, files=[intent, *(extra or [])], msg=f"memory: {why}", epoch=epoch))


async def awrite_prompt(app: "App", rel: str, text: str | None, *, why: str, expect_hash: str | None = None,
                        extra: list[FileIntent] | None = None, epoch: int | None = None) -> Result:
    """协程里写 PromptSurface：交给记忆操作线程（和用户保存同一条队），不在事件循环里等文件与库。"""
    from . import memory_ops

    if _ops_thread() or not _on_loop():
        return write_prompt(app, rel, text, why=why, expect_hash=expect_hash, extra=extra, epoch=epoch)
    return await memory_ops.run(app, functools.partial(write_prompt, why=why, expect_hash=expect_hash, extra=extra, epoch=epoch), app, rel, text)


# ---------- 入口 ----------
def _resources(change: Change) -> tuple[str, ...]:
    """这一笔要用的资源，按名字排好（固定顺序：两个维护方也不会互相咬住）。
    改正文的提交同时要记忆门和工作区门，而且要在**任何副作用之前**一起拿全：修复前只拿记忆门，
    claim 派生已经提交、走到 ws.write 才发现工作区门关着——维护方这时看到库是 after、正文还是 before。"""
    res = {admission.MEMORY}
    if change.files:  # 正文落盘走工作区那道门（Workspace.write 自己也会登记，这里提前占住整次提交）
        res.add(admission.WORKSPACE)
    return tuple(sorted(res))


def commit(app: "App", change: Change) -> Result:
    """同步提交（记忆操作线程、人物页 / 关系整理 / 遗忘清理这些同步属主直接调）。段内不许 await、不许调模型。
    进段前把整次提交要用的资源一起过维护准入（store/admission.py）：任一资源正被数据操作整份替换时这一笔直接拒绝（不排队），
    带的是换之前那一代的意图同样拒绝——两件事都由属主在同一把门的同一个临界区里判。"""
    with _GATE:
        _DEPTH.n = getattr(_DEPTH, "n", 0) + 1
        try:
            try:
                with contextlib.ExitStack() as stack:  # 第二道门拿不到就整体退出，先拿到的那道跟着还回去
                    for resource in _resources(change):
                        stack.enter_context(admission.writer(resource, change.epoch if resource == admission.MEMORY else None))
                    res = _run(app, change)
                    # 这一版在段内就交出去：按这一笔实际落下的字节（含删掉的路径）记，段外不再读盘。
                    # 段外读盘记时，后一个写者可能已经改过同一个文件：前一版把后一版的内容记走（说明和内容对不上），
                    # 后一版成了「没有改动」被丢——顺序和内容就对不上了（b7）。
                    # 这一段（batch）里的话攒进那一段，收尾时凑成一版：同一次操作里的几笔不该各记一版，也不该写完之后读盘。
                    picked = _current()
                    if picked is not None:
                        if res.ok:
                            picked.take(res)
                    elif res.ok and res.outcome == "applied" and change.msg is not None and (res.written or res.removed):
                        try:
                            res.version = app.ws.commit(change.msg, paths=[*res.written, *res.removed], contents=dict(res.written),
                                                        removed=list(res.removed))
                        except RuntimeError as e:  # 版本线程已停（Core 正在关）：正文已经落盘，这一版退回调用方的读盘老路
                            log.warning("记忆这一版没交出去（%s）：%r", change.msg[:60], e)
                    return res
            except admission.MaintenanceBusy as e:
                return Result(False, "replaced", detail={"why": change.why, "resource": e.resource})
            except admission.StaleEpoch as e:
                return Result(False, "replaced", detail={"why": change.why, "stale_epoch": True})
        finally:
            _DEPTH.n -= 1


async def acommit(app: "App", change: Change) -> Result:
    """协程里提交：交给记忆操作线程（和用户保存同一条队），不在事件循环里等文件与库。"""
    from . import memory_ops

    if _ops_thread() or not _on_loop():
        return commit(app, change)
    return await memory_ops.run(app, commit, app, change)


def _run(app: "App", change: Change) -> Result:
    sec = Section(app, new_id("mop"))
    # ① 段内重读最新内容 + 核 base hash；② 在最新内容上算后像。全做完才算「可以写」。
    planned: list[tuple[FileIntent, str, str | None]] = []
    for f in change.files:
        cur = app.ws.read(f.rel)  # 要删的也读一下：删之前同样核 base hash（不能按旧判断删别人刚写的页）
        sec.olds[f.rel] = cur
        if f.expect_hash is not None and text_hash(cur) != f.expect_hash:
            return Result(False, "snapshot_changed", detail={"rel": f.rel, "why": change.why})
        try:
            after = f.target(cur)
            if after is not None:
                guard_prompt(f.rel, cur, after)  # PromptSurface：不论谁拼的这一笔，写之前都过一遍密钥判定
        except Refused as e:
            return Result(False, e.outcome, detail={"rel": f.rel, "why": change.why, "detail": e.detail})
        planned.append((f, cur, after))
    # ③ claim 前态：后台结果依赖的条目必须还是原样（只删 claim、不动文件的情况看的是这里，不是文件 hash）。
    bad = _claims_changed(app, change.claims)
    if bad:
        return Result(False, "claim_changed", detail={"claims": bad, "why": change.why})

    writes = [(f, cur, after) for f, cur, after in planned if after != cur]
    if not writes and change.derive is None:
        return Result(True, "no_change", op_id=sec.op_id, files=tuple(f.rel for f, _, _ in planned))

    # ④ 先落持久意图，再动文件
    if change.durable:
        try:
            _prepare(app, sec, change, planned)
        except Refused as e:
            return Result(False, e.outcome, detail={"why": change.why, "detail": e.detail})
    # ⑤ 先提交派生（一个 DB 事务）+ 提交标记；⑥ 再原子替换文件，最后清标记与意图。
    marker = sec.op_id
    try:
        with app.db.write() as cx:
            if change.derive is not None:
                change.derive(cx, sec)
            app.db.commit_marker_set_tx(cx, marker, str(now()))
    except BaseException:
        _drop_journal(app, sec.op_id)
        raise
    try:
        for f, _cur, after in writes:
            if after is None:
                _unlink(app, f.rel)
            else:
                app.ws.write(f.rel, after)
        app.db.commit_marker_del(marker)
    except BaseException:
        # 文件没写完：标记与意图都留着，下次启动按后像接着滚（不重跑派生）
        raise
    _drop_journal(app, sec.op_id)
    return Result(True, "applied", applied=len(change.files), op_id=sec.op_id, files=tuple(f.rel for f, _, _ in planned),
                  detail={"writes": [f.rel for f, _, _ in writes]},
                  written={f.rel: after.encode("utf-8") for f, _, after in writes if after is not None},
                  removed=tuple(f.rel for f, _, after in writes if after is None))


def _claims_changed(app: "App", want: dict[str, tuple[str, ...]]) -> list[str]:
    if not want:
        return []
    ids = list(want)
    rows = app.db.all(f"SELECT claim_id, status FROM memory_claims WHERE claim_id IN ({','.join('?' * len(ids))})", tuple(ids))
    have = {r["claim_id"]: r["status"] for r in rows}
    return sorted(cid for cid, states in want.items() if have.get(cid) not in states)


def _unlink(app: "App", rel: str) -> None:
    p = app.ws.path(rel)
    if p.exists():
        p.unlink()


def inside(app: "App", path: str | "Path") -> bool:
    """这个路径在不在工作区里（工作区外的文件从来进不了版本库，别拿它算相对路径）。"""
    p = Path(path)
    p = p.resolve() if p.is_absolute() else (app.ws.root / p).resolve()
    root = app.ws.root.resolve()
    return p == root or root in p.parents


def rel_of(app: "App", path: str | "Path") -> str:
    """工作区里的绝对路径 → 提交用的相对路径（人物页 / 圈子页 / 画像这些属主手里多是 Path）。"""
    p = Path(path)
    return p.resolve().relative_to(app.ws.root.resolve()).as_posix() if p.is_absolute() else p.as_posix()


def version(app: "App", res: Result, msg: str) -> Future | None:
    """这一笔的版本（段外收尾用）：段内已经按落下的字节交出去了就用那一版，不再读盘；
    没交出去（这一笔没写文件、版本库还没建好、版本线程已停）按老路读盘记一版。"""
    if not res.ok or res.outcome != "applied":
        return None
    if res.version is not None:
        return res.version
    picked = _current()
    if picked is not None:  # 这一段还在攒（外层开着 batch）：这一笔跟着那一段一起记，别在这儿回头读盘
        picked.take(res)
        return None
    return app.ws.commit(msg, paths=list(res.files)) if res.files else None


def record(app: "App", res: Result, msg: str) -> str | None:
    """记这一笔的版本并等它记完（同 Workspace.commit_wait 的语义：在事件循环里不等，别的线程里等到做完）。"""
    fut = version(app, res, msg)
    return app.ws.settle(fut) if fut is not None else None


async def arecord(app: "App", res: Result, msg: str) -> str | None:
    """协程里记这一笔的版本并等它记完（同 Workspace.acommit）。"""
    fut = version(app, res, msg)
    return None if fut is None else await asyncio.wrap_future(fut)


def save(app: "App", path: str | "Path", text: str, *, why: str, expect_hash: str | None = None) -> Result:
    """单文件后像走短提交段（人物页 / 圈子页 / INDEX / 画像这些同步属主的直写入口）。"""
    return commit(app, Change(why=why, files=[FileIntent(rel_of(app, path), after=text, expect_hash=expect_hash)]))


def remove(app: "App", path: str | "Path", *, why: str, expect_hash: str | None = None) -> Result:
    return commit(app, Change(why=why, files=[FileIntent(rel_of(app, path), remove=True, expect_hash=expect_hash)]))


# ---------- 持久意图 ----------
def _journal_dir(app: "App") -> Path:
    return Path(app.cfg.data_dir) / JOURNAL_DIR


def _prepare(app: "App", sec: Section, change: Change, planned: list[tuple[FileIntent, str, str | None]]) -> None:
    """动文件之前先把意图落盘：改哪些文件、前 / 后 hash、后像。后像存不下就标不可恢复（恢复时如实报，不猜）。"""
    files, recoverable = [], True
    for f, cur, after in planned:
        item = {"rel": f.rel, "before_hash": text_hash(cur), "remove": after is None,
                "after_hash": None if after is None else text_hash(after), "after": None}
        if after is not None:
            if len(after.encode("utf-8")) <= MAX_TEXT:
                item["after"] = after
            else:
                recoverable = False
        files.append(item)
    rec = {"op_id": sec.op_id, "why": change.why, "created_at": now(), "files": files, "recoverable": recoverable}
    d = _journal_dir(app)
    try:
        d.mkdir(parents=True, exist_ok=True)
        tmp = d / f".{sec.op_id}.tmp"
        tmp.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        tmp.replace(d / f"{sec.op_id}.json")
    except OSError as e:  # 留不下意图：宁可这次拒绝，也不留一笔没法恢复的半成品
        log.warning("记忆写回留不下持久意图：%r", e)
        raise Refused("unavailable", "留不下持久意图") from e


def _drop_journal(app: "App", op_id: str) -> None:
    try:
        (_journal_dir(app) / f"{op_id}.json").unlink(missing_ok=True)
    except OSError:
        log.warning("记忆写回意图 %s 删不掉", op_id, exc_info=True)


# ---------- 启动恢复 ----------
def recover(app: "App") -> dict:
    """启动时收拾上一进程留下的半截记忆写回（开放记忆读写入口之前调）。返回 {completed, discarded, unfinished}（形状不变）。
    以前这里对没恢复的那几笔只 log.error：用户看不到自己的记忆有一笔没落全。现在除了日志，还在既有的事件通道上发一条
    用户可见的状态（memory.updated，payload 里带 recovered / unfinished / 每一笔的 op_id、why、原因、文件名；不带正文），
    记忆页收到会重拉；CLI `pam events --follow` 也看得到。没有没恢复的就不发——那条通道只在有事要说时才响。"""
    out = {"completed": 0, "discarded": 0, "unfinished": 0}
    unfinished: list[dict] = []
    d = _journal_dir(app)
    if d.exists():
        for p in sorted(d.glob("*.json")):
            try:
                rec = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                log.warning("记忆写回意图 %s 读不出来：留着，人工看", p.name)
                out["unfinished"] += 1
                unfinished.append({"op_id": p.stem, "why": "unreadable", "reason": "意图文件读不出来", "files": []})
                continue
            with _GATE:
                how, why_not = _recover_one(app, rec)
                if how != "unfinished":  # 只有明确完成（completed）或确认作废（discarded）的才清：其余的清掉等于把恢复材料扔了，下次只能报 0
                    p.unlink(missing_ok=True)
            out[how] = out.get(how, 0) + 1
            if how == "unfinished":
                log.error("记忆写回 %s（%s）没恢复：%s", rec.get("op_id"), rec.get("why"), why_not)
                unfinished.append({"op_id": str(rec.get("op_id") or p.stem), "why": str(rec.get("why") or ""), "reason": why_not,
                                   "files": [str(f.get("rel")) for f in rec.get("files") or []]})
    for key, _ in app.db.commit_markers():  # 没意图文件的标记：文件已写完，只剩清理
        op_id = key.removeprefix(app.db.COMMIT_MARKER)
        if (d / f"{op_id}.json").exists():  # 意图还留着的那一笔：标记同样是恢复材料（它说明派生已提交），跟着意图一起留
            continue
        app.db.commit_marker_del(op_id)
    if unfinished:
        _announce(app, out, unfinished)
    return out


def _announce(app: "App", out: dict, unfinished: list[dict]) -> None:
    """把「有一笔记忆没落全」发到既有的事件通道上（memory.updated）：用户看得见、端上会重拉记忆页，不新造一套状态。
    发不出去只记日志——恢复本身不因为通知失败而失败。"""
    from ..store.events import MEMORY_UPDATED

    try:
        app.bus.emit(MEMORY_UPDATED, {"recovered": {"completed": out["completed"], "discarded": out["discarded"]},
                                      "unfinished": out["unfinished"], "ops": unfinished})
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # best-effort: 通知不是恢复的前提，发不出去只记日志
        log.warning("记忆写回恢复结果没发出去（%d 笔没恢复）", out["unfinished"], exc_info=True)


def _recover_one(app: "App", rec: dict) -> tuple[str, str]:
    """返回 (结果, 没恢复的原因)。结果是 completed / discarded / unfinished；原因只在 unfinished 时有值：
    file_changed（文件既不是前像也不是后像：有人在我之外动过）/ too_big（后像没进意图文件，恢复材料不全）/ no_after（记的前像、却没有后像可滚）。"""
    op_id, files = str(rec.get("op_id") or ""), rec.get("files") or []
    marker = app.db.commit_marker_get(op_id)
    state = []
    for f in files:
        rel = str(f["rel"])
        p = app.ws.path(rel)
        cur = p.read_text(encoding="utf-8") if p.exists() else None
        at_before = (cur is None and f.get("before_hash") == text_hash("")) or (cur is not None and text_hash(cur) == f.get("before_hash"))
        at_after = (cur is None) if f.get("remove") else (cur is not None and text_hash(cur) == (f.get("after_hash") or ""))
        state.append((rel, at_before, at_after))
    if all(a for _, _, a in state):  # 文件都已是后像
        app.db.commit_marker_del(op_id)
        return "completed", ""
    if not rec.get("recoverable"):
        return "unfinished", "too_big"
    if not all(b or a for _, b, a in state):
        return "unfinished", "file_changed"  # 既不是记下的前像也不是后像：有人在我之外动过，不覆盖
    if marker:  # 派生已提交、文件还是前像：按记下的后像往前滚（不重跑模型、不重新推断删除对象）
        for f, (rel, _b, at_after) in zip(files, state):
            if at_after:
                continue
            if f.get("remove"):
                _unlink(app, rel)
            elif f.get("after") is not None:
                app.ws.write(rel, f["after"])
            else:
                return "unfinished", "no_after"
        app.db.commit_marker_del(op_id)
        return "completed", ""
    return "discarded", ""  # 派生没提交、文件还是前像：当这次没发生过
