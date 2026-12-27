# 工作流模块 workflows（docs/design/collab.md §4，照 Claude Code 的 Workflow 脚本编排）：模型写一段 Python 编排脚本，
# 脚本在子进程里跑（child.py，python -I，工作目录是工作区），agent() 在 Core 侧落成 subagents.run_step（会话 kind=workflow，不能再派子 agent）；
# 跑前出审批卡（payload kind=workflow）；规模、超时读 policies/workflows.toml；同 cache_key 且上次 succeeded 的步骤续跑时直接用缓存；跑完给发起会话投完成通知。
# 开关：app.modules.enabled("workflows")；RPC / 工具 / 提示块写在 modules/REGISTRY.toml owns 里由框架拿掉；workflows.updated、job.progress、运行卡 state 在 _changed 里按开关不发；关掉后正在跑的运行停下（数据保留）。
# 用法：await app.workflows.start(session_id, script=... | name=..., args={}, resume_from=None, turn=ctx) -> {run_id, status}；stop(run_id)；pause / unpause(run_id)；view(run_id)
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..base import respath, design, locale as i18n
from ..store import ledger
from ..guard import subproc
from ..model import model_gate
from ..jobs import run_center, bg
from ..store.db import dumps, new_id, now
from ..store.events import JOB_PROGRESS
from ..modules.halt import REASON as HALT_REASON
from ..jobs.run_clock import CLOCK, WAITING_CHILD, WAITING_RESOURCE, RunClock
from ..base.timeconv import ms
from .script import ScriptError, analyze, sha, valid_name

if TYPE_CHECKING:
    from ..app import App
    from ..store.events import EventBus
    from ..store.workspace import Workspace
    from ..conf.config import Config
    from ..store.db import DB
    from ..base.tool_api import ToolContext

log = logging.getLogger("pam.workflows")
MODULE_ID = "workflows"
UPDATED = "workflows.updated"  # {run_id, change: step|status}
DIR = "workflows"  # 工作区里已存工作流的目录
SCRIPT_PREVIEW_CHARS = 6000  # 审批卡带出的脚本原文上限（C07-03）
CHILD = respath.pkg_file("workflows", "child.py")
ACTIVE = ("queued", "running", "paused")  # paused：暂停中（已派出的步骤跑完，后面的 agent() 等 unpause）
TIMED_OUT = "审批超时"
MODULE_OFF = "工作流模块已关闭"
# 停止原因的稳定码（view().stop_reason，端上只按码取文案，不再读 error 里的中文）；error 原文留着只作详情 / 旧版兼容
STOP_USER, STOP_CANCEL, STOP_APPROVAL_TIMEOUT, STOP_MODULE_OFF, STOP_CORE_RESTART, STOP_OTHER = (
    "user_stop", "user_cancel", "approval_timeout", "module_off", "core_restart", "other")
STOP_REASONS = (STOP_USER, STOP_CANCEL, STOP_APPROVAL_TIMEOUT, STOP_MODULE_OFF, STOP_CORE_RESTART, STOP_OTHER)
RESTART_ERROR = "Familiar 重启，运行中断"
CANCEL_ERROR = "用户取消了这次运行"
_LEGACY_STOP = {"用户停止": STOP_USER, CANCEL_ERROR: STOP_CANCEL, TIMED_OUT: STOP_APPROVAL_TIMEOUT, MODULE_OFF: STOP_MODULE_OFF,
                RESTART_ERROR: STOP_CORE_RESTART, **{v: STOP_MODULE_OFF for v in HALT_REASON.values()}}


def stop_code(error: str | None) -> str:
    """没存码的老记录 / 只给了原因文字的 stop()：按 Core 自己写下的整句原因（等号，不是 contains）归到码；认不出的 = other。"""
    return _LEGACY_STOP.get(error or "", STOP_OTHER)


def policy() -> dict:
    return design.policy("workflows")


class Conflict(Exception):
    """续跑时旧运行还在跑（先停掉）等：rpc 映射为 conflict。"""


class StepFailed(Exception):
    pass


def _loads(v: Any, default: Any = None) -> Any:
    if v in (None, ""):
        return default
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return default


class _WorkflowAgents:
    """工作流同时步骤名额：每次 acquire 现读 run_center.limit("runs.workflow_agents", None)，
    不再把固定 4 当第二份物理容量；None / <=0 视为不设上限。"""

    def __init__(self) -> None:
        self._active = 0
        self._waiting = 0
        self._gate = asyncio.Semaphore(0)

    @staticmethod
    def limit() -> int | None:
        raw = run_center.limit("runs.workflow_agents", None)
        if raw is None:
            return None
        try:
            n = int(raw)
        except (TypeError, ValueError):
            return None
        return n if n > 0 else None

    async def acquire(self) -> None:
        while True:
            cap = self.limit()
            if cap is None or self._active < cap:
                self._active += 1
                return
            self._waiting += 1
            try:
                try:
                    await asyncio.wait_for(self._gate.acquire(), timeout=0.05)
                except asyncio.TimeoutError:
                    pass
            finally:
                self._waiting -= 1

    def release(self) -> None:
        self._active = max(0, self._active - 1)
        if self._waiting:
            self._gate.release()


@contextlib.asynccontextmanager
async def _queued(sem: _WorkflowAgents, clock: RunClock):
    """等同时步骤的名额（runs.toml workflow_agents）：资源入口，等的这段这一步报等资源。"""
    with clock.waiting(WAITING_RESOURCE):
        await sem.acquire()
    try:
        yield
    finally:
        sem.release()


def _summary(result: Any, n: int = 200) -> str:
    if result is None:
        return ""
    s = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
    return s if len(s) <= n else s[:n] + "…"


class Workflows:
    def __init__(self, app: "App", db: "DB", cfg: "Config", ws: "Workspace", bus: "EventBus"):
        self.app = app
        self.db = db
        self.cfg = cfg
        self.ws = ws
        self.bus = bus
        self.drivers: dict[str, asyncio.Task] = {}
        self.procs: dict[str, asyncio.subprocess.Process] = {}
        self.steps: dict[str, set[asyncio.Task]] = {}
        self.gates: dict[str, asyncio.Event] = {}  # 运行中的闸：set = 放行，clear = 暂停（agent() 开始前等它）
        self._restarted: dict[str, str] = {}  # recover 看到的被重启打断的运行 → auto（自动续跑）/ 原来的状态（告诉发起的对话）

    # ---------- 开关与恢复 ----------
    def enabled(self) -> bool:
        """只给 owns 管不到的地方用（共享的 job.progress、运行卡 state、关掉后停下正在跑的运行）；其余由框架按 owns 处理。"""
        return self.app.modules.enabled(MODULE_ID)

    def recover(self) -> int:
        """Core 启动：上次进程留下的 queued / running 运行没有执行者了，记 cancelled（reason_code=stopped，数据保留，可续跑）。
        原执行身份已结束，通知用户停在哪；新运行需要自己的请求许可。"""
        rows = self.db.all("SELECT run_id, status, started_at, created_at FROM wf_runs WHERE status IN ('queued','running','paused')")
        if rows:
            for r in rows:
                self._restarted[r["run_id"]] = r["status"]
            with self.db.write() as c:
                c.executemany("UPDATE wf_runs SET status='cancelled', reason_code='stopped', error=?, ended_at=? WHERE run_id=?",
                              [(RESTART_ERROR, now(), r["run_id"]) for r in rows])
                c.executemany("UPDATE wf_runs SET meta=json_set(meta,'$.stop_reason',?) WHERE run_id=?", [(STOP_CORE_RESTART, r["run_id"]) for r in rows])
                c.executemany("UPDATE wf_steps SET status='cancelled', reason_code='stopped', ended_at=? WHERE run_id=? AND status IN ('queued','running')",
                              [(now(), r["run_id"]) for r in rows])
            for r in rows:
                self._book(r["run_id"])
        return len(rows)

    def after_restart(self) -> dict:
        """pam serve 起来后调一次（要在事件循环里）：recover 记下的中断运行告诉发起的对话；不隐式批准新的运行。返回 {resumed: [新 run_id], told: [旧 run_id]}。"""
        out: dict = {"resumed": [], "told": []}
        for rid, plan in list(self._restarted.items()):
            row = self.db.one("SELECT session_id FROM wf_runs WHERE run_id=?", (rid,))
            if not row:
                continue
            bg.spawn(self.notify(rid), name="workflows.notify")
            out["told"].append(rid)
        self._restarted.clear()
        return out

    # ---------- 已存工作流 ----------
    def _saved_path(self, name: str) -> Path:
        if not valid_name(name):
            raise ValueError("工作流名字只能用字母、数字、汉字、- 和 _（最长 64）")
        return self.ws.path(f"{DIR}/{name}.py")

    def read_saved(self, name: str) -> str:
        p = self._saved_path(name)
        if not p.exists():
            raise KeyError(f"没有名为 {name} 的已存工作流")
        return p.read_text(encoding="utf-8")

    def list_saved(self) -> list[dict]:
        d = self.ws.path(DIR)
        out = []
        for p in sorted(d.glob("*.py")) if d.exists() else []:
            name = p.stem
            try:  # 工作区里这个目录谁都能放文件（Bash / 编辑器）：一个读不出来的（不是 UTF-8、被占用）不能让整份列表和 workflow.list / view 一起抛错
                src = p.read_text(encoding="utf-8")
                info = analyze(src)
                meta, err = info["meta"], None
            except (ScriptError, UnicodeDecodeError, OSError) as e:
                src = src if isinstance(e, ScriptError) else ""
                err = str(e) if isinstance(e, ScriptError) else f"读不了这个文件：{type(e).__name__}"
                info, meta = {"agents_estimate": None, "args": [], "sha": sha(src)}, {"name": name, "description": "", "phases": []}
            last = self.db.one("SELECT run_id, status, created_at FROM wf_runs WHERE saved=1 AND name=? ORDER BY created_at DESC LIMIT 1", (name,))
            out.append({"name": name, "title": meta["name"], "description": meta["description"], "phases": meta["phases"],
                        "args": info["args"], "agents_estimate": info["agents_estimate"], "sha": info["sha"], "path": f"{DIR}/{name}.py",
                        "error": err, "last_run": {"run_id": last["run_id"], "status": last["status"], "at": ms(last["created_at"])} if last else None})
        return out

    def save(self, name: str, script: str) -> dict:
        info = analyze(script, max_chars=int(policy().get("max_script_chars", 20000)))
        self._saved_path(name)
        rel = f"{DIR}/{name}.py"
        self.ws.write(rel, script, commit_msg=f"workflow: save {name}")
        return {"name": name, "path": rel, "sha": info["sha"], "meta": info["meta"], "agents_estimate": info["agents_estimate"], "args": info["args"]}

    def delete_saved(self, name: str) -> dict:
        p = self._saved_path(name)
        if not p.exists():
            raise KeyError(f"没有名为 {name} 的已存工作流")
        p.unlink()
        self.ws.commit(f"workflow: delete {name}").result()
        return {"name": name, "deleted": True}

    # ---------- 发起与审批 ----------
    def _snap(self, run_id: str) -> Path:
        d = self.cfg.data_dir / "wf_runs"
        d.mkdir(parents=True, exist_ok=True)
        return d / f"{run_id}.py"

    def _gate_tool(self):
        from ..base.tool_api import Action, action_tool, bind

        async def _noop(app, ctx, a):  # 只用来过 sentinel：审批类型 ask、作用域字段 workflow（= 名字@脚本 sha）
            return None

        # 绑定到动作：name = 显示名 workflow.run（审批卡、grant 都按它），base = workflow、action = run
        return bind(action_tool("workflow", "", {"run": Action(_noop, approval="ask", scope_fields=("workflow",))}, approval="never"), "run")

    async def start(self, session_id: str, *, script: str | None = None, name: str | None = None, args: dict | None = None,
                    resume_from: str | None = None, ctx: "ToolContext | None" = None) -> dict:
        """建一条运行并出审批卡（或命中「始终允许这个工作流」直接跑）。返回 {run_id, status: queued（等确认，带 approval_id）|running|cancelled, approval_id?}。
        出卡前先取选项文字（和别的审批卡同一个出选项入口，sentinel.labels_for_card），所以是异步的。"""
        plan = self._plan(session_id, script=script, name=name, args=args, resume_from=resume_from, ctx=ctx)
        labels = await self.app.sentinel.labels_for_card(plan["tool"], plan["gate_args"], plan["scope"], plan["gctx"], plan["card"]) if plan["card"] else {}
        approval_id, status = self._commit(plan, labels)
        return {"run_id": plan["rid"], "status": status, **({"approval_id": approval_id} if approval_id else {})}

    def _plan(self, session_id: str, *, script: str | None, name: str | None, args: dict | None, resume_from: str | None,
              ctx: "ToolContext | None") -> dict:
        """校验、分析脚本、定下审批方式和卡的内容；不写库（只落一份脚本快照）。"""
        if not self.enabled():
            raise PermissionError("module_disabled")
        if args is not None and not isinstance(args, dict):
            raise ValueError("args 必须是对象")
        prev = None
        if resume_from:
            prev = self.db.one("SELECT * FROM wf_runs WHERE run_id=?", (resume_from,))
            if not prev:
                raise KeyError(f"没有这次运行：{resume_from}")
            if prev["status"] in ACTIVE:
                raise Conflict("这次运行还没结束：先 workflow.stop 停掉再续跑")
            if not script and not name:
                if prev["saved"] and self._saved_path(prev["name"]).exists():
                    name = prev["name"]
                else:
                    script = Path(prev["script_path"]).read_text(encoding="utf-8") if Path(prev["script_path"]).exists() else None
                    if script is None:
                        raise KeyError("上次运行的脚本已经不在了：带上 script 重跑")
            if args is None:
                args = _loads(prev["args"], {})
        saved = bool(name) and not script
        if saved:
            script = self.read_saved(name)
        if not script:
            raise ValueError("要给 script（脚本全文）或 name（已存工作流的名字）")
        args = args or {}
        info = analyze(script, args, max_chars=int(policy().get("max_script_chars", 20000)))
        missing = [a["name"] for a in info["args"] if a["required"] and a["name"] not in args]
        if missing:
            raise ValueError(f"缺少参数：{', '.join(missing)}")
        meta, ssha = info["meta"], info["sha"]
        run_name = name if saved else meta["name"]
        rid = new_id("wfr")
        snap = self._snap(rid)
        snap.write_text(script, encoding="utf-8")
        path = f"{DIR}/{name}.py" if saved else str(snap)
        # 已存工作流第二次起才能「始终允许这个工作流」（作用域 = 名字 + 脚本 sha）：同名同 sha 以前真跑起来过
        can_always = saved and bool(self.db.one("SELECT 1 AS x FROM wf_runs WHERE saved=1 AND name=? AND script_sha=? AND started_at IS NOT NULL LIMIT 1",
                                                (name, ssha)))
        from ..base.tool_api import ToolContext as TC, ALLOW_ALL

        gctx = ctx or TC(session_id=session_id, origin="chat", turn_id=new_id("turn"), allow=ALLOW_ALL)
        gate_args = {"run": rid, "script_sha": ssha, "args": args, **({"workflow": f"{run_name}@{ssha}".lower()} if can_always else {})}
        from dataclasses import replace
        gctx = replace(gctx, turn_id=rid, turn={**gctx.turn, "approval_invocation_id": rid,
                                             "approval_execution": {"tool": "workflow.run", "args": gate_args}})
        tool = self._gate_tool()
        from ..tasking.sentinel import scope_of

        scope = scope_of(tool, gate_args)
        grant = self.app.sentinel.match_grant(tool, scope, session_id, gctx) if can_always else None
        card = None
        if grant is None:
            card = {"kind": "workflow", "run_id": rid, "name": run_name, "title": meta["name"], "description": meta["description"],
                    "phases": meta["phases"], "agents_estimate": info["agents_estimate"], "max_agents": int(policy().get("max_agents", 10)),
                    "args": args, "saved": saved, "can_always": can_always, "resumed_from": resume_from, "editable": False,
                    "channel": "", "recipient": "", "recipient_display": "", "body": "",
                    # 审批卡带上脚本本身（C07-03）：用户批的是代码，不是模型写的描述。新增字段，老客户端忽略
                    "script_sha": ssha, "script_preview": script[:SCRIPT_PREVIEW_CHARS], "script_truncated": len(script) > SCRIPT_PREVIEW_CHARS}
        return {"session_id": session_id, "rid": rid, "run_name": run_name, "ssha": ssha, "path": path, "args": args, "saved": saved,
                "resume_from": resume_from, "meta": meta, "info": info, "ctx": ctx, "gctx": gctx,
                "gate_args": gate_args, "tool": tool, "scope": scope, "grant": grant, "card": card}

    def _commit(self, plan: dict, labels: dict) -> tuple[str | None, str]:
        """写运行行、出审批卡（带上选项文字）、起驱动协程。返回 (approval_id, status)。"""
        session_id, rid, run_name, ssha, path = plan["session_id"], plan["rid"], plan["run_name"], plan["ssha"], plan["path"]
        args, saved, resume_from, meta, info, ctx = plan["args"], plan["saved"], plan["resume_from"], plan["meta"], plan["info"], plan["ctx"]
        gctx, gate_args, tool, scope, grant = plan["gctx"], plan["gate_args"], plan["tool"], plan["scope"], plan["grant"]
        with self.db.write() as c:
            c.execute("INSERT INTO wf_runs(run_id,session_id,name,script_sha,script_path,args,status,resumed_from,created_at,saved,meta,agents_estimate)"
                      " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                      (rid, session_id, run_name, ssha, path, dumps(args), "queued", resume_from, now(), 1 if saved else 0,
                       dumps({**meta, "dispatch_tier": model_gate.priority()}),  # 派它那一轮的档：做完交回时谁派的跟谁（dispatch_tier）
                       info["agents_estimate"]))
        try:  # 行已经写了、驱动还没起：这里任何一步抛错（出卡、建运行卡）都会留下一条永远 queued 又没人管的运行，所以先收成失败再抛
            if ctx is not None and ctx.turn_id:  # 聊天里发起：运行卡挂在发起这次调用的回复上（presentations.TURN_BIND）
                p = self.app.presentations.create("workflow_run", {"run_id": rid, "name": run_name, "title": meta["name"],
                                                                   "phases": [x["title"] for x in meta["phases"]]}, session_id)
                with self.db.write() as c:
                    c.execute("UPDATE wf_runs SET presentation_id=? WHERE run_id=?", (p["presentation_id"], rid))
                self.app.presentations._update_state(self.app.presentations.get(p["presentation_id"]), self._card_state(rid))
            approval_id = None
            if grant is None:
                approval_id = self.app.sentinel.prepare_request(tool, gate_args, scope, gctx, "运行工作流前确认", message_id=(ctx.turn.get("message_id") if ctx else None),
                                                        card_extra={**plan["card"], **labels})
                with self.db.write() as c:
                    c.execute("UPDATE wf_runs SET approval_id=? WHERE run_id=?", (approval_id, rid))
        except Exception as e:
            with self.db.write() as c:
                c.execute("UPDATE wf_runs SET status='failed', reason_code='error', error=?, ended_at=? WHERE run_id=? AND status='queued'",
                          (f"{type(e).__name__}: {e}"[:2000], now(), rid))
            self._book(rid)
            raise
        status = "queued" if grant is None else ("running" if grant["effect"] == "allow" else "cancelled")  # queued + approval_id = 等确认
        t = asyncio.ensure_future(self._drive(rid, approval_id, tool, gate_args, gctx))
        self.drivers[rid] = t
        self._changed(rid, "status")
        return approval_id, status

    async def _drive(self, rid: str, approval_id: str | None, tool, gate_args: dict, gctx) -> None:
        """等审批 → 跑脚本（max_runtime_s 总时限）→ 收尾、发完成通知。"""
        try:
            if approval_id:
                row = await self.app.sentinel.wait(approval_id, self.app.sentinel.timeout_s)
                g = self.app.sentinel.execute_request(approval_id, gctx, tool.name, gate_args)
                ok, decision = g.allowed, g.decision
            else:
                g = await self.app.sentinel.gate_for_task(tool, gate_args, gctx)  # 命中授权：记一条审计
                ok, decision = g.allowed, g.decision
            cur = self.db.one("SELECT status FROM wf_runs WHERE run_id=?", (rid,))
            if not cur or cur["status"] != "queued":
                return  # 等审批时被停掉了
            if not ok:
                timed = decision == "timed_out"
                self._finish(rid, "cancelled", None, TIMED_OUT if timed else CANCEL_ERROR, STOP_APPROVAL_TIMEOUT if timed else STOP_CANCEL)
                return
            await self._execute(rid)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            log.exception("workflow %s", rid)
            cur = self.db.one("SELECT status FROM wf_runs WHERE run_id=?", (rid,))
            if cur and cur["status"] in ACTIVE:
                self._finish(rid, "failed", None, f"{type(e).__name__}: {e}")
        finally:
            self.drivers.pop(rid, None)

    # ---------- 执行 ----------
    def _child_argv(self) -> list[str]:
        """工作流脚本子进程的命令行。runtime.toml workflow.sandbox 关着（默认）= 直接起；开着 = 并进命令沙箱（§13 拍板：脚本子进程进命令沙箱，
        S8 / S1 同一个标准）：用 procs.sandbox_argv 包一层，工作区之外只读、凭证路径拒。stdin / stdout 管道照常穿过沙箱。"""
        argv = [sys.executable, "-X", "utf8", "-I", str(CHILD)]  # -I 会忽略 PYTHONUTF8；-X utf8 让子进程的 stdin / open() 默认都是 UTF-8（Windows 默认 GBK）
        from ..runtime import conf

        if conf.value("workflow.sandbox", False):
            import shlex

            return self.app.procs.sandbox_argv(shlex.join(argv), self.ws.root)
        return argv

    async def _execute(self, rid: str) -> None:
        app = self.app
        pol = policy()
        with self.db.write() as c:
            c.execute("UPDATE wf_runs SET status='running', started_at=? WHERE run_id=?", (now(), rid))
        self._changed(rid, "status")
        run = self.db.one("SELECT * FROM wf_runs WHERE run_id=?", (rid,))
        script = self._snap(rid).read_text(encoding="utf-8")
        # 续跑：上一次运行里 status=succeeded 的步骤按 cache_key 复用（同 key 出现几次就按顺序各用一次）
        st = {"rid": rid, "session_id": run["session_id"], "count": 0, "seq": 0, "used": set(),
              "sem": _WorkflowAgents(),
              "cache": self.db.all("SELECT * FROM wf_steps WHERE run_id=? AND status='succeeded' ORDER BY seq", (run["resumed_from"],)) if run["resumed_from"] else []}
        proc = (await subproc.start(self._child_argv(), cwd=app.ws.root, env=app.procs.env(), stdin=subproc.PIPE, stdout=subproc.PIPE, stderr=subproc.PIPE,
                                    limit=16 * 1024 * 1024)).proc
        self.procs[rid] = proc
        rt_env = getattr(app, "runtime_env", None)
        rt_id = rt_env.workflow_spawned(rid, proc, run["session_id"]) if rt_env is not None else None  # 运行环境登记（影子，默认关）
        if rt_id:
            asyncio.ensure_future(proc.wait()).add_done_callback(lambda _f, rt_id=rt_id: rt_env.release(rt_id, "exited"))
        tasks: set[asyncio.Task] = set()
        self.steps[rid] = tasks
        if rid not in self.gates:
            self.gates[rid] = asyncio.Event()
            self.gates[rid].set()
        logf = self._snap(rid).with_suffix(".log")
        errpump = asyncio.ensure_future(self._pump_stderr(proc, logf))
        watch = asyncio.ensure_future(self._watch_enabled(rid))
        outcome: tuple[str, Any, str | None] | None = None
        limit = float(pol.get("max_runtime_s", 3600.0))
        clock = RunClock()  # 这次运行的父钟：脚本自己在跑时照常计时；有步骤在途时脚本在等它们，按步骤的状态取并集（暂停中没开始的步骤不算）
        CLOCK.set(clock)

        def step_finished(task: asyncio.Task) -> None:
            tasks.discard(task)
            if not tasks:
                clock.leave(WAITING_CHILD)

        try:
            proc.stdin.write((json.dumps({"type": "start", "script": script, "args": _loads(run["args"], {})}, ensure_ascii=False) + "\n").encode())
            await proc.stdin.drain()
            while True:
                left = None if limit <= 0 else limit - clock.active()
                timeout = None if left is None else max(0.0, left)
                try:
                    line = await asyncio.wait_for(proc.stdout.readline(), timeout=timeout)
                except asyncio.TimeoutError:
                    if clock.active() < limit:
                        continue
                    outcome = ("failed", None, f"做太久：真正在跑的时间超过 {limit:g} 秒还没跑完，已停止（排队、等你确认的时间不算在内）")
                    break
                if not line:
                    break
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                kind = msg.get("type")
                if kind == "agent":
                    if not tasks:
                        clock.enter(WAITING_CHILD)
                    t = asyncio.ensure_future(self._reply(proc, msg, st))
                    tasks.add(t)
                    t.add_done_callback(step_finished)
                elif kind == "phase":
                    with self.db.write() as c:
                        c.execute("UPDATE wf_runs SET phase=? WHERE run_id=?", (str(msg.get("title") or "")[:200], rid))
                    self._changed(rid, "status")
                elif kind == "log":
                    with logf.open("a", encoding="utf-8") as f:
                        f.write(str(msg.get("text") or "") + "\n")
                elif kind == "done":
                    outcome = ("succeeded", msg.get("result"), None)
                    break
                elif kind == "error":
                    outcome = ("failed", None, str(msg.get("error") or "脚本出错")[:2000])
                    break
        finally:
            watch.cancel()
            for t in list(tasks):
                t.cancel()
            if tasks:
                await asyncio.wait(tasks, timeout=5)
            if proc.returncode is None:
                await subproc.stop(proc)
            await proc.wait()
            await asyncio.wait({errpump}, timeout=2)
            self.procs.pop(rid, None)
            self.steps.pop(rid, None)
            self.gates.pop(rid, None)
            clock.finish()
        cur = self.db.one("SELECT status FROM wf_runs WHERE run_id=?", (rid,))
        if not cur or cur["status"] not in ("running", "paused"):
            return  # 已被停止
        if outcome is None:
            tail = logf.read_text(encoding="utf-8")[-600:] if logf.exists() else ""
            outcome = ("failed", None, f"脚本进程意外退出（{proc.returncode}）" + (f"：{tail.strip()}" if tail.strip() else ""))
        self._finish(rid, *outcome)

    async def _pump_stderr(self, proc, logf: Path) -> None:
        while True:
            line = await proc.stderr.readline()
            if not line:
                return
            with logf.open("a", encoding="utf-8") as f:
                f.write(line.decode("utf-8", "replace"))

    async def _watch_enabled(self, rid: str) -> None:
        """模块被关掉：正在跑的停掉（status=cancelled，reason_code=stopped），数据保留。"""
        while True:
            await asyncio.sleep(1.0)
            if not self.enabled():
                self.stop(rid, MODULE_OFF, tell=True)
                return

    async def _reply(self, proc, msg: dict, st: dict) -> None:
        try:
            value = await self._step(msg, st)
            out = {"id": msg["id"], "ok": True, "value": value}
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001  StepFailed / 意外错误都交给脚本，由它决定要不要接着跑
            out = {"id": msg["id"], "ok": False, "error": str(e)[:2000]}
        try:
            proc.stdin.write((json.dumps(out, ensure_ascii=False, default=str) + "\n").encode())
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError, RuntimeError):
            pass

    @staticmethod
    def cache_key(prompt: str, label: str, phase: str, schema: Any, model: str) -> str:
        import hashlib

        blob = json.dumps([prompt, label, phase, schema, model], ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()

    async def _step(self, msg: dict, st: dict) -> Any:
        """一个 agent()：数上限 → 查缓存 → 排队（runs.toml runs.workflow_agents）→ subagents.run_step → 有 schema 时结构化交付（不合格重试一次）。"""
        rid, pol = st["rid"], policy()
        await self._unpaused(rid)  # 暂停中：新的 agent() 不开始
        prompt, label = str(msg.get("prompt") or ""), str(msg.get("label") or "")[:120]
        phase, schema, model = (str(msg["phase"]) if msg.get("phase") else ""), msg.get("schema"), msg.get("model") or ""
        if schema is not None and not isinstance(schema, dict):
            raise StepFailed("schema 必须是 JSON schema 对象")
        st["count"] += 1
        st["seq"] += 1
        seq = st["seq"]
        sid_ = new_id("wfs")
        key = self.cache_key(prompt, label, phase, schema, model)
        cap = int(pol.get("max_agents", 10))
        t0 = now()
        if cap > 0 and st["count"] > cap:
            err = f"这次运行已经派了 {cap} 个 agent（policies/workflows.toml max_agents），不能再派：合并任务或分成几次运行"
            self._insert_step(sid_, rid, seq, phase, label, key, "failed", error=err, t0=t0, t1=t0)
            raise StepFailed(err)
        hit = next((r for r in st["cache"] if r["cache_key"] == key and r["step_id"] not in st["used"]), None)
        if hit:
            st["used"].add(hit["step_id"])
            self._insert_step(sid_, rid, seq, phase, label, key, "succeeded", output=hit["output"], session_id=hit["session_id"],
                              subagent_id=hit["subagent_id"], t0=t0, t1=now(), cached=1)
            self._bump(rid, done=True)
            return _loads(hit["output"])
        self._insert_step(sid_, rid, seq, phase, label, key, "queued", t0=None)
        self._bump(rid, done=False)
        clock = RunClock(parent=CLOCK.get())  # 这一步的钟：等同时步骤名额、模型门排队、等批卡都停表
        try:
            async with _queued(st["sem"], clock):
                await self._unpaused(rid)  # 排队时被暂停的也不开始
                with self.db.write() as c:
                    c.execute("UPDATE wf_steps SET status='running', started_at=? WHERE step_id=?", (now(), sid_))
                self._changed(rid, "step")
                task = prompt
                if schema:
                    task += ("\n\n最后一条回复要把结果写全，后面会按这个 JSON schema 整理成结构化结果，schema 要求的每个字段都要有内容：\n"
                             + json.dumps(schema, ensure_ascii=False)[:3000])

                def started(session_id: str) -> None:
                    with self.db.write() as c:
                        c.execute("UPDATE wf_steps SET session_id=? WHERE step_id=?", (session_id, sid_))
                    self._changed(rid, "step")

                res = await self.app.subagents.run_step(st["session_id"], task, label or prompt[:40], run_id=rid, on_start=started,
                                                        model=model or None, clock=clock, llm_kind="workflow.agent_step")
                with self.db.write() as c:
                    c.execute("UPDATE wf_steps SET session_id=?, subagent_id=? WHERE step_id=?", (res["session_id"], sid_, sid_))
                if res["status"] != "succeeded":
                    raise StepFailed(res["error"] or "子 agent 失败")
                value: Any = res["text"][: int(pol.get("result_max_chars", 20000))]
                if schema:
                    value = await self._structured(prompt, res["text"], schema, model or None, res["session_id"])
        except asyncio.CancelledError:
            with self.db.write() as c:
                c.execute("UPDATE wf_steps SET status='cancelled', reason_code='stopped', ended_at=? WHERE step_id=? AND status IN ('queued','running')", (now(), sid_))
            raise
        except Exception as e:  # noqa: BLE001
            with self.db.write() as c:
                c.execute("UPDATE wf_steps SET status='failed', reason_code='error', error=?, ended_at=? WHERE step_id=?", (str(e)[:2000], now(), sid_))
            self._changed(rid, "step")
            raise StepFailed(str(e)) from None
        finally:
            clock.finish()
        with self.db.write() as c:
            c.execute("UPDATE wf_steps SET status='succeeded', output=?, ended_at=? WHERE step_id=?", (dumps(value), now(), sid_))
        self._bump(rid, done=True)
        return value

    def _insert_step(self, step_id: str, rid: str, seq: int, phase: str, label: str, key: str, status: str, *, output: str | None = None,
                     error: str | None = None, session_id: str | None = None, subagent_id: str | None = None, t0: float | None = None,
                     t1: float | None = None, cached: int = 0) -> None:
        with self.db.write() as c:
            c.execute("INSERT INTO wf_steps(step_id,run_id,seq,phase,label,cache_key,status,subagent_id,session_id,output,error,started_at,ended_at,cached)"
                      " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (step_id, rid, seq, phase or None, label, key, status, subagent_id, session_id, output, error, t0, t1, cached))
        self._changed(rid, "step")

    def _bump(self, rid: str, done: bool) -> None:
        col = "agents_done" if done else "agents_total"
        with self.db.write() as c:
            c.execute(f"UPDATE wf_runs SET {col}={col}+1 WHERE run_id=?", (rid,))
            if done:  # 命中缓存的步骤没经过 pending：total 也跟着加
                c.execute("UPDATE wf_runs SET agents_total=MAX(agents_total, agents_done) WHERE run_id=?", (rid,))
        self._changed(rid, "step")

    async def _structured(self, task: str, text: str, schema: dict, model: str | None, session_id: str) -> dict:
        """把子 agent 交回的文字按 schema 整理成 dict：json_schema 模型走 response_format（同管线），其他模型调 pam.finish_step；不合格带错误重试一次。"""
        from ..model import kind_call, llm_json
        from ..model.llm_kinds import kind_cfg
        from ..jobs.pipeline import FINISH, envelope_format, finish_tool, parse_result, skeleton, validate, _is_finish

        app = self.app
        kcfg = kind_cfg(app, "workflow.structure")
        pl = await kind_call.plan(app, kcfg, role="subagent", model=model, schema=schema, auto_expanded=True)
        json_mode = pl.json_mode
        system = ("你把一个子 agent 已经完成的工作结果整理成结构化结果。只依据它交回的内容填写，不要编造；"
                  "内容里没有的字段按 schema 允许的最小值填（空串、空列表）。\n\n# 输出语言\n" + i18n.lang_instruction(i18n.effective(app)))
        msgs = [{"role": "system", "content": system},
                {"role": "user", "content": f"任务：\n{task[:4000]}\n\n子 agent 交回的结果：\n{text[:16000]}\n\n"
                                            + ("只输出符合 schema 的 JSON 对象。" if json_mode else f"调用 {FINISH} 交结果。")}]
        sk = json.dumps(skeleton(schema), ensure_ascii=False)

        async def call(t: llm_json.Try) -> str:
            m = msgs + t.fix  # 重问：上一次交回的文字 + 错在哪、形状应该是什么
            if json_mode:
                with model_gate.at_least(model_gate.DELEGATED), ledger.scope(session_id=session_id, origin="workflow"):
                    res = await kind_call.chat(app.llm, kcfg, m, role="subagent", model=pl.model, response_format=envelope_format(schema, False),
                                               structured_tool=(finish_tool(schema, False), {"type": "function", "function": {"name": FINISH.replace(".", "__")}}),
                                               auto_expanded=True)
                fin = next((tc for tc in res.tool_calls if _is_finish(tc.name)), None)  # 回退到只支持工具交结果的来源时
            else:
                with model_gate.at_least(model_gate.DELEGATED), ledger.scope(session_id=session_id, origin="workflow"):
                    res = await kind_call.chat(app.llm, kcfg, m, role="subagent", model=pl.model, tools=[finish_tool(schema, False)],
                                               tool_choice={"type": "function", "function": {"name": FINISH.replace(".", "__")}},
                                               auto_expanded=True)
                fin = next((tc for tc in res.tool_calls if _is_finish(tc.name)), None)
            return (fin.arguments if fin else res.text) or ""

        def parse(shown: str) -> Any:
            data = parse_result(shown, schema) if shown else None
            if isinstance(data, dict):
                data.pop("next_step_handoff", None)
            return data

        out = await llm_json.parse_with_retry(
            call, schema, default=llm_json.Policy(max=1, feedback=True), parse=parse,
            check=lambda d: ["没有交出可解析的 JSON 对象"] if not isinstance(d, dict) else validate(d, schema),
            prompt=lambda errs: llm_json.schema_prompt(errs, sk, "只交这个 JSON 对象。"))
        if not out.ok:
            raise StepFailed(f"结果{out.attempts}次都不符合 schema：{'; '.join(out.errs)[:500]}")
        return out.data

    # ---------- 视图与事件 ----------
    def view(self, row_or_id: dict | str) -> dict:
        r = row_or_id if isinstance(row_or_id, dict) else self.db.one("SELECT * FROM wf_runs WHERE run_id=?", (row_or_id,))
        if not r:
            raise KeyError("没有这次运行")
        meta = _loads(r["meta"], {}) or {}
        result = _loads(r["result"])
        end = r["ended_at"] or (now() if r["started_at"] else None)
        return {"run_id": r["run_id"], "session_id": r["session_id"], "name": r["name"], "title": meta.get("name") or r["name"],
                "description": meta.get("description") or "", "saved": bool(r["saved"]), "status": r["status"], "phase": r["phase"],
                "agents_done": r["agents_done"], "agents_total": max(r["agents_total"], r["agents_estimate"] or 0),
                "agents_estimate": r["agents_estimate"], "args": _loads(r["args"], {}), "result": result, "summary": _summary(result),
                "error": r["error"], "stop_reason": (meta.get("stop_reason") or stop_code(r["error"])) if r["status"] == "cancelled" else None,
                "resumed_from": r["resumed_from"], "approval_id": r["approval_id"], "script_sha": r["script_sha"],
                "created_at": ms(r["created_at"]), "started_at": ms(r["started_at"]), "ended_at": ms(r["ended_at"]),
                "duration_ms": int((end - r["started_at"]) * 1000) if r["started_at"] and end else None}

    def step_view(self, s: dict) -> dict:
        end = s["ended_at"] or (now() if s["started_at"] and s["status"] == "running" else None)
        return {"step_id": s["step_id"], "seq": s["seq"], "phase": s["phase"], "label": s["label"], "status": s["status"],
                "cached": bool(s["cached"]), "session_id": s["session_id"], "output": _loads(s["output"]), "error": s["error"],
                "started_at": ms(s["started_at"]), "ended_at": ms(s["ended_at"]),
                "duration_ms": int((end - s["started_at"]) * 1000) if s["started_at"] and end else None}

    def detail(self, rid: str) -> dict:
        v = self.view(rid)
        row = self.db.one("SELECT meta FROM wf_runs WHERE run_id=?", (rid,))
        steps = [self.step_view(s) for s in self.db.all("SELECT * FROM wf_steps WHERE run_id=? ORDER BY seq", (rid,))]
        titles = [p["title"] for p in (_loads(row["meta"], {}) or {}).get("phases", [])]
        for s in steps:  # meta 里没写的阶段（脚本里现起的）按出现顺序接在后面
            if s["phase"] and s["phase"] not in titles:
                titles.append(s["phase"])
        groups = [{"title": t, "steps": [s for s in steps if s["phase"] == t]} for t in titles]
        loose = [s for s in steps if not s["phase"]]
        if loose:
            groups.insert(0, {"title": "", "steps": loose})
        logf = self._snap(rid).with_suffix(".log")
        return {"run": v, "phases": groups, "steps": steps, "log": logf.read_text(encoding="utf-8")[-4000:] if logf.exists() else "",
                "approvals": self.pending_cards(rid, v["approval_id"])}

    def pending_cards(self, rid: str, approval_id: str | None = None) -> list[dict]:
        """这次运行在等的卡：运行前的确认卡 + 步骤里碰到要批准的动作（卡出在发起会话，card.via.workflow_run 指回这里）。
        详情页照常能批（G-D21-18），和聊天里那张是同一张。"""
        rows = self.db.all("SELECT * FROM approvals WHERE status='pending' AND audit=0 AND (approval_id=? OR json_extract(card,'$.via.workflow_run')=?)"
                           " ORDER BY created_at", (approval_id or "", rid))
        return [self.app.sentinel.view(r) for r in rows]

    def runs(self, status: str | None = None, limit: int = 30, session_id: str | None = None) -> list[dict]:
        sql, a = "SELECT * FROM wf_runs WHERE 1=1", []
        if status:
            sql += " AND status=?"
            a.append(status)
        if session_id:
            sql += " AND session_id=?"
            a.append(session_id)
        return [self.view(r) for r in self.db.all(sql + " ORDER BY created_at DESC LIMIT ?", (*a, max(1, min(int(limit), 200))))]

    def _card_state(self, rid: str) -> dict:
        v = self.view(rid)
        return {k: v[k] for k in ("status", "phase", "agents_done", "agents_total", "summary", "error", "stop_reason", "started_at", "ended_at")}

    def _book(self, rid: str) -> None:
        """这一次运行在登记表里的那一件（jobs/native）：状态变的每个地方（_changed("status")、重启收口）叫一下。在办的登记，到头的收工。登记表出错不挡工作流。"""
        from ..jobs import native

        try:
            r = self.db.one("SELECT run_id, session_id, name, status, created_at, started_at FROM wf_runs WHERE run_id=?", (rid,))
            if r is not None and r["status"] in ACTIVE:
                native.put_delegated(self.app, "workflow", rid, title=r["name"] or "", state=r["status"], session_id=r["session_id"] or "",
                                     started_at=r["started_at"] or r["created_at"])
            else:
                native.settle(self.app, "workflow_run", rid)
        except Exception:
            log.warning("workflow %s 登记出错", rid, exc_info=True)

    def _changed(self, rid: str, change: str) -> None:
        """进度事件：workflows.updated 给进度页，job.progress（workflow="script"）给通用进度条，运行卡 state 跟着刷新。模块关着不发。"""
        if change == "status":
            self._book(rid)
        if not self.enabled():
            return
        v = self.view(rid)
        self.bus.emit(UPDATED, {"run_id": rid, "change": change, "status": v["status"], "session_id": v["session_id"]})
        if change == "status" or v["status"] in ("running", "paused"):
            st = {"queued": "running", "running": "running", "paused": "running", "succeeded": "done"}.get(v["status"], "failed")  # job.progress 自己的词（running / done / failed），不是任务状态
            self.bus.emit(JOB_PROGRESS, {"job_id": rid, "workflow": "script", "stage": v["phase"] or "", "label": v["phase"] or v["title"],
                                             "done": v["agents_done"], "total": v["agents_total"], "eta_ms": None,
                                             "elapsed_ms": v["duration_ms"] or 0, "status": st})
        row = self.db.one("SELECT presentation_id FROM wf_runs WHERE run_id=?", (rid,))
        if row and row["presentation_id"]:
            try:
                p = self.app.presentations.get(row["presentation_id"])
            except KeyError:
                return
            st = self._card_state(rid)
            if p["state"] != st:
                if p["message_id"]:
                    self.app.presentations._update_state(p, st)
                else:  # 还没挂到消息上：只存，不推
                    self.app.presentations.patch(p["presentation_id"], state=dumps(st))

    # ---------- 收尾、停止、通知 ----------
    def _finish(self, rid: str, status: str, result: Any, error: str | None, stop_reason: str | None = None) -> None:
        with self.db.write() as c:
            n = c.execute("UPDATE wf_runs SET status=?, reason_code=?, result=?, error=?, ended_at=? WHERE run_id=? AND status IN ('queued','running','paused')",
                          (status, {"cancelled": "stopped", "failed": "error"}.get(status), dumps(result) if result is not None else None, error, now(), rid)).rowcount
            if n and status == "cancelled":
                c.execute("UPDATE wf_runs SET meta=json_set(meta,'$.stop_reason',?) WHERE run_id=?", (stop_reason or stop_code(error), rid))
            c.execute("UPDATE wf_steps SET status='cancelled', reason_code='stopped', ended_at=? WHERE run_id=? AND status IN ('queued','running')", (now(), rid))
        if not n:
            return  # 已经被停止 / 收过尾
        self._changed(rid, "status")
        if status in ("succeeded", "failed") or (status == "cancelled" and error == TIMED_OUT):  # 确认卡超时没人批：告诉发起的对话（T-083）
            bg.spawn(self.notify(rid), name="workflows.notify")

    def stop(self, rid: str, reason: str = "用户停止", tell: bool = False, code: str | None = None) -> dict:
        """tell：不是他按的停止（模块被关掉）：停下后在发起的对话里说一句（T-083）。code：停止原因的稳定码（STOP_REASONS）；不给就按 reason 整句归。"""
        row = self.db.one("SELECT * FROM wf_runs WHERE run_id=?", (rid,))
        if not row:
            raise KeyError("没有这次运行")
        if row["status"] not in ACTIVE:
            return self.view(rid)
        with self.db.write() as c:
            c.execute("UPDATE wf_runs SET status='cancelled', reason_code='stopped', error=?, ended_at=?, meta=json_set(meta,'$.stop_reason',?) WHERE run_id=?",
                      (reason, now(), code if code in STOP_REASONS else stop_code(reason), rid))
            c.execute("UPDATE wf_steps SET status='cancelled', reason_code='stopped', ended_at=? WHERE run_id=? AND status IN ('queued','running')", (now(), rid))
        if row["approval_id"]:
            a = self.db.one("SELECT status FROM approvals WHERE approval_id=?", (row["approval_id"],))
            if a and a["status"] == "pending":
                self.app.sentinel.decide(row["approval_id"], "deny")
        proc = self.procs.get(rid)
        if proc and proc.returncode is None:
            bg.spawn(subproc.stop(proc), name="workflows.stop")  # 脚本和它起的子进程整组停：先请它停，宽限后强杀
        for t in list(self.steps.get(rid, ())):
            t.cancel()
        d = self.drivers.get(rid)
        if d and not d.done():
            d.cancel()
        self._changed(rid, "status")
        if tell:
            bg.spawn(self.notify(rid), name="workflows.notify")
        return self.view(rid)

    # ---------- 暂停 ----------
    async def _unpaused(self, rid: str) -> None:
        g = self.gates.get(rid)
        if g is not None and not g.is_set():
            await g.wait()

    def pause(self, rid: str) -> dict:
        """暂停正在跑的运行：已派出的步骤跑完，后面的 agent() 不开始，直到 unpause；没开始的步骤不在执行，运行的钟按步骤状态汇总时自然不算。已暂停的原样返回。"""
        row = self.db.one("SELECT status FROM wf_runs WHERE run_id=?", (rid,))
        if not row:
            raise KeyError("没有这次运行")
        if row["status"] == "paused":
            return self.view(rid)
        if row["status"] != "running":
            raise Conflict("只有正在跑的运行能暂停" + ("（还在等用户确认）" if row["status"] == "queued" else f"（现在是 {row['status']}）"))
        with self.db.write() as c:
            c.execute("UPDATE wf_runs SET status='paused' WHERE run_id=? AND status='running'", (rid,))
        self.gates.setdefault(rid, asyncio.Event()).clear()
        self._changed(rid, "status")
        return self.view(rid)

    def unpause(self, rid: str) -> dict:
        """继续一次暂停的运行（RPC workflows.unpause / 工具 workflow.resume）；不是暂停中的原样返回。"""
        row = self.db.one("SELECT status FROM wf_runs WHERE run_id=?", (rid,))
        if not row:
            raise KeyError("没有这次运行")
        if row["status"] != "paused":
            return self.view(rid)
        with self.db.write() as c:
            c.execute("UPDATE wf_runs SET status='running' WHERE run_id=? AND status='paused'", (rid,))
        g = self.gates.get(rid)
        if g is not None:
            g.set()
        self._changed(rid, "status")
        return self.view(rid)

    def stop_all(self, reason: str, tell: bool = False) -> int:
        """停掉全部没结束的运行（含等确认的，它的卡一起作废）。tell：给发起的对话发一条停止说明（关掉工作流功能时）。"""
        rows = self.db.all("SELECT run_id FROM wf_runs WHERE status IN ('queued','running','paused')")
        for r in rows:
            self.stop(r["run_id"], reason, tell=tell)
        return len(rows)

    def notice_text(self, rid: str) -> str:
        v = self.view(rid)
        n = int(policy().get("notice_max_chars", 2000))
        res = v["result"]
        body = (res if isinstance(res, str) else json.dumps(res, ensure_ascii=False, indent=1)) if res is not None else ""
        body = body if len(body) <= n else body[:n] + "…"
        if v["status"] == "cancelled":
            return self._stopped_text(v)
        if i18n.effective(self.app) == "en":
            head = f"[Workflow update] Workflow \"{v['title']}\" " + ("finished" if v["status"] == "succeeded" else "failed")
            return f"{head} ({v['agents_done']} agents).\n" + (f"Result:\n{body}" if v["status"] == "succeeded" else f"Error: {v['error']}")
        head = f"[工作流更新] 工作流「{v['title']}」" + ("跑完了" if v["status"] == "succeeded" else "失败了")
        return f"{head}（{v['agents_done']} 个 agent）。\n" + (f"结果：\n{body}" if v["status"] == "succeeded" else f"错误：{v['error']}")

    def _stopped_text(self, v: dict) -> str:
        """不是他按的停止（重启、模块被关、确认卡超时）：说清停在哪、做完的留着、怎么续。"""
        en = i18n.effective(self.app) == "en"
        why = v["error"] or ""
        code = v.get("stop_reason") or stop_code(why)  # 按稳定码选说法（传进来的 dict 没带码就按整句原因归）；其它原因（用户停止等）原文照给
        if en:
            why = {STOP_APPROVAL_TIMEOUT: "nobody confirmed it in time", STOP_MODULE_OFF: "the workflows module was turned off", STOP_CORE_RESTART: "Familiar restarted"}.get(code, why)
            how = ("Turn the workflows module back on first, then " if why.startswith("the workflows") else "") + \
                "to pick it up, find this run with workflow.runs and start workflow.run with resume_from (finished agents reuse their results; the user confirms again)."
            return f"[Workflow update] Workflow \"{v['title']}\" stopped because {why} ({v['agents_done']} agents had finished; their results are kept). {how}"
        why = {STOP_APPROVAL_TIMEOUT: "确认卡一直没人批，超时了", STOP_MODULE_OFF: "工作流模块被关掉了", STOP_CORE_RESTART: "Familiar 重启了"}.get(code, why)
        how = ("要先重新打开工作流模块，然后" if why.startswith("工作流模块") else "") + \
            "要接着做就用 workflow.runs 找到这次运行，workflow.run 带 resume_from 续跑（做完的 agent 直接用上次的结果，会再请他确认）。"
        return f"[工作流更新] 工作流「{v['title']}」停下了：{why}（{v['agents_done']} 个 agent 已做完，结果都留着）。{how}"

    async def notify(self, rid: str) -> None:
        """完成通知（§4.4 / §4.6）：session_comm 模块开着就经 comm.deliver 投递（来源条、去重、hop），否则直接写隐藏消息起一轮。
        comm.deliver 不收发给自己：发送方是这次运行的通知会话（kind=workflow，标题 = 工作流名字），client_msg_id = run_id，重复调用只投一次。"""
        v = self.view(rid)
        sid, text = v["session_id"], self.notice_text(rid)
        try:
            self.app.session_store.session(sid)
        except KeyError:
            return
        if self.app.modules.enabled("session_comm"):  # 跨会话通信开着：直接调它的投递函数（不再经 RPC）
            try:
                self.app.comm.deliver(self._notice_session(rid, v), sid, text,
                                      {"client_msg_id": rid, "origin": "workflow_done", "hidden": True, "hop": 0})
                return
            except Exception as e:  # noqa: BLE001  投递失败：退回直接写
                log.info("comm.deliver 不可用，直接写完成通知：%r", e)
        await self._direct_notice(sid, rid, text)

    def _notice_session(self, rid: str, v: dict) -> str:
        """这次运行的通知发送方会话：没有就建一个（kind=workflow、parent_id = 发起会话），会话 id 记在运行的 meta 里。"""
        row = self.db.one("SELECT meta FROM wf_runs WHERE run_id=?", (rid,))
        meta = _loads(row["meta"], {}) or {}
        sid = meta.get("notice_session")
        if sid:
            try:
                self.app.session_store.session(sid)
                return sid
            except KeyError:
                pass
        sid = self.app.session_store.new_session("workflow", title=v["title"], parent_id=v["session_id"], context={"workflow_run": rid, "notice": True})
        with self.db.write() as c:
            c.execute("UPDATE wf_runs SET meta=? WHERE run_id=?", (dumps({**meta, "notice_session": sid}), rid))
        return sid

    def dispatch_tier(self, rid: str) -> int:
        """这次运行做完交回的那一轮排哪档（用户 11-13「谁派的跟谁」，origins.handoff_tier）：用户 / 交办派的交办，系统派的第 3 档；旧运行没记按交办。"""
        from ..jobs import origins

        row = self.db.one("SELECT meta FROM wf_runs WHERE run_id=?", (rid,))
        t = (_loads(row["meta"], {}) or {}).get("dispatch_tier") if row else None
        return origins.handoff_tier([t if isinstance(t, int) and not isinstance(t, bool) else None])

    async def _direct_notice(self, sid: str, rid: str, text: str) -> None:
        from .. import prompts

        ag = self.app.agent
        meta = {"hidden": True, "origin": "workflow_done", "workflow_run": rid}
        if ag.app.session_store.archived(sid) or ag.app.session_store.session(sid)["kind"] not in ("main", "side", "feed", "idea", "goal"):
            ag.app.session_store.add_message(sid, "user", text, meta=meta)  # 正在跑的那一轮下一步就能读到；归档的对话不起回合，恢复后下一轮读到
            return
        full = text + "\n\n" + prompts.load("blocks/runtime/background_handoff").strip()
        try:
            turn = await ag.queue.submit(full, session_id=sid, origin="workflow_done", layout="proactive_delivery", hidden_input=True,
                                     input_meta={"workflow_run": rid}, role="chat", llm_kind="workflow.done", buffered=True, tier=self.dispatch_tier(rid))
        except Exception:
            log.exception("workflow notice %s", rid)
            ag.app.session_store.add_message(sid, "user", text, meta=meta)
            return
        if turn["status"] == "done" and turn["text"].strip() and turn["message_ids"]:
            ag.app.session_store.emit_bot_message(sid, turn["message_ids"][-1], self.app.persona.identity()["name"], turn["text"], source="reply")
        elif turn["status"] in ("cancelled", "error", "interrupted"):
            ag.app.session_store.add_message(sid, "user", text, meta=meta)


def prompt_vars(app: "App") -> dict:
    """agent.prompt.build_system 用：shared/workflows 块里的规模数字（块本身归 owns.prompts，模块关着框架不拼）。"""
    pol = policy()
    return {"workflows_max_agents": pol.get("max_agents", 10), "workflows_max_parallel": run_center.limit("runs.workflow_agents", None)}


def services() -> list:
    from ..base.lifecycle import Service

    return [Service("workflows.recover", "U16-artifacts-office", "recover", "workflows.recover", recover_only=True)]
