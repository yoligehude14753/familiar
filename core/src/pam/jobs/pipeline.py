# 后台管线统一骨架（逆向 E0/G4）：代码取窗口 → 无新信号直接结束（gate）→ 唯一 writer 步 → 独立 judge → 最多修一次 → 代码校验后写盘。
# 模型步骤按 schema 交结构化结果（json_schema 约束输出或 pam.finish_step 工具，按模型配置；可选 no_change）；每个 run / step 记进 workflow_runs / workflow_steps。
# 用法：
#   wf = Workflow(app, "ideas", trigger="manual")
#   wf.code("allocate", {...})
#   out = await wf.model("plan", role="ideas_writer", llm_kind="ideas.write", task=prompts.render("steps/ideas_plan", ...), schema={...})
#   llm_kind = 这一步在 LLM 任务配置层（llm_kinds.py）里是哪一种事：给了就每次现取 kind_cfg，用它的 model / temperature / max_tokens / timeout_s / retry / allowed_tools（空 = 沿用本函数现状）；不给 = 原样。
#   wf.end("ok", "生成 2 张")
# polite=True：每个模型步骤给用户前台让路——用户有看得见的回合在跑就先等（pam.background.wait_clear）；步骤跑到一半他开口，撤不撤由模型门按名额定。
#   同一块 GPU 上后台和聊天并发时首字会被拖到几十秒（首次体验实测：首屏后台写第一期动态时首字 31.9 s，不写时 4.8 s）。
from __future__ import annotations

from ..base.tool_api import ALLOW_ALL

import asyncio
import json
import logging
import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable

from ..base import locale as i18n, design, loop_contract
from ..base.loop_contract import LoopSignal, StepPlan, ToolCallRef, ToolResult
from ..store import ledger
from .. import prompts
from ..model import kind_call, llm_json, model_gate
from ..store.db import dumps, new_id, now
from ..store.events import WORKFLOW_UPDATED
from . import PROGRESS_WORKFLOWS, JobProgress, native, registry as R
from ..model.inline_calls import parse_pseudo_calls
from ..model.llm import LLMError, ToolCall
from ..model.llm_kinds import KindCfg, kind_cfg
from ..base.tool_api import ToolContext, canonical, wire_name

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.pipeline")
NO_CHANGE = "no_change"
RETRY_FALLBACK = "retry_fallback"  # workflow_steps.reason_code：这一次没交对、换回退模型重做，这一行记的是被放弃的那次
PIPELINE_RETRY = llm_json.Policy(max=1, feedback=True, switch_model=True)  # 现状：同一个模型带错误修 1 次，还不行换回退模型从头来一遍（那边也修 1 次）
FINISH = "pam.finish_step"
# 后台作业的 workflow：模型调用走 app.background.model_call(wait=False)——后台档的用户回合在跑就不调，抛 Yielded 由作业留到下一次；
# 调用方给了比后台靠前的档（事件判断）就不让，在模型门里排在当面那一轮后面（在途的撤不撤归模型门）
BACKGROUND_WORKFLOWS = {"proactive"}


# 进行中的 Workflow（run_id -> Workflow）：调用方捕获异常后用 fail_running() 收尾
ACTIVE: dict[str, "Workflow"] = {}


def wf_key(run_id: str) -> str:
    """这一整次管线在登记表里的 key（pipeline_step 类；调模型那一步的票是 pipe:<run_id>，两件不同）。"""
    return f"wf:{run_id}"


def _orphaned_here(wf: "Workflow") -> bool:
    """这个 Workflow 是不是调用方这一次运行留下、已经没人收尾的：建它的 asyncio 任务就是当前任务，或者那个任务已经结束
    （定时任务的 worker 跑在 run_child 开的子任务里，异常冒到 _perform 时子任务已结束，它自己再也走不到 end()）。
    同步建的（_owner 为 None，测试 / 脚本）只在当前也没有任务时算。别的运行还在跑的同名 Workflow 一律不碰。"""
    try:
        current = asyncio.current_task()
    except RuntimeError:
        current = None
    owner = wf._owner
    if owner is None:
        return current is None
    return owner is current or owner.done()


def fail_running(error: str, app: "App | None" = None) -> None:
    """调用方捕获异常后，把这一次运行开的、没走到 end() 的 Workflow 记成失败（按运行实例收，不按 workflow 名：
    以前一个 memory 运行报错会把同进程另一个在跑的 memory 一起收掉）。ACTIVE 是进程级的表：给了 app 就只收这个 app 的
    （别的 app 留下的、库已关的不碰，不然它们写库抛错会把这次调用方的收尾一起带断——同进程多个 app 只在测试里有）。"""
    for wf in [w for w in ACTIVE.values() if (app is None or w.app is app) and _orphaned_here(w)]:
        wf.fail(error)


def fail_stale_runs(db, summary: str = "interrupted", at: float | None = None, c=None) -> int:
    """上次进程退出时还记着 running 的 workflow_runs 一律收成失败（启动对账用；进程内在跑的走 fail_running）。c：已经在写事务里的连接。"""
    sql = "UPDATE workflow_runs SET status='failed', reason_code='interrupted', outcome='error', summary=?, finished_at=? WHERE status='running'"
    args = (summary, at if at is not None else now())
    if c is not None:
        return c.execute(sql, args).rowcount
    with db.write() as cx:
        return cx.execute(sql, args).rowcount


@dataclass
class _ModelStepState:
    loop: loop_contract.LoopContext
    tool_context: ToolContext
    privacy_scope: Any
    messages: list[dict] = field(default_factory=list)
    research_rounds: int = 0
    privacy_scrubbed: bool = False


class StepError(RuntimeError):
    """一步没做成。kind：失败的类别（模型调用失败时是 model_errors 里的类别，如 timeout / connect；不知道就是 None）——
    下游（比如没处理成的提示）看这个字段判断，不去匹配报错文字。"""

    def __init__(self, *args: Any, kind: str | None = None) -> None:
        super().__init__(*args)
        self.kind = kind


def validate(v: Any, schema: dict, path: str = "$") -> list[str]:
    """够用的 JSON Schema 子集：type / properties / required / items / enum / minimum / maximum / maxItems / minItems。"""
    errs: list[str] = []
    t = schema.get("type")
    types = {"object": dict, "array": list, "string": str, "boolean": bool, "integer": int, "number": (int, float)}
    if t == "null":
        return errs if v is None else [f"{path}: 类型应为 null，实际 {type(v).__name__}"]  # 以前非空值也放过，["string","null"] 这类联合类型就什么都收
    if isinstance(t, list):
        if not any(validate(v, {**schema, "type": x}, path) == [] for x in t):
            errs.append(f"{path}: 类型应为 {t}")
        return errs
    if t and t in types:
        ok = isinstance(v, types[t]) and not (t in ("integer", "number") and isinstance(v, bool))
        if not ok:
            return [f"{path}: 类型应为 {t}，实际 {type(v).__name__}"]
    if "enum" in schema and v not in schema["enum"]:
        errs.append(f"{path}: 取值应为 {schema['enum']}，实际 {v!r}")
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if "minimum" in schema and v < schema["minimum"]:
            errs.append(f"{path}: 不应小于 {schema['minimum']}")
        if "maximum" in schema and v > schema["maximum"]:
            errs.append(f"{path}: 不应大于 {schema['maximum']}")
    if isinstance(v, dict):
        for k in schema.get("required", []):
            if k not in v:
                errs.append(f"{path}.{k}: 缺少必填字段")
        for k, sub in (schema.get("properties") or {}).items():
            if k in v:
                errs += validate(v[k], sub, f"{path}.{k}")
    if isinstance(v, list):
        if "maxItems" in schema and len(v) > schema["maxItems"]:
            errs.append(f"{path}: 最多 {schema['maxItems']} 项")
        if "minItems" in schema and len(v) < schema["minItems"]:
            errs.append(f"{path}: 至少 {schema['minItems']} 项")
        if "items" in schema:
            for i, x in enumerate(v):
                errs += validate(x, schema["items"], f"{path}[{i}]")
    return errs


def coerce_shape(v: Any, schema: dict, pos: int | None = None, fill: bool = False, strict_decision: bool = False) -> Any:
    """模型交的形状和 schema 差一点（实测 Qwen/Strata 在「对象数组」上反复出现）：按 schema 做确定性的容错归一，所有管线的模型步骤共用（Workflow._check）。
    只做不丢信息、不编造内容的几种，其余原样返回交给 validate 报错再带错误重问：
    - 要对象交了字符串：字符串在必填枚举字段的取值里 → 填那个字段（verdict: "pass"）；否则必填字段全是字符串 → 当第一个必填字段的值、其余补空；
      剩下的必填整数字段在数组里时取它在数组中的位置（审稿 verdicts 按顺序对应被审的项）；
    - 要对象交了只有一个数组属性能接的列表 → 包回去；要数组交了单个对象 / 字符串 → 包成一项；要整数 / 数字交了数字字符串 → 转；
    - fill=True（审稿类步骤，漏判由调用方按各自的 fail-closed 规则处理）：必填的数组字段缺了 → 补空数组。
    - strict_decision=True（判官类步骤，见 _check 的 kind == "judge"，CORE-066）：上面「字符串 → 对象」的两条补全一律不补。
      判官的必填枚举字段就是它的结论（exit=quiet / done…、verdict=pass/fail…），模型只漏交一个词时把它补成合法取值，
      等于替模型拍了「这件事不用出声」的板：残缺输出被静默变成合法 quiet，用户永远看不到本该提醒的事。
      严格模式下字符串原样返回，交给 validate 报「类型应为 object」，走既有的带错误重问（重问一次再换回退模型）。
      只砍带枚举的那类对象：枚举字段就是「决定」；没有枚举的纯自由文本对象（如审稿结论里 failing[].reason 这种）
      补的是内容而不是决定，且下游按各自的 fail-closed 规则处理，容错照旧。数组缺省补空数组也不受影响——「没有内容」不是「决定」。
    pos：v 在父数组里的下标。"""
    t = schema.get("type")
    props = schema.get("properties") or {}
    if t == "object":
        if isinstance(v, list):
            arrays = [k for k, x in props.items() if x.get("type") == "array"]
            if len(arrays) == 1:
                v = {arrays[0]: v}
        elif isinstance(v, str):
            req = [k for k in (schema.get("required") or list(props)) if k != "next_step_handoff"]
            if strict_decision and any((props.get(k) or {}).get("enum") for k in req):
                return v  # 这个对象里有「决定」字段（枚举）：不许用一个词把它补成合法结论
            ints = [k for k in req if (props.get(k) or {}).get("type") == "integer"]
            strs = [k for k in req if (props.get(k) or {}).get("type") == "string"]
            enum_hit = [k for k in strs if v in ((props.get(k) or {}).get("enum") or [])]
            if req and enum_hit and len(ints) + len(strs) == len(req) and (not ints or (pos is not None and len(ints) == 1)):
                out = {k: "" for k in strs}
                out[enum_hit[0]] = v
                if ints:
                    out[ints[0]] = pos
                return out
            if req and len(strs) == len(req) and not any((props[k]).get("enum") for k in req[:1]):
                return {**{k: "" for k in req}, req[0]: v}
            return v
        if isinstance(v, dict):
            if fill:
                for k in schema.get("required") or []:
                    if k not in v and (props.get(k) or {}).get("type") == "array":
                        v[k] = []
            for k, sub in props.items():
                if k in v:
                    v[k] = coerce_shape(v[k], sub, fill=fill, strict_decision=strict_decision)
        return v
    if t == "array" and "items" in schema:
        it = schema["items"]
        if isinstance(v, (dict, str)):
            v = [v]
        if isinstance(v, list):
            v[:] = [coerce_shape(x, it, pos=i, fill=fill, strict_decision=strict_decision) for i, x in enumerate(v)]
        return v
    if t in ("integer", "number") and isinstance(v, str):
        try:
            n = float(v.strip())
        except ValueError:
            return v
        if not math.isfinite(n):  # "NaN" / "inf"：int() 会抛，整步崩；原样交给 validate 报类型不对
            return v
        return int(n) if t == "integer" and n == int(n) else n if t == "number" else v
    return v


def unwrap(data: Any) -> Any:
    """接受 Muse 式信封（H1：output 与 no_change 二选一，可带 next_step_handoff）和本项目的平铺写法，统一成平铺 dict。"""
    if not isinstance(data, dict):
        return data
    keys = set(data) - {"next_step_handoff"}
    if "no_change" in data and keys <= {"no_change", "outcome", "reason"} and data.get("no_change") not in (False, None):
        return {"outcome": NO_CHANGE, "reason": data["no_change"] if isinstance(data["no_change"], str) else data.get("reason", ""),
                **({"next_step_handoff": data["next_step_handoff"]} if data.get("next_step_handoff") else {})}
    if isinstance(data.get("output"), dict) and keys <= {"output", "outcome"}:
        return {**data["output"], **({"next_step_handoff": data["next_step_handoff"]} if data.get("next_step_handoff") else {})}
    return data


def skeleton(schema: dict, depth: int = 0) -> Any:
    """按 schema 生成一个示意结构，给修复提示用。"""
    t = schema.get("type")
    if isinstance(t, list):
        t = t[0]
    if t == "object" and depth < 3:
        return {k: skeleton(v, depth + 1) for k, v in (schema.get("properties") or {}).items() if k != "next_step_handoff"}
    if t == "array":
        return [skeleton(schema.get("items") or {"type": "string"}, depth + 1)]
    if "enum" in schema:
        return "|".join(map(str, schema["enum"]))
    return {"integer": 1, "number": 1, "boolean": True}.get(t, "...")


def wrap_bare_list(data: Any, schema: dict) -> Any:
    """模型把唯一的数组字段直接交成裸列表（实测 Qwen 偶发）：schema 恰有一个 array 属性时包回去。"""
    if isinstance(data, dict) and set(data) == {"_value"}:
        data = data["_value"]
    if isinstance(data, list):
        arrays = [k for k, v in (schema.get("properties") or {}).items() if v.get("type") == "array"]
        if len(arrays) == 1:
            return {arrays[0]: data}
    return data


def finish_tool(schema: dict, allow_no_change: bool) -> dict:
    params = json.loads(json.dumps(schema))
    params.setdefault("properties", {})["next_step_handoff"] = {"type": "string", "description": "可选：后面步骤需要知道、但不属于本步结果的话"}
    if allow_no_change:
        params.setdefault("properties", {})["outcome"] = {"type": "string", "enum": ["result", NO_CHANGE],
                                                          "description": "确实没有可做的变化时填 no_change，此时其他字段可省略"}
        params["required"] = []  # no_change 时不要求其他字段；result 时代码按原 schema 校验
    desc = "交付本步骤的结构化结果。这是唯一算数的交付方式。" + ("没有变化时交 outcome=no_change。" if allow_no_change else "")
    return {"type": "function", "function": {"name": wire_name(FINISH), "description": f"[{FINISH}] {desc}", "parameters": params}}


def obj(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required if required is not None else list(props)}


S = {"type": "string"}
I15 = {"type": "integer", "minimum": 1, "maximum": 5}
YIELD_POLL_S = 0.25   # polite 步骤多久看一次用户前台（累计让路上限在 goals.toml background.polite_max_wait_s）


def pipeline_limits(app: "App") -> tuple[float, float]:
    """(单步上限, 整次运行上限)秒，读 policies/goals.toml [pipeline]；0 = 不限。"""
    p = design.policy("goals")
    big = 10 ** 9
    return float(p.get("pipeline.step_timeout_s", 1800.0)) or big, float(p.get("pipeline.run_timeout_s", 7200.0)) or big


def reap_overdue(app: "App", at: float | None = None) -> int:
    """后台管线统一的超时回收（调度器每拍调一次，loop、定时任务、事件触发的管线共用）：进程里还记着在跑、却已超过 pipeline.run_timeout_s 的 Workflow
    记成 failed(reason_code=timeout)，并叫停跑它的任务（卡在不归 wf.model 管的地方时）。返回回收了几个。"""
    limit = pipeline_limits(app)[1]
    n = 0
    for wf in [w for w in ACTIVE.values() if w.app is app and not w._stopping and w.clock.active() > limit]:
        wf._stopping = True
        owner = wf._owner
        if owner is not None and not owner.done():
            owner.add_done_callback(lambda _t, w=wf: w.fail("实际执行超时，执行体已结束", reason="timeout"))
            owner.cancel()
        else:
            wf.fail("实际执行超时，执行体已结束", reason="timeout")
        n += 1
    return n


class Workflow:
    def __init__(self, app: "App", workflow: str, trigger: str = "manual", polite: bool = False, tier: int | None = None,
                 background: bool | None = None):
        """background：这一次的模型调用走不走后台闸（app.background.model_call）；不给按 workflow 名（BACKGROUND_WORKFLOWS）定。"""
        self.app, self.db, self.bus = app, app.db, app.bus
        self.workflow = workflow
        self.trigger = trigger
        self._tier = tier
        self.background = workflow in BACKGROUND_WORKFLOWS if background is None else background
        self.polite = polite
        self._yielded = 0.0
        self.run_id = new_id("wf")
        self.steps: list[dict] = []
        with app.db.write() as c:
            c.execute("INSERT INTO workflow_runs(run_id,workflow,trigger,status,started_at) VALUES(?,?,?,?,?)",
                      (self.run_id, workflow, trigger, "running", now()))
        app.bus.emit(WORKFLOW_UPDATED, {"run_id": self.run_id, "workflow": workflow, "change": "started"})
        # 分阶段进度（job.progress）：job_id = run_id；只给用户会等的 workflow 发
        self.progress = JobProgress(app, self.run_id, workflow) if workflow in PROGRESS_WORKFLOWS else None
        self.started = now()
        from .run_clock import CLOCK, RunClock

        self.clock = RunClock(parent=CLOCK.get())
        self._stopping = False
        try:
            self._owner = asyncio.current_task()
        except RuntimeError:  # 同步建（测试 / 脚本）：没有事件循环
            self._owner = None
        # 跑这次管线的 asyncio 任务：超时回收时叫停它
        ACTIVE[self.run_id] = self
        native.put(app, "pipeline_step", wf_key(self.run_id), label=workflow, claims=[], tier=self.tier(), owner="familiar", stage=workflow)  # 登记表里这一整次的一行（只展示，不占名额：占名额的是下面调模型那一步的票）
        if self.progress:
            self.progress.stage("start")

    def _log(self, step: str, kind: str, status: str, output: Any = None, error: str | None = None, model: str | None = None, t0: float | None = None,
             reason_code: str = "") -> None:
        """记一步：status 只许统一词（succeeded / failed）；「没改动」「换回退模型重做」这类细分写 reason_code。"""
        out = output if isinstance(output, str) else dumps(output) if output is not None else None
        with self.db.write() as c:
            c.execute("INSERT INTO workflow_steps(run_id,step,kind,model,status,reason_code,output,error,started_at,finished_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (self.run_id, step, kind, model, status, reason_code or None, (out or "")[:8000], error, t0 or now(), now()))
        self.steps.append({"step": step, "kind": kind, "status": status, "model": model})
        if self.progress and reason_code != RETRY_FALLBACK:
            self.progress.step_done(step)

    def code(self, step: str, output: Any = None, status: str = "succeeded") -> Any:
        """代码步骤：只记录。"""
        self._log(step, "code", status, output)
        return output

    def _settle(self, status: str, outcome: str, summary: str, reason: str | None, progress_extra: dict) -> bool:
        """一次运行唯一的收尾：先从 ACTIVE 摘掉（摘不到 = 已经收过，直接返回 False），再写库、登记表收工、发事件、收进度条。
        end() / fail() 只是包装；进度条 finish 后关闭，之后的 _log 不会再发出 running。"""
        if ACTIVE.pop(self.run_id, None) is None:
            return False
        self.clock.finish()
        with self.db.write() as c:
            c.execute("UPDATE workflow_runs SET status=?, reason_code=?, outcome=?, summary=?, finished_at=? WHERE run_id=? AND status='running'",
                      (status, reason, outcome, summary[:2000], now(), self.run_id))
        native.end(self.app, "pipeline_step", wf_key(self.run_id), R.SUCCEEDED if status == "succeeded" else R.FAILED, (summary or outcome or "没做成")[:100])
        self.bus.emit(WORKFLOW_UPDATED, {"run_id": self.run_id, "workflow": self.workflow, "change": "finished", "outcome": outcome})
        if self.progress:
            self.progress.finish("done" if status == "succeeded" else "failed", **progress_extra)
        return True

    def fail(self, error: str, reason: str = "error") -> None:
        """管线抛异常没走到 end()：记失败并发 job.progress(failed)。重复调用无副作用。reason：workflow_runs.reason_code（error / timeout）。"""
        if self._stopping and self._owner is not None and not self._owner.done():
            return
        if self._settle("failed", "error", error, reason, {"error": error[:300]}):
            log.warning("workflow %s %s failed: %s", self.workflow, self.run_id, error[:300])

    def end(self, outcome: str, summary: str = "", status: str = "succeeded") -> dict:
        if self._stopping:
            return {"run_id": self.run_id, "workflow": self.workflow, "outcome": "error", "summary": "执行超时，停止中", "steps": len(self.steps)}
        result = {"run_id": self.run_id, "workflow": self.workflow, "outcome": outcome, "summary": summary, "steps": len(self.steps)}
        if not self._settle(status, outcome, summary, outcome if status == "failed" else None, {"outcome": outcome}):
            # 已经收过尾（超时回收 / fail 先收成失败了）：晚到的 end 不再把失败改回成功、不再发第二次事件
            log.info("workflow %s %s 已收尾，忽略晚到的 end(%s)", self.workflow, self.run_id, outcome)
            return {**result, "late": True}
        if status != "succeeded":
            log.warning("workflow %s %s ended %s outcome=%s", self.workflow, self.run_id, status, outcome)
        return result

    async def model(self, step: str, **kw: Any) -> dict:
        """模型步骤（参数见 _model）：先向任务闸门要一张票、做完还（纯脚本步骤 wf.code 不过这里）。"""
        from . import steps as jobs_steps

        from .run_clock import Overdue, run_child

        async def execute():
            ticket = await jobs_steps.enter(self.app, self, step)
            try:
                return await self._model(step, **kw)
            finally:
                jobs_steps.leave(self.app, ticket)

        cap = min(pipeline_limits(self.app)[0], max(pipeline_limits(self.app)[1] - self.clock.active(), 0.001))
        try:
            return await run_child(execute, cap, parent=self.clock)
        except Overdue:
            self._log(step, kw.get("kind", "writer"), "failed", None, error=f"active timeout {cap:g}s", t0=None, reason_code="timeout")
            raise StepError(f"{self.workflow}/{step} 超时（实际执行 {cap:g} 秒没有结果）") from None

    def _trust_no_record(self) -> bool:
        return self.workflow in {
            "memory", "memory_flush", "memory_portrait", "about_you",
            "relationships", "proactive", "ingest_summarize", "diary",
        }

    async def _model(self, step: str, *, role: str, task: str, schema: dict, allow_no_change: bool = False,
                    tools: list[str] | None = None, max_tool_rounds: int = 4, kind: str = "writer",
                    tool_gate: Callable[[str, dict], str | None] | None = None, images: list[dict] | None = None, no_share: bool = False,
                    allow_cloud_images: Callable[[], bool] | None = None,
                    retry: Any = None, llm_kind: str | None = None) -> dict:
        """模型步骤：系统提示 = pipeline_step 块集 + 本步任务；按 schema 交结构化结果，形状不对带错误重问一次。
        交付方式按模型（cfg.structured_output）：
        - json_schema：研究工具轮（tool_choice=required，可直接调 finish_step）结束后，单独一次 response_format=json_schema 约束输出；
        - tool：调 pam.finish_step（研究轮用完后 tool_choice 指名 finish_step）。
        两次都交不对：换 kind_call.switch_target 选的回退模型（kind 配置的 fallback ＞ 角色链上带可用来源的下一个）用 retry_temperature 继续已有研究与剩余预算，每次切换记一行 retry_fallback；没有可换的就不换。
        返回 dict；no_change 时返回 {"outcome": "no_change"}。tools 给研究步骤用（只读工具）。
        tool_gate(显示名, 参数)：每个研究调用执行前问一次，返回拒绝理由时不执行，理由作为工具结果交回模型（巡检的搜索门槛）。
        images：OpenAI image_url 内容块（读图步骤用，ingest/images.py）；调用方自己先确认这个角色的模型能收图。
        no_share：这一步不许走朋友分享的来源（读图：图和图上的字不发给别人的机器），回落时也滤掉。
        retry：KindCfg.retry（形状重问；没给 = 现状）。重问几次 / 带不带错误 / 换不换回退模型都按 pam.llm_json.policy 读它，默认 = 重问 1 次、带错误、再换回退模型。给了 llm_kind 而没给 retry 时用 kind 配置里的 retry。
        llm_kind：LLM 任务配置层的 kind 名（docs/design/llm-kinds.md）。给了就在这里现取一次配置（热更新），各项空 = 沿用现状：
          model 非空 = 这一步固定用它（空 = 照旧 cfg.model_for(role)，不显式传）；params.temperature / max_tokens 进每次请求（temperature 只管首次，重做仍是 retry_temperature）；
          params.timeout_s 给每一次模型请求包超时；retry 见上（backoff_s 只在同一个模型带错误重问前睡，之后翻倍；换回退模型前不睡）；
          allowed_tools 非 None 时只收窄本步的研究工具（取交集，不会给调用点没给的工具）。这里的重做因「形状不对」而起，只读 retry（形状重问），不读 call_retry（整次调用重试）。"""
        app = self.app
        t0 = now()
        from ..mem import privacy_scope

        # 所有辅助管线（memory/alignment/relationships/portrait/about_you/studying/quiet_moment…）共用的唯一模型输入边界：
        # 一次任务读一份策略快照，按句剔除命中已遗忘 / 屏蔽目录 / 围栏的内容；策略读坏直接抛出（fail closed），不发请求。
        scope = privacy_scope.load(app)
        task = scope.sanitize_text(task, protect_no_record=self._trust_no_record()) if isinstance(task, str) else task
        if images:
            images = scope.scrub_images(images)
        if self.progress:
            self.progress.stage(step)  # 模型步骤动辄几十秒：开始就告诉端“正在撰写”
        kcfg = kind_cfg(app, llm_kind) if llm_kind else None
        if kcfg is not None:
            if kcfg.role and kcfg.role != role:
                log.warning("workflow %s 步骤 %s：调用点的 role=%s 与 kind %s 登记的 role=%s 不一致，按登记的走", self.workflow, step, role, llm_kind, kcfg.role)
            role = kcfg.role or role
            if tools and kcfg.allowed_tools is not None:
                ok = set(kcfg.allowed_tools)
                tools = [t for t in tools if ok & {t, app.tools.display(t), canonical(t)}]
        primary = (kcfg.model if kcfg is not None else "") or app.cfg.model_for(role)
        pol = llm_json.policy(retry if retry is not None else (kcfg.retry if kcfg is not None else None), PIPELINE_RETRY)
        plan: list[tuple[str | None, float | None]] = [(None, kcfg.params.temperature if kcfg is not None else None)]
        if pol.switch_model and pol.max >= 1:
            fb = kind_call.switch_target(app, kcfg or KindCfg(role=role), role, primary)
            if fb:
                plan.append((fb, app.cfg.retry_temperature))
        last_errs: list[str] = []
        # Research is budgeted once per step; each model has its configured delivery retries
        # and may make one transition from an empty research response to structured delivery.
        state = _ModelStepState(loop_contract.LoopContext(
            loop_contract.WORKFLOW_OWNER, self.run_id,
            max(0, max_tool_rounds) + len(plan) * (max(0, pol.max) + 2)),
            ToolContext(session_id=f"wf:{self.run_id}", origin="workflow", audience="worker", turn_id=self.run_id, allow=ALLOW_ALL),
            privacy_scope=scope)  # 本任务的策略快照：研究工具结果 / 每一轮外发消息都用它，不能再绕过去
        state.privacy_scrubbed = True  # task / images 已在 _model 按本任务策略快照清洗过（直接调 _attempt 时由它自己洗）
        for i, (mdl, temp) in enumerate(plan):
            with model_gate.level(self.tier()), model_gate.job(self.workflow):
                data, errs, used = await self._run_polite(lambda m=mdl or primary, t=temp: self._attempt(
                    step, role, task, schema, allow_no_change, tools, max_tool_rounds, m, t, state, tool_gate, images, no_share, pol, kcfg, kind,
                    allow_cloud_images=allow_cloud_images))
            if not errs:
                self._log(step, kind, "succeeded", data, model=used + (f" (retry {i}, T={temp})" if i else ""), t0=t0,
                          reason_code="no_change" if data.get("outcome") == NO_CHANGE else "")
                return data
            last_errs = errs
            if i + 1 < len(plan):
                self._log(step, kind, "failed", data, error="; ".join(errs)[:1000], model=used, t0=t0, reason_code=RETRY_FALLBACK)
        self._log(step, kind, "failed", None, error="; ".join(last_errs)[:1000], model=primary, t0=t0, reason_code="schema")
        log.warning("workflow %s %s step %s failed (model %s): %s", self.workflow, self.run_id, step, primary, "; ".join(last_errs)[:300])
        raise StepError(f"{self.workflow}/{step} 输出不符合 schema：{'; '.join(last_errs)[:300]}")

    def tier(self) -> int:
        """管线在模型门排第几档：调用方给了 tier 就照它；用户点的（manual）算交办；压缩前的记忆冲洗在用户那一轮里跑，跟着那一轮；其余是后台整理。"""
        if self._tier is not None:
            return self._tier
        if self.trigger == "compaction":
            return model_gate.guess("chat")
        return model_gate.DELEGATED if self.trigger == "manual" else model_gate.IDLE

    async def _run_polite(self, attempt: Callable[[], Any]) -> Any:
        """polite 时：用户回合在跑就先等（经后台闸 wait_clear，累计最多 goals.toml background.polite_max_wait_s，不把后台饿死）。
        进行中他开口不在这里撤：撤不撤只由模型门定（名额满了才撤后台档、撤下的排回原位重做）。不 polite 直接跑。"""
        cap = float(design.policy("goals").get("background.polite_max_wait_s", 600))
        if self.polite and self._yielded < cap:
            t0 = asyncio.get_running_loop().time()
            from .run_clock import waiting_resource

            with waiting_resource():
                await self.app.background.wait_clear(max_wait=cap - self._yielded, poll=YIELD_POLL_S)
            self._yielded += asyncio.get_running_loop().time() - t0
        return await attempt()

    def _check(self, data: Any, schema: dict, allow_no_change: bool, kind: str = "writer") -> tuple[Any, list[str]]:
        """(归一后的结果, 校验错误)。errs 空 = 这一步交对了。
        归一后的值必须一起交回去给调用方：coerce_shape 会造新对象（字符串 → 对象、对象 → 数组、数字字符串 → 整数），
        只把 errs 交回去、调用方继续用没归一的 data，下游就是在 str / dict 上做对象访问
        （AttributeError: 'str' object has no attribute 'get'），真正的校验信息反被这层异常盖掉。"""
        if data is None:
            return None, ["没有交出结果（既没调 pam.finish_step，也没有可解析的 JSON）"]
        if isinstance(data, dict) and data.get("outcome") == NO_CHANGE and allow_no_change:
            return data, []
        if isinstance(data, dict) and data.get("outcome") == "result":
            data.pop("outcome")
        # TODO(R3)：coerce_shape 目前只在这一个入口；后续应上移到 kind_call（llm_json 重问、结构化输出、phone pay_facts 同样受益），
        # 并带「被容错次数/模型」指标与棘轮计数。本次不改 kind_call。
        # 判官类步骤（kind="judge"）按严格模式归一（CORE-066）：判官的 enum 必填字段就是它的结论，
        # 模型只交一个词（"quiet"）时不许把结论替它补出来——那样残缺输出会静默变成合法 quiet，
        # 本该提醒的事永远不出声；严格模式让它落成校验错误，走既有的带错误重问。写手步骤照旧容错。
        cp = kind == "judge"
        coerced = coerce_shape(data, schema, fill=cp, strict_decision=cp)
        return coerced, validate(coerced, schema)

    def _allowed(self, name: str, args: dict, allowed: set[str]) -> bool:
        """研究工具调用是否在本步 tools= 里：按显示名比（file{action:read} -> file.read），写工具名放整组；新旧名都认。"""
        t = self.app.tools.get(name, args)
        if t is None:
            return False
        return t.name in allowed or (t.base or t.name) in allowed

    async def _attempt(self, step: str, role: str, task: str, schema: dict, allow_no_change: bool, tools: list[str] | None,
                       max_tool_rounds: int, model: str, temperature: float | None, state: _ModelStepState,
                       tool_gate: Callable[[str, dict], str | None] | None = None, images: list[dict] | None = None,
                       no_share: bool = False, pol: llm_json.Policy = PIPELINE_RETRY, kcfg: KindCfg | None = None, kind: str = "writer",
                       *, allow_cloud_images: Callable[[], bool] | None = None) -> tuple[Any, list[str], str]:
        """一次完整尝试（研究轮 + 交付 + 最多修一次）。返回 (data, errs, 实际模型)。"""
        app = self.app
        scope = getattr(state, "privacy_scope", None)
        if not getattr(state, "privacy_scrubbed", False) or scope is None:
            from ..mem import privacy_scope

            scope = privacy_scope.load(app)
            task = scope.sanitize_text(task, protect_no_record=self._trust_no_record()) if isinstance(task, str) else task
            if images:
                images = scope.scrub_images(images)
            state.privacy_scope = scope
            state.privacy_scrubbed = True
        # 能力由 kind 的 require 定（没给 kind 的步骤默认要求 json_schema）；选中的模型可能是 require 判断后换的，下面用 pl.model
        pl = await kind_call.plan(app, kcfg or KindCfg(role=role, require=("json_schema",)), role=role, schema=schema,
                                  model=None if model == app.cfg.model_for(role) else model)
        json_mode = pl.json_mode
        model = pl.model or model
        system = prompts.assemble("pipeline_step", {"workflow": self.workflow, "step": step, "task": task,
                                                    "pipeline_map": prompts.pipeline_map(self.workflow),
                                                    "example": json.dumps(skeleton(schema), ensure_ascii=False)[:1500],
                                                    "no_change_hint": "；确实没有可做的变化时交 {\"outcome\": \"no_change\", \"reason\": \"查过什么\"}" if allow_no_change else ""})
        system += "\n\n# 输出语言\n" + i18n.lang_instruction(i18n.effective(app))
        first = "开始这一步。" + ("需要查证就调用研究工具，查完调用 pam.finish_step。" if tools else
                                 ("直接输出本步结果的 JSON 对象。" if json_mode else "完成后调用 pam.finish_step。"))
        if not state.messages:
            state.messages.extend([{"role": "system", "content": system},
                                   {"role": "user", "content": [{"type": "text", "text": first}, *images] if images else first}])
        # Keep completed research across model changes; schema repair prompts belong to one attempt.
        msgs = list(state.messages)
        ftool = finish_tool(schema, allow_no_change)
        registry = app.tools
        extra = registry.openai_schemas(only=tools) if tools else []
        allowed = {registry.display(t) for t in tools or []} | {canonical(t) for t in tools or []}  # 显示名（file.read）和原写法都认，旧名解析到新显示名
        ctx = state.tool_context
        delivery_only = False
        used, rt = model, llm_json.Retrier(pol)
        # 角色的默认模型不显式传：传了 llm.candidates 会把它钉在第一位，朋友分享的来源就绕过后台的来源排序（S8 回归）
        kw: dict[str, Any] = {} if model == app.cfg.model_for(role) else {"model": model}
        if temperature is not None:
            kw["temperature"] = temperature
        if no_share:
            kw["no_share"] = True
        if images and allow_cloud_images is not None:
            kw["allow_cloud_images"] = allow_cloud_images
        if kcfg is not None and kcfg.params.max_tokens is not None:
            kw["max_tokens"] = kcfg.params.max_tokens  # kind 配置的最大输出（空 = 不传，同现状）

        def timed(coro):  # kind 配置的 timeout_s：每一次模型请求最多等多久（空 = 不包）
            return kind_call.with_timeout(kcfg, coro) if kcfg is not None else coro

        async def chat(m: list[dict], **more):
            # 管线没有会话：用量记 origin=pipeline、run_ref=工作流运行号（以前把 "wf:<运行号>" 当会话号写进 usage，线上约 77% 的行指向不存在的会话）
            # 出站统一边界：非系统消息一律 protect_no_record=False；仅受信任记忆写回管线的 system 提示允许保留 {{no_record}} 清单
            outbound = [
                scope.scrub_messages([msg], protect_no_record=(self._trust_no_record() and isinstance(msg, dict) and msg.get("role") == "system"))[0]
                for msg in m
            ]
            with ledger.scope(origin="pipeline", run_ref=f"wf:{self.run_id}", run_id=self.run_id, kind=kcfg.kind if kcfg is not None else None):
                if self.background:
                    return await app.background.model_call(lambda: timed(app.llm.chat(list(outbound), role=role, **kw, **more)), wait=False,
                                                           yield_user=self._tier is None or self._tier >= model_gate.IDLE)
                return await timed(app.llm.chat(outbound, role=role, **kw, **more))

        workflow = self

        class ResearchStep:
            async def before_step(hooks, loop):
                return LoopSignal.CONTINUE

            async def prepare(hooks, loop):
                hooks.researching = bool(extra) and not delivery_only and state.research_rounds < max_tool_rounds
                tools = [ftool, *extra] if hooks.researching else ([] if json_mode else [ftool])
                return StepPlan(msgs, tools, loop.budget_remaining, {"run_id": loop.state_key, "step": step})

            async def request(hooks, loop, plan):
                if json_mode and not plan.tools:
                    try:
                        # 实际调用的来源只支持工具交结果时（回退到了别的来源），llm 改用 finish_step 交，不带 json_schema
                        res = await chat(plan.messages, response_format=envelope_format(schema, allow_no_change),
                                         structured_tool=(ftool, {"type": "function", "function": {"name": wire_name(FINISH)}}))
                    except LLMError as e:
                        if e.status != 422:
                            raise
                        # 上游约束输出没过它自己的 JSON 校验（实测偶发）：本次不带 response_format，只要求输出 JSON，下面宽松解析 + schema 校验
                        res = await chat(plan.messages + [{"role": "user", "content": "只输出本步结果的 JSON 对象，不要任何别的文字。"}])
                else:
                    choice: str | dict = "required" if hooks.researching else {"type": "function", "function": {"name": wire_name(FINISH)}}
                    res = await chat(plan.messages, tools=plan.tools, tool_choice=choice)
                return res

            async def accept(hooks, loop, res):
                nonlocal delivery_only, used
                used = res.model or used
                calls = [(tc.id, tc.name, tc.arguments) for tc in res.tool_calls]
                if not calls and res.text and hooks.researching:  # 伪工具调用文本（<function=X>…）：只认本步允许的研究工具和 finish_step
                    calls = [(f"pseudo_{state.research_rounds}_{j}", n, json.dumps(a, ensure_ascii=False)) for j, (n, a) in enumerate(parse_pseudo_calls(res.text))
                             if _is_finish(n) or workflow._allowed(n, a, allowed)]
                fin = next((c for c in calls if registry.get(c[1]) is None and _is_finish(c[1])), None)
                research = [c for c in calls if c is not fin and workflow._allowed(c[1], _args(c[2]), allowed)]
                if fin is not None:
                    data = parse_result(fin[2], schema)
                elif research and hooks.researching:
                    state.research_rounds += 1
                    assistant = {"role": "assistant", "content": "", "tool_calls": [
                        {"id": cid, "type": "function", "function": {"name": n, "arguments": a}} for cid, n, a in research]}
                    msgs.append(assistant)
                    state.messages.append(assistant)
                    return [ToolCallRef(cid, name, args, request_id=res.request_id) for cid, name, args in research]
                else:
                    data = parse_result(res.text, schema) if res.text else None
                    if data is None and json_mode and hooks.researching:
                        delivery_only = True  # 本次模型尝试转入结构化交付，保留实际已用研究轮数
                        msgs.append({"role": "user", "content": "研究到此为止。现在只输出本步结果的 JSON 对象。"})
                        return LoopSignal.NEXT
                coerced, errs = workflow._check(data, schema, allow_no_change, kind)
                if not errs:
                    hooks.result = coerced, errs, used
                    return LoopSignal.DONE
                shown = res.text or (json.dumps(data, ensure_ascii=False) if data is not None else "")
                shape = json.dumps(skeleton(schema), ensure_ascii=False)
                tail = ("确实没有可交的就交 {\"outcome\": \"no_change\"}。" if allow_no_change else "") + ("请只输出这个 JSON 对象。" if json_mode else "请重新调用 pam.finish_step。")
                fix = await rt.again(errs, shown, lambda e: llm_json.schema_prompt(e, shape, tail))
                if fix is None:
                    hooks.result = data, errs, used
                    return LoopSignal.DONE
                if extra:
                    delivery_only = True  # 本次模型只修复交付格式，换模型仍可使用剩余研究轮数
                msgs.extend(fix)
                return LoopSignal.NEXT

            async def execute(hooks, loop, call):
                args = ToolCall(call.call_id, call.name, call.arguments).args()
                why = tool_gate(registry.display(call.name, args), args) if tool_gate else None
                if why:
                    return ToolResult(call.call_id, call.name, "error", json.dumps({"error": why}, ensure_ascii=False))
                out = await registry.execute(call.call_id, call.name, args, ctx, f"wf:{workflow.run_id}:{step}")
                return ToolResult(call.call_id, call.name, out["status"], out["content"])

            async def record_tool(hooks, loop, result):
                clean = scope.scrub_value(result.content)
                message = {"role": "tool", "tool_call_id": result.call_id, "content": clean}
                msgs.append(message)
                state.messages.append(message)

            async def after_tools(hooks, loop):
                return LoopSignal.NEXT

        hooks = ResearchStep()
        if await loop_contract.run_loop(hooks, state.loop) is not LoopSignal.DONE:
            raise StepError(f"{workflow.workflow}/{step} 步数预算耗尽")
        # run_loop leaves terminal responses uncounted; this step can continue with another model.
        state.loop.step_index += 1
        return hooks.result


def _args(raw: str) -> dict:
    try:
        v = json.loads(raw or "{}")
    except ValueError:
        return {}
    return v if isinstance(v, dict) else {}


def _is_finish(name: str) -> bool:
    return name.replace("__", ".").endswith("finish_step")


def parse_result(raw: str, schema: dict) -> Any:
    """宽松解析一段模型输出：JSON / 代码块包裹 / 前后带话 / 伪 finish_step 调用 / 信封 / 裸列表，统一成平铺 dict；认不出返回 None。"""
    v = llm_json.extract(raw)
    pseudo = [a for n, a in parse_pseudo_calls(raw) if _is_finish(n)]
    if pseudo and (v is None or (isinstance(v, dict) and _is_finish(str((v.get("function") or v).get("name", ""))))):
        v = pseudo[0]
    if v is None:
        return None
    return wrap_bare_list(unwrap(v), schema)


def envelope_format(schema: dict, allow_no_change: bool) -> dict:
    """response_format=json_schema：结果对象（+可选 next_step_handoff），允许 no_change 时与 {outcome: no_change, reason} 二选一。"""
    res = json.loads(json.dumps(schema))
    res.setdefault("properties", {})["next_step_handoff"] = {"type": "string"}
    if allow_no_change:
        nc = {"type": "object", "properties": {"outcome": {"type": "string", "enum": [NO_CHANGE]}, "reason": {"type": "string"}},
              "required": ["outcome", "reason"]}
        res = {"anyOf": [res, nc]}
    return {"type": "json_schema", "json_schema": {"name": "finish_step", "schema": res}}
