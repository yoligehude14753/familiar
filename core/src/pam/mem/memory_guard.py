# 记忆的后台写手（整理、复核、画像重写、关系整理）：
# - 一把锁 hold()：整理、复核、画像重写、关系整理（定时的、手动的、CLI 另起进程跑的）同时只跑一个；同一个任务里嵌套（复核里顺手重写画像）不重复拿。
#   进程内 asyncio.Lock，跨进程再加 <data_dir>/memory.lock 上的文件锁（oscompat.lock_nb，Windows 上也生效）。
# - 被忘掉的内容不靠这里挡：不再记的话题作为 {{no_record}} 交给写记忆的步骤自己遵守（mem/forget_block.py）。
# - 这些写手都是闲时的活（没人在等，status/batch-release/SCHED-IDLE.md 第 6 档）：开工前、两步之间问 busy_ahead(app)，有人在等的事就先不做。
# - 密钥兜底（M-08）登记表 SWEEP_SURFACES：每一个「能把内容写进记忆 / 日记」的入口都列在这里，写明它拦在哪一层、还是只报不拦（残余风险）。
#   为什么要有这张表：修复前是一个个写入面自己记得调 looks_secret，新加一个写入面就自动漏（memory.files.put、diary.db、换库恢复都漏过）。
#   现在「要过一遍密钥判定」这件事集中登记，tests/test_memory_secret_surfaces.py 表驱动地枚举全部写入入口，漏登记一个就红。
#   判定口径只有一处（mem/memory.py 的 secret_hits / looks_secret）；这里管的是「哪些面必须读它」。
# 用法：async with app.memory_guard.hold("memory"): …；secret_sweep(text, surface="memory.note") / sweep_workspace(app) / dry_run_report(...)
from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, AsyncIterator

from ..base import oscompat

if TYPE_CHECKING:
    from ..app import App
    from ..store.db import DB

log = logging.getLogger("pam.memory_guard")
POLL_S = 0.5


# ---------- 密钥兜底：写入面登记表（M-08）----------
# guard 的取值说明这条面拦在哪一层：
#   deny     写之前整条拒绝（返回错误 / 不写），内容不会进库、不会进文件
#   drop     写之前把命中的那一条（不是整批）丢掉
#   scrub    写之前把命中的值换成占位（日记正文这类要留话、不能留值的地方）
#   funnel   底层兜底：所有 claim / item 都从这一处落库，前面哪一层漏了，这里还不记
#   report   只列不拦：dry_run 清单 / 日志里报出来，内容照写（写明为什么现在不能拦）
@dataclass(frozen=True)
class SweepSurface:
    id: str       # 入口名（RPC 方法名或内部入口的稳定写法，tests/test_memory_secret_surfaces.py 拿它和真实入口对表）
    where: str    # 代码位置 "模块:函数"（测试会 import 它并核那段源码真的读了判定）
    guard: str    # deny / drop / scrub / funnel / report
    note: str = ""  # 一句话：拦在哪、或者为什么只报不拦


SWEEP_SURFACES: tuple[SweepSurface, ...] = (
    # ---- 记忆正文：拦在写入面 ----
    SweepSurface("memory.note", "pam.mem.memory:Memory.note", "deny", "聊天里记一笔：判定不成立就不记，返回 rejected/secret"),
    SweepSurface("memory.append", "pam.mem.memory:Memory.append", "deny", "CLI 与内部调用走的待整理条目入口（当天日记那行由 append_diary 再过一遍）"),
    SweepSurface("memory.flush", "pam.mem.memory:Memory.safe_diary_lines", "drop", "压缩前把要点追加进当天日记：行先过 safe_diary_lines 同一道"),
    SweepSurface("memory.consolidate.claims", "pam.mem.memory:Memory.drop_secrets", "drop", "整理抽出的条目、judge 改写过的正文、复核结论"),
    SweepSurface("memory.consolidate.diary", "pam.mem.memory:Memory.safe_diary_lines", "drop", "写进 memory/YYYY-MM-DD.md 的日记行（最后一道：命中的整行不写，记一条日志）"),
    # ---- 记忆页（RPC，都是 kind=write 的入口）----
    SweepSurface("memory.files.put", "pam.mem.memory_files:put_guard", "deny", "整份保存 MEMORY.md / USER.md / IDENTITY.md / 人物页：只拦这次新加进来的行，旧行不挡他保存"),
    SweepSurface("memory.claims.update", "pam.mem.memory_files:clean_text", "deny", "记忆页改一条：secret_rejected"),
    SweepSurface("memory.claims.label", "pam.mem.memory_files:label_guard", "deny", "边界短标签：secret_rejected"),
    SweepSurface("memory.claims.mute", "pam.mem.memory_files:mute_guard", "deny", "别再提：写进边界那一行的文字再过一遍（原文来自 claim，进来时已过判定）"),
    SweepSurface("memory.about.set", "pam.mem.memory_files:routes", "report", "只切「关于你」的自动开关，不写正文：文字来自条目库，进来时已过判定"),
    SweepSurface("memory.about.clear", "pam.mem.memory_files:routes", "report", "只清 AI 段，不写新内容"),
    SweepSurface("memory.topics.unblock", "pam.mem.memory_files:routes", "report", "只动遗忘禁用表（说法），不写记忆正文"),
    SweepSurface("memory.topics.undo", "pam.mem.memory_files:routes", "report", "只放回刚解除的那一行禁用说法"),
    SweepSurface("memory.forget", "pam.mem.memory_files:routes", "report", "删行 / 删条目：只减不增；要删的原文进来时已过判定"),
    SweepSurface("memory.retract", "pam.mem.memory_files:routes", "report", "撤回：正文保留、状态变化，不写新内容"),
    SweepSurface("memory.restore", "pam.mem.memory_files:routes", "report", "恢复撤回的条目：正文是原来那份，进来时已过判定"),
    SweepSurface("memory.claims.close", "pam.mem.memory_files:routes", "report", "不用记着了：状态变化，正文保留"),
    SweepSurface("memory.claims.confirm", "pam.mem.memory_files:routes", "report", "确认推断：原文不变，只改 kind / 置信度"),
    SweepSurface("forget.card.decide", "pam.mem.memory_files:routes", "report", "遗忘预览卡上的按钮：转给遗忘执行器（只删不写）"),
    # ---- 注入 prompt 的记忆面（块 3）：统一经 memory_commit 的 PromptSurface 通道 ----
    # 这几格修复前是各自 ws.write 直接落盘、一道判定都没过（C3-11）：alignment 写的「相处总结」每轮都进主聊天上下文，
    # 却既不是 claim 也不是 MEMORY.md，遗忘扫不到、dry_run 清单也列不出来。现在集中登记，写入口只有
    # memory_commit.write_prompt() / acommit()，段内对最新内容核一次 new_hits（只认这次新加的行）。
    SweepSurface("memory.prompt.soul", "pam.mem.memory_commit:guard_prompt", "deny", "SOUL.md（夜间成长增补的性格两节）：新加的行命中就不写"),
    SweepSurface("memory.prompt.identity", "pam.mem.memory_commit:guard_prompt", "deny", "IDENTITY.md（frontmatter 旋钮、预设）：整份后像过一遍新加的行"),
    SweepSurface("memory.prompt.alignment", "pam.mem.memory_commit:guard_prompt", "deny", "dreams/alignment/derived/ALIGNMENT_SYNTHESIS.md：每轮注入主聊天的相处总结，整份后像过一遍"),
    SweepSurface("memory.prompt.portrait", "pam.mem.memory_commit:guard_prompt", "deny", "memory/portrait.md（记忆页顶部画像，每轮注入）：整份后像过一遍"),
    SweepSurface("memory.prompt.dreams", "pam.mem.memory_commit:guard_prompt", "deny", "dreams/YYYY-MM-DD.md（夜间梦与复盘）：整份后像过一遍"),
    # ---- 底层兜底 ----
    SweepSurface("memory_source.insert", "pam.mem.memory_source:_insert", "funnel", "claim / item 落库的唯一一处：前面哪一层漏了，这里还不写（记一条日志）"),
    # ---- 记忆之外的落盘面 ----
    SweepSurface("diary.db", "pam.mem.diary:PamDiaryGenerator.settle", "scrub", "每晚那篇日记（agent_diary 的 diary.db）：标题和正文里的值换成占位"),
    SweepSurface("data.restore", "pam.mem.forget_block:reapply", "scrub", "换库 / 恢复备份包之后：包里的 MEMORY.md / USER.md 再扫一遍，值换成占位"),
    SweepSurface("ingest.observation", "pam.ingest:Ingest._write_items", "drop", "摄取链路写 memory_items 的观察摘要（调 looks_secret；正则升级跟着生效）"),
    SweepSurface("agent_ingest.transcript", "pam.agent_ingest.obs:redact", "scrub", "其他 AI 的会话段：先用 credentials.redact_secrets 抹一遍再进 observation"),
    SweepSurface("chat.intro.picks", "pam.chat.intro:remember_picks", "drop", "进门一屏勾选记下的那几条（调 looks_secret）"),
)

SURFACES_BY_ID = {s.id: s for s in SWEEP_SURFACES}
MASK = "***"
MEMORY_FILES = ("MEMORY.md", "USER.md")


def _hits(text: str) -> list[dict]:
    from .memory import secret_hits

    return secret_hits(text or "")


def _label(kind: str) -> str:
    from .memory import SECRET_KINDS

    return SECRET_KINDS.get(kind, kind)


def mask_value(text: str, hit: dict) -> str:
    """命中处的脱敏样例：只留前 3 个字符和长度，值本身不出现（“sk_l***（22 位）”）。
    没有位点的那种（“密码是 482913”由 credentials 内部判）只给种类。"""
    a, b = hit.get("start"), hit.get("end")
    if a is None or b is None or b <= a:
        return f"{hit['kind']}:{MASK}"
    v = text[a:b]
    return f"{(v[:3] if len(v) > 6 else '')}{MASK}（{len(v)} 位）"


def secret_sweep(texts, *, surface: str, dry_run: bool = True) -> dict:
    """一个写入面上过一遍密钥判定。返回 {surface, guard, dry_run, hit, hits:[{kind, label, sample}], texts}：
    hit=True 表示有命中；sample 是脱敏样例（值本身不进返回值、不进日志、不落盘）；texts 是查了几段。
    dry_run=True 只列不写；dry_run=False 也是纯查询——真正的拦截由写入面按返回值自己做，
    这样「列清单」和「拦」读的是同一份判定，不会两处口径不一致。"""
    items = [texts] if isinstance(texts, str) else list(texts or [])
    rows, seen = [], set()
    for text in items:
        for h in _hits(text):
            key = (h["kind"], h["start"], h["end"])
            if key in seen:
                continue
            seen.add(key)
            rows.append({"kind": h["kind"], "label": _label(h["kind"]), "sample": mask_value(text or "", h)})
    if surface not in SURFACES_BY_ID:  # 写错了名字就当没拦：宁可在这里炸（测试必跑到），也不让一条写入面悄悄裸奔
        raise KeyError(f"写入面 {surface!r} 没登记进 SWEEP_SURFACES（mem/memory_guard.py）")
    return {"surface": surface, "guard": SURFACES_BY_ID[surface].guard,
            "dry_run": bool(dry_run), "hit": bool(rows), "hits": rows, "texts": len(items)}


def dry_run_report(samples, *, surface: str) -> dict:
    """dry_run 清单：samples = [{"name": 名字, "text": 构造样本}]，逐条给出命中的种类与脱敏样例，不落原文、不写任何地方。
    验收用（tests/test_memory_secret_surfaces.py）：一条含 sk_live_ 与 JWT 的构造样本在 dry_run 下必须被列出来。"""
    items, hit = [], 0
    for s in samples or []:
        r = secret_sweep([s.get("text") or ""], surface=surface, dry_run=True)
        hit += r["hit"]
        items.append({"name": str(s.get("name") or ""), **r})
    return {"surface": surface, "dry_run": True, "samples": len(items), "hit_samples": hit, "items": items}


def _line_at(text: str, pos: int | None) -> str:
    if pos is None:
        return ""
    start = text.rfind("\n", 0, pos) + 1
    end = text.find("\n", pos)
    return text[start:end if end >= 0 else len(text)].strip()


def new_hits(current: str, incoming: str, *, surface: str = "memory.files.put") -> list[dict]:
    """整份保存时只认「这次新加进来的行」：原来就有的行不算他的新错（否则文件里留着一行旧密钥，以后每次保存都被挡）。
    返回命中 + 它所在的那一行（行本身不写日志、不进返回值，只给保存方做提示用）；空列表 = 可以保存。"""
    if not secret_sweep((incoming or "",), surface=surface, dry_run=False)["hit"]:
        return []
    old = {ln.strip() for ln in (current or "").splitlines() if ln.strip()}
    out = []
    for h in _hits(incoming):
        line = _line_at(incoming or "", h.get("start"))
        if line and line in old:
            continue
        out.append({**h, "line": line})
    return out


def scrub_text(text: str, mask: str = MASK) -> tuple[str, int]:
    """把命中的值换成占位（日记 / 恢复后的文件用）：说话的那部分留着，值不留。返回 (新文本, 换了几处)。"""
    t = text or ""
    spans: list[tuple[int, int]] = []
    for h in _hits(t):
        a, b = h.get("start"), h.get("end")
        if a is not None and b is not None and b > a:
            spans.append((a, b))
    merged: list[tuple[int, int]] = []
    for a, b in sorted(spans):
        if merged and a < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else:
            merged.append((a, b))
    if not merged:
        return t, 0
    parts, pos = [], 0
    for a, b in merged:
        parts += [t[pos:a], mask]
        pos = b
    parts.append(t[pos:])
    return "".join(parts), len(merged)


def sweep_workspace(app: "App", surface: str = "data.restore") -> dict:
    """换库 / 恢复备份包之后扫一遍工作区里用户看得见的记忆文件（M-08 登记表里的 data.restore）：包是从别处来的，写入面一道都没过。
    命中的值换成占位（说话的部分留着），走短提交段落盘（CAS：他这中间存过就整份不动）。返回 {files, scrubbed}。"""
    from . import memory_commit as mc

    out = {"files": 0, "scrubbed": 0}
    for rel in MEMORY_FILES:
        cur = app.ws.read(rel)
        new, n = scrub_text(cur or "")
        if not n:
            continue
        res = mc.commit(app, mc.Change(why=f"{surface} {rel}", files=[mc.FileIntent(rel, after=new, expect_hash=mc.text_hash(cur or ""))],
                                       msg=f"memory: {surface} {rel}"))
        if res.ok and res.outcome == "applied":
            out["files"] += 1
            out["scrubbed"] += n
            app.ws.commit_wait(f"memory: {surface} {rel}", paths=[rel])
    return out


def busy_ahead(app: "App") -> str | None:
    """记忆整理、来源摘要开工前和两步之间问：现在有没有人在等的事。None = 闲着，可以做；否则是原因，这次先不做、留到下次。
    「闲」不另判一套，用后台闸那一个（pam.background.busy_ahead：他在用或刚说过话、有人等的活占着后台位子、交办 / 定时 / 目标的回合没跑完、
    模型门里有更靠前的请求在途或排队）。排着还没开工的主动工单也算有人在等。安静时段不算忙：那是最闲的时候。"""
    gate = app.background
    mine = (gate.owner() or "").partition(":")[2] or None  # 自己占着的后台位子不算别人的活（画像目标的一圈里读图：loop:<目标>）
    if why := gate.busy_ahead(skip=mine):
        return why
    pw = getattr(app, "proactive_work", None)
    return "work_waiting" if pw is not None and pw.waiting() else None


class MemoryGuard:
    def __init__(self, db: "DB", data_dir: Path):
        self.db = db
        self.path = Path(data_dir) / "memory.lock"
        self._lock = asyncio.Lock()
        self._owner: asyncio.Task | None = None
        self.holder = ""

    @contextlib.asynccontextmanager
    async def hold(self, who: str) -> AsyncIterator[None]:
        task = asyncio.current_task()
        if task is not None and task is self._owner:  # 同一个任务里嵌套
            yield
            return
        async with self._lock:
            fh = await self._flock()
            self._owner, self.holder = task, who
            try:
                yield
            finally:
                self._owner, self.holder = None, ""
                if fh is not None:
                    _unlock(fh)

    async def _flock(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fh = open(self.path, "ab")
        except OSError as e:
            log.warning("memory.lock 打不开，只用进程内的锁：%r", e)
            return None
        while True:
            try:
                if oscompat.lock_nb(fh.fileno()):
                    return fh
            except OSError as e:
                log.warning("memory.lock 锁不上，只用进程内的锁：%r", e)
                fh.close()
                return None
            await asyncio.sleep(POLL_S)


def _unlock(fh) -> None:
    try:
        oscompat.unlock(fh.fileno())
    finally:
        fh.close()
