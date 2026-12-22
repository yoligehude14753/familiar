# 工作流的模型工具 workflow{action}（docs/design/collab.md §4.4，契约 D3：一个领域一个工具）：save/list/view/run/pause/resume/stop/runs。
# 只下发给主聊天、旁聊（子 agent 不能发起工作流）；懒加载组；模块关着由框架（owns.tools）不下发。旧名 workflow.status 等经 tool_aliases 指过来。
# 用法：register(reg)（app 装配时调一次）
from __future__ import annotations

from typing import TYPE_CHECKING

from ..base.tool_api import Action, action_tool
from . import Conflict, ScriptError

if TYPE_CHECKING:
    from ..tools import ToolRegistry

AUD = frozenset({"chat", "side"})
STR = {"type": "string"}
RUN_ID = {"type": "string", "description": "运行 id（workflow.run 返回的 run_id）"}
RUN_KEYS = ("run_id", "name", "status", "phase", "agents_done", "agents_total", "created_at")


def _err(e: Exception) -> dict:
    return {"error": str(e.args[0]) if isinstance(e, KeyError) and e.args else str(e)}


async def _run(app, ctx, a):
    try:
        r = await app.workflows.start(ctx.session_id, script=a.get("script") or None, name=a.get("name") or None, args=a.get("args"),
                                resume_from=a.get("resume_from") or None, ctx=ctx)
    except (ScriptError, ValueError, KeyError, Conflict) as e:
        return _err(e)
    note = {"queued": "已出确认卡，用户点「运行」后在后台跑。跑完会自动把结果交回给你，不要轮询 workflow.runs。",
            "running": "已在后台开始跑。跑完会自动把结果交回给你，不要轮询 workflow.runs。",
            "cancelled": "用户以前对这个工作流选过「始终拒绝」，这次没有运行。"}[r["status"]]
    return {"run_id": r["run_id"], "status": r["status"], "note": note}


async def _save(app, ctx, a):
    try:
        r = app.workflows.save(str(a.get("name") or ""), str(a.get("script") or ""))
    except (ScriptError, ValueError) as e:
        return _err(e)
    return {"name": r["name"], "path": r["path"], "agents_estimate": r["agents_estimate"], "args": r["args"]}


async def _list(app, ctx, a):
    w = app.workflows
    return {"saved": [{k: x[k] for k in ("name", "title", "description", "args", "agents_estimate", "last_run", "error")} for x in w.list_saved()],
            "recent_runs": [{k: v[k] for k in RUN_KEYS} for v in w.runs(limit=10, session_id=ctx.session_id)]}


async def _view(app, ctx, a):
    w, name = app.workflows, str(a.get("name") or "")
    try:
        script = w.read_saved(name)
    except (ValueError, KeyError) as e:
        return _err(e)
    x = next((x for x in w.list_saved() if x["name"] == name), None) or {}
    return {"name": name, "path": x.get("path"), "title": x.get("title"), "description": x.get("description"), "phases": x.get("phases"),
            "args": x.get("args"), "agents_estimate": x.get("agents_estimate"), "error": x.get("error"), "last_run": x.get("last_run"),
            "script": script}


async def _runs(app, ctx, a):
    rid = str(a.get("run_id") or "")
    if not rid:  # 不给 run_id：本会话最近的运行
        return {"runs": [{k: v[k] for k in RUN_KEYS} for v in app.workflows.runs(limit=int(a.get("limit") or 10), session_id=ctx.session_id)]}
    try:
        d = app.workflows.detail(rid)
    except KeyError as e:
        return _err(e)
    steps = [{k: s[k] for k in ("phase", "label", "status", "cached", "error")} for s in d["steps"]]
    return {**{k: d["run"][k] for k in ("run_id", "name", "status", "phase", "agents_done", "agents_total", "summary", "error")}, "steps": steps}


def _by_run(fn):
    async def h(app, ctx, a):
        try:
            v = fn(app.workflows, str(a.get("run_id") or ""))
        except (KeyError, Conflict) as e:
            return _err(e)
        return {"run_id": v["run_id"], "status": v["status"]}
    return h


def register(reg: "ToolRegistry") -> None:
    rid = {"run_id": RUN_ID}
    reg.register(action_tool("workflow", (
        "工作流：一段在后台跑的 Python 编排脚本，按 parallel / pipeline 派多个子 agent。只在用户这一轮明确要求用工作流 / 并行派几个 agent，"
        "或点了已存工作流、回话同意了你提的分法时 run；否则先说清打算怎么分、大约几个 agent，再用 widget.options 给他选项。跑完会自动把结果交回给你，不要轮询。"), {
        "save": Action(_save, {"name": STR, "script": STR}, ["name", "script"],
                       "把工作流脚本存成命名工作流（工作区 workflows/<name>.py），之后可以按名字跑。name 只用字母、数字、汉字、- 和 _"),
        "list": Action(_list, {}, [], "列出已存的工作流（名字、说明、参数、预计 agent 数）和本会话最近的运行"),
        "view": Action(_view, {"name": STR}, ["name"], "看一个已存工作流的脚本全文、参数和说明"),
        "run": Action(_run, {"script": STR, "name": STR, "args": {"type": "object"}, "resume_from": STR}, [],
                      "在后台跑一个工作流：给 script（全文）或 name（已存工作流），可带 args；resume_from = 上次的运行 id（续跑：没改过的 agent() 直接用上次的结果）。"
                      "调用后先出确认卡，立刻返回 run_id"),
        "pause": Action(_by_run(lambda w, r: w.pause(r)), rid, ["run_id"],
                        "暂停一次正在跑的运行：已派出的 agent 跑完，后面的 agent() 不再开始，直到 resume"),
        "resume": Action(_by_run(lambda w, r: w.unpause(r)), rid, ["run_id"], "继续一次暂停的运行"),
        "stop": Action(_by_run(lambda w, r: w.stop(r)), rid, ["run_id"], "停止一次正在跑、暂停中或等确认的运行"),
        "runs": Action(_runs, {**rid, "limit": {"type": "integer"}}, [],
                       "不给 run_id：列本会话最近的运行；给 run_id：看这次运行的状态和每个步骤。只在用户问起时用，不要用来轮询"),
    }, audiences=AUD, summary="工作流：写编排脚本在后台派多个子 agent 并行做事，可存名字复用、暂停/继续/停止、查看运行进度",
       read_only=("list", "view", "runs"), volatile=("runs",), approval="never"))
