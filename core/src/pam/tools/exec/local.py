# exec 在工作区本地跑命令：ExecGuard（受保护文件执行前后核对）和本地执行体。（X35 拆分，纯搬家）
from __future__ import annotations

from typing import TYPE_CHECKING

from ...base import design, locale as i18n
from ...base.seeding import SEEDS_MANIFEST as SEEDS, tree_hash
from ...base.tool_api import ToolContext
from ...base.toolresult import normalize, stamp, with_effect
from .._schema import WRITERS

if TYPE_CHECKING:
    from ...app import App


class ExecGuard:
    """exec.run 不经过 _guard_write：会话用 shell 写人物页（R-REL-08）、自带 skill 和种子清单（R-SK-06）时，命令结束后按执行前的快照还原，
    并在结果里说明。Muse 对 exec 写文件有没有限制未取证，这里只守本模块的两处唯一写手约定（自定）。
    人物页在命令执行期间被 relationships 管线写过（writes 计数变了）就不还原人物页，免得盖掉管线的正常更新。"""

    def __init__(self, app: "App", ctx: ToolContext):
        self.app = app
        self.ws = app.ws
        self.on = ctx.audience in WRITERS
        self.dirs = []
        if self.on and not design.policy("relationships").get("pages.chat_write", False):
            self.dirs += ["memory/people", "memory/groups"]
        self.skills = sorted(app.skills.builtin_names()) if self.on else []
        self.learned = app.skills.learned_hashes() if self.on else {}  # T-419：shell 改了学到的 skill 也转成「你的」
        self.rel_writes = getattr(app.relationships, "writes", 0)
        self.snap = self._take() if self.on else {}

    def _files(self) -> list[str]:
        root = self.ws.root
        rels = [f"skills/{SEEDS}"]
        for d in self.dirs + [f"skills/{n}" for n in self.skills]:
            p = root / d
            rels += [f.relative_to(root).as_posix() for f in p.rglob("*") if f.is_file()] if p.exists() else []
        return rels

    def _take(self) -> dict[str, bytes]:
        root = self.ws.root
        return {r: (root / r).read_bytes() for r in self._files() if (root / r).is_file()}

    def restore(self) -> list[str]:
        if not self.on:
            return []
        root = self.ws.root
        people = tuple(d + "/" for d in self.dirs)
        skip_people = getattr(self.app.relationships, "writes", 0) != self.rel_writes
        fixed = []
        for r in sorted(set(self._files()) | set(self.snap)):
            if skip_people and r.startswith(people):
                continue
            p = root / r
            cur = p.read_bytes() if p.is_file() else None
            old = self.snap.get(r)
            if cur == old:
                continue
            if old is None:
                p.unlink(missing_ok=True)
            else:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(old)
            fixed.append(r)
        if fixed:
            self.ws.commit("exec: 还原受保护文件", paths=fixed)
            if any(r.startswith(people) for r in fixed):
                self.app.memory.reindex()
        mine = [n for n, h in self.learned.items() if (self.app.skills.root / n).is_dir()
                and tree_hash(self.app.skills.root / n) != h and self.app.skills.mark_user_edited(n)]
        if mine:
            self.ws.commit(f"exec: {', '.join(mine)} 被改过，转成用户的")
        return fixed

    @staticmethod
    def note(fixed: list[str], lang: str = "zh") -> str:
        if lang == "en":
            return ("The command changed protected files; they were restored: " + ", ".join(fixed[:6]) + (" and more" if len(fixed) > 6 else "") +
                    ". People pages are kept by the background process; use memory.note for what to remember. Built-in skills are read-only; write a separate skill with amends to change how one works.")
        return ("命令改动了受保护的文件，已经还原：" + "、".join(fixed[:6]) + ("等" if len(fixed) > 6 else "") +
                "。人物页由后台整理，要记的事用 memory.note；自带 skill 只读，改做法另写一份 amends。")


async def exec_local(app, ctx, a):
    """只在工作区里执行；HOME 指向工作区；直接执行不审批（照 Muse：exec 不在审批范围内）。
    yield_ms（照 Muse）：前台最多等这么久，没跑完就转后台，结果自动交回（procs.py）；不给就等 exec_timeout_s。
    写到人物页、自带 skill 的改动在命令结束后还原（ExecGuard；转后台的在后台结束时还原）。
    交回前给结果补业务层信封（base/toolresult.normalize）：退出码 0 但正文写着报错的，不是成功；
    被还原的受保护文件从 effect.changed 里扣掉（净改动）。只说有话要说的：成功且干净的结果原样交回。"""
    guard = ExecGuard(app, ctx)
    out = await app.procs.run(ctx.session_id, a["command"], a.get("cwd") or ".", a.get("yield_ms"), guard=guard if guard.on else None,
                              stdin=a.get("stdin"), keep_stdin=bool(a.get("keep_stdin")), ctx=ctx)
    fixed: list[str] = []
    if out.get("status") != "running_in_background":
        fixed = guard.restore()
        if fixed:
            out["protected_restored"] = ExecGuard.note(fixed, i18n.effective(app))
    env = normalize("exec.run", out)
    if fixed and env.effect.get("changed"):  # 改了又被还原的：净改动里没有它们
        env = with_effect(env, changed=[p for p in env.effect["changed"] if p not in fixed])
    # 成功且干净的命令也要带 effect 契约（Evidence v5 的 action/stop 轴要读 executed/steps/changed）：
    # 以前成功时原样交回，证据里 actions 恒空，动作轴把「真跑了」判成没跑。
    return stamp(out, env)
