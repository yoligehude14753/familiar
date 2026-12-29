# 子 agent（逆向 C3，T20）：最多 policies/subagent.toml max_depth 层（默认 root=0 → coordinator=1 → worker=2，worker 不能再派）；
# 同时在跑的个数、单个最长运行时间、结果长度也在那里；每个子 agent 一个独立会话、后台 asyncio 任务跑一轮 agent loop（块集 subagent，记忆只读）。
# 后台化（harness-exec-gap §2.2）：可见会话派出后本轮照常结束，不等；结果以隐藏 handoff 交回——父会话忙时下一步读到，空闲时另起隐藏 handoff 回合。
# 子 agent 会话自己派的下一层仍等到交回（它的最后一条消息就是报告）。send 补指示、resume 续跑、close 取消；父会话停止时 cancel_for 连带取消。
# 重启：pam serve 启动时 recover() 把上次进程留下的 running 行在原会话里续跑一次，续不了的记 failed 并交回（见 recover 的说明）。
# 预设类型（H16）：general 不限；researcher、explorer 只读，白名单在 policies/subagent.toml [types.*]（代码里有同样的默认值）。
# 用法：await app.subagents.spawn(ctx, "任务…", agent_type="researcher")；send / resume / close(ctx, agent_id, …)；app.subagents.list(session_id)
from __future__ import annotations

from ...base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolAccess, ToolContext

import asyncio
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...base import design, handoff, locale as i18n
from ...base.rpc_base import RpcError
from ...mesh.nodes import public_nodes_of
from ...runtime import shutdown
from ...store.db import new_id, now
from ...store.events import SUBAGENTS_UPDATED
from ...jobs.run_clock import CLOCK, WAITING_RESOURCE, Overdue, RunClock, within
from ...jobs import task_steer
from ..sandbox import REVIEWER_ALLOW, REVIEWER_DENY, ExecutionSandbox, MountSpec

if TYPE_CHECKING:
    from ...app import App
    from ...store.events import EventBus
    from ...conf.config import Config
    from ...store.db import DB

log = logging.getLogger("pam.subagents")

# 可执行远程任务的设备能力（与 agent_worker_runtime / client 注册一致）
EXECUTOR_CAPABILITIES = ("agent.computer.dsh", "agent.computer.codex")
DEFAULT_EXECUTOR_CAPABILITY = "agent.computer.dsh"

# 结果落盘（CORE-SUBAGENT-LAND）：子 agent 成功交回的结果由代码写成一份文件并登记成产物，不再指望主会话某一步碰巧去写。
LAND_DIR = "研究/整理"  # policies/subagent.toml persist_dir 覆盖
LAND_MARK = "<!-- pam-subagent: {} -->"  # 第一行的归属标记：同一 spawn 重放（重启续跑 / resume）认这一行，不产生第二份
LAND_NAME_MAX = 60

# 预设类型的默认值（policies/subagent.toml [types.<name>] 覆盖）：allow 写组名放整组、写显示名只放这个动作；没有 allow = 不限
DEFAULT_TYPES: dict[str, dict] = {
    "general": {"description": "通用：不限工具（受众、深度和审批照常）"},
    "researcher": {"description": "只读搜索：查网页、记忆、技能和连接器（灵感库里对口的 skill 可以装上再读），交回带来源的结论",
                   "allow": ["web_search", "web_fetch", "date", "file.read", "memory.search", "memory.get", "context.fetch", "skill_search", "skill_install", "connector_search", "todo"]},
    "explorer": {"description": "只读摸底：读文件、跑只读命令、翻对话和记忆，交回现状",
                 "allow": ["date", "file.read", "exec.run", "memory.search", "memory.get", "chat.read", "chat.list", "context.fetch", "todo", "skill_search"]},
    # 检视者（Group §2.2 抽象 4 / T-141）：只读审计，只读挂载项目目录，交回带引用的结论。
    # 白名单就是 tools/sandbox.py 的 REVIEWER_ALLOW（单一来源），工具边界另由 ExecutionSandbox 的 deny 与挂载再压一遍。
    "reviewer": {"description": "只读审计：只读挂载的项目目录里核对交付物与底稿，交回带引用（文件 + 行号）的结论",
                 "allow": sorted(REVIEWER_ALLOW)},
}


def agent_types() -> dict[str, dict]:
    """预设类型表：默认值叠 policy（toml 里的同名类型逐键覆盖，新类型直接加）。"""
    over = design.policy("subagent").get("types", {}) or {}
    out = {k: dict(v) for k, v in DEFAULT_TYPES.items()}
    for k, v in over.items():
        if isinstance(v, dict):
            out[k] = {**out.get(k, {}), **v}
    return out


def land_name(title: str) -> str:
    """结果文件名用的标题：路径分隔符、Windows 不许的字符、控制字符都换成 -，空白压成一个空格，去掉首尾的点和空格，太长截断；空了给「子任务」。"""
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', "-", str(title or "").strip())
    s = re.sub(r"\s+", " ", s).strip(" .-")
    return s[:LAND_NAME_MAX].strip(" .-") or "子任务"


def allow_of(agent_type: str | None) -> frozenset | ToolAccess:
    """类型的工具白名单；general、未知类型、没写 allow 的返回 ALLOW_ALL（不限）。"""
    t = agent_types().get(agent_type or "general") or {}
    allow = t.get("allow")
    return frozenset(str(x) for x in allow) if isinstance(allow, list) else ALLOW_ALL


# ---------- 路径级沙箱（Group §2.2 抽象 4 / T-104 / T-141；红线 R-04）----------
# 只有 reviewer 这类只读角色套沙箱：项目目录只读挂载 + REVIEWER_DENY。判定不在工具实现里，也不在这里：
# 工具与路径的唯一判定点在 tools/__init__.py:sandbox_why（读 ctx.sandbox，或这里按会话登记的那份）。
# 会话 context 里存的是 spec（JSON 可存，好让重启 / 别的入口照着重建），进程内这张表存已经建好的实例（每步判定不查库）。
_SANDBOX_BY_SESSION: dict[str, ExecutionSandbox] = {}


def sandbox_spec(root: str | Path, *, mode: str = "ro", max_depth: int = 1, timeout_s: int = 120) -> dict:
    """写进子会话 context["sandbox"] 的那份（纯 JSON）：挂载根 + 模式 + 工具黑白名单 + 层数与时间预算。"""
    return {"root": str(root), "mode": mode, "allow": sorted(REVIEWER_ALLOW), "deny": sorted(REVIEWER_DENY),
            "max_depth": int(max_depth), "timeout_s": int(timeout_s)}


def sandbox_of(spec: dict | None) -> ExecutionSandbox | None:
    """context["sandbox"] -> ExecutionSandbox；没写或者写坏返回 None（没沙箱 = 不限制，与旧行一致）。"""
    if not isinstance(spec, dict) or not spec.get("root"):
        return None
    try:
        return ExecutionSandbox(mounts=(MountSpec(Path(spec["root"]), spec.get("mode") or "ro"),),
                                allow_tools=frozenset(spec.get("allow") or ()), deny_tools=frozenset(spec.get("deny") or ()),
                                max_depth=int(spec.get("max_depth", 1)), timeout_s=int(spec.get("timeout_s", 120)))
    except (ValueError, TypeError, OSError):
        log.warning("沙箱 spec 建不出来：%r", spec, exc_info=True)
        return None


def sandbox_for(session_id: str | None) -> ExecutionSandbox | None:
    """这个会话当前的沙箱（工具调度层每一步问一次，只查内存）；没有 = None（不限制）。"""
    return _SANDBOX_BY_SESSION.get(str(session_id or ""))


def _bind_sandbox(session_id: str, root: str | Path) -> ExecutionSandbox:
    """给一个子会话套上只读检视沙箱：只读挂载 + REVIEWER_ALLOW / REVIEWER_DENY + 1 层 + 120s（T-141 的冻结默认值）。"""
    sb = ExecutionSandbox(mounts=(MountSpec(Path(root), "ro"),), allow_tools=REVIEWER_ALLOW, deny_tools=REVIEWER_DENY,
                          max_depth=1, timeout_s=120)
    _SANDBOX_BY_SESSION[str(session_id)] = sb
    return sb


def session_allow(context: dict) -> frozenset | ToolAccess:
    """一个会话的工具白名单：预设类型的白名单，加上这个会话另外放开的
    （context["extra_allow"]，组名或显示名）；ALLOW_ALL = 不限。context["allow"]：这个会话自己的完整白名单（主动产出的回合），代替类型的。"""
    if isinstance(context.get("allow"), list):
        return frozenset(str(x) for x in context["allow"])
    allow = allow_of(context.get("agent_type"))
    return allow if allow is ALLOW_ALL else allow | frozenset(str(x) for x in context.get("extra_allow") or [])


def inherited_allow(parent_allow: frozenset | ToolAccess, agent_type: str | None) -> list[str] | None:
    """子 agent 的工具范围不超过派它的那个上下文：父不限就按类型；父有白名单时取类型白名单里父也放行的（类型不限就是父的白名单）。None = 不另记。"""
    if parent_allow is ALLOW_ALL:
        return None
    own = allow_of(agent_type)
    if own is ALLOW_ALL:
        return sorted(parent_allow)
    from .. import allowed

    return sorted(x for x in own if allowed(parent_allow, x))


def parent_record(ctx: "ToolContext") -> dict:
    """派它的那个上下文里要随子任务留下的部分（来源、回合、没人在场、工具范围）：重启后续跑时据它还原父上下文。"""
    return {"session_id": ctx.session_id, "origin": ctx.origin, "turn_id": ctx.turn_id, "unattended": ctx.unattended,
            "allow": None if ctx.allow is ALLOW_ALL else sorted(ctx.allow)}


def parent_from_record(record: dict | None) -> "ToolContext | None":
    """parent_record 的反向：没有记录（上一版派出的）返回 None，不凭空补一个不限权限的上下文。"""
    if not isinstance(record, dict) or not record.get("session_id") or not record.get("origin"):
        return None
    from ...base.tool_api import ToolContext

    allow = record.get("allow")
    return ToolContext(session_id=record["session_id"], origin=record["origin"], turn_id=record.get("turn_id"),
                       allow=ALLOW_ALL if allow is None else frozenset(str(x) for x in allow), unattended=bool(record.get("unattended")))


def type_note(agent_type: str | None, lang: str = "zh", extra_allow: list | None = None, allow: list | None = None) -> str:
    """子 agent 系统提示里的一句：你是哪类、能用哪些工具（general 不加）。extra_allow：这个会话另外放开的工具，一并列出；allow：会话自己的完整白名单。"""
    allow = session_allow({"agent_type": agent_type, "extra_allow": extra_allow, "allow": allow})
    if allow is ALLOW_ALL:
        return ""
    desc = str((agent_types().get(agent_type or "") or {}).get("description") or "")
    names = ", ".join(sorted(allow))
    ro = any(x == "exec" or x.startswith("exec.") for x in allow)
    if lang == "en":
        return (f"You are a {agent_type} sub-agent ({desc}). You can only use: {names}; anything else will be refused, so put what you could not do in your report."
                + (" Use exec.run only for read-only commands such as ls, rg, cat; do not change files or install anything." if ro else ""))
    return (f"你是 {agent_type} 类型的子 agent（{desc}）。只能用这些工具：{names}；别的调用会被拒，做不了的写进结果交回。"
            + ("exec.run 只用来跑 ls、rg、cat 这类只读命令，不改文件、不装东西。" if ro else ""))


class Subagents:
    def __init__(self, app: "App", db: "DB", cfg: "Config", bus: "EventBus"):
        self.app = app
        self.db = db
        self.cfg = cfg
        self.bus = bus
        handoff.register(app, HandoffSource(app))  # 交回来源登记表（X34）里的子任务这一家
        self.tasks: dict[str, asyncio.Task] = {}
        self.inbox: dict[str, list] = {}  # 子 agent 会话 -> 还没读到的补充指示（subagent.send）：[{text, source_message_id}]
        self.waiting: dict[str, list[tuple[str, asyncio.Task]]] = {}  # 父会话 -> 还没拿到名额的 (agent_id, 任务)（先来先走）
        self.holding: dict[str, set[asyncio.Task]] = {}  # 父会话 -> 占着名额在跑的任务
        self.clocks: dict[str, RunClock] = {}  # 子 agent / 工作流步骤会话 -> 它的运行时钟（运行中心看是不是在排队）
        self._wakers: list[asyncio.Future] = []

    async def spawn(self, ctx: "ToolContext", task: str, title: str | None = None, agent_type: str | None = None,
                    items: list | None = None, project_root: str | Path | None = None,
                    *, target_node_id: str | None) -> dict:
        """派一个子 agent。agent_type：general / researcher / explorer / reviewer（policies/subagent.toml types）；
        items：[{type:"text", text} | {type:"file", file_id}]，文字接在任务后面，文件作为附件给子 agent（同 chat.stream）。
        project_root：reviewer 只读挂载的项目目录（交付物 + 被引用底稿）；不给就用当前工作区。别的类型不受它影响。"""
        pol = design.policy("subagent")
        depth = ctx.depth + 1
        if (bg := self.app.background).paused() and (bg.owner() or bg.owns(ctx.session_id)):
            return {"error": i18n.t("subtask.paused", i18n.effective(self.app))}
        if depth > min(2, int(pol.get("max_depth", 2))):
            return {"error": i18n.t("subtask.depth", i18n.effective(self.app))}
        kind = (agent_type or "general").strip().lower()
        if kind not in agent_types():
            return {"error": f"没有 {kind} 这种子 agent，可选：{', '.join(agent_types())}"}
        if kind == "reviewer" and target_node_id:
            return {"error": i18n.t("subtask.review_local", i18n.effective(self.app))}
        atts: list[dict] = []
        if items:
            if not isinstance(items, list) or not all(isinstance(x, dict) for x in items):
                return {"error": "items 必须是对象数组：{type:\"text\", text} 或 {type:\"file\", file_id}"}
            extra = "\n".join(str(x.get("text") or "") for x in items if x.get("type") == "text").strip()
            task = (task + "\n\n" + extra) if extra else task
            try:
                atts = self.app.uploads.resolve([x.get("file_id") for x in items if x.get("type") == "file"])
            except (KeyError, ValueError) as e:
                return {"error": str(e).strip("'\"")}
        project_id = ctx.turn.get("project_id")
        worker_target, worker_error = (None, None) if kind == "reviewer" else self._worker_target(ctx, target_node_id)
        if worker_error:
            return {"error": worker_error}
        if worker_target and atts:
            if target_node_id:
                return {"error": i18n.t("subtask.attachment", i18n.effective(self.app))}
            worker_target = None
        if not worker_target and (err := self._cap(ctx.session_id, pol)):
            return {"error": err}
        aid = new_id("sub")
        name = title or task[:40]
        brief = self.app.briefs.handoff(ctx.session_id, ctx.turn.get("input_id"))
        context = {"agent_id": aid, "goal_id": ctx.goal_id, "agent_type": kind, "acceptance_rules": list(ctx.acceptance_rules or []),
                   "unattended": ctx.unattended, "parent": parent_record(ctx)}
        if kind == "reviewer":  # 只读检视：项目目录只读挂载（缺省 = 当前工作区），spec 随会话存，沙箱实例挂进进程内那张表
            root = Path(project_root) if project_root else Path(getattr(self.app.ws, "root", Path.cwd()))
            context["sandbox"] = sandbox_spec(root)
        if (scoped := inherited_allow(ctx.allow, kind)) is not None:
            context["allow"] = scoped
        if worker_target:
            instruction = f"[子任务]\n{task}" + (f"\n\n{brief}" if brief else "")
            required_capability = self._required_capability(worker_target, project_id)
            context["agent_worker_dispatch"] = {
                "task_id": aid,
                "target_node_id": worker_target,
                "project_id": str(project_id) if project_id else None,
                "required_capability": required_capability,
                "instruction": instruction,
            }
        sid = self.app.session_store.new_session("subagent", title=name, parent_id=ctx.session_id, depth=depth, context=context)
        if kind == "reviewer":
            _bind_sandbox(sid, context["sandbox"]["root"])
        with self.db.write() as c:
            c.execute("INSERT INTO subagents(agent_id,parent_session_id,session_id,depth,title,task,status,model,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                      (aid, ctx.session_id, sid, depth, name, task, "running", self.cfg.model_for("subagent"), now()))
        from ...initiative import push

        push.want_tell(self.app, ctx, f"sub:{aid}")
        pos = 0 if worker_target else self._would_queue(ctx.session_id, pol)
        if worker_target:
            self._start_worker(aid, ctx, context["agent_worker_dispatch"]["instruction"], kind, [], project_id, worker_target)
        else:
            self._start(aid, ctx, f"[子任务]\n{task}" + (f"\n\n{brief}" if brief else ""), {"attachments": atts} if atts else None)
            self._book(aid)
        ctx.turn.setdefault("spawned", []).append(aid)  # 这一轮派过谁：回合末自检（turn/vet.py persist_gap）看它们有没有结果落盘
        self.bus.emit(SUBAGENTS_UPDATED, {"agent_id": aid, "parent_session_id": ctx.session_id, "depth": depth, "change": "spawned"})
        if pos:
            return {"agent_id": aid, "session_id": sid, "agent_type": kind, "depth": depth, "status": "queued", "position": pos,
                    "note": f"这个对话同时在跑的子任务已满，它排在第 {pos} 个，前面的做完就自动开始（排队不算进它的时限）。"
                            "简短告诉用户派了什么、排在第几，然后结束本轮；不要轮询，结果会自动交回给你。"}
        return {"agent_id": aid, "session_id": sid, "agent_type": kind, "depth": depth, "status": "running",
                "note": "已在后台开始。简短告诉用户派了什么去做，然后结束本轮；不要轮询 subagent.list，不要预测或编造结果，也不估计要多久。结果会自动交回给你。"}

    def _supports_capability(self, node_id: str, required: str | tuple[str, ...], *, require_lease: bool = True) -> bool:
        workers = self.app.agent_workers
        try:
            return bool(workers.supports_node(node_id, required, require_lease=require_lease))
        except TypeError:
            return bool(workers.supports_node(node_id, required))

    def _required_capability(self, target_node_id: str, project_id: str | None) -> str:
        """这个真实登记节点上可用的执行器能力（DSH / Codex 等）；选不出时保守按 DSH。"""
        workers = self.app.agent_workers
        resolver = getattr(workers, "executor_capability_for", None)
        if callable(resolver):
            got = resolver(target_node_id, str(project_id) if project_id else None)
            if isinstance(got, str) and got:
                return got
        for base in EXECUTOR_CAPABILITIES:
            required: tuple[str, ...] = (base, f"{base}.project:{project_id}") if project_id else (base,)
            if self._supports_capability(target_node_id, required):
                return base
        return DEFAULT_EXECUTOR_CAPABILITY

    def _online_worker_nodes(self) -> set[str]:
        online: set[str] = set()
        nodes = getattr(self.app, "nodes", None)
        if nodes is None:
            return online
        for node in public_nodes_of(nodes):
            node_id = node.get("node_id")
            if isinstance(node_id, str) and node_id and node.get("online") and node.get("platform") != "fake":
                online.add(node_id)
        return online

    def _node_online(self, node_id: str) -> bool:
        nodes = getattr(self.app, "nodes", None)
        describe = getattr(nodes, "describe", None)
        if callable(describe):
            try:
                desc = describe(node_id)
            except (AttributeError, KeyError, TypeError, ValueError, RuntimeError):
                desc = None
            if isinstance(desc, dict):
                return bool(desc.get("online")) and desc.get("platform") != "fake"
        return node_id in self._online_worker_nodes()

    def _project_authorized_nodes(self, project_id: Any, explicit_target: str | None) -> tuple[list[str] | None, str | None]:
        if not project_id:
            return None, None
        try:
            from ...project.rpc import project_worker_node_ids

            return list(project_worker_node_ids(self.app, str(project_id))), None
        except (ImportError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, RpcError):
            if explicit_target:
                return None, i18n.t("subtask.project_check", i18n.effective(self.app))
            return None, None

    def _worker_target(self, ctx: "ToolContext", explicit_target: str | None) -> tuple[str | None, str | None]:
        """无限模式开启时个人 / 项目会话都自动择优派到在线、租约有效、能力匹配且有空闲槽位的 worker；
        关闭时自动派发回退本机 subagent；显式指定目标始终按真实注册能力与项目授权复检。"""
        project_id = ctx.turn.get("project_id")
        workers = self.app.agent_workers
        authorized, auth_error = self._project_authorized_nodes(project_id, explicit_target)
        if auth_error:
            return None, auth_error
        if explicit_target:
            node = self.app.nodes.describe(explicit_target)
            if not isinstance(node, dict) or node.get("platform") == "fake":
                return None, i18n.t("subtask.device_missing", i18n.effective(self.app))
            base = next(
                (candidate for candidate in EXECUTOR_CAPABILITIES
                 if self._supports_capability(explicit_target, candidate, require_lease=False)),
                None,
            )
            if base is None:
                return None, i18n.t("subtask.unsupported", i18n.effective(self.app))
            required: tuple[str, ...] = (base, f"{base}.project:{project_id}") if project_id else (base,)
            if not self._supports_capability(explicit_target, required, require_lease=False):
                if project_id:
                    return None, i18n.t("subtask.no_folder", i18n.effective(self.app))
                return None, i18n.t("subtask.unsupported", i18n.effective(self.app))
            if project_id and explicit_target not in (authorized or []):
                return None, i18n.t("subtask.denied", i18n.effective(self.app))
            lease_fn = getattr(workers, "node_lease_valid", None)
            if callable(lease_fn) and not lease_fn(explicit_target):
                return None, i18n.t("subtask.expired", i18n.effective(self.app))
            return explicit_target, None
        from ...conf import edition

        if not edition.orchestration_unlimited():
            return None, None
        online = self._online_worker_nodes()
        if not online:
            return None, None
        selector = getattr(workers, "select_candidate_for_executors", None)
        if callable(selector):
            picked = selector(str(project_id) if project_id else None, authorized, online)
            return (picked[0], None) if picked else (None, None)
        for base in EXECUTOR_CAPABILITIES:
            required_list = [base, f"{base}.project:{project_id}"] if project_id else [base]
            candidate = workers.select_unique_candidate(required_list, authorized, online)
            if candidate:
                return candidate, None
        return None, None

    def _reselect_worker_target(self, project_id: Any, *, exclude: str) -> tuple[str, str] | None:
        workers = self.app.agent_workers
        authorized, _err = self._project_authorized_nodes(project_id, None)
        online = self._online_worker_nodes()
        if not online:
            return None
        selector = getattr(workers, "select_candidate_for_executors", None)
        if not callable(selector):
            return None
        return selector(
            str(project_id) if project_id else None,
            authorized,
            online,
            exclude_node_ids={exclude} if exclude else (),
        )

    def _worker_target_lost(self, target_node_id: str) -> bool:
        """目标节点租约失效/注销，或设备清单明确不在线。"""
        workers = self.app.agent_workers
        lease_fn = getattr(workers, "node_lease_valid", None)
        if callable(lease_fn):
            try:
                if not lease_fn(target_node_id):
                    return True
            except (AttributeError, TypeError, ValueError, RuntimeError):
                return True
        nodes = getattr(self.app, "nodes", None)
        if nodes is not None:
            describe = getattr(nodes, "describe", None)
            if callable(describe):
                try:
                    desc = describe(target_node_id)
                except (AttributeError, KeyError, TypeError, ValueError, RuntimeError):
                    desc = None
                if isinstance(desc, dict) and (desc.get("platform") == "fake" or not desc.get("online")):
                    return True
            for node in public_nodes_of(nodes):
                if node.get("node_id") == target_node_id:
                    return not (node.get("online") and node.get("platform") != "fake")
        return False

    def _start_worker(self, aid: str, parent_ctx: "ToolContext", task: str, agent_type: str,
                      attachments: list[dict], project_id: str | None, target_node_id: str) -> asyncio.Task:
        """把项目授权/显式指定的子任务写入 durable queue，并用原 subagents 状态机交回结果。"""
        from ...jobs import origins

        row = self.db.one("SELECT * FROM subagents WHERE agent_id=?", (aid,))
        session = self.app.session_store.session(row["session_id"])
        context = session["context"]
        worker = context["agent_worker_dispatch"]
        worker_task_id = str(worker["task_id"])
        token = origins.UNATTENDED.set(parent_ctx.unattended)
        try:
            pending = asyncio.create_task(
                self._run_worker(aid, worker_task_id, row["session_id"], parent_ctx, task, agent_type, attachments,
                                 project_id, target_node_id, worker["required_capability"], worker.get("dsh_session_id")),
                name=f"subagent-worker:{aid}",
            )
        finally:
            origins.UNATTENDED.reset(token)
        self._track_task(aid, pending, local_parent=None)
        self._book(aid, worker_state="queued")
        return pending

    async def _run_worker(self, aid: str, worker_task_id: str, sid: str, parent_ctx: "ToolContext",
                          task: str, agent_type: str,
                          attachments: list[dict], project_id: str | None, target_node_id: str,
                          required_capability: str, dsh_session_id: str | None) -> None:
        """直接进入设备队列，不占用本机模型名额。重启后仍按同一 task_id 接续。"""
        clock = RunClock()
        self.clocks[sid] = clock
        try:
            with clock.waiting(WAITING_RESOURCE):
                row = self.db.one("SELECT status FROM subagents WHERE agent_id=?", (aid,))
                if row is None or row["status"] not in ("running", "queued"):
                    return
                payload = {
                    "instruction": task,
                    "agent_type": agent_type,
                    "attachments": attachments,
                    "project_id": str(project_id) if project_id else None,
                    "authorized_relative_paths": ["."] if project_id else [],
                    "context": {"session_id": sid, "parent_session_id": parent_ctx.session_id},
                }
                if dsh_session_id is not None:
                    payload["context"]["dsh_session_id"] = dsh_session_id
                self.app.agent_workers.enqueue(
                    worker_task_id,
                    parent_ctx.session_id,
                    "agent.computer.subtask",
                    payload,
                    required_capability,
                    target_node_id,
                    resume_policy="unknown",
                )
                retargeted: set[str] = set()
                booked = "queued"
                while True:
                    durable = self.app.agent_workers.get(worker_task_id)
                    if durable is None:
                        self._finish_worker(aid, worker_task_id, None, "failed", "", i18n.t("subtask.lost_task", i18n.effective(self.app)))
                        return
                    if durable["status"] in ("completed", "failed", "unknown", "cancelled", "expired"):
                        result = durable.get("result") or {}
                        text = result.get("text") if isinstance(result, dict) else ""
                        self._finish_worker(
                            aid,
                            worker_task_id,
                            durable,
                            "succeeded" if durable["status"] == "completed" and isinstance(text, str) and text.strip() else (
                                "cancelled" if durable["status"] == "cancelled" else "failed"
                            ),
                            text if isinstance(text, str) else "",
                            durable.get("error") or (
                                durable.get("cancel_reason") if durable["status"] == "cancelled" else None
                            ),
                        )
                        return
                    if durable["status"] != booked:
                        booked = durable["status"]
                        self._book(aid, worker_state=booked)
                    if durable["status"] == "queued" and int(durable.get("attempt") or 0) == 0:
                        current_target = durable.get("target_node_id") or target_node_id
                        if (
                            isinstance(current_target, str)
                            and current_target
                            and current_target not in retargeted
                            and self._worker_target_lost(current_target)
                        ):
                            retargeted.add(current_target)
                            picked = self._reselect_worker_target(project_id, exclude=current_target)
                            updated = None
                            if picked is not None:
                                new_target, new_capability = picked
                                retarget = getattr(self.app.agent_workers, "retarget_task", None)
                                if callable(retarget):
                                    updated = retarget(worker_task_id, new_target, required_capability=new_capability)
                                if updated is not None:
                                    target_node_id, required_capability = new_target, new_capability
                                    self._update_dispatch_target(sid, worker_task_id, new_target, new_capability)
                            if updated is None:
                                fresh = self.app.agent_workers.get(worker_task_id)
                                if fresh is not None and (
                                    fresh["status"] != "queued" or int(fresh.get("attempt") or 0) > 0
                                ):
                                    await asyncio.sleep(0.5)
                                    continue
                                reason = i18n.t("subtask.disconnected", i18n.effective(self.app))
                                cancel = getattr(self.app.agent_workers, "cancel", None)
                                if callable(cancel):
                                    try:
                                        cancel(worker_task_id, reason=reason)
                                    except (RpcError, ValueError, TypeError):
                                        pass
                                self._finish_worker(aid, worker_task_id, None, "failed", "", reason)
                                return
                    await asyncio.sleep(0.5)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("agent worker task %s", aid)
            self._finish_worker(aid, worker_task_id, None, "failed", "", i18n.t("subtask.failed", i18n.effective(self.app)))
        finally:
            if self.clocks.get(sid) is clock:
                self.clocks.pop(sid, None)

    def _finish_worker(self, aid: str, worker_task_id: str, durable: dict | None,
                       status: str, result: str, error: str | None) -> None:
        row = self.db.one("SELECT * FROM subagents WHERE agent_id=?", (aid,))
        if row is None or row["status"] not in ("running", "queued"):
            return
        if durable is not None and (
            durable.get("task_id") != worker_task_id
            or durable.get("parent_session_id") != row["parent_session_id"]
            or int(durable.get("attempt") or 0) < (
                0 if durable.get("status") in ("cancelled", "expired") else 1
            )
            or int(durable.get("fence") or 0) < 1
            or durable.get("status") not in ("completed", "failed", "unknown", "cancelled", "expired")
        ):
            return
        if status == "succeeded" and result.strip():
            self._land(row, result)
        changed = self._finish_row(aid, status, result, error, book=False)
        if changed != 1:
            return
        parent = row["parent_session_id"]
        self._book(aid)
        self.bus.emit(SUBAGENTS_UPDATED, {
            "agent_id": aid, "parent_session_id": parent, "change": "finished", "status": status
        })
        if status != "cancelled" and not self.app.agent.busy(parent):
            self.app.agent.recovery.handoff_ready(parent)

    def _update_dispatch_target(self, sid: str, task_id: str, target_node_id: str, required_capability: str) -> None:
        try:
            session = self.app.session_store.session(sid)
        except KeyError:
            return
        context = dict(session.get("context") or {})
        dispatch = context.get("agent_worker_dispatch")
        if not isinstance(dispatch, dict) or dispatch.get("task_id") != task_id:
            return
        context["agent_worker_dispatch"] = {
            **dispatch,
            "target_node_id": target_node_id,
            "required_capability": required_capability,
        }
        from ...store.db import dumps

        self.app.session_store.session_patch(sid, context=dumps(context))

    def _book(self, aid: str, *, worker_state: str | None = None) -> None:
        """这一个子任务在登记表里的那一件（jobs/native）：派出 / 续跑 / 轮到 / 收尾 / 重启收口的每个地方叫一下。running 的登记成在做（名额满了在排的是排队中），到头的问它自己的表怎么结束的收工。
        浏览器任务也记在 subagents 表里，但它按浏览器那一件登记（占一个子任务名额），这里不单独登记。"""
        from ...jobs import native

        try:
            r = self.db.one("SELECT agent_id, parent_session_id, title, task, created_at, status FROM subagents WHERE agent_id=?", (aid,))
            if r is None or (r["title"] or "").startswith("浏览器任务 · "):
                return
            if r["status"] == "running":
                state = worker_state or ("queued" if self.position(aid, r["parent_session_id"]) else "running")
                native.put_delegated(self.app, "subagent", aid, title=(r["title"] or r["task"] or "")[:80],
                                     state=state, agent_slot=worker_state is None,
                                     session_id=r["parent_session_id"], started_at=r["created_at"],
                                     resources=[{"kind": "conversation", "name": r["parent_session_id"]}])
            else:
                native.settle(self.app, "subagent", aid)
        except Exception:  # 登记表出错不挡子任务
            log.warning("subagent %s 登记出错", aid, exc_info=True)

    def _cap(self, parent_sid: str, pol, exclude: str | None = None) -> str:
        """本机内置子任务占用 runs.subagents 名额，已交给 CLI 的任务由执行设备调度。"""
        from ...jobs import run_center

        total = int(run_center.limit("runs.subagents", 12))
        if total <= 0:
            return ""
        live = self.db.one(
            "SELECT COUNT(*) AS n FROM subagents a LEFT JOIN sessions s ON s.session_id=a.session_id "
            "WHERE a.status='running' AND a.agent_id IS NOT ? AND json_extract(s.context,'$.agent_worker_dispatch') IS NULL",
            (exclude,),
        )["n"]
        if live >= total:
            return f"整个 Familiar 已经有 {live} 个子 agent 在跑（最多 {total} 个）：等它们交回再派，或者自己接着做"
        return ""

    @staticmethod
    def _per_session(pol) -> int:
        """一个会话同时在跑的子 agent：runs.toml runs.subagents_per_session（subagent.toml 写了 max_children 的以它为准）。"""
        from ...jobs import run_center

        own = int(pol.get("max_children") or 0)
        return own if own > 0 else int(run_center.limit("runs.subagents_per_session", 5))  # ST-F6：写成 0 / 负数当没配，不当成「不限」

    # ---------- 名额（每个会话同时在跑的最多 _per_session 个，满了排队，不报错） ----------
    # 派出 / 续跑时同步登记进 waiting（先来先走），拿到名额移进 holding；任务结束（含还没开跑就被取消）由 done 回调移除
    def _busy(self, parent_sid: str) -> int:
        return len(self.holding.get(parent_sid, ()))

    def _would_queue(self, parent_sid: str, pol) -> int:
        """接下来登记的这一个会不会排队：会就返回排在第几（1 起），否则 0。"""
        cap = self._per_session(pol)
        pos = len(self.waiting.get(parent_sid, ())) + self._busy(parent_sid) + 1 - cap
        return pos if cap > 0 and pos > 0 else 0

    def position(self, aid: str, parent_sid: str) -> int:
        """排在第几（1 起）；没在排队或马上就轮到它返回 0。"""
        cap = self._per_session(design.policy("subagent"))
        for i, (a, _) in enumerate(self.waiting.get(parent_sid, ())):
            if a == aid:
                pos = i + 1 + self._busy(parent_sid) - cap
                return pos if cap > 0 and pos > 0 else 0
        return 0

    def _track_task(self, aid: str, task: asyncio.Task, *, local_parent: str | None) -> None:
        self.tasks[aid] = task

        def finished(t: asyncio.Task) -> None:
            # 旧任务的回调可能晚于同一子任务的 resume。
            if self.tasks.get(aid) is t:
                del self.tasks[aid]
            if local_parent is not None:
                self._leave(local_parent, t)

        if local_parent is not None:
            self.waiting.setdefault(local_parent, []).append((aid, task))
        task.add_done_callback(finished)

    def _leave(self, parent_sid: str, task: asyncio.Task) -> None:
        q = [x for x in self.waiting.get(parent_sid, ()) if x[1] is not task]
        if q:
            self.waiting[parent_sid] = q
        else:
            self.waiting.pop(parent_sid, None)
        held = self.holding.get(parent_sid)
        if held is not None:
            held.discard(task)
            if not held:
                self.holding.pop(parent_sid, None)
        self._wake()

    def _wake(self) -> None:
        for f in self._wakers:
            if not f.done():
                f.set_result(None)
        self._wakers.clear()

    async def _slot(self, aid: str, parent_sid: str, pol) -> None:
        """等到这个会话有空名额再开始（先来先走）。"""
        me = asyncio.current_task()
        cap = self._per_session(pol)
        queued = False
        while True:
            q = self.waiting.get(parent_sid, [])
            if not any(t is me for _, t in q):
                return  # 没登记（不经 _start 起的）：不占名额
            if cap <= 0 or (q[0][1] is me and self._busy(parent_sid) < cap):
                break
            queued = True
            fut = asyncio.get_running_loop().create_future()
            self._wakers.append(fut)
            await asyncio.wait({fut}, timeout=1.0)
        self.waiting[parent_sid] = [x for x in q if x[1] is not me] or []
        if not self.waiting[parent_sid]:
            self.waiting.pop(parent_sid, None)
        self.holding.setdefault(parent_sid, set()).add(me)
        self._wake()
        if queued:
            self.bus.emit(SUBAGENTS_UPDATED, {"agent_id": aid, "parent_session_id": parent_sid, "change": "started"})

    def _start(self, aid: str, parent_ctx: "ToolContext", text: str, meta: dict | None = None, hidden: bool = False,
               clock: RunClock | None = None) -> asyncio.Task:
        """parent_ctx 是派它的那个真实上下文：来源、没人在场、工具范围都从它继承；目标和验收规则以子任务会话里记下的为准（续跑时调用方可能已换了一轮）。"""
        from ...base.tool_api import ToolContext

        row = self.db.one("SELECT * FROM subagents WHERE agent_id=?", (aid,))
        context = self.app.session_store.session(row["session_id"])["context"]
        ctx = ToolContext.from_parent(parent_ctx, session_id=row["parent_session_id"],
                                      goal_id=context.get("goal_id", parent_ctx.goal_id),
                                      acceptance_rules=list(context.get("acceptance_rules") or parent_ctx.acceptance_rules or []),
                                      unattended=parent_ctx.unattended or bool(context.get("unattended")))
        if (own_sandbox := sandbox_for(row["session_id"])) is not None:  # 子 context 带上沙箱（判定仍只在 tools/__init__.py:sandbox_why）
            ctx.sandbox = own_sandbox
        from ...jobs import origins

        token = origins.UNATTENDED.set(ctx.unattended)
        try:
            t = asyncio.ensure_future(self._run(aid, row["session_id"], text, ctx.goal_id, list(ctx.acceptance_rules), meta, hidden=hidden, clock=clock))
        finally:
            origins.UNATTENDED.reset(token)
        # 工作流的 agent() 已取得 workflow_agents 名额，只跟踪任务，不进入父会话的 FIFO。
        self._track_task(aid, t, local_parent=None if "workflow_run" in context else ctx.session_id)
        return t

    def _own(self, ctx: "ToolContext", aid: str) -> dict | None:
        """只认这个会话派出的子 agent（别的会话的当不存在，不露 id）。"""
        return self.db.one("SELECT * FROM subagents WHERE agent_id=? AND parent_session_id=?", (str(aid or ""), ctx.session_id))

    # ---------- send / resume / close（Muse subagent.send/resume/close） ----------
    def _append_inbox(self, row: dict, message: str, source_message_id: str | None = None) -> None:  # default-ok: None = 收件箱条目没有来源用户消息时只存正文
        """把一句补充指示排进这个子 agent 会话的收件箱，并记下来源用户消息 id（取走时按 id 回执 delivered）。"""
        self.inbox.setdefault(row["session_id"], []).append(
            {"text": message, "source_message_id": str(source_message_id) if source_message_id else None})

    def send(self, ctx: "ToolContext", aid: str, message: str, *, source_message_id: str | None = None) -> dict:  # default-ok: None = 没显式给来源时按本轮唯一触发消息解析
        """给运行中的子 agent 补一条指示：排进它的收件箱，它下一步作为隐藏 user 消息读到；这一轮已写完最后一步没读到的，结束后接着再跑一轮。
        已结束的等同 resume。source_message_id：这句话来自本轮哪条用户消息（Core 校验后随收件箱条目走，取走时回执 delivered）。"""
        row = self._own(ctx, aid)
        if not row:
            return {"error": i18n.t("subtask.missing_send", i18n.effective(self.app))}
        message = (message or "").strip()
        if not message:
            return {"error": i18n.t("subtask.empty_message", i18n.effective(self.app))}
        if self._worker_dispatch(row):
            return {
                "error": i18n.t("subtask.no_steer", i18n.effective(self.app))
            }
        raw_src = str(source_message_id).strip() if source_message_id is not None else None
        mid, src_err = task_steer.resolve_source_message_for_steer(self.app, ctx, raw_src)
        if src_err:
            return src_err
        task = self.tasks.get(aid)
        if row["status"] != "running" or task is None or task.done():
            return self.resume(ctx, aid, message, source_message_id=mid)  # 已结束的续跑：来源消息由 resume 在交进去时回执 delivered
        self._append_inbox(row, message, mid)
        task_steer.mark(self.app, ctx, SubagentSteerTarget(self.app, row), message, task_steer.STEER, task_steer.QUEUED,
                        source_message_id=mid)
        return {"agent_id": aid, "status": "running", "note": "已转给它，下一步就会读到。不用等它回话，结果照常自动交回。"}

    def take_inbox(self, sid: str) -> list[str]:
        """agent loop 每步开头取走发给这个子 agent 会话的补充指示：返回正文（调用点拼给模型），
        同时按取走条目的 source_message_id 回执 delivered（没有 agent.py 改动）。"""
        raw = self.inbox.pop(sid, None) or []
        texts: list[str] = []
        mids: list[str] = []
        for e in raw:
            if isinstance(e, dict):
                text = str(e.get("text") or "")
                texts.append(text)
                if e.get("source_message_id"):
                    mids.append(str(e["source_message_id"]))
            else:
                texts.append(str(e))
        if mids:
            row = self.db.one("SELECT agent_id FROM subagents WHERE session_id=?", (sid,))
            if row:
                task_steer.delivered(self.app, "subagent", row["agent_id"], mids)
        return texts

    def resume(self, ctx: "ToolContext", aid: str, message: str | None = None, *, source_message_id: str | None = None) -> dict:  # default-ok: None = 没显式给来源时按本轮唯一触发消息解析
        """在原会话再跑一轮（failed / cancelled / lost / 已完成都可以），结果照常交回；还在跑的等同 send。"""
        from ...chat.session_store import update_session_context

        row = self._own(ctx, aid)
        if not row:
            return {"error": i18n.t("subtask.missing_resume", i18n.effective(self.app))}
        msg = (message or "").strip()
        try:
            context = self.app.session_store.session(row["session_id"])["context"]
        except KeyError:
            return {"error": i18n.t("subtask.chat_missing", i18n.effective(self.app))}
        # 只有真正续跑才随 running 一起换父回合，给在跑的任务补指示不换归属。
        patch = {}
        if ctx.turn_id:
            patch["parent"] = {**(context.get("parent") or {}), "turn_id": ctx.turn_id}
        if isinstance(dispatch := context.get("agent_worker_dispatch"), dict):
            if row["status"] == "running":
                return {"agent_id": aid, "status": "running", "note": i18n.t("subtask.queued", i18n.effective(self.app))}
            required_capability = dispatch.get("required_capability") or DEFAULT_EXECUTOR_CAPABILITY
            target_node_id = dispatch.get("target_node_id")
            if not isinstance(target_node_id, str) or not target_node_id:
                return {"error": i18n.t("subtask.original_missing", i18n.effective(self.app))}
            workers = self.app.agent_workers
            if not self._supports_capability(target_node_id, required_capability, require_lease=False):
                return {"error": i18n.t("subtask.original_unsupported", i18n.effective(self.app))}
            project_id = dispatch.get("project_id")
            if project_id:
                scoped = f"{required_capability}.project:{project_id}"
                if not self._supports_capability(target_node_id, scoped, require_lease=False):
                    return {"error": i18n.t("subtask.original_folder", i18n.effective(self.app))}
                try:
                    from ...project.rpc import project_worker_node_ids

                    authorized = list(project_worker_node_ids(self.app, str(project_id)))
                except (ImportError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, RpcError):
                    return {"error": i18n.t("subtask.resume_check", i18n.effective(self.app))}
                if target_node_id not in authorized:
                    return {"error": i18n.t("subtask.resume_denied", i18n.effective(self.app))}
            lease_fn = getattr(workers, "node_lease_valid", None)
            if callable(lease_fn) and not lease_fn(target_node_id):
                return {"error": i18n.t("subtask.resume_expired", i18n.effective(self.app))}
            if not self._node_online(target_node_id):
                return {"error": i18n.t("subtask.offline", i18n.effective(self.app))}
            instruction = (
                f"[补充指示]\n{msg}" if msg else
                f"[子任务]\n接着把原来的任务做完（上一轮{('没做完：' + row['error']) if row.get('error') else '已结束'}）。"
                "已经做过的不要重做，最后照常写结果。"
            )
            # 换 task_id 前读回同一设备的 DSH 续接标识。Familiar 的父、子会话标识始终不变。
            previous = self.app.agent_workers.get(dispatch["task_id"])
            if (previous and previous["status"] == "completed" and previous["worker_node_id"] == target_node_id
                    and previous["parent_session_id"] == ctx.session_id and isinstance(previous["result"], dict)):
                dsh_sid = previous["result"].get("session_id")
                if isinstance(dsh_sid, str) and dsh_sid.strip() and "\x00" not in dsh_sid:
                    dispatch["dsh_session_id"] = dsh_sid
            dispatch = {
                **dispatch,
                "task_id": new_id("aw"),
                "instruction": instruction,
                "required_capability": required_capability,
            }
            patch["agent_worker_dispatch"] = dispatch
            with self.db.write() as c:
                update_session_context(self.db, row["session_id"], patch)
                c.execute(
                    "UPDATE subagents SET status='running', result=NULL, error=NULL, finished_at=NULL, delivered=0 "
                    "WHERE agent_id=?",
                    (aid,),
                )
            self._start_worker(
                aid,
                ctx,
                instruction,
                str(context.get("agent_type") or "general"),
                [],
                dispatch.get("project_id"),
                target_node_id,
            )
            if source_message_id:
                task_steer.mark(self.app, ctx, SubagentSteerTarget(self.app, row), msg, task_steer.STEER,
                                task_steer.DELIVERED, source_message_id=source_message_id)
            self.bus.emit(SUBAGENTS_UPDATED, {
                "agent_id": aid,
                "parent_session_id": ctx.session_id,
                "depth": row["depth"],
                "change": "resumed",
            })
            return {
                "agent_id": aid,
                "status": "running",
                "target_node_id": target_node_id,
                "note": i18n.t("subtask.requeued", i18n.effective(self.app)),
            }
        # 续跑检视任务：按会话里存的 spec 重建沙箱。
        if (sb := sandbox_of(context.get("sandbox"))) is not None:
            _SANDBOX_BY_SESSION[row["session_id"]] = sb
        if row["status"] == "running" and aid in self.tasks and not self.tasks[aid].done():
            return (self.send(ctx, aid, msg, source_message_id=source_message_id) if msg
                    else {"agent_id": aid, "status": "running", "note": "它还在跑，结果会自动交回。"})
        err = self._cap(ctx.session_id, design.policy("subagent"), exclude=aid if row["status"] == "running" else None)
        if err:
            return {"error": err}
        text = f"[补充指示]\n{msg}" if msg else (f"[子任务]\n接着把原来的任务做完（上一轮{('没做完：' + row['error']) if row.get('error') else '已结束'}）。"
                                                   "已经做过的不要重做，最后照常写结果。")
        with self.db.write() as c:
            if patch:
                update_session_context(self.db, row["session_id"], patch)
            c.execute("UPDATE subagents SET status='running', error=NULL, finished_at=NULL, delivered=0 WHERE agent_id=?", (aid,))
        pos = self._would_queue(ctx.session_id, design.policy("subagent"))
        self._start(aid, ctx, text)
        self._book(aid)
        if source_message_id:
            task_steer.mark(self.app, ctx, SubagentSteerTarget(self.app, row), msg, task_steer.STEER,
                            task_steer.DELIVERED, source_message_id=source_message_id)
        self.bus.emit(SUBAGENTS_UPDATED, {"agent_id": aid, "parent_session_id": ctx.session_id, "depth": row["depth"], "change": "resumed"})
        if pos:
            return {"agent_id": aid, "status": "queued", "position": pos,
                    "note": f"这个对话同时在跑的子任务已满，它排在第 {pos} 个，前面的做完就在原来的会话里接着跑，结果会自动交回。"}
        return {"agent_id": aid, "status": "running", "note": "已在原来的会话里接着跑，结果会自动交回。不要轮询，不要预测结果。"}

    def close(self, ctx: "ToolContext", aid: str, reason: str = "") -> dict:
        """取消一个子 agent（连带它派出的下一层和后台命令），记 cancelled、不再交回。"""
        row = self._own(ctx, aid)
        if not row:
            return {"error": i18n.t("subtask.missing_stop", i18n.effective(self.app))}
        if row["status"] != "running":
            return {"agent_id": aid, "status": row["status"], "note": "它已经结束了，不用关。"}
        self._cancel(row, (reason or "").strip() or "已关闭")
        return {"agent_id": aid, "status": "cancelled", "note": "已关掉，它的结果不会再交回。"}

    def _cancel(self, row: dict, why: str) -> None:
        dispatch = self._worker_dispatch(row)
        if isinstance(dispatch, dict) and isinstance(dispatch.get("task_id"), str):
            durable = self.app.agent_workers.get(dispatch["task_id"])
            if durable is not None and durable["status"] not in ("completed", "failed", "unknown", "cancelled", "expired"):
                self.app.agent_workers.cancel(
                    dispatch["task_id"], node_id=None, attempt=None, fence=None, reason=why
                )
        with self.db.write() as c:
            c.execute("UPDATE subagents SET status='cancelled', error=?, delivered=1, finished_at=? WHERE agent_id=?", (why, now(), row["agent_id"]))
        self._book(row["agent_id"])
        self.inbox.pop(row["session_id"], None)
        task_steer.cancel_pending(self.app, "subagent", row["agent_id"])
        t = self.tasks.get(row["agent_id"])
        if t and not t.done():
            t.cancel()
        self.cancel_for(row["session_id"], why)
        self.app.procs.cancel_for(row["session_id"], why)
        self.bus.emit(SUBAGENTS_UPDATED, {"agent_id": row["agent_id"], "parent_session_id": row["parent_session_id"], "change": "finished", "status": "cancelled"})

    def _worker_dispatch(self, row: dict) -> dict | None:
        try:
            dispatch = self.app.session_store.session(row["session_id"])["context"].get("agent_worker_dispatch")
        except KeyError:
            return None
        return dispatch if isinstance(dispatch, dict) else None

    async def run_step(self, parent_sid: str | None, task: str, title: str, *, run_id: str, extra_system: str = "", on_start=None,
                       model: str | None = None, agent_type: str | None = None, allow: list | None = None, clock: RunClock | None = None,
                       llm_kind: str | None = None) -> dict:
        """工作流的一个 agent()（docs/design/collab.md §4.2）：新会话 kind=workflow、parent_id=发起会话，深度按 worker（max_depth）算，
        不能再派子 agent；model 给了就这一轮用它（不改角色配置）；结果直接返回给工作流脚本，运行同样登记 subagents 表、不交回父会话（父会话也不会等它）。超时同 run_timeout_s。
        agent_type：预设类型（researcher / explorer），工具按它的白名单过滤；None = 不限（工作流脚本照旧）。allow：这一步自己的白名单，代替类型的。
        返回 {session_id, status: succeeded|failed, text, error}；被停止时抛 CancelledError（调用方记 stopped）。"""
        pol = design.policy("subagent")
        depth = min(2, int(pol.get("max_depth", 2)))
        context: dict = {"workflow_run": run_id}
        if agent_type:
            if agent_type not in agent_types():
                raise ValueError(f"没有 {agent_type} 这种子 agent")
            context["agent_type"] = agent_type
        if allow is not None:
            context["allow"] = list(allow)
        sid = self.app.session_store.new_session("workflow", title=title or task[:40], parent_id=parent_sid, depth=depth, context=context)
        if on_start:  # 会话一建好就告诉调用方（运行详情页能马上点进去看）
            on_start(sid)
        aid = new_id("sub")
        context.update({"agent_id": aid, "step_turn": {"extra_system": extra_system, "model": model, "llm_kind": llm_kind}})
        from ...store.db import dumps

        self.app.session_store.session_patch(sid, context=dumps(context))
        with self.db.write() as c:
            c.execute("INSERT INTO subagents(agent_id,parent_session_id,session_id,depth,title,task,status,model,created_at,delivered) VALUES(?,?,?,?,?,?,?,?,?,1)",
                      (aid, parent_sid or self.app.session_store.main_session_id(), sid, depth, title, task, "running", model, now()))
        from ...base.tool_api import ToolContext
        from ...jobs import origins

        # 工作流步骤没有派它的 agent 回合：上下文的根就是这次工作流运行，没人在场与否沿用发起它的那段（origins.UNATTENDED）
        run_ctx = ToolContext(session_id=parent_sid or self.app.session_store.main_session_id(), origin=Origin.WORKFLOW, turn_id=run_id,
                              allow=session_allow(context), unattended=origins.UNATTENDED.get())
        await self._start(aid, run_ctx, f"[子任务]\n{task}", clock=clock)
        row = self.db.one("SELECT * FROM subagents WHERE agent_id=?", (aid,))
        return {"session_id": sid, "status": row["status"], "text": row["result"] or "", "error": row["error"]}

    async def _run(self, aid: str, sid: str, text: str, goal_id: str | None, rules: list, meta: dict | None = None, hidden: bool = False, clock: RunClock | None = None) -> None:
        status, result, error = "succeeded", "", None
        pol = design.policy("subagent")
        limit, qlimit = float(pol.get("run_timeout_s", 900.0)), float(pol.get("queue_timeout_s", 3600.0))
        if (sandbox := sandbox_for(sid)) is not None:
            limit = min(limit, float(sandbox.timeout_s))  # 检视任务的时间预算写在沙箱里（T-141：120s，不占主会话）
        clock = clock or RunClock()
        CLOCK.set(clock)  # 这个任务里的模型门排队、等批卡、等它派出的下一层都停表（run_clock）
        self.clocks[sid] = clock
        context = self.app.session_store.session(sid)["context"]
        workflow = "workflow_run" in context
        turn_options = {"llm_kind": "chat.subagent", "auto_expanded": True, **context.get("step_turn", {})}
        try:
            if not workflow:
                up = self.db.one("SELECT parent_session_id FROM subagents WHERE agent_id=?", (aid,))
                with clock.waiting(WAITING_RESOURCE):  # 资源入口：这个对话的子任务名额满了，排队
                    await self._slot(aid, up["parent_session_id"], pol)
            self._book(aid)  # 轮到了：排队中改成在做
            async def turns() -> dict:
                turn = await self.app.agent.run_turn(text, session_id=sid, origin="subagent", goal_id=goal_id, acceptance_rules=rules,
                                                     role="subagent", input_meta=meta, hidden_input=hidden, **turn_options)
                published = list(turn.get("published") or [])
                # 最后一步写完之后才到的补充指示（send）：接着再跑一轮，让它按新指示改完再交回
                while turn["status"] in ("done", "max_steps") and self.inbox.get(sid):
                    turn = await self.app.agent.run_turn("[补充指示]\n" + "\n".join(self.take_inbox(sid)), session_id=sid, origin="subagent",
                                                         goal_id=goal_id, acceptance_rules=rules, role="subagent", llm_kind="chat.subagent", hidden_input=True,
                                                         auto_expanded=True)
                    published.extend(x for x in turn.get("published") or [] if x not in published)
                return {**turn, "published": published}

            turn = await within(turns(), clock, limit, qlimit)
            result = (turn.get("text") or "").strip()
            result += self._cards_note(turn.get("published") or [], result)
            if turn["status"] not in ("done", "max_steps"):
                status, error = "failed", f"{turn['status']}: {turn.get('error') or ''}"
            elif not result:
                status, error = "failed", i18n.t("subtask.empty_result", i18n.effective(self.app))
        except Overdue as o:
            status, error = "failed", o.message()
            # 超时只取消了这一轮：它派出的子 agent、后台命令一并停掉（同用户按停止），不再往这个已判失败的会话交回
            kids = [self.tasks[r["agent_id"]] for r in self.db.all("SELECT agent_id FROM subagents WHERE parent_session_id=? AND status='running'", (sid,))
                    if r["agent_id"] in self.tasks]
            self.cancel_for(sid)
            self.app.procs.cancel_for(sid)
            if kids:  # 等被连带取消的下一层收尾：它们已写出的文件登记成卡后 token 并到这一层
                await asyncio.wait(kids, timeout=10)
            # 停下之前已写出 / 已挂卡的文件（run_turn 收尾时登记，卡建在可见会话）：随失败交回一起带给父会话，不静默丢掉
            result = self._cards_note(self.app.agent.partial_published.pop(sid, []), "").strip()
        except asyncio.CancelledError:
            if workflow:
                self.app.procs.cancel_for(sid)
                with self.db.write() as c:
                    c.execute("UPDATE subagents SET status='cancelled',error='cancelled',delivered=1,finished_at=? WHERE agent_id=?", (now(), aid))
                self._book(aid)
                raise
            if shutdown.stopping():  # Familiar 正常关停：不是用户停，表里留着在跑，下次启动 recover 在原会话里接着做、做完照常交回
                status = "restart"
                raise
            status, error = "cancelled", "cancelled"
            got = self.app.agent.partial_published.pop(sid, [])
            up = self.db.one("SELECT parent_session_id FROM subagents WHERE agent_id=?", (aid,))
            if got and up and self.app.session_store.session(up["parent_session_id"])["kind"] == "subagent":
                self.app.agent.partial_published.setdefault(up["parent_session_id"], []).extend(got)  # 上一层超时连带取消的：交给上一层带回
        except Exception as e:
            status, error = "failed", f"{type(e).__name__}: {e}"
            log.exception("subagent %s", aid)
        finally:
            if self.clocks.get(sid) is clock:
                self.clocks.pop(sid, None)
            _SANDBOX_BY_SESSION.pop(sid, None)  # 这一趟跑完就摘掉（手动续跑时 resume() 照着会话里的 spec 重新挂）
            if self.tasks.get(aid) is asyncio.current_task() and status != "restart":
                self.app.agent.compaction.forget_session(sid)
                if status != "cancelled":
                    self.app.agent.partial_published.pop(sid, None)
                self.inbox.pop(sid, None)
                task_steer.cancel_pending(self.app, "subagent", aid)
            self._wake()
        if self.tasks.get(aid) is not asyncio.current_task():  # close 后立即 resume：旧任务的收尾不能覆盖新一轮状态
            return
        row = self.db.one("SELECT * FROM subagents WHERE agent_id=?", (aid,))
        if row is None:
            return
        parent = row["parent_session_id"]
        if row["status"] == "cancelled":  # 用户按了停止（cancel_for 已记 cancelled、不交回）
            return
        if status == "succeeded" and result.strip() and not workflow:  # 结果先落盘（文件 + 产物登记），再交回：派出去的事有东西留在工作区，不靠主会话哪一步碰巧去写
            # 工作流的一步（workflow）不落盘：它的结果直接回给脚本，一步一份文件只会把 研究/整理 灌满
            self._land(row, result)
        self._finish_row(aid, status, result, error, workflow=workflow, book=False)  # 写终态只动还在跑的行（重启后已记 failed 的不许被改成 cancelled）
        self._book(aid)
        self.bus.emit(SUBAGENTS_UPDATED, {"agent_id": aid, "parent_session_id": parent, "change": "finished", "status": status})
        if not workflow and status != "cancelled" and not self.app.agent.busy(parent):  # 父会话这时不在跑：交给 handoff（可见会话起一轮隐藏回合）
            self.app.agent.recovery.handoff_ready(parent)

    def _finish_row(self, aid: str, status: str, result: str, error: str | None, *, workflow: bool = False, book: bool = True) -> int:
        """写子 agent 的终态。只动还在跑的行（running / queued）：
        重启时 recover() 可能已经把这一行记成 failed「被重启时打断…可以用 subagent.resume 接着做」，
        而上一进程那个被取消的任务稍后才收尾——没这道闸，它会把 failed 改成 cancelled，resume 提示就丢了（-n 6 全量里见过）。"""
        cap = int(design.policy("subagent").get("result_max_chars", 20000))
        with self.db.write() as c:
            changed = c.execute("UPDATE subagents SET status=?, result=?, error=?, finished_at=?, delivered=? WHERE agent_id=? AND status IN ('running','queued')",
                                (status, result[:cap], error, now(), 1 if workflow or status == "cancelled" else 0, aid)).rowcount
        if book:
            self._book(aid)
        return changed

    @staticmethod
    def _cards_note(tokens: list[str], result: str) -> str:
        """子 agent 挂好的卡（artifact.publish、生成工具、回合结束登记的文件）：token 随交回带给父会话，父会话回复结束时自动挂上，
        父 agent 不用再 publish，也不用抄 token。"""
        pub = [x for x in tokens if x not in result]
        return ("\n已挂成卡，会随你的回复显示给用户（不用再挂、不用抄写）：" + " ".join(pub)) if pub else ""

    # ---------- 结果落盘（CORE-SUBAGENT-LAND） ----------
    def _land_dir(self) -> str:
        """落盘目录（policies/subagent.toml persist_dir，默认 研究/整理）。"""
        return str(design.policy("subagent").get("persist_dir", LAND_DIR) or "").strip("/ ") or LAND_DIR

    def _landed_rel(self, aid: str) -> str:
        """这个子 agent 上次落的那份文件（按第一行的归属标记找）；没落过返回空串。"""
        root = self.app.ws.path(self._land_dir())
        if not root.is_dir():
            return ""
        for p in sorted(root.glob("*.md")):
            try:
                head = p.read_text(encoding="utf-8", errors="replace")[:200]
            except OSError:
                continue
            if LAND_MARK.format(aid) in head:
                return p.relative_to(self.app.ws.root.resolve()).as_posix()
        return ""

    def _land_rel(self, aid: str, title: str) -> str:
        """这份结果该写到哪：<目录>/<标题>.md；被别的子 agent 占了就 -2、-3…（同一次 spawn 重放总落在同一份上）。"""
        name, d = land_name(title), self._land_dir()
        for i in range(1, 51):
            rel = f"{d}/{name}.md" if i == 1 else f"{d}/{name}-{i}.md"
            if not self.app.ws.path(rel).exists():
                return rel
        return f"{d}/{name}-{aid[-6:]}.md"

    def _land(self, row: dict, result: str) -> str:
        """成功交回的结果全文写成文件并登记成产物（走 artifacts 现有写入口），返回相对路径。
        幂等：同一次 spawn 重放（重启续跑 / resume）认归属标记，原地更新、不产生第二份。落盘出问题只记日志，不影响交回。"""
        try:
            if not design.policy("subagent").get("persist_result", True):
                return ""
            aid, title = row["agent_id"], (row.get("title") or row.get("task") or "").strip()
            rel = self._landed_rel(aid) or self._land_rel(aid, title)
            body = f"{LAND_MARK.format(aid)}\n# {land_name(title)}\n\n{result.strip()}\n"
            if self.app.ws.read(rel) != body:  # 内容一样就不重写：不打乱 mtime，也不多记一版
                self.app.ws.write(rel, body)
            self.app.artifacts.register(rel, session_id=self.app.session_store.visible_session(row["parent_session_id"]), title=land_name(title))
            return rel
        except (OSError, RuntimeError, ValueError, KeyError):  # best-effort: 落盘是交回之外的事——磁盘满、工作区在换、路径越界都只记一行日志，交回与产物清单照旧，缺失由回合末 persist_gap 自检补报
            log.warning("子 agent 结果落盘失败（不影响交回）：%s", (row or {}).get("agent_id"), exc_info=True)
            return ""

    def missing_landing(self, ids: list[str]) -> list[str]:
        """这些子 agent 里「成功交回了结果、名下却没有落盘文件」的（回合末自检用，见 turn/vet.py 的 persist_gap）。"""
        out = []
        for aid in ids or []:
            aid = str(aid or "").strip()
            if not aid:
                continue
            row = self.db.one("SELECT agent_id, status, result FROM subagents WHERE agent_id=?", (aid,))
            if not row or row["status"] != "succeeded" or not (row["result"] or "").strip():
                continue
            if not self._landed_rel(aid):
                out.append(aid)
        return out

    def cancel_for(self, parent_sid: str, why: str = "用户停止") -> int:
        """停止连带（A:chat-status S07-5）：取消父会话名下还在跑的子 agent（再往下一层也取消），记 cancelled、不再交回。返回取消个数。
        why：记进 error 的原因（后台总暂停时是「已暂停后台」）。"""
        rows = self.db.all("SELECT * FROM subagents WHERE parent_session_id=? AND status='running'", (parent_sid,))
        for r in rows:
            self._cancel(r, why)
        return len(rows)

    def handoff_text(self, row: dict) -> str:
        """子 agent 交回父会话的隐藏消息：按渠道语言写（英文渠道里它也是模型上下文，免得被复述成中文）。不带 agent_id：内部 id 不进模型上下文。"""
        en = i18n.effective(self.app) == "en"
        if en:
            body = row["result"] if row["status"] == "succeeded" else f"Not finished: {row['error']}\n{row['result'] or ''}"
            state = "lost contact" if row.get("reason_code") == "lost" else {"succeeded": "finished", "failed": "failed", "cancelled": "was cancelled"}.get(row["status"], "ended")
            return f"[Background update] Sub-agent \"{row['title']}\" {state}:\n{body}"
        body = row["result"] if row["status"] == "succeeded" else f"没有完成：{row['error']}\n{row['result'] or ''}"
        state = "失联" if row.get("reason_code") == "lost" else {"succeeded": "完成", "failed": "失败", "cancelled": "已取消"}.get(row["status"], "结束")
        return f"[后台更新] 子 agent「{row['title']}」{state}：\n{body}"

    def undelivered(self, parent_sid: str) -> list[dict]:
        return self.db.all("SELECT * FROM subagents WHERE parent_session_id=? AND status!='running' AND delivered=0 ORDER BY finished_at", (parent_sid,))

    def in_flight(self, parent_sid: str) -> list[dict]:
        """这个会话派出去、此刻还在跑的（子 agent 和浏览器任务同一张表）。只认本进程里真有任务在跑的：上次进程留下的 running 行不算（启动时 recover 会续跑或收掉）。"""
        rows = self.db.all("SELECT agent_id, title, task FROM subagents WHERE parent_session_id=? AND status='running' ORDER BY created_at", (parent_sid,))
        return [r for r in rows if r["agent_id"] in self.tasks and not self.tasks[r["agent_id"]].done()]

    def in_flight_lines(self, parent_sid: str) -> list[str]:
        """给模型看的在途清单：哪趟、在做什么（一行一趟；标题就是任务开头时不重复写）。"""
        out = []
        for r in self.in_flight(parent_sid):
            title, task = (r["title"] or "").strip(), " ".join((r["task"] or "").split())
            out.append((task if not title or task.startswith(title) else f"{title}：{task}")[:160])
        return out

    COLS = frozenset({"agent_id", "parent_session_id", "session_id", "depth", "title", "task", "status", "model", "result", "error", "created_at", "finished_at"})

    def put(self, row: dict) -> None:
        """记一行子任务（云浏览器任务也登记成子任务，交回给父会话）。row 的键只许是 COLS 里的列；created_at 不给就取现在。"""
        row = {"created_at": now(), **row}
        bad = set(row) - self.COLS
        if bad:
            raise ValueError(f"subagents 没有这些列：{sorted(bad)}")
        with self.db.write() as c:
            c.execute(f"INSERT INTO subagents({','.join(row)}) VALUES({','.join('?' * len(row))})", tuple(row.values()))

    def patch(self, aid: str, **cols) -> int:
        """改一行子任务的列（status / result / error / finished_at …，白名单同 put）。返回改到的行数。"""
        bad = set(cols) - self.COLS
        if bad or not cols:
            raise ValueError(f"subagents 不能改这些列：{sorted(bad) or '没给列'}")
        with self.db.write() as c:
            return c.execute(f"UPDATE subagents SET {', '.join(f'{k}=?' for k in cols)} WHERE agent_id=?", (*cols.values(), aid)).rowcount

    def mark_delivered(self, aid: str, delivered: bool = True) -> None:
        with self.db.write() as c:
            c.execute("UPDATE subagents SET delivered=? WHERE agent_id=?", (1 if delivered else 0, aid))

    def pending(self, parent_sid: str) -> bool:
        return bool(self.db.one("SELECT 1 AS x FROM subagents WHERE parent_session_id=? AND (status='running' OR delivered=0)", (parent_sid,)))

    def recover(self) -> dict:
        """pam serve 启动时调一次（要在事件循环里）：上次进程留下的 status='running' 行没有任务在跑，父会话会一直等（0.3.9.8：发版重启后调研子 agent 失联）。
        能续的在原子会话里接着跑一轮（历史都在库里），结果照常交回；续不了的记 failed「被重启打断」并交回父会话，由它告诉用户、可用 subagent.resume 续。
        不续的：浏览器任务行（窗口随进程没了）、父会话已归档、父会话那一轮已经没了（定时任务 / 工作流会话，或上一层子 agent 没续上）、已经自动续过 restart_resume_max 次、创建超过 restart_resume_max_age_s 的。
        太旧的和父会话已归档的只改状态不起交回回合（那个会话下一轮照常读到）；父会话已删的直接收掉。
        上次已结束、还没交回（delivered=0）的近期行也在这里补起一次交回。返回 {resumed, interrupted}（agent_id 列表）。"""
        from ...chat.session_store import VISIBLE_KINDS

        pol = design.policy("subagent")
        tries, max_age = int(pol.get("restart_resume_max", 1)), float(pol.get("restart_resume_max_age_s", 7200))
        t_now, resumed, interrupted, ready = now(), [], [], []
        # 上次已结束没交回的：父会话当时在跑（等下一步读）或进程在交回前退出，重启后没人再触发
        for r in self.db.all("SELECT DISTINCT parent_session_id AS sid FROM subagents WHERE status!='running' AND delivered=0 AND created_at>=?", (t_now - max_age,)):
            ready.append(r["sid"])
        rows = self.db.all("SELECT * FROM subagents WHERE status='running' ORDER BY depth, created_at")  # 从外到内：上一层续上了，下一层才续
        for row in rows:
            aid, sid, parent = row["agent_id"], row["session_id"], row["parent_session_id"]
            if aid in self.tasks and not self.tasks[aid].done():
                continue
            try:
                up = self.app.session_store.session(parent)
            except KeyError:  # 父会话已删：没有可交回的地方
                with self.db.write() as c:
                    c.execute("UPDATE subagents SET status='failed', error=?, delivered=1, finished_at=? WHERE agent_id=?", ("Familiar 重启时被打断，父会话已不在", t_now, aid))
                self._book(aid)
                interrupted.append(aid)
                continue
            try:
                ctx = self.app.session_store.session(sid)["context"]
            except KeyError:
                ctx = None
            fresh = t_now - float(row["created_at"] or 0) <= max_age
            if isinstance(ctx, dict) and ctx.get("sandbox"):  # 检视任务（T-141）：重启不接着跑，标 failed(restarted) 交回父会话，由它决定要不要重派
                error = "Familiar 重启时被打断（restarted）：检视任务不自动续跑，需要的话重新派一次"
                with self.db.write() as c:
                    c.execute("UPDATE subagents SET status='failed', error=?, delivered=0, finished_at=? WHERE agent_id=?", (error, t_now, aid))
                self._book(aid)
                self.bus.emit(SUBAGENTS_UPDATED, {"agent_id": aid, "parent_session_id": parent, "change": "finished", "status": "failed"})
                interrupted.append(aid)
                if fresh:
                    ready.append(parent)
                continue
            done = int(self.db.kv_get(f"subagent.restart_resume:{aid}") or 0)
            above = self.tasks.get(up["context"].get("agent_id") or "")
            # 父会话是可见会话（交回时另起回合）才续；上一层也是子 agent 的，它续上了（或本来就在跑）才续；定时任务 / 工作流那一轮已经没了，续了也没人收
            up_ok = up["kind"] in VISIBLE_KINDS or (up["kind"] == "subagent" and bool(above and not above.done()))
            parent_ctx = parent_from_record(ctx.get("parent")) if ctx is not None else None
            dispatch = ctx.get("agent_worker_dispatch") if isinstance(ctx, dict) else None
            if isinstance(dispatch, dict):
                if (
                    parent_ctx is not None
                    and ctx.get("agent_id") == aid
                    and not up["archived"]
                    and fresh
                    and up_ok
                    and isinstance(dispatch.get("target_node_id"), str)
                    and isinstance(dispatch.get("task_id"), str)
                ):
                    self._start_worker(
                        aid,
                        parent_ctx,
                        str(dispatch.get("instruction") or f"[子任务]\n{row['task']}"),
                        str(ctx.get("agent_type") or "general"),
                        [],
                        dispatch.get("project_id"),
                        dispatch["target_node_id"],
                    )
                    self.bus.emit(SUBAGENTS_UPDATED, {
                        "agent_id": aid,
                        "parent_session_id": parent,
                        "depth": row["depth"],
                        "change": "resumed",
                    })
                    resumed.append(aid)
                    continue
                error = i18n.t("subtask.interrupted", i18n.effective(self.app))
                with self.db.write() as c:
                    c.execute(
                        "UPDATE subagents SET status='failed', error=?, delivered=0, finished_at=? WHERE agent_id=?",
                        (error, t_now, aid),
                    )
                self._book(aid)
                interrupted.append(aid)
                if fresh:
                    ready.append(parent)
                continue
            if parent_ctx is not None and ctx.get("agent_id") == aid and not up["archived"] and fresh and done < tries and up_ok:
                self.db.kv_set(f"subagent.restart_resume:{aid}", str(done + 1))
                text = ("[子任务]\n刚才 Familiar 重启了，这个任务被打断了。已经查到、做完的都在上面，不要重做，接着把原来的任务做完，最后照常写结果交回。"
                        "结果未知的对外动作（发送、提交、付款这类）不要自动重做，在结果里写明停在哪一步。")
                from ...model import model_gate
                with model_gate.level(self.app.agent.recovery.resume_tier(sid)):  # 档位照被打断的那一轮（主动链路派的回第 3 档，他交办的回交办）：任务建出时带走这一档
                    self._start(aid, parent_ctx, text, {"restart_resume": True}, hidden=True)
                self.bus.emit(SUBAGENTS_UPDATED, {"agent_id": aid, "parent_session_id": parent, "depth": row["depth"], "change": "resumed"})
                resumed.append(aid)
                continue
            browser = ctx is None or ctx.get("agent_id") != aid
            error = ("Familiar 重启时被打断，浏览器窗口已关闭；需要的话重新派一次" if browser
                     else "Familiar 重启时被打断，没做完；已做的都在它的会话里，可以用 subagent.resume 接着做")
            with self.db.write() as c:
                c.execute("UPDATE subagents SET status='failed', error=?, delivered=0, finished_at=? WHERE agent_id=?", (error, t_now, aid))
            self._book(aid)
            self.bus.emit(SUBAGENTS_UPDATED, {"agent_id": aid, "parent_session_id": parent, "change": "finished", "status": "failed"})
            interrupted.append(aid)
            if fresh:
                ready.append(parent)
        for psid in dict.fromkeys(ready):
            try:
                if not self.app.session_store.session(psid)["archived"] and not self.app.agent.busy(psid):
                    self.app.agent.recovery.handoff_ready(psid)
            except KeyError:
                pass
        if resumed or interrupted:
            log.warning("subagents after restart: resumed %s, interrupted %s", resumed, interrupted)
        return {"resumed": resumed, "interrupted": interrupted}

    async def wait(self, parent_sid: str) -> None:
        ids = [r["agent_id"] for r in self.db.all("SELECT agent_id FROM subagents WHERE parent_session_id=? AND status='running'", (parent_sid,))]
        ts = [self.tasks[i] for i in ids if i in self.tasks]
        if ts:
            await asyncio.wait(ts)
        elif ids:  # 别的进程派的、本进程没有任务：标记失联，避免永等
            with self.db.write() as c:
                c.executemany("UPDATE subagents SET status='failed', reason_code='lost', error='进程已退出' WHERE agent_id=?", [(i,) for i in ids])
            for i in ids:
                self._book(i)

    def tree(self, root_sid: str, limit: int = 20) -> list[dict]:
        """root_sid 这个会话派出的子 agent，连同它们再往下派的，最近的在前（/subagents 用）。"""
        return self.db.all("WITH RECURSIVE t(sid) AS (SELECT ? UNION SELECT s.session_id FROM subagents s JOIN t ON s.parent_session_id=t.sid) "
                           "SELECT * FROM subagents WHERE parent_session_id IN (SELECT sid FROM t) ORDER BY created_at DESC LIMIT ?", (root_sid, limit))

    def list(self, parent_sid: str | None) -> list[dict]:
        if parent_sid:
            rows = self.db.all("SELECT a.agent_id, a.session_id, a.depth, a.title, a.status, a.delivered, a.result, a.error, a.created_at, a.finished_at,"
                               " a.parent_session_id, COALESCE(json_extract(s.context,'$.agent_type'),'general') AS agent_type"
                               " FROM subagents a LEFT JOIN sessions s ON s.session_id=a.session_id WHERE a.parent_session_id=? ORDER BY a.created_at DESC",
                               (parent_sid,))
            for r in rows:  # 名额满了在排队的：status 写 queued、带排在第几
                if r["status"] == "running" and (pos := self.position(r["agent_id"], parent_sid)):
                    r["status"], r["position"] = "queued", pos
            return rows
        return self.db.all("SELECT * FROM subagents ORDER BY created_at DESC LIMIT 20")


class SubagentSteerTarget:
    """本地子 agent：包 Subagents 的收件箱（steer）和 close（stop）；worker 任务运行中不可追加，不列在这里。"""
    kind = "subagent"

    def __init__(self, app: "App", row: dict):
        self.app = app
        self.row = row
        self.id = row["agent_id"]
        self.session_id = row["parent_session_id"]
        self.started_at = row.get("created_at") or 0.0

    def goal(self) -> str:
        return (self.row.get("task") or self.row.get("title") or "").strip()

    def progress(self) -> str:
        cur = self.app.db.one("SELECT status FROM subagents WHERE agent_id=?", (self.id,)) or self.row
        if cur["status"] == "running":
            pos = self.app.subagents.position(self.id, self.session_id)
            return f"queued（排在第 {pos} 个）" if pos else "running"
        return str(cur["status"])

    def asking(self) -> dict | None:
        return None

    async def steer(self, text: str, *, source_message_id: str | None = None) -> str:  # default-ok: None = 调用方没有来源用户消息，只存收件箱正文
        row = self.app.db.one("SELECT * FROM subagents WHERE agent_id=?", (self.id,))
        if not row or row["status"] != "running":
            return task_steer.NEXT_TURN
        if self.app.subagents._worker_dispatch(row):
            return task_steer.REJECTED
        message = (text or "").strip()
        if not message:
            return task_steer.REJECTED
        self.app.subagents._append_inbox(row, message, source_message_id)
        return task_steer.QUEUED

    async def stop(self, why: str) -> dict:
        ctx = ToolContext(session_id=self.session_id, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
        return self.app.subagents.close(ctx, self.id, why or "")


def _steer_targets(app: "App", sid: str) -> list[SubagentSteerTarget]:
    """task_steer 的子任务来源：这个会话在途、能收补充指示的本地子 agent（worker 任务运行中不可追加，不算）。"""
    sub = getattr(app, "subagents", None)
    if sub is None:
        return []
    mgr = getattr(app, "_browser_manager", None)
    browser_aids = {getattr(e, "agent_id", None) for e in (mgr.entries.values() if mgr else ())}
    out: list[SubagentSteerTarget] = []
    for r in sub.in_flight(sid):
        row = sub.db.one("SELECT * FROM subagents WHERE agent_id=?", (r["agent_id"],))
        if not row or row["agent_id"] in browser_aids:
            continue
        if (row.get("title") or "").startswith("浏览器任务 · ") or sub._worker_dispatch(row):
            continue
        out.append(SubagentSteerTarget(app, row))
    return out


task_steer.register("subagent", _steer_targets)


class HandoffSource(handoff.Source):
    """交回来源：子任务（浏览器任务的结果也记在 subagents 表里，走这一家）。三个方法原样包 Subagents 的，不改怎么存、怎么判断未交回。"""

    kind = "subagent"

    def __init__(self, app: "App") -> None:
        self.app = app

    def undelivered(self, sid: str) -> list[dict]:
        return self.app.subagents.undelivered(sid)

    def text(self, item: dict) -> str:
        return self.app.subagents.handoff_text(item)

    def item_id(self, item: dict) -> str:
        return item["agent_id"]

    def finished_at(self, item: dict) -> float | None:
        return item.get("finished_at")

    def mark(self, item_id: str, delivered: bool = True) -> None:
        self.app.subagents.mark_delivered(item_id, delivered)

    def tier(self, item: dict) -> int | None:
        return self.app.agent.recovery.sub_tier(item)

    def ref(self, item: dict) -> tuple[str, bool] | None:
        return f"sub:{item['agent_id']}", item["status"] != "succeeded"
