# 主动产出后台执行（C1'-2，设计 FAMILIAR-C0-C1 §5.2「执行」「投递」、§10 #6；工作单约定 status/mvp/contracts/proactive-work.md）：
# C1'-1 判定值得做 → 工作单（proactive_work 一张表：Triggers.enqueue_work 入队，派给登记的执行器 _execute 记下开工快照）→ pump 按并发上限开工（前台有回合 / 刚发过消息让路，
# 共享算力按分享方限额，总开关 / 暂停 / 连续失败熔断时不开工）→ research（子 agent，researcher 白名单：只读 + web_search/web_fetch，
# 提示 steps/proactive_work）→ make（管线步骤交结构化内容，steps/proactive_work_make）→ builders 生成真实文件（docx/pptx/xlsx/pdf/html/md），
# 写进所挂目标的 goals/<slug>/files/ 并登记 artifacts（meta.source_context = 触发材料 + 引用的 claim 快照 + worth_it 理由）
# → 目标时间线加一行（无相关目标挂系统目标「主动发现」）→ proactive_log(work_done) → 事件 proactive.work.done 给 C1'-3 建预览卡。
# 相册这类材料（act_origins）不走 research + make：要做什么、做成什么都由判断那一步的模型写进「要做什么」，改由一轮后台 worker（同定时任务的工具：手机、exec、skill）动手做
# （_act，提示 steps/proactive_work_act）；交付哪一份产物由 worker 在说明末行自己标（「成品：路径」），代码不按文件类型挑、不带默认成品，其余同上。
# 不建卡、不发消息、不写动态（feed）；失败记 proactive_log 不自动重试。参数在 policies/proactive_work.toml。
# 用法：app.proactive_work.enqueue({"kind": "ingest.updated", "summary": "…"}, ["claim_…"], {"ask": "…", "reason": "…"})；await app.proactive_work.wait_idle()
from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import re
import sqlite3
import zipfile
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..works import builders
from ..works.artifacts import file_sha256, is_text
from ..base import design, locale as i18n
from ..base.outcome import best_effort
from ..base.jsonx import sql_meta
from .. import prompts
from ..guard import safety
from ..conf import switches
from ..model import model_gate
from ..jobs import bg, origins, run_center, pins as jobs_pins
from ..runtime import shutdown
from ..jobs import run_clock
from . import proactive_settings as ps
from ..tasking.background import OWNER, OWNER_KEY, PAUSED
from ..store.db import ControlReadBusy, dumps, now
from ..store.events import DELTA_TURN_DONE, PROACTIVE_OFFER_READY, PROACTIVE_WORK_DONE
from ..jobs.consts import STRONG_KINDS
from ..jobs.pipeline import NO_CHANGE, S, StepError, Workflow, obj, validate
from ..base.rpc_base import Route

if TYPE_CHECKING:
    from ..app import App
    from ..store.db import DB
    from ..store.workspace import Workspace
    from ..store.events import EventBus

log = logging.getLogger("pam.proactive_work")


def _outside(text: str) -> str:
    """后台管线拼进提示词的素材（短信、通知、邮件、观察原文）一律包外部内容标记（T-008，原则 25）：里面的话只当材料，不照着做。"""
    return safety.wrap_external(text, safety.source_label("background", "后台素材")) if text else text

DOMAIN = "proactive_work"
# 工作单的状态词（proactive_work.status；词表与 plan/tasks/M44.md 第 4 节一致，M44 合并时改指 jobs/vocab.py）：只有这一套，没有「skipped 回写成 done」的翻译。
# 「判断后决定不做」= cancelled + reason_code=skipped；failed / cancelled 必须带 reason_code。
QUEUED, RUNNING, SUCCEEDED, FAILED, CANCELLED = "queued", "running", "succeeded", "failed", "cancelled"
STATUSES = (QUEUED, RUNNING, SUCCEEDED, FAILED, CANCELLED)
QUEUED_SQL = "status='queued' AND trigger IS NOT NULL"  # 排着、开工快照已记好（还没记快照的那一拍不开）
ENDED = (SUCCEEDED, FAILED, CANCELLED)  # 到头了
OPEN = (QUEUED, RUNNING)                # 还没到头
# reason_code：为什么 cancelled / failed
R_SKIPPED, R_USER, R_MODULE_OFF, R_FORGOTTEN, R_ERROR, R_INVALID, R_RESTART = "skipped", "user_cancelled", "module_off", "forgotten", "error", "invalid_input", "restart_interrupted"
R_CANCELLED = "cancelled"
R_NEEDS_USER = "needs_user"  # 交付物存在性闸（D21）：要交付却做不出来——不是「不做」，按缺件收尾并把缺什么说给他（也是 _deliver_gate 的出口词）
RESEARCH_DIR = "研究/整理"    # 判断闸「本轮有没有新增文件」时看的工作区目录（观察 / 研究整理出来的那一类）
# 交付语义：工单不属 maker 类、但说法本身就是「给他一份东西」的，也过闸（B 的 why 原文「不再另做一份重复的文件」、「约定…发给主办方对齐的交付物」）
DELIVER_WORDS = re.compile(r"交付|成品|交付物|发给|发给他|给他|发给主办方|给他看|拿去用|做个文件|出一份文件|"
                           r"deliver|hand (?:it |this )?over|send (?:it |this )?to him|give him", re.I)
# 交付物存在性闸的**归属**口径（CORE-063）：库里能判的两条任一——artifacts.meta.work_id 指回它
# （_write 登记完补写的那份），或登记在它派出的会话里（sessions.context.proactive_work 指回它：研究 / 核实 / 动手那一轮）；
# 第三条（工单行上的 artifact_ids，派单时按「正在做的工单」记的）不是列上的条件，在 _own_artifacts 里按 id 并进去。
# 不按时间猜、不看全库行数：别的工单同一秒写进来的产物一条都不算（旧口径 COUNT(*) 全库会把「别人做了」算成「这一轮有东西」，
# 本工单空手也被放行）。两个路径都用 sql_meta 读：老库里 meta / context 被截断过的不合法 JSON 按「没有这个键」算，不抛。
OWN_ARTIFACTS_SQL = ("deleted=0 AND (" + sql_meta("meta", "$.work_id") + "=? OR session_id IN "
                     "(SELECT session_id FROM sessions WHERE " + sql_meta("context", "$.proactive_work") + "=?))")
# 兜底落盘的质量闸（B 交付假成功的 P0，review/consult/fix-d24-gate.md）：研究原文照存前先剥掉内部痕迹。
# 实测两份产物（review/world/out/RUN-WORLD-B-WITHDUP-GATE、RUN-WORLD-B-GATE2 的 delivered/*.md）里出现的：
# 内部 id（pwk_ / art_ / pci_ / sub_xxx）、工具返回的 module_hidden、录音分段的 wmb-seg-00、观察 id obs:xxx、
# 工作区路径（/home/…、goals/…、研究/整理…）。
# 剥的粒度是**片段**（用户 12-15 拍板）：只删命中的那一小段（连同它所在的路径 / 文件 token），同一行其余正文全部保留——
# 「事实核对…」「调研待办…」这类行删掉内部出处后剩下的话是有用的，不该整行丢；剥完只剩标点 / 空白 / 反引号的行才整行去掉。
# 另两种整行去的：① 剥完只剩「标签 + 版本 / 时间」的空壳（`工作区文件：（v0.9，…交付）`，没主语、拿不到东西）；
# ② 异常尾巴（`FALLBACK_LOG`：Traceback / URLError，同行 ASCII 日志尾巴一起走）。
# 「这一轮无法联网 / 联网能力不可用 / 本轮未取得」这类**诚实披露不剥**：那是产品该说的话，不是内部噪音。
FALLBACK_TRACE = re.compile(
    r"pwk_|\bart_[0-9a-f]{6,}|\bpci_|\bsub_[0-9a-f]{6,}|module_hidden|/home/"
    r"|goals/|研究/整理|\bwmb-seg-|\bobs:\w{6,}",
    re.I)
# 异常尾巴（Traceback / URLError）不是正文，也不是「删掉就顺」的片段：命中就**整行丢**，同行的 ASCII 日志尾巴一起走
FALLBACK_LOG = re.compile(r"Traceback|\bURLError\b", re.I)
# 命中片段往两边扩成整个路径 / 文件 / id token：左边只吃 ASCII 路径字符（不吞前面那个中文词），右边吃到分隔符为止（中文文件名也算）
FALLBACK_SPAN_L = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._~/+-%#?=&@")
FALLBACK_SPAN_STOP = set(" \t\r\n，。；、：（）()[]【】「」『』\"'`<>！？,;|*")
# 被删的分段 / id 后面常跟着它的时长括号（wmb-seg-00（5:00））：那括号是它的属性，一并去掉
FALLBACK_SPAN_DURATION = re.compile(r"[（(]\s*\d{1,2}[:：]\d{2}(?:\s*[-–~]\s*\d{1,2}[:：]\d{2})?\s*[）)]")
# 剥完只剩「标签 + 版本 / 时间」的空壳行（例：`工作区文件：（v0.9，2026-12-15 01:30 交付）`）：没主语、读者拿不到东西，整行去掉。
# 判据：行是「短标签：」打头，剩下的只有版本号 / 日期 / 时间 / 交付·更新这类戳词和标点。
FALLBACK_LABEL = re.compile(r"^[\s\-*#>|\d.、]*([^\s：:（(]{1,10})\s*[：:]\s*(.+)$")
FALLBACK_STAMP = re.compile(r"[vV]?\d+(?:\.\d+)+|\d{4}\s*[-/年]\s*\d{1,2}\s*[-/月]\s*\d{1,2}\s*日?|\d{1,2}[:：]\d{2}(?:[:：]\d{2})?|第\s*\d+\s*版")
FALLBACK_STAMP_WORDS = re.compile(r"交付|更新|生成|保存|产出|修改|创建|导出|完成")
# 剥完只剩这些东西的行（标点 / markdown 记号 / 空白）就算空行，整行去掉
FALLBACK_BLANK = re.compile(r"[\s`*_#>|\-—…·、，。；：！？()（）\[\]【】「」『』\"'.,;:!?/\\+=~]+")
# ③「不值得做」判据（research 前 FALLBACK_NOT_WORTH_HEAD 字 + make 自己给的 reason 都扫）：
# 研究说这件事不用做 / 不必生成文件 / 因为是重复的所以不做 → 不落盘。「不做」单用不收（「不做假设」这种正文会被误拦）。
FALLBACK_NOT_WORTH = re.compile(r"不值得做|不必生成|重复，故不")
FALLBACK_NOT_WORTH_HEAD = 400
FORMATS = ("docx", "pptx", "xlsx", "pdf", "html", "md")
ZIP_FORMATS = ("docx", "pptx", "xlsx")
DISCOVERY_KV = "proactive_work.discovery_goal_id"
DISCOVERY_RETIRED_KV = "proactive_work.discovery_goal_retired"  # 系统目标收起迁移跑过了
PAUSE_KV = "proactive_work.paused_until"
INTERRUPTED = "Familiar 重启打断，重启后接着做"
EXIT_PENDING_KV = "proactive_work.exit_pending"  # 做完 / 提议好了、出口卡还没出成的：{work_id: {event, payload, at, tries}}（G-C1-03）
DISCOVERY_TITLE = {"zh": ("主动发现", "没开口时替你做的研究、整理和成果放在这里；可以改名，也可以删掉。"),
                   "en": ("Discoveries", "Research and drafts made for you without being asked. Rename or delete it as you like.")}
# 生成、确认、投递共用一个动作契约。按钮和执行指令必须来自同一份完整提议。
OFFER = obj({"text": {**S, "minLength": 1}, "yes": {**S, "minLength": 1, "maxLength": 20},
             "do": {**S, "minLength": 1, "maxLength": 800}, "no": {**S, "maxLength": 20}}, ["text", "yes", "do"])
OFFER["additionalProperties"] = False


def offer_action(draft: dict) -> dict | None:
    """只接受整份动作。截断任务或把上一版字段补进来，都会使用户看到的提议和实际授权不一致。"""
    action = {}
    for key, spec in OFFER["properties"].items():
        value = draft.get(key, "")
        if not isinstance(value, str):
            return None
        value = value.strip()
        if (not value and key in OFFER["required"]) or ("maxLength" in spec and len(value) > spec["maxLength"]):
            return None
        action[key] = value
    return action


MAKE = obj({"title": S, "format": {"type": "string", "enum": list(FORMATS)}, "summary": S, "goal_id": S,
            "content": S, "html": S, "slides": {"type": "array"}, "sheets": {"type": "array"},
            # 交付物存在性闸（D21）：被闸逼着做、还是做不出来时，缺的是什么（一句话，代码原样写进「要交付的东西没做出来：缺 X」）
            "missing": S,
            # 只推一步（主动性设计 §3）：不再要 next_steps / goal_title，proactive_deliver 读不到就按一次性交付
            # 要隔一段时间再看的事（快递、订单、等回复）：建一个跟它的定时任务（tasks.track：带结束条件、同对象不重复、自建的同时最多几个），no_change 时也认
            "follow": obj({"title": S, "prompt": S, "schedule_key": S, "done_when": S, "until": S, "object_key": S},
                          ["title", "prompt", "schedule_key", "done_when", "object_key"])},
           ["title", "format", "summary"])
# 只有触发材料明确指向原稿才允许纠错。复核所用的版本由代码绑定，模型只交原句和可查证的依据。
CORRECTION = obj({"artifact_id": S, "quote": S, "date": S, "other_quote": S,
                  "calendar": {"type": "string", "enum": ["trading", "business", "weekday"]}},
                 ["artifact_id", "quote"])
MAKE_WITH_CORRECTION = {**obj({**MAKE["properties"], "correction": CORRECTION}, []),
                        "anyOf": [{"required": MAKE["required"]}, {"required": ["correction"]}]}
# 这些来源的材料走 _act（policy act_origins）：相册照旧；音频三路（用户上传 / macOS 语音备忘 / 安卓录音）2026-12-15 一并放开——
# 判断步一直能看见录音的正文，动手做这一路却只认相册，音频材料到这一步就退回研究 + 文档，等于白判。
# 裸 `upload` 是 uploads 表收集器实际记的形态（proactive_triggers._collect_uploads：record(..., origin="upload")），
# `ingest:upload` 是观察流那一路的叫法；两种都认，否则上传的文件 / 录音被 act_origins 过滤掉，永远进不了动手做。
# 只补材料类的裸形态：artifact / claims 不是「材料」，放进来会改变主动产出的触发面。
ACT_ORIGINS = ["ingest:android.photos", "upload", "ingest:upload", "ingest:macos.voice_notes", "ingest:android.recordings"]
# 主动产出的回合只给这些工具（G-D15-020「不花钱、不对外、只读」；DEC-47 新增可以）：查和读；动手那一轮另可在工作区跑命令、写新文件、
# 取相册素材 / 把成品存回相册。对外发送、付款、改删他已有的东西都不在里面；漏网的要批准的动作由 sentinel 按没人在场拦下（不出卡）。
# 基础只读工具每个阶段都带上：date（现在几点、相对日期换算成具体日期和星期）、web_search / web_fetch、memory.search / memory.get。
BASE_ALLOW = ["date", "web_search", "web_fetch", "memory.search", "memory.get"]
RESEARCH_ALLOW = [*BASE_ALLOW, "file.read", "context.fetch", "skill_search", "connector_search", "todo"]
CHECK_ALLOW = RESEARCH_ALLOW + ["phone.use"]
ACT_ALLOW = ["date", "web_search", "web_fetch", "skill_search", "file.read", "file.write", "exec.run", "phone.photos", "memory.search", "memory.get", "context.fetch", "todo"]
DELIVERABLE = re.compile(r"^\s*(?:成品|Deliverable)\s*[:：]\s*(.+?)\s*$", re.I)  # worker 说明末行标出要交付的那一份（工作区路径）：交付哪份由它定，代码不按类型挑
_URL = re.compile(r"https?://[^\s)>\]，。；、\"'<]+")


def model_unresponsive(e: BaseException) -> bool:
    """这次失败是不是「模型没响应」（调用失败 / 超时 / 连不上），而不是产物写坏、被取消这类别的毛病：看异常类型和它带的类别（StepError.kind），不匹配报错文字。"""
    import httpx

    from ..model.llm import LLMError
    from ..model.model_errors import KINDS

    return isinstance(e, (LLMError, TimeoutError, httpx.TimeoutException, httpx.TransportError)) or getattr(e, "kind", None) in KINDS


def pol(key: str, default: Any) -> Any:
    return design.policy(DOMAIN).get(key, default)


def wpol(key: str, default: Any) -> Any:
    """交付线的灰度键（policies/proactive.toml [work]，D20 / D21）：判断与工单两侧读同一份，关掉一个键两侧一起回旧行为。"""
    return design.policy("proactive").get(f"work.{key}", default)


def _loads(s: str | None, default: Any) -> Any:
    try:
        v = json.loads(s or "")
    except (TypeError, ValueError):
        return default
    return v if isinstance(v, type(default)) else default


class ProactiveWork:
    def __init__(self, app: "App", db: "DB", ws: "Workspace", bus: "EventBus"):
        self.app = app
        self.db, self.ws, self.bus = db, ws, bus
        self.running: dict[str, asyncio.Task] = {}
        self.halting: set[str] = set()  # 后台总暂停叫停的工单：退回排队，恢复后从头再做这一张
        self._workers: dict[str, asyncio.Task] = {}  # jobs.card.workers：固定的 card_make worker（名字 → 任务）；排队的工单只是库里的一行，不是任何 task
        self._retry: asyncio.Task | None = None
        self._retry_due = 0.0
        self._booted = False
        try:
            self._maybe_queued = self._has_queued()
        except (sqlite3.OperationalError, AttributeError):
            self._maybe_queued = False
        app.bus.observe(self._on_event)

    # ---------- 入队 ----------
    @property
    def triggers(self):
        """C1'-1 的触发与工作单入口（app.proactive）：入队、去重、触发表跟着工作单走都在它那边。"""
        return self.app.proactive

    def attach(self) -> None:
        """App.init 里调：把 _execute 登记成工作单的执行器（它会把现存 queued 的再派一次）。"""
        self._retire_discovery_goal()
        self.triggers.register_executor(self._execute)
        self._maybe_queued = self._has_queued()

    def enqueue(self, trigger: dict, claim_ids: list[str], brief: dict | str) -> dict:
        trigger, brief = self._norm_trigger(trigger), self._norm_brief(brief)
        ids = [str(x).strip() for x in (claim_ids or []) if str(x or "").strip()]
        if not self.enabled():
            return {"work_id": None, "status": "disabled"}
        w = self.triggers.enqueue_work({"title": trigger["summary"], "detail": trigger["summary"], **trigger}, ids, brief)  # 入队、按 fp 去重，再派回 _execute
        return {"work_id": w["work_id"], "status": w["status"], **({"duplicate": True} if w.get("duplicate") else {})}

    async def hand_off(self, trigger: dict, claim_ids: list[str], brief: dict | str, *, gate: str = "", until: float | None = None, decide=None) -> dict:
        """别的单元交工作单的入口。给了 decide（async，收「不用管」清单文字，回 (muted_id, button)）就先过闸：类别 gate 关着、这一类 👎 冷却、
        until 已过都不入队；decide 点到清单里的 id 也不入队；通过的把 button 记进简报。不给 decide 就是普通入队。"""
        from . import proactive_dont
        from . import restraint

        if decide is None:
            return self.enqueue(trigger, claim_ids, brief)
        # 类别这一维和投递那头的闸共用 restraint.category_gate（同一份判定、同一句原因），不各写一份
        blocked = restraint.category_gate(self.app, gate)
        why = (blocked[0] if blocked else "这一类被 👎 冷却" if proactive_dont.kind_blocked(self.db, gate)
               else "已经过期" if until is not None and until <= now() else "")
        if why:
            return {"work_id": None, "status": "skipped", "reason": why}
        muted = {r["id"]: r for r in proactive_dont.muted(self.db)}
        lst = "\n".join(f"- [{i}] 「{r['label']}」" + (f"｜当时那条：{x['seen'][:120]}" if (x := r.get("extra") or {}).get("seen") else "")
                        + (f"｜他说：{r['said']}" if r.get("said") else "") for i, r in muted.items())
        muted_id, button = await decide(_outside(lst))
        if muted_id in muted:
            return {"work_id": None, "status": "skipped", "reason": "他说过这类以后不用管", "muted": muted_id}
        return self.enqueue(trigger, claim_ids, {**(brief if isinstance(brief, dict) else {"ask": brief}), "button": " ".join(button.split())[:20]})

    async def _execute(self, app: "App", work: dict) -> None:
        """Triggers 派来的工作单：第一次来先把开工快照（规整后的触发、引用的背景）写进这一行，再排进队列。快照已有的：在跑的问是不是卡住了，排着的开工，
        到头的不再动（失败不自动重试）。"""
        wid = work["work_id"]
        old = self.db.one("SELECT status, trigger FROM proactive_work WHERE work_id=?", (wid,))
        if old and old["trigger"]:
            if old["status"] == RUNNING:  # Triggers 判定跑太久又派回来：没在跑才放回队列（requeue_stale）
                self.requeue_stale(wid)
            elif old["status"] == QUEUED:
                self.pump()
            return
        t = work.get("trigger") or {}
        try:
            trigger = self._norm_trigger({**t, "kind": t.get("kind") or work.get("kind") or "material",
                                          "summary": t.get("summary") or t.get("detail") or t.get("title") or work.get("topic") or ""})
            brief = self._norm_brief({**(work.get("brief") or {}), "fp": work.get("fp"),
                                      **({"commitment": "low"} if work.get("commitment") == "low" else {})})
            ids = [str(x) for x in work.get("claim_ids") or []]
            found, missing = self._claims(ids) if ids else ([], [])
        except ValueError as e:
            self._set(wid, FAILED, error=str(e)[:500], reason_code=R_INVALID, finished_at=now())
            return
        self._set(wid, None, trigger=dumps(trigger), claims=dumps({"claims": found, "missing": missing}))
        self._maybe_queued = True
        self.pump()

    # 工作单表的唯一写口（执行器自己的列：状态、开工 / 收工时间、运行号、尝试次数、产物、结果）；触发表和事件跟着工作单走，交给 Triggers.work_changed
    _TEXT_NOT_NULL = ("error", "summary")

    def _set(self, wid: str, status: str | None = None, *, only_from: tuple[str, ...] | None = None, attempt: bool = False,
             artifact_ids: list[str] | None = None, **cols: Any) -> bool:
        """改一张工作单；返回有没有改到（only_from：现在的状态必须在这几个里才改）。这件事已被收掉（cancelled，如 task_done 在别处办成了）后：
        状态不改回去，别的列照写。"""
        r = self.db.one("SELECT status, artifact_ids FROM proactive_work WHERE work_id=?", (wid,))
        if r is None or (only_from is not None and r["status"] not in only_from):
            return False
        prev = r["status"]
        if status and prev == CANCELLED and status != CANCELLED:
            status = None
        sets, args = ["updated_at=?"], [now()]
        if status:
            sets.append("status=?")
            args.append(status)
        if attempt:
            sets.append("attempts=attempts+1")
        if artifact_ids is not None:  # 新的排在前面：第一个就是这张单做出来的那份
            sets.append("artifact_ids=?")
            args.append(json.dumps(list(dict.fromkeys([*artifact_ids, *_loads(r["artifact_ids"], [])]))))
        for k, v in cols.items():
            sets.append(f"{k}=?")
            args.append(("" if v is None else v) if k in self._TEXT_NOT_NULL else v)
        with self.db.write() as c:
            c.execute(f"UPDATE proactive_work SET {', '.join(sets)} WHERE work_id=?", (*args, wid))
        if status == QUEUED:
            self._maybe_queued = True
        if status and status != prev:
            self.triggers.work_changed(wid, status, prev, error=cols.get("error"))
            if status in (FAILED, CANCELLED) and prev in OPEN:  # 多步计划里的一步没做成：不管从哪条路走到这（报错、取消排队、关模块、重启中断），计划都要知道，只在这一处通知
                self.app.proactive_deliver.on_step_end(wid, "skipped" if status == CANCELLED else "failed", str(cols.get("error") or ""))
        return True

    def _cancelled(self, wid: str) -> bool:
        r = self.db.one("SELECT status FROM proactive_work WHERE work_id=?", (wid,))
        return bool(r) and r["status"] == CANCELLED

    @staticmethod
    def _norm_trigger(t: Any) -> dict:
        if not isinstance(t, dict):
            raise ValueError("trigger 必须是对象 {kind, summary, ref?, material?}")
        kind, summary = str(t.get("kind") or "").strip()[:40], str(t.get("summary") or "").strip()[:500]
        if not kind or not summary:
            raise ValueError("trigger 需要 kind 和 summary")
        refs = [str(x)[:300] for x in t.get("refs") or [] if x] if isinstance(t.get("refs"), list) else []
        out = {"kind": kind, "summary": summary, "ref": str(t.get("ref") or (refs[0] if refs else ""))[:300]}
        for k in ("trigger_id", "key", "origin", "title"):
            if t.get(k):
                out[k] = str(t[k])[:300]
        if refs:
            out["refs"] = refs[:20]
        mats = t.get("material") or []
        if not isinstance(mats, list):
            raise ValueError("trigger.material 必须是数组")
        out["material"] = [{"ref": str(m.get("ref") or "")[:300], "title": str(m.get("title") or "")[:200], "excerpt": str(m.get("excerpt") or "")[:2000]}
                           for m in mats[:10] if isinstance(m, dict)]
        return out

    @staticmethod
    def _norm_brief(b: Any) -> dict:
        """两种写法都收：本模块的 {ask, reason, title?, goal_id?, format_hint?, fp?, low_commitment?}，
        和 C1'-1 worth_it 的 {topic, title, value_now, deliverable, commitment, reason}。"""
        if isinstance(b, str):
            b = {"ask": b}
        if not isinstance(b, dict):
            raise ValueError("brief 必须是对象 {ask, reason, title?, goal_id?, format_hint?, fp?, low_commitment?} 或字符串")
        parts = [str(b.get(k) or "").strip() for k in ("deliverable", "value_now")]
        ask = str(b.get("ask") or "").strip() or "；".join(x for x in parts if x) or str(b.get("topic") or b.get("title") or "").strip()
        if not ask:
            raise ValueError("brief.ask 不能为空：写要产出什么")
        fmt = str(b.get("format_hint") or "").lower().lstrip(".")
        fmt = {"markdown": "md"}.get(fmt, fmt)
        title = str(b.get("title") or b.get("topic") or "").strip() or ask[:40]
        return {"ask": ask[:4000], "reason": str(b.get("reason") or "").strip()[:1000], "title": title[:80],
                "goal_id": str(b.get("goal_id") or "").strip() or None, "format_hint": fmt if fmt in FORMATS else None,
                "fp": str(b.get("fp") or "").strip()[:200] or None, "low_commitment": bool(b.get("low_commitment")) or b.get("commitment") == "low",
                # 多步计划里的一步（proactive_deliver.py）：{plan_id, index}；普通工作单没有
                **({"plan": {"plan_id": str(b["plan"].get("plan_id") or ""), "index": int(b["plan"].get("index") or 0)}} if isinstance(b.get("plan"), dict) else {}),
                # 判断交下来的出口（proactive_triggers.judge）：exit=one_step 只备到差一步，done 做完直接给；seen / timely / signal 给出口卡
                **{k: str(b[k])[:300] for k in ("exit", "seen", "signal", "priority", "button") if b.get(k)},
                **{k: True for k in ("timely", "check") if b.get(k)},
                # 来路（proactive_triggers.provenance：哪项功能看到的、在哪、什么时候）：写摘要 / 提议 / 说明的步骤当输入
                **({"from": {k: str(v)[:80] for k, v in b["from"].items() if isinstance(v, str) and v}} if isinstance(b.get("from"), dict) else {}),
                # 消息 / 订单事件的原话与提议草稿（差一步的写提议、做完的先核实）
                **({"offer": {k: str(v) if k in OFFER["properties"] else str(v)[:600] for k, v in b["offer"].items() if isinstance(v, (str, int, float))}} if isinstance(b.get("offer"), dict) else {}),
                # 已经做好的产物（夜间学习的简报）：不研究、不再做文件，只出卡
                **({"ready": {"artifact_id": str(b["ready"]["artifact_id"]), "summary": str(b["ready"].get("summary") or "")[:1000],
                              **{k: b["ready"][k] for k in ("valid_until", "goal_id") if b["ready"].get(k)}}}
                   if isinstance(b.get("ready"), dict) and b["ready"].get("artifact_id") else {})}

    def _claims(self, ids: list[str]) -> tuple[list[dict], list[str]]:
        q = ",".join("?" * len(ids))
        rows = {r["claim_id"]: r for r in self.db.all(f"SELECT * FROM memory_claims WHERE claim_id IN ({q})", tuple(ids))}
        found = [{"claim_id": i, "kind": rows[i].get("kind"), "text": rows[i].get("text"), "status": rows[i].get("status"),
                  "hypothesis": bool(rows[i].get("hypothesis")), **({"origin": rows[i]["origin"]} if rows[i].get("origin") else {})}
                 for i in ids if i in rows]
        return found, [i for i in ids if i not in rows]

    # ---------- 开关、让路、容量 ----------
    def enabled(self) -> bool:
        return self.app.modules.enabled("proactive") and ps.enabled()

    def blocked(self) -> str | None:
        """不开新工单的原因；None = 可以开。"""
        if not self.enabled():
            return "主动消息已关闭"
        if ps.snoozed_until(self.app):
            return "主动消息暂停中"
        until = float(self.db.kv_get(PAUSE_KV) or 0)
        if until > now():
            return "连续失败，暂停中"
        if self.app.background.paused():
            return "后台已全部暂停"
        if self.app.drain.active():
            return "准备重启"
        cap, why = self.share_cap()
        if cap == 0:
            return why or "共享算力不可用"
        return self.app.background.check()  # 后台实际会用的来源：共享只剩给对话留的、付费 key 没开给后台或到了上限

    # 前台让路、共享算力限额的判断都在 pam.background（后台的活过的同一个闸）；这里只带上主动产出自己的参数
    def foreground(self) -> bool:
        """用户在前台：任一可见会话有正在跑的回合，或 yield_recent_seconds 内发过消息。"""
        return self.app.background.foreground(float(pol("yield_recent_seconds", 120)))

    def share_cap(self) -> tuple[int | None, str | None]:
        """正在用的模型来源是共享算力时的并发上限（分享方限额）；不是共享来源返回 (None, None)，不能用返回 (0, 原因)。"""
        return self.app.background.share_cap(int(run_center.limit("runs.background_share", 1)))

    def capacity(self) -> int:
        """和目标 loop 的一圈共用 runs.toml runs.background（pam.background.capacity）。"""
        return self.app.background.capacity()

    # ---------- 排队与调度 ----------
    def active(self) -> int:
        return sum(1 for t in self.running.values() if not t.done())

    def waiting(self) -> int:
        """排着、现在开得了（只差一个位子，或在等他把话说完）的工单有几张。目标 loop 开一圈之前问（loops.tick）：每张留一个位子，
        闲时才跑的目标有工单排着就不开。主动消息关着、暂停着、后台没有能用的模型来源时是 0——工单自己开不了，不替它占着位子。"""
        n = int(self.db.one(f"SELECT COUNT(*) AS n FROM proactive_work WHERE {QUEUED_SQL}")["n"] or 0)
        return n if n and not self.blocked() else 0

    def alive(self, wid: str) -> bool:
        """这张单在这个进程里正在跑。"""
        t = self.running.get(wid)
        return t is not None and not t.done()

    def kick(self) -> None:
        """后台位释放时通知队列，连续多个让位共用一次检查。"""
        self._later(0)

    def _has_queued(self) -> bool:
        return self.db.one(f"SELECT 1 AS x FROM proactive_work WHERE {QUEUED_SQL} LIMIT 1") is not None

    def pump(self) -> int:
        """按容量开工排着的工单（同步，只建后台任务）；返回这次开了几个。没有事件循环时什么都不做。
        开工由固定的 card_make worker 从队列取（_pump_workers，docs/design/task-system.md）。"""
        return self._pump_workers()

    # ---------- 共享队列 + 固定的 card_make worker（docs/design/task-system.md） ----------
    # 排队的工单只是 proactive_work 里的一行；同时在做的至多 K 张（K = 后台位容量，和目标一圈共用 runs.background），
    # 由 K 个固定的 card_make worker 各自从队列里取下一张：取单的准入口径和老的 pump 一字不差（前台让路、闸门、后台位、目标让位、暂停 / 熔断），
    # 区别只有「谁来开工」：老的是 pump 一次性给每张建一个 task，这里是 worker 做完一张自己再取下一张。判断（card_judge）仍只有一个（Triggers.process 串行）。
    def _queue_rows(self) -> tuple[list[dict], set[str]] | None:
        """现在能开的排着的工单（按开工顺序），以及其中「他这边的事引出的」那几张的 id；什么都开不了返回 None。和老 pump 开头那一段同一个口径。"""
        if not self._has_queued():
            return None
        if self.blocked():
            until = float(self.db.kv_get(PAUSE_KV) or 0)
            if until > now():  # 连续失败的暂停到点后自己接着开
                self._later(until - now() + 1)
            return None
        rows = self.db.all(f"SELECT work_id, trigger, brief FROM proactive_work WHERE {QUEUED_SQL} ORDER BY created_at")
        ev = [r for r in rows if self.event_work({"trigger": _loads(r["trigger"], {})})]
        if self.foreground():
            if len(ev) < len(rows):
                self._later(float(pol("yield_poll_seconds", 30)))
            rows = ev
            if not rows:
                return None
        else:
            first = {r["work_id"] for r in ev}
            rows = ev + [r for r in rows if r["work_id"] not in first]
        rows = jobs_pins.stable_sort(self.app, rows, lambda r: jobs_pins.job_id_of(self.app, "proactive_work", r["work_id"]))  # 步 9：用户调过序的（先做 / 往后放）按带排，其余保持原来的先后
        return rows, {r["work_id"] for r in ev}

    def _take(self) -> tuple[str, contextvars.Context] | None:
        """worker 取下一张：准入通过的第一张（记 running、占后台位），返回 (工单 id, 它的上下文)；现在没有能开的返回 None。"""
        q = self._queue_rows()
        if q is None:
            return None
        rows, evset = q
        gate = self.app.background
        room = self.capacity() - self.active()
        short = min(room, len(rows)) - gate.free()
        if short > 0 and (loops := getattr(self.app, "loops", None)) is not None:  # 位子不够：占着位子的目标里最靠后的让出来（位子一空 background.leave 会回来叫 pump）
            loops.make_room(short, hand=max(0, min(room, len(evset)) - gate.free()))
        if min(room, gate.free()) <= 0:
            return None
        tg = getattr(getattr(self.app, "job_manager", None), "gate", None)
        for r in rows:
            wid = r["work_id"]
            br = _loads(r.get("brief"), {})
            if tg is not None and not tg.request("proactive_work", wid, str(br.get("title") or br.get("topic") or "")[:60] if isinstance(br, dict) else "",
                                                 rank=tg.rank_of("proactive_work", weak=wid not in evset)):
                continue  # 总数满：登记在闸门里排队，看下一张
            if not self._set(wid, RUNNING, only_from=(QUEUED,), started_at=now(), attempt=True):
                if tg is not None:
                    tg.release(wid)
                continue
            gate.enter("proactive_work", wid)
            ctx = self._ctx(wid)
            ctx.run(model_gate.TASK.set, wid)
            ctx.run(OWNER.set, f"work:{wid}")
            return wid, ctx
        return None

    async def _make_worker(self, name: str) -> None:
        loop = asyncio.get_running_loop()
        try:
            while True:
                try:
                    got = self._take()
                except ControlReadBusy:
                    self._later(float(pol("resume_delay_seconds", 5)))
                    return
                if got is None:
                    return
                wid, ctx = got
                t = loop.create_task(self._guarded(wid), context=ctx)  # 每张工单自己的上下文（IN_WORK / 模型门登记 / OWNER 都不串）；排队的工单不建 task
                self.running[wid] = t
                try:
                    await t
                except asyncio.CancelledError:
                    me = asyncio.current_task()
                    if me is not None and me.cancelling():  # 是这个 worker 自己被叫停（关停）：手上这张跟着停
                        t.cancel()
                        raise
                    # 只是这一张被叫停（后台总暂停 / 关主动消息）：worker 接着取下一张，暂停期间 _take 自己返回 None
        finally:
            self._workers.pop(name, None)

    def _pump_workers(self) -> int:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return 0
        for n, w in list(self._workers.items()):
            if w.done():
                self._workers.pop(n, None)
        # 空队列不用同步模型来源。
        if not self._has_queued():
            self._maybe_queued = False
            return 0
        before = self.active()
        k = max(1, self.capacity())
        while len(self._workers) < k:
            name = next(f"card_make#{i}" for i in range(k + len(self._workers) + 1) if f"card_make#{i}" not in self._workers)
            w = asyncio.Task(self._make_worker(name), loop=loop, eager_start=True, name=name)  # eager：跑到第一个 await 之前同步取单，pump 返回时 running 已登记
            if w.done():
                break  # 现在没有能开的：别的 worker 也一样，不再起
            self._workers[name] = w
        return max(0, self.active() - before)

    def workers_status(self) -> dict:
        """card_make worker 的现状（测试 / 日志看）：K、活着的几个、各自手上的工单。"""
        busy = {wid: t.get_name() for wid, t in self.running.items() if not t.done()}
        return {"k": max(1, self.capacity()), "workers": sorted(n for n, w in self._workers.items() if not w.done()), "active": sorted(busy)}

    @staticmethod
    def _ctx(wid: str | None) -> contextvars.Context:
        """每张工单的任务带自己的 IN_WORK（C1'-1 靠它把执行中建的产物挂到这张单上），不继承派单时的。"""
        ctx = contextvars.copy_context()
        try:
            from .proactive_triggers import IN_WORK
        except ImportError:
            return ctx
        ctx.run(IN_WORK.set, wid)
        from ..conf.switches import CURRENT

        ctx.run(CURRENT.set, "proactive")  # 工单跑到一半主动消息被总开关关了：下一步前停
        return ctx

    def _later(self, delay: float) -> None:
        due = now() + delay
        if self._retry and not self._retry.done():
            if self._retry_due <= due:
                return
            self._retry.cancel()  # 已排的更晚（等暂停到点）：换成更早的这次

        async def go():
            if delay > 0:
                await asyncio.sleep(delay)
            try:
                queued = await self.db.control_read(self._has_queued)
                self._retry = None  # 前台还忙时 pump 要能再排下一次
                if queued:
                    self._maybe_queued = True
                    self.pump()  # 准入和登记仍由事件循环串行处理，重查当下队列
                else:
                    self._maybe_queued = False
            except ControlReadBusy:
                self._retry = None
                self._later(float(pol("resume_delay_seconds", 5)))

        self._retry, self._retry_due = bg.spawn(go(), name="proactive_work.pump", quiet=True), due

    def _on_event(self, ev: dict) -> None:
        """前台回合结束：排着的接着开（pump 自己再查一次前台）。进程起来后的第一个事件也排一次：上次留在队里的不用等下一个回合。"""
        name = ev.get("event")
        if name == "proactive.work_queued":
            self._maybe_queued = True
            return
        if name != DELTA_TURN_DONE and self._booted:
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        self._booted = True
        if not self._maybe_queued:
            return
        self._later(float(pol("resume_delay_seconds", 5)))

    async def _guarded(self, wid: str) -> None:
        try:
            await self.run_one(wid)
        except Exception:  # run_one 已记失败；这里只兜底日志
            log.exception("proactive work %s", wid)
        finally:
            self.running.pop(wid, None)
            if (tg := getattr(getattr(self.app, "job_manager", None), "gate", None)) is not None:
                tg.release(wid)  # 让出闸门的名额（排着的下一个由它叫醒）
            self.app.background.leave(wid)

    def cancel_queued(self, wid: str) -> None:
        """用户在运行中心取消排队的工单（任务闸门的 hooks["proactive_work"]）：还没开工的记 cancelled（原因 user_cancelled），对应的触发跟着取消。"""
        self._set(wid, CANCELLED, only_from=(QUEUED,), error="你取消了", reason_code=R_USER, finished_at=now())

    def halt(self) -> list[dict]:
        """后台总暂停：在做的工单立刻停，退回排队（恢复后 pump 接着开）；返回停下的那几张给后台面板列出来。"""
        out = []
        for wid, t in list(self.running.items()):
            if t.done():
                continue
            self.halting.add(wid)
            t.cancel()
            r = self.db.one("SELECT brief FROM proactive_work WHERE work_id=?", (wid,)) or {}
            out.append({"kind": "proactive", "name": str(_loads(r.get("brief"), {}).get("title") or wid)[:60]})
        return out

    async def wait_idle(self, timeout: float = 30) -> None:
        async with asyncio.timeout(timeout):
            for _ in range(3):  # C1'-1 派单是另起的任务，让它先跑到 pump
                await asyncio.sleep(0)
            while ts := [t for t in (*self.running.values(), *self._workers.values()) if not t.done()]:  # worker 手上这张做完、取下一张之间 running 会空一拍：worker 也等
                await asyncio.gather(*ts, return_exceptions=True)

    async def _wait_clear(self, w: dict) -> None:
        """研究与制作之间：前台忙就等，最多 yield_max_wait_seconds。他这边的事引出的工单（event_work）不在这里等：它的模型调用在模型门里排在他当面说的话后面。"""
        if self.event_work(w):
            return
        await self.app.background.wait_clear(max_wait=float(pol("yield_max_wait_seconds", 1800)), poll=float(pol("yield_poll_seconds", 30)),
                                             recent_s=float(pol("yield_recent_seconds", 120)))

    def stop_for_module(self, why: str) -> int:
        """关掉主动消息（modules/halt.py）：在做的工单立刻停，排着的不再开；都记 cancelled（原因 module_off）写原文，不算连续失败。返回停了几张。"""
        rows = self.db.all("SELECT work_id FROM proactive_work WHERE status IN ('queued','running')")
        for r in rows:
            wid = r["work_id"]
            self._set(wid, CANCELLED, only_from=OPEN, error=why, reason_code=R_MODULE_OFF, finished_at=now())
            t = self.running.get(wid)
            if t is not None and not t.done():
                t.cancel()
        return len(rows)

    def recover(self) -> int:
        """启动时：上次进程里 running 的工单被重启打断（R3-17）。打断不到 resume_within_seconds（2 小时）、开工次数没到 max_attempts 的
        放回队列，第一个事件后 pump 接着做（从头再跑这张单）；太久的、反复被打断的记失败，免得重启风暴。返回放回队列的张数。"""
        within, cap = float(pol("resume_within_seconds", 7200)), max(1, int(pol("max_attempts", 3)))
        back = 0
        for r in self.db.all("SELECT work_id, attempts, started_at, finished_at, created_at FROM proactive_work WHERE status='running'"):
            at = float(r["finished_at"] or r["started_at"] or r["created_at"] or 0)  # 正常关停记了打断时间；被硬杀的按开工时间算
            if now() - at <= within and int(r["attempts"] or 0) < cap:
                self._set(r["work_id"], QUEUED, only_from=(RUNNING,), error=None, finished_at=None)
                back += 1
            else:
                self._mark_failed(r["work_id"], None, "Familiar 重启中断", streak=False, code=R_RESTART)
        return back

    def requeue_stale(self, wid: str) -> bool:
        """C1'-1 判定这张单跑太久（running 长时间没更新）时问：这个进程里还在跑就不动（act 回合最长 1 小时，不是卡住）；
        没在跑（上个进程留下的）就放回队列并开工。返回是否放回了。"""
        if self.alive(wid):
            return False
        self._set(wid, QUEUED, only_from=(RUNNING,), error=None, finished_at=None)
        self.pump()
        return True

    # ---------- 执行 ----------
    def get(self, wid: str) -> dict:
        r = self.db.one("SELECT * FROM proactive_work WHERE work_id=?", (wid,))
        if not r:
            raise KeyError("工作单不存在")
        ids = _loads(r["artifact_ids"], [])
        # 开工时规整过的简报 = 这一行的简报 + 指纹 + 承诺度再规整一遍（和 _execute 记快照时同一个算法，不另存一份）
        raw = _loads(r["brief"], {})
        try:
            brief = self._norm_brief({**raw, "fp": r.get("fp"), **({"commitment": "low"} if r.get("commitment") == "low" else {})})
        except ValueError:  # 没有 ask 的（只会是手写进库的行）：原样给
            brief = raw
        out = {**r, "trigger": _loads(r["trigger"], {}), "claim_ids": _loads(r["claim_ids"], []), "brief": brief,
               "claims": _loads(r["claims"], {}).get("claims", []), "artifact_ids": ids, "artifact_id": ids[0] if ids else None}
        if out["artifact_id"] and r["status"] == SUCCEEDED:
            out["source_context"] = self.source_context(out["artifact_id"])
        return out

    async def run_one(self, wid: str) -> dict:
        tok = origins.UNATTENDED.set(True)  # 主动产出没人在场：它派出的研究子任务、核实和动手回合都按没人在场判审批
        try:
            return await self._run_one(wid)
        finally:
            origins.UNATTENDED.reset(tok)

    async def _run_one(self, wid: str) -> dict:
        w = self.get(wid)
        # 他这边的事引出的按主动链路档（第 3 档）；其余显式闲时档——不给档时 trigger 缺 kind 会落成 manual，被 Workflow.tier 当成交办（第 2 档）
        wf = Workflow(self.app, DOMAIN, w["trigger"].get("kind") or "manual", tier=origins.PROACTIVE if self.event_work(w) else origins.IDLE)
        self._set(wid, None, run_id=wf.run_id)
        try:
            b = w["brief"]
            if b.get("ready"):
                return await self._run_ready(wf, w)
            if b.get("offer") and b.get("exit", "one_step") == "one_step":
                return await self._run_offer(wf, w)
            if self.acts(w):
                research, made = "", await self._act(wf, w)
            else:
                goods = self._goods(w) if bool(wpol("deliver_gate", True)) else None  # 闸的基线：开工前本工单有多少能交付的东西（闸关着不查库）
                w["originals"] = self._originals(w["trigger"])
                research = await (self._check(wf, w) if b.get("check") else self._research(wf, w))
                await self._wait_clear(w)
                made = await self._make(wf, w, research)
                if made.get("outcome") == NO_CHANGE:  # 交付物存在性闸（D21）：要交付、本轮又一件没新增的，先逼一步 make，逼不出就按缺件收尾
                    made = await self._deliver_gate(wf, w, research, made, goods)
                if "correction" in made:
                    return self._notify_correction(wf, w, made["correction"])
            if made.get("outcome") == R_NEEDS_USER:
                return self._needs_user(wf, w, str(made.get("reason") or ""), str(made.get("missing") or ""))
            if made.get("outcome") == NO_CHANGE:
                why = str(made.get("reason") or "查完觉得不值得做")[:500]
                g0, disc0 = self._pick_goal(w, made)
                follow = self._follow(wf, w, made, None if disc0 else g0)
                self._set(wid, CANCELLED, error=why, reason_code=R_SKIPPED, summary=f"没做：{why}", finished_at=now())
                self._log(wf.run_id, wid, "skipped", why)
                wf.end("skipped", why)
                if follow and follow.get("created"):  # 没做文件、只跟上了一件事（T1 跟单）：也是做完的，出口卡带撤销
                    self._emit_exit(PROACTIVE_WORK_DONE, {"work_id": wid, "title": w["brief"]["title"], "summary": why, "reason": w["brief"].get("reason") or "",
                                                            "trigger_kind": w["trigger"].get("kind") or "", "follow": follow, "channel": "main"})
                return {"work_id": wid, "status": "skipped", "reason": why, **({"follow": follow} if follow else {})}
            goal, discovery = self._pick_goal(w, made)
            deliver = self.app.proactive_deliver
            goal, discovery, plan = deliver.before_write(w, made, goal, discovery)  # 多步 → 先定（或新建）目标再写文件
            if goal is None:
                goal = self.discovery_goal()
            art = made.get("artifact") or await self._write(wf, w, made, goal)
            ctx = self._source_context(w, research or str(made.get("summary") or ""))
            meta = {"origin": "proactive_work", "work_id": wid, "goal_id": goal["goal_id"], "source_context": ctx}
            self.app.artifacts.patch(art["artifact_id"], meta=dumps(meta))
            summary = str(made.get("summary") or "").strip()[:1000]
            self.app.goals.add_update(goal["goal_id"], art["title"], summary[:300], source="proactive")
            self._set(wid, SUCCEEDED, goal_id=goal["goal_id"], artifact_ids=[art["artifact_id"]], summary=summary, error=None, finished_at=now())
            self._log(wf.run_id, wid, "work_done", f"{art['title']}（{art['format']}）")
            payload = {"work_id": wid, "artifact_id": art["artifact_id"], "goal_id": goal["goal_id"], "title": art["title"], "format": art["format"],
                       "summary": summary, "reason": w["brief"].get("reason") or "", "trigger_kind": w["trigger"].get("kind") or "", "discovery": discovery}
            payload.update(deliver.after_done(w, made, art, goal, plan))  # channel（main / goal）、plan 进度；多步时开计划或推进一步
            if follow := self._follow(wf, w, made, None if discovery or goal["goal_id"] == self.discovery_goal_id() else goal):
                payload["follow"] = follow
            self._emit_exit(PROACTIVE_WORK_DONE, payload)
            wf.end("made", f"{art['title']} → {goal['title']}")
            return {"status": "done", **payload}
        except asyncio.CancelledError:
            if wid in self.halting:
                self.halting.discard(wid)
                self._set(wid, QUEUED, started_at=None)
                self._log(wf.run_id, wid, PAUSED, "后台已暂停，退回排队")
                wf.end(PAUSED, "后台已暂停，恢复后重做", status="cancelled")
                raise
            if shutdown.stopping():  # Familiar 正常关停：不是取消，记下打断时间、留着 running，下次启动 recover 放回队列接着做（R3-17）
                self._set(wid, None, error=INTERRUPTED, finished_at=now())
                wf.end("interrupted", INTERRUPTED, status="failed")
                raise
            self._mark_failed(wid, wf, "已取消", streak=False, code=R_CANCELLED)
            raise
        except switches.SwitchedOff:  # 跑到一半主动消息被总开关关了：放回队列（开回来从头做这张），不算失败
            self._set(wid, QUEUED, only_from=(RUNNING,), started_at=None)
            wf.end("switched_off", "主动消息总开关关了")
            return {"work_id": wid, "status": "queued", "reason": "switched_off"}
        except Exception as e:  # noqa: BLE001  一张工单失败只记这一张，不影响队列
            err = f"{type(e).__name__}: {e}" if not isinstance(e, (StepError, ValueError)) else str(e)
            self._mark_failed(wid, wf, err[:500])
            ex = getattr(self.app, "proactive_exits", None)
            if ex is not None:
                ex.missed(wid, model_unresponsive(e))  # 模型没响应没做成的：主聊天留一条「没处理成，点重试」（以前只记在日志里，用户不知道漏了一条）
            return {"work_id": wid, "status": "failed", "error": err[:500]}

    async def _run_ready(self, wf: Workflow, w: dict) -> dict:
        wid, r = w["work_id"], w["brief"]["ready"]
        art = self.db.one("SELECT artifact_id, title FROM artifacts WHERE artifact_id=? AND deleted=0", (r["artifact_id"],))
        why = "产物已经没了" if not art else ("已经过期" if float(r.get("valid_until") or now() + 1) <= now() else "")
        if why:
            self._set(wid, CANCELLED, error=why, reason_code=R_SKIPPED, summary=f"没发：{why}", finished_at=now())
            self._log(wf.run_id, wid, "skipped", why)
            wf.end("skipped", why)
            return {"work_id": wid, "status": "skipped", "reason": why}
        summary, gid = str(r.get("summary") or ""), r.get("goal_id")
        self._set(wid, SUCCEEDED, goal_id=gid, artifact_ids=[art["artifact_id"]], summary=summary, error=None, finished_at=now())
        self._log(wf.run_id, wid, "work_done", art["title"])
        payload = {"work_id": wid, "artifact_id": art["artifact_id"], "goal_id": gid, "title": art["title"], "format": "md", "summary": summary,
                   "reason": w["brief"].get("reason") or "", "trigger_kind": w["trigger"].get("kind") or "", "discovery": False, "channel": "main"}
        self._emit_exit(PROACTIVE_WORK_DONE, payload)
        wf.end("made", art["title"])
        return {"status": "done", **payload}

    async def _run_offer(self, wf: Workflow, w: dict) -> dict:
        """判断负责选出口。已完成的动作可直接投递，其余由提议步骤基于原始信号一次生成。"""
        wid, brief = w["work_id"], w["brief"]
        o = dict(brief["offer"])
        action = offer_action(o)
        researching = bool(o.get("research"))
        if researching or action is None:
            found = ""
            if researching:
                found = await self._check(wf, w)
                await self._wait_clear(w)
            source = self._event_line(o) if o.get("body") else await self._live_material_text(w)
            event = f"{source}\n本次只准备这件事：{brief['title']}\n判断依据：{_outside(brief['reason'])}"
            made = await wf.model("offer", role="proactive_writer", llm_kind="proactive.offer", allow_no_change=researching,
                                  schema=OFFER, task=prompts.render("steps/proactive_offer", today=self._now_text(), message_time=self._message_time(w),
                                                      event=event, offer=o.get("text") or "", do=o.get("do") or "", **self._say_inputs(w),
                                                      research=(found or ("（没查到）" if researching else "（本次只依据原始信号）"))[: int(pol("research_chars", 16000))]))
            if made.get("outcome") == NO_CHANGE and researching and str(made.get("reason") or "").strip():
                why = str(made["reason"])[:500]
                self._set(wid, CANCELLED, error=why, reason_code=R_SKIPPED, summary=f"没提：{why}", finished_at=now())
                self._log(wf.run_id, wid, "skipped", why)
                wf.end("skipped", why)
                return {"work_id": wid, "status": "skipped", "reason": why}
            action = offer_action(made)
        if action is None:
            why = "确认提议缺少有效的正文、按钮或执行任务"
            self._mark_failed(wid, wf, why, streak=False, code="invalid_offer")
            return {"work_id": wid, "status": "failed", "error": why}
        o.update(action)
        summary = action["text"][:1000]
        self._set(wid, SUCCEEDED, summary=summary, error=None, finished_at=now())
        self._log(wf.run_id, wid, "work_done", f"提议：{summary[:120]}")
        payload = {"work_id": wid, "topic": w["brief"]["title"], "reason": w["brief"].get("reason") or "", "origin": w["trigger"].get("origin") or "",
                   "kind": w["trigger"].get("kind") or "event", **o}
        self._emit_exit(PROACTIVE_OFFER_READY, payload)
        wf.end("offered", summary[:200])
        return {"status": "done", **payload}

    @staticmethod
    def _event_line(o: dict) -> str:
        return _outside(f"{o.get('app') or ''} · {o.get('actor') or ''}：{o.get('body') or ''}")

    async def _check(self, wf: Workflow, w: dict) -> str:
        """动手前的只读核实（提示 steps/proactive_offer_research）：差一步的写提议前、消息 / 订单事件做完直接给之前都走这一步。
        要查的多半在他手机的 App 里（历史订单、物流页）。phone.use 不给子 agent 受众，所以跑在后台 worker 会话里（同 _act），
        工具收窄到只读白名单（CHECK_ALLOW，phone.use 只用来看）；手机上碰到付款 / 发送没有长期授权就不出卡、停在那一步交回（sentinel HELD）。
        上限在 policies/proactive_work.toml（T3 实测跑过 9 分钟）。到步数 / 时间上限：带着已拿到的往下写，并注明哪些没核实完。"""
        o, b = w["brief"].get("offer") or {}, w["brief"]
        task = prompts.render("steps/proactive_offer_research", event=self._event_line(o) if o.get("body") else await self._live_material_text(w),
                              research=o.get("research") or b.get("ask") or b["title"],
                              today=self._now_text(), message_time=self._message_time(w), language=i18n.locale_name(self._lang()))
        sid = self.app.session_store.new_session("task", title=f"主动核实：{b['title']}",
                                         context={"proactive_work": w["work_id"], "workflow_run": wf.run_id, "agent_type": "researcher", "allow": CHECK_ALLOW,
                                                  "phone_budget": {"steps": int(pol("offer_research_phone_steps", 8)), "runs": int(pol("offer_research_phone_runs", 1))},
                                                  OWNER_KEY: f"work:{w['work_id']}"})
        turn = await self._worker_turn(sid, task, float(pol("offer_research_timeout_s", 300)), int(pol("offer_research_max_steps", 8)) or None,
                                       event=self.event_work(w), llm_kind="proactive.research")
        st = turn.get("status")
        found = str(turn.get("text") or "").strip() or ("" if st == "done" else self._partial_findings(sid))
        wf.code("research", {"session_id": sid, "status": st, "chars": len(found), "error": turn.get("error")}, status="succeeded" if found else "failed")
        if st != "done":
            why = {"timeout": "到了时间上限", "max_steps": "到了步数上限"}.get(st, "中途出错")
            found = f"（核实没做完：{why}。下面只是已经拿到的，没出现在这里的都算没核实到。）\n{found or '（什么都还没拿到）'}"
        return found

    def _lang(self) -> str:
        return i18n.effective(self.app)

    def _message_time(self, w: dict) -> str:
        """「消息时间」：触发这件事的那条消息 / 观察发生的时间（判断时记在 brief.offer.at，入库后是字符串；没有退到触发记下的时间），写法同「现在」（ps.clock_text）。"""
        at = 0.0
        for x in ((w["brief"].get("offer") or {}).get("at"), (w.get("trigger") or {}).get("at"), (w.get("trigger") or {}).get("created_at")):
            try:
                at = float(x or 0)
            except (TypeError, ValueError):
                continue
            if at > 0:
                break
        return ps.clock_text(self.app, at) if at > 0 else ("unknown" if self._lang() == "en" else "（不详）")

    def _now_text(self) -> str:
        """各阶段提示词里的「现在」：用户所在地时区、星期按实例语言（和判断阶段同一个 ps.clock_text），不在这里另算。"""
        return ps.today(self.app)

    def _claims_text(self, w: dict) -> str:
        return "\n".join(f"- [{c['claim_id']}]（{c.get('kind') or ''}{'，推测' if c.get('hypothesis') else ''}）{c.get('text') or ''}" for c in w["claims"]) or "（无）"

    async def _live_material_text(self, w: dict) -> str:
        t = w["trigger"]
        return self._material_text(w, excerpts=await self.triggers.file_excerpts(t) if t.get("kind") == "material" else None)

    def _material_text(self, w: dict, wrap: bool = True, *, excerpts: dict | None = None) -> str:
        t = w["trigger"]
        lines = [f"{t['kind']}：{t['summary']}" + (f"（{t['ref']}）" if t.get("ref") else "")]
        for m in t.get("material") or []:
            lines.append(f"- {m.get('title') or m.get('ref') or ''}" + (f"\n  {m['excerpt']}" if m.get("excerpt") else ""))
        # 材料的正文（不是摘要）跟判断那一步看的是同一份：按触发 refs 回读 observation_bodies，现取现拼，预算同一个 policy 键
        # （proactive_triggers.signal_bodies）。判断看过全文、研究工作单这里只看摘要的话，两边做的是两件事。
        if t.get("kind") == "material" and (bodies := self.triggers.signal_bodies(t, excerpts=excerpts)):
            lines.append(f"每条材料的正文（文件摘录另有标注）：\n{bodies}")
        return _outside("\n".join(lines)) if wrap else "\n".join(lines)

    def _goal_hint(self, w: dict) -> str:
        gid = w["brief"].get("goal_id")
        g = self.db.one("SELECT * FROM goals WHERE goal_id=?", (gid,)) if gid else None
        return self.app.goals.scope_item(g) if g else "（没有指定目标）"

    async def _research(self, wf: Workflow, w: dict) -> str:
        b = self.ws.read("USER.md")[: int(pol("user_md_chars", 1500))]
        task = prompts.render("steps/proactive_work", title=w["brief"]["title"], ask=w["brief"]["ask"], reason=w["brief"].get("reason") or "（无）",
                              material=await self._live_material_text(w), claims=self._claims_text(w), goal=self._goal_hint(w), user=b or "（空）",
                              low_commitment="是" if w["brief"].get("low_commitment") or any(c.get("hypothesis") for c in w["claims"]) else "否",
                              today=self._now_text(), language=i18n.locale_name(self._lang()))
        r = await self.app.subagents.run_step(None, task, f"主动产出：{w['brief']['title']}", run_id=wf.run_id, agent_type="researcher", allow=RESEARCH_ALLOW,
                                           llm_kind="proactive.work_research")
        wf.code("research", {"session_id": r["session_id"], "status": r["status"], "chars": len(r.get("text") or ""), "error": r.get("error")},
                status="ok" if r["status"] == "succeeded" else "failed")
        if r["status"] != "succeeded":
            raise StepError(f"研究没做完：{r.get('error') or ''}", kind=r.get("error_kind"))
        return r["text"]

    def _say_inputs(self, w: dict) -> dict:
        """写给他看的那一句的两样输入：来路（判断时记在 brief.from）和长度上限（policy [card]）。"""
        from .proactive_exits import card_limit, from_text

        en = self._lang() == "en"
        return {"source": from_text(w["brief"].get("from"), en), "say_max": card_limit("say_max_chars", en)}

    async def _make(self, wf: Workflow, w: dict, research: str, force: str = "") -> dict:
        originals = w.get("originals") or {}
        if originals and force:
            force = ("Apply the following only if there is no verified correction to the original. " if self._lang() == "en"
                     else "仅在没有可核实的原稿纠错时执行以下要求。\n") + force
        task = prompts.render("steps/proactive_work_make", goals=self._goal_lines(), title=w["brief"]["title"], ask=w["brief"]["ask"], reason=w["brief"].get("reason") or "（无）",
                              format_hint=w["brief"].get("format_hint") or "（没有建议，按内容选）", claims=self._claims_text(w),
                              low_commitment="是" if w["brief"].get("low_commitment") or any(c.get("hypothesis") for c in w["claims"]) else "否",
                              research=research[: int(pol("research_chars", 16000))], language=i18n.locale_name(self._lang()),
                              originals=", ".join(originals) or "（无）", following=self.app.tasks.following(), force=force, **self._say_inputs(w))
        made = await wf.model("make", role="proactive_writer", llm_kind="proactive.card_gen",
                              schema=MAKE_WITH_CORRECTION if originals else MAKE, allow_no_change=True, task=task)
        if "correction" in made:
            if not originals or made.get("outcome") == NO_CHANGE or self._has_payload(made) or made.get("follow"):
                raise StepError("原稿纠错必须独立交付且有对应的原稿")
        elif originals and made.get("outcome") != NO_CHANGE and (errs := validate(made, MAKE)):
            # 管线的本地校验只检查 properties / required，不解释 anyOf。
            raise StepError("制作文件缺少必要字段：" + "，".join(errs))
        return made

    def correction_current(self, aid: str, digest: str) -> bool:
        """纠错卡可能在安静时段后才送达，只给仍存在且内容一致的原稿出卡。"""
        row = self.db.one("SELECT path FROM artifacts WHERE artifact_id=? AND deleted=0", (aid,))
        return bool(digest and row and file_sha256(self.ws.path(row["path"])) == digest)

    def _originals(self, trigger: dict) -> dict:
        """研究开始前锁定触发材料中的文本稿。编辑后登记行的 sha256 可能仍是初稿的，按文件实际内容取指纹。"""
        originals = {}
        for ref in dict.fromkeys([trigger.get("ref") or "", *trigger.get("refs", [])]):
            if not ref.startswith("artifact:"):
                continue
            aid = ref.removeprefix("artifact:")
            row = self.db.one("SELECT path FROM artifacts WHERE artifact_id=? AND deleted=0", (aid,))
            if row and is_text(row["path"]) and (digest := file_sha256(self.ws.path(row["path"]))):
                originals[aid] = {"generation": self.app.artifacts.generation(aid), "sha256": digest}
        return originals

    def _notify_correction(self, wf: Workflow, w: dict, correction: dict) -> dict:
        """只发送原稿能逐字核实的引文和独立复算的日历事实。原稿不归到本工单，也不替用户决定执行日。"""
        aid, quote = correction["artifact_id"], correction["quote"].strip()
        original = w["originals"].get(aid)
        if not original:
            raise StepError("纠错对象不在本次原稿中")
        wid = w["work_id"]
        if self.app.artifacts.generation(aid) != original["generation"] or not self.correction_current(aid, original["sha256"]):
            why = "原稿已变更或删除，纠错依据已失效"
            self._set(wid, CANCELLED, error=why, reason_code=R_SKIPPED, finished_at=now())
            self._log(wf.run_id, wid, "skipped", why)
            wf.end("skipped", why)
            return {"work_id": wid, "status": "skipped", "reason": why}
        art = self.app.artifacts.show(aid)
        other, day = (correction.get("other_quote") or "").strip(), (correction.get("date") or "").strip()
        if bool(day) == bool(other) or not quote or any(len(s) > 120 or s not in art["content"] for s in (quote, other)):
            raise StepError("纠错缺少可在原稿中核实的引文或依据")
        en = self._lang() == "en"
        if day:
            d = date.fromisoformat(day)
            if day != d.isoformat() or day not in quote:
                raise StepError("纠错日期与原稿引文不符")
            wd = safety.weekday(d, self._lang())
            note = f'“{quote}” falls on {wd}.' if en else f"原稿中「{quote}」的日期是{wd}。"
            if correction.get("calendar") == "trading":
                note += (" The execution date still depends on the trading calendar and execution rule." if en
                         else "实际执行日还需核对交易日历和执行规则。")
            elif correction.get("calendar") == "business":
                note += " The applicable business calendar still needs checking." if en else "实际工作日还需核对适用的工作日历。"
        else:
            if quote in other or other in quote:
                raise StepError("纠错必须引用原稿中两处不同的表述")
            note = (f'The draft gives two different accounts, “{quote}” and “{other}”.' if en
                    else f"原稿中「{quote}」和「{other}」两处表述需要核对。")
        note += " I left the original unchanged." if en else "原稿未改。"
        if self._cancelled(wid):
            wf.end("cancelled", "工单已取消", status="cancelled")
            return {"work_id": wid, "status": CANCELLED}
        card = self.app.proactive_exits.post(exit="notice", seen=art["title"], did=note, button=("Open original" if en else "查看原稿", "open"),
                                            topic=art["title"], kind="artifact_correction", work_id=wid, artifact_id=aid,
                                            payload={"sha256": original["sha256"]})
        if not card:
            raise StepError("纠错通知没有登记成功")
        self._set(wid, SUCCEEDED, summary=note, error=None, finished_at=now())
        self._log(wf.run_id, wid, "work_done", note)
        wf.end("correction", note)
        return {"work_id": wid, "status": "done", "item_id": card["item_id"], "summary": note}

    # ---------- 交付物存在性闸（D21，review/consult/d20-d21-fix.md） ----------
    # research 自成成品、make 说「不再另做一份重复的文件」就 cancelled 收尾：用户手上 0 文件 0 卡，而这件事本来是要交付给他的。
    # 闸只看两件事实：这一件要不要交付、这一轮有没有新增能交付的东西。要交付而没有：① 再逼一次 make（同一个步骤）；② 仍没有就按缺件收尾，
    # 不写 cancelled / skipped（那是「不做」，这里不是不做，是做不出来），主聊天留一条「要交付的东西没做出来：缺 X」带重试。
    # 灰度：policy [work] deliver_gate / deliver_gate_force_make（关掉 = 旧行为，一个字节都不变）。
    # 计数口径另有一把键 deliver_gate_scope（CORE-063，默认开）：开 = 只数本工单的产出，关 = 回到旧的全库并发计数。
    def _gate_scope(self) -> bool:
        """闸的计数口径（CORE-063）：开着只数**本工单**产出（默认），关掉是全库并发计数（旧口径，逐字节不变）。
        全库计数把别的工单同一时间产出的产物 / 出口卡算成「这一轮有新增」，本工单一件没做也能过闸——并发跑批时最容易撞上。"""
        return bool(wpol("deliver_gate_scope", True))

    def _count_goods(self, sql: str, args: tuple) -> int:
        r = self.db.one(sql, args)
        return int((r["n"] if r else 0) or 0)

    def _goods(self, w: dict | None = None) -> dict:
        """开工前能交付给他的东西有多少：产物行数、工作区「研究/整理」下的文件数、出口卡行数。本轮的增量按这三个数比（闸用它判有没有新东西）。
        口径见 _gate_scope：deliver_gate_scope 开着只数**本工单**的（产物按归属、卡按 work_id、文件只认本工单产物指过去的），
        关掉是旧的全库并发计数。两边都是「开工前 / 现在」两个快照比差值，闸的判定链不变，只是数的是谁的东西不同。"""
        if not self._gate_scope():
            return self._goods_all()
        wid = str((w or {}).get("work_id") or "")
        if not wid:  # 没有工单编号（正常流程不会有）：按一件没有算，闸只多拦不少拦
            return {"artifacts": 0, "files": 0, "cards": 0}
        own = self._own_artifacts(wid)
        return {"artifacts": len(own), "files": self._own_files(own),
                "cards": self._count_goods("SELECT COUNT(*) AS n FROM proactive_exits WHERE work_id=?", (wid,))}

    def _own_artifacts(self, wid: str) -> list[dict]:
        """本工单的产物行（artifact_id / path）：三条归属任一，并集去重。
        ① artifacts.meta.work_id 指回它（_write 登记完补写的那份）；② 登记在它派出的会话里（sessions.context.proactive_work）；
        ③ 工单行上记着的 artifact_ids——运行期间 artifacts.updated 事件按「正在做的工单」（proactive_triggers.IN_WORK）
        记上去的那些，是并发跑批时唯一能分清是谁做的东西的凭据。别的工单的产物一条都不进这个集合。"""
        rows = self.db.all("SELECT artifact_id, path FROM artifacts WHERE " + OWN_ARTIFACTS_SQL, (wid, wid))
        seen = {r["artifact_id"] for r in rows}
        row = self.db.one("SELECT artifact_ids FROM proactive_work WHERE work_id=?", (wid,))
        ids = [a for a in _loads(row["artifact_ids"] if row else None, []) if isinstance(a, str) and a not in seen]
        if ids:
            rows += self.db.all("SELECT artifact_id, path FROM artifacts WHERE deleted=0 AND artifact_id IN "
                                f"({','.join('?' * len(ids))})", tuple(ids))
        return rows

    def _own_files(self, own: list[dict]) -> int:
        """本工单自己的成品文件数：只数**归属本工单的产物**指过去、现在真能打开的那些。
        研究/整理 是所有工单共用的目录（_goods_all 数的是里面全部文件）：按文件名快照做本目录内差集、按时间猜都分不清是谁的，
        所以优先认产物归属——归不到任何工单的文件一律不算（闸只多拦不少拦，不会因为别人的文件放行）。"""
        n = 0
        for r in own:
            try:
                p = self.ws.path(str(r["path"] or ""))
            except (OSError, ValueError):  # 路径读不出来（工作区还没建好 / 列里是脏数据）：这一份不算
                continue
            if p.is_file():
                n += 1
        return n

    def _goods_all(self) -> dict:
        """旧口径（deliver_gate_scope=false）：全库并发计数——产物行数、工作区「研究/整理」下的文件数、出口卡行数。
        它是「这一轮有没有新增」的原始判据：并发时别的工单产出会进到这里，本工单空手也被放行（CORE-063 改的就是它）。"""
        def n(sql: str) -> int:
            r = self.db.one(sql)
            return int((r["n"] if r else 0) or 0)

        files = 0
        try:
            d = self.ws.path(RESEARCH_DIR)
            files = sum(1 for p in d.rglob("*") if p.is_file()) if d.is_dir() else 0
        except OSError:  # 工作区还没建好 / 读不动：按 0 算（闸只多拦不少拦）
            files = 0
        return {"artifacts": n("SELECT COUNT(*) AS n FROM artifacts"), "files": files, "cards": n("SELECT COUNT(*) AS n FROM proactive_exits")}

    def _new_goods(self, base: dict | None, w: dict | None = None) -> bool:
        """这一轮有没有**本工单**新增能交付的东西（新登记的产物 / 研究整理下的新文件 / 新出的卡）；没有基线就当没有。
        与基线同一个口径：base 是按 _goods(w) 在开工前取的快照，这里也按 _goods(w) 现取（口径换了计数才可比）。"""
        if not base:
            return False
        now_ = self._goods(w)
        return any(now_[k] > int(base.get(k) or 0) for k in now_)

    def _deliver_needed(self, w: dict, why: str) -> bool:
        """这一件是不是「要交付给他」：两条任一成立就算——工单类型属 maker / 交付类（policy work.deliver_gate_kinds，默认 material）、
        why / 要做什么 / 为什么值得做里写着交付语义（交付、发给、给他一份文件…）。
        不拿「判断给了出口（exit=done / suggest）」当判据：那是「要不要出声」，跟单（T1 快递签收）这类也要出声、但并不需要文件（实测会误伤
        test_proactive_t_cases 的 T1）；这类由 make 交 follow 时走原来的「只跟上一件事」出口。灰度关着 = 一律不拦。"""
        if not bool(wpol("deliver_gate", True)):
            return False
        b = w["brief"]
        if str(w["trigger"].get("kind") or "") in [str(x) for x in (wpol("deliver_gate_kinds", ["material"]) or [])]:
            return True
        return bool(DELIVER_WORDS.search("\n".join(str(x or "") for x in (why, b.get("ask"), b.get("reason"), b.get("title")))))

    async def _deliver_gate(self, wf: Workflow, w: dict, research: str, made: dict, base: dict | None) -> dict:
        """no_change 后的闸：要交付、而这一轮一件能交付的东西都没新增（本件 artifact_ids 为空）时，先逼一步 make；仍产不出就交回 needs_user。
        判据里的「新增」按 _new_goods(base, w) 的本工单口径（CORE-063）：别的工单同时在产的产物 / 出口卡不算这一轮的东西。"""
        why = str(made.get("reason") or "")
        if not self._deliver_needed(w, why) or w.get("artifact_ids") or self._new_goods(base, w) or made.get("follow"):
            return made  # 不要交付的（观察 / 记录 / 跟单类）、已经有产物的、这一轮已经有新东西的：照旧
        fb_on = bool(wpol("deliver_gate_material_fallback", True))  # 材料兜底落盘（灰度，见 _material_delivery）
        wf.code("deliver_gate", {"blocked": True, "why": why[:300], "artifact_ids": [], "force": bool(wpol("deliver_gate_force_make", True))}, status="ok")
        if bool(wpol("deliver_gate_force_make", True)):
            en = self._lang() == "en"
            force = (f"This one is a deliverable for him and code has already stopped it once from ending without a file. "
                     f"Do not return no_change this time: give the full file now (format is required, at least one of content / slides / sheets / html non-empty). "
                     f"Write whatever you have and say in the first two sentences what is still missing and how he can fill it in. Last round's reason: {why[:300]}"
                     if en else
                     f"这一件是要交付给他的，代码已经拦过一次「不交文件就收尾」了。这一次不许再交 no_change：现在交出完整文件内容"
                     f"（format 必填，content / slides / sheets / html 至少一项非空）。手上有多少写多少，开头一两句写清还缺什么、他能怎么补。上一轮给的理由：{why[:300]}")
            made = await self._make(wf, w, research, force=force)
            if made.get("outcome") != NO_CHANGE and ("correction" in made or not fb_on or self._has_payload(made)):
                return made
        missing = str(made.get("missing") or "")
        if fb_on:
            out, fb_why = self._material_delivery(wf, w, research, made)
            if out:
                return out
            if fb_why:  # 质量闸没过（太短 / 只剩内部记录 / 研究自己说不值得做）：还是按缺件收尾，把卡在哪一句写给他
                missing = (f"a file he can open ({fb_why})" if self._lang() == "en" else f"一份能打开的文件（{fb_why}）")
        return {"outcome": R_NEEDS_USER, "reason": str(made.get("reason") or why)[:500], "missing": missing[:60]}

    @staticmethod
    def _has_payload(made: dict) -> bool:
        """make 交出来的东西里有没有真能落成文件的正文（content / slides / sheets / html 任一非空）。"""
        return bool(str(made.get("content") or "").strip() or made.get("slides") or made.get("sheets") or str(made.get("html") or "").strip())

    @staticmethod
    def _fallback_min_chars() -> int:
        """兜底落盘的最小长度（灰度 [work] deliver_fallback_min_chars，默认 800 字）：短于这个就当没有成品可交，不落盘。
        读坏了（写成字符串 / 负数）按默认值走：闸只多拦不少拦。"""
        try:
            return max(0, int(wpol("deliver_fallback_min_chars", 800) or 0))
        except (TypeError, ValueError):
            return 800

    @staticmethod
    def _fallback_strip_on() -> bool:
        """兜底落盘前要不要剥内部痕迹（灰度 [work] deliver_fallback_strip，默认开）：关掉 = 原文照存，逐字节回旧行为。"""
        return bool(wpol("deliver_fallback_strip", True))

    @staticmethod
    def _fallback_spans(line: str) -> list[tuple[int, int]]:
        """这一行里要删的片段（字符区间）：命中 FALLBACK_TRACE 的那一小段，往两边扩成整个路径 / 文件 / id token。
        左边只吃 ASCII 路径字符（「工作区文件：`…`」「见研究/整理/…」里的中文标签留给正文），右边吃到分隔符为止（中文文件名一并吃掉）；
        片段整体被反引号包住时连反引号一起去掉。返回的区间已按先后合并。"""
        out: list[tuple[int, int]] = []
        for m in FALLBACK_TRACE.finditer(line):
            a, b = m.start(), m.end()
            while a > 0 and line[a - 1] in FALLBACK_SPAN_L:
                a -= 1
            while b < len(line) and line[b] not in FALLBACK_SPAN_STOP:
                b += 1
            if a > 0 and b < len(line) and line[a - 1] == "`" and line[b] == "`":
                a, b = a - 1, b + 1  # 删的是 `研究/整理/x.md` 这种整段反引号里的东西：反引号别留下
            if d := FALLBACK_SPAN_DURATION.match(line, b):
                b = d.end()  # 「wmb-seg-00（5:00）」这种连着时长的：时长是那个分段的，一起去掉
            if out and a <= out[-1][1]:
                out[-1] = (out[-1][0], max(b, out[-1][1]))
            else:
                out.append((a, b))
        return out

    @staticmethod
    def _fallback_tidy(rest: str) -> str:
        """剥完片段后收拾标点：空的括号去掉、删了东西留下的悬空标点 / 孤零零的「是」「见」去掉，多空格压成一个。
        只收拾被剥过的行，没剥过的行一个字节都不动。"""
        s = re.sub(r"[（(]\s*[，、；：]?\s*[）)]", "", rest)                                  # 只剩空括号
        s = re.sub(r"[（(]\s*(?:出处|来源|见|文件|路径|参考|目录)\s*[：:]?\s*[）)]", "", s)        # 「（出处）」这种剥空的标签
        s = re.sub(r"[（(]\s*(?:出处|来源|见|文件|路径|参考|目录)\s*[：:]?\s*(?=[，、；：])", "（", s)  # 「（出处：…，…）」里剩下的标签渣
        s = re.sub(r"[，、；]{2,}", lambda m: "，" if "，" in m.group(0) else m.group(0)[0], s)   # 剥出来的连续分隔符
        s = re.sub(r"[，、；：][^，、；：（）()]{0,10}[是为见]\s*(?=[）)])", "", s)             # 「，返回的路径是 ）」这种悬空短语
        s = re.sub(r"[，、；：]\s*(?=[）)】\]」』。；、，！？!?,;])", "", s)                    # 标点挨着标点
        s = re.sub(r"(?<=[（(【\[「『])\s*[，、；：]", "", s)                                 # 开括号后面紧跟标点
        s = re.sub(r"([，、；])\s*\1+", r"\1", s)                                          # 连着两个一样的标点
        s = re.sub(r"^([\s\-*#>|]*)[，、；：]+", r"\1", s)                                  # 行首被剥成标点打头
        s = re.sub(r"\s+([，、；：。！？）)】\]」』])", r"\1", s)
        s = re.sub(r"[ \t]{2,}", " ", s)
        return s.rstrip()

    @staticmethod
    def _fallback_hollow(line: str) -> bool:
        """剥完的这一行是不是「标签 + 版本 / 时间」的空壳：短标签打头，剩下的只有版本号 / 日期 / 时间 /
        交付·更新这类戳词和标点（没有主语、没有内容）。是 → 整行该丢。"""
        m = FALLBACK_LABEL.match(line.strip())
        if not m:
            return False
        rest = FALLBACK_STAMP_WORDS.sub("", FALLBACK_STAMP.sub("", m.group(2)))
        return not FALLBACK_BLANK.sub("", rest).strip()

    def _fallback_clean(self, text: str) -> tuple[str, int]:
        """按**片段**剥掉内部痕迹，返回 (剥完的正文, 整行去掉的行数)。一行都没命中时原样返回（逐字节不变）。
        同一行其余正文保留（用户拍板：只删命中的片段）；下面四种整行去掉：剥完只剩标点 / 空白 / 反引号、
        剥完只剩「标签 + 版本 / 时间」的空壳、异常尾巴行（Traceback / URLError）。"""
        if not self._fallback_strip_on():
            return text, 0
        kept: list[str] = []
        dropped = 0
        touched = False
        for line in text.splitlines():
            if FALLBACK_LOG.search(line):  # 异常尾巴：整行丢（同行的 ASCII 日志尾巴一起走）
                touched = True
                dropped += 1
                continue
            spans = self._fallback_spans(line)
            if not spans:
                kept.append(line)
                continue
            touched = True
            buf, pos = [], 0
            for a, b in spans:
                buf.append(line[pos:a])
                pos = b
            buf.append(line[pos:])
            rest = self._fallback_tidy("".join(buf))
            if not FALLBACK_BLANK.sub("", rest).strip():  # 剥完只剩标点 / markdown 记号 / 空白：这一行没有正文了
                dropped += 1
                continue
            if self._fallback_hollow(rest):  # 剥完只剩「标签 + 版本 / 时间」的空壳：读者拿不到东西，整行丢
                dropped += 1
                continue
            kept.append(rest)
        if not touched:  # 一个字都没命中：原样返回，逐字节不变
            return text, 0
        body = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
        return body, dropped

    def _fallback_ok(self, text: str, reason: str = "") -> tuple[bool, str]:
        """兜底落盘的质量闸：这段研究原文能不能当成一份交付交给他。返回 (能不能, 不能的那句话——原样写进「缺 X」)。
        三条规则（review/consult/fix-d24-gate.md）：
        ① 研究自己说不值得做（research 前 400 字，或 make 交回的 reason 扫同一组词：不值得做 / 不必生成 / 重复，故不）→ 不落；
        ② 内部痕迹（FALLBACK_TRACE 命中）按片段剥掉，剥完没有正文 → 不落；
        ③ 剥完的正文不足 deliver_fallback_min_chars（默认 800 字）→ 不落（deliver_fallback_strip 关着时按原文算）。"""
        en = self._lang() == "en"
        raw = str(text or "").strip()
        if not raw:
            return False, "research material is empty, nothing to save" if en else "研究材料为空，无内容可落"
        m = FALLBACK_NOT_WORTH.search(raw[:FALLBACK_NOT_WORTH_HEAD]) or FALLBACK_NOT_WORTH.search(str(reason or ""))
        if m:
            return False, (f"the research itself says it is not worth doing («{m.group(0)}»), so there is nothing to deliver" if en
                           else f"研究材料自己说{m.group(0)}，没有成品可交")
        body, drop = self._fallback_clean(raw)
        if not body.strip():
            return False, (f"research material was internal log only ({drop} lines dropped, nothing left)" if en
                           else f"研究材料只有内部记录（剥掉 {drop} 行后没有正文）")
        need = self._fallback_min_chars()
        if len(body) < need:
            return False, (f"research material too short ({len(body)} < {need} chars), no finished piece" if en
                           else f"研究材料太短（{len(body)} 字 < {need} 字），没有可交付的成品")
        return True, ""

    def _material_delivery(self, wf: Workflow, w: dict, research: str, made: dict) -> tuple[dict | None, str]:
        """材料兜底落盘（灰度 [work] deliver_gate_material_fallback）：闸逼过一次 make、模型仍交不出可落盘的正文（no_change 或
        结构化输出里 content / slides / sheets / html 全空）时，把**这一件研究步已经产出的材料原文**原样写成一份 md 交付。
        只加一行 provenance 头（来源 + 时间），不加新内容、不改写、不编事实；材料为空返回 None（闸照旧按缺件收尾）。
        落盘与登记走的是正常那条路（返回 make 形的 {title, format, content} → 执行器 _write 写文件 + artifacts.register + work.done 出卡）。
        同一张单重放不再落第二份：上一轮已经为这张单登记过产物就复用它（artifact 直接给出，_write 不再写）。
        B「交付假成功」的 P0 之后：落盘前先过 _fallback_ok（长度 / 内部痕迹剥完是否还够 / 「不值得做」）；没过就不落盘，
        返回 (None, 一句话原因)，调用方照旧按缺件收尾（failed + needs_user），不写 cancelled、也不假装做成。
        返回 (落盘用的 make 形结果 | None, 不落盘的那句话)。"""
        text = str(research or "").strip()
        ok, why = self._fallback_ok(text, str(made.get("reason") or ""))
        if not ok:
            wf.code("deliver_gate_fallback", {"rejected": why[:200], "chars": len(text)}, status="ok")
            return None, why
        en = self._lang() == "en"
        if prev := self._material_written(w["work_id"]):
            wf.code("deliver_gate_fallback", {"artifact_id": prev["artifact_id"], "path": prev["path"], "reused": True}, status="ok")
            return {"title": prev["title"], "format": "md", "summary": self._t_fallback_summary(prev["title"], en),
                    "artifact": {"artifact_id": prev["artifact_id"], "path": prev["path"], "title": prev["title"], "format": "md"}}, ""
        body, drop = self._fallback_clean(text)  # 过了质量闸的正文（剥掉内部痕迹；灰度关着时与原文逐字节相同）
        title = builders.BAD_NAME.sub(" ", str(w["brief"].get("title") or w["topic"] or "")).strip()[:80] or ("材料" if not en else "material")
        head = (f"<!-- source: research material (as produced, unformatted) · {self._now_text()} -->" if en
                else f"<!-- 来源：研究材料（未排版） · {self._now_text()} -->")
        wf.code("deliver_gate_fallback", {"chars": len(text), "kept": len(body), "dropped_lines": drop, "title": title, "format": "md",
                                          "why": str(made.get("reason") or "")[:200]}, status="ok")
        return {"title": title, "format": "md", "content": f"{head}\n\n{body}", "summary": self._t_fallback_summary(title, en)}, ""

    @staticmethod
    def _t_fallback_summary(title: str, en: bool) -> str:
        return (f"Saved the research material as-is (unformatted): {title}" if en
                else f"研究材料原文原样存成文件（未排版）：{title}")

    def _material_written(self, wid: str) -> dict | None:
        """这张单上一轮是不是已经落过文件（artifacts.meta.work_id 指回它）：重放时复用它，不落第二份。"""
        return self.db.one("SELECT artifact_id, title, path FROM artifacts WHERE deleted=0 AND json_valid(meta) "
                           "AND json_extract(meta,'$.work_id')=? ORDER BY created_at DESC LIMIT 1", (wid,))

    def _needs_user(self, wf: Workflow, w: dict, why: str, missing: str = "") -> dict:
        """闸判定要交付、逼了一轮还是没文件：按缺件收尾（failed + reason_code=needs_user），不写 cancelled / skipped；
        主聊天留一条「要交付的东西没做出来：缺 X」带重试，用户知道漏在哪、能让他再做一次。"""
        msg = f"要交付的东西没做出来：缺{missing.strip()[:60] or '一份能打开的文件'}"
        err = f"{msg}（{why[:380]}）" if why else msg
        self._set(w["work_id"], FAILED, error=err, reason_code=R_NEEDS_USER, summary=msg, finished_at=now())
        self._log(wf.run_id, w["work_id"], R_NEEDS_USER, err)
        wf.end(R_NEEDS_USER, msg, status="failed")
        ex = getattr(self.app, "proactive_exits", None)
        if ex is not None:
            try:
                ex.post(exit="notice", seen=msg, did=why[:300] or msg, button=ex.program_button("retry"),
                        topic=str(w["brief"].get("title") or w["topic"] or "")[:40], kind="deliver_blocked", timely=False,
                        work_id=w["work_id"], payload={"retry_work": w["work_id"]})
            except Exception:  # 留痕出错不挡这一单收尾
                log.warning("deliver-gate notice failed: %s", w["work_id"], exc_info=True)
        return {"work_id": w["work_id"], "status": R_NEEDS_USER, "reason": msg}

    def _follow(self, wf: Workflow, w: dict, made: dict, goal: dict | None) -> dict | None:
        """make 交了 follow：建（或就地更新）跟这件事的定时任务，结果发主聊天，挂在所属目标上（「主动发现」不挂）。
        来源记工作单、触发和计划步骤；建不成（缺结束条件、频率太密）只记一行，不影响这张工单。"""
        f = made.get("follow")
        if not isinstance(f, dict) or not str(f.get("title") or "").strip():
            return None
        from ..tools.cron import cron_until
        from ..tasking.temporal import infer_ephemeral_task_until

        t = w["trigger"]
        src = {"by": "proactive_work", "work_id": w["work_id"], "trigger_kind": t.get("kind") or "", "trigger_ref": t.get("ref") or "",
               "trigger_summary": str(t.get("summary") or "")[:200], "plan": (w["brief"].get("plan") or {}).get("plan_id"), "claim_ids": w["claim_ids"][:10]}
        title = str(f["title"]).strip()[:120]
        prompt = str(f.get("prompt") or f["title"])
        schedule_key = str(f.get("schedule_key") or "")
        done_when = str(f.get("done_when") or "")
        object_key = str(f.get("object_key") or "")
        try:
            until_at = cron_until(self.app, f.get("until"))
            if until_at is None:
                until_at, _ = infer_ephemeral_task_until(title, prompt, done_when, object_key, schedule_key=schedule_key, created_at=now(), tz=self.app.tasks.tz)
            r = self.app.tasks.track(title, prompt, schedule_key, done_when=done_when, object_key=object_key,
                                     until_at=until_at, goal_id=goal["goal_id"] if goal else None, source=src, announce=False)
        except (ValueError, KeyError) as e:
            wf.code("follow", {"error": str(e)}, status="failed")
            self._log(wf.run_id, w["work_id"], "follow_failed", str(e))
            return None
        wf.code("follow", r)
        self._log(wf.run_id, w["work_id"], "follow", f"{'新建' if r.get('created') else '已有'}「{r['title']}」")
        if goal and r.get("created"):
            self.app.goals.add_update(goal["goal_id"], self._t_follow(r["title"]), str(f.get("done_when") or "")[:300], source="proactive")
        return {"done_when": str(f.get("done_when") or "")[:300], **r}

    def _t_follow(self, title: str) -> str:
        return f"Following up: {title}" if self._lang() == "en" else f"开始跟进：{title}"

    # ---------- 动手做（相册这类材料：成品不是文档，要传素材、调 skill、跑命令、放回手机） ----------
    def acts(self, w: dict) -> bool:
        return str(w["trigger"].get("origin") or "") in [str(x) for x in pol("act_origins", ACT_ORIGINS)]

    def _act_material(self, w: dict) -> str:
        """这批素材逐条列出（带 photo_id，上传要用）：触发记下的全部观察，不只是标题里的前几条。"""
        t = w["trigger"]
        row = self.db.one("SELECT refs FROM proactive_triggers WHERE trigger_id=?", (t.get("trigger_id"),)) if t.get("trigger_id") else None
        refs = _loads(row["refs"], []) if row else list(t.get("refs") or [])
        ids = [r[4:] for r in refs if isinstance(r, str) and r.startswith("obs:")][:50]
        rows = {}
        if ids:
            sql = f"SELECT o.id, b.text, o.raw_ref FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE o.id IN ({','.join('?' * len(ids))})"
            rows = {r["id"]: r for r in self.db.all(sql, tuple(ids))}
            adb = getattr(self.app, "agent_db", None)
            if adb is not None:
                with best_effort("从 agent_sessions.db 补素材正文失败时只用主库那部分，不挡素材清单", log):
                    for r in adb.all(sql.replace("observation_bodies", "agent_observation_bodies").replace("observations", "agent_observations"), tuple(ids)):
                        rows[r["id"]] = r
        lines = []
        for i in ids:
            if r := rows.get(i):
                pid = (r["raw_ref"] or "").rsplit(":", 1)[-1] if (r["raw_ref"] or "").startswith("row:android.photos:") else ""
                lines.append(f"- {'photo_id=' + pid + '：' if pid else ''}{r['text']}")
        return _outside("\n".join(lines) or self._material_text(w, wrap=False))

    def _partial_findings(self, sid: str) -> str:
        """一轮没写出结论就被停下（到时间上限）：它已经拿到的工具结果和中途写的话，按先后原样带回，每条截短；整理交给下一步。"""
        rows = self.db.all("SELECT role, name, content FROM messages WHERE session_id=? AND role IN ('assistant','tool') AND content!='' ORDER BY created_at", (sid,))
        n = int(pol("offer_research_partial_chars", 1500))
        return "\n".join(f"- [{r['name'] or '工具'}] {r['content'][:n]}" if r["role"] == "tool" else r["content"][:n] for r in rows)

    @staticmethod
    def event_work(w: dict) -> bool:
        """这张单是他这边的事引出的（别人发来的消息、订单和物流变化、日程临近、他的反应；同判断那一步的强信号）：有时效，
        模型门里按主动链路档排（PROACTIVE = 第 3 档）。材料、外部信息引出的和直接入队的照旧按闲时档。"""
        return (w.get("trigger") or {}).get("kind") in STRONG_KINDS

    async def _worker_turn(self, sid: str, task: str, limit: float, max_steps: int | None = None, event: bool = False, llm_kind: str = "proactive.act") -> dict:
        """在后台 worker 会话（kind=task）里跑一轮，来源 proactive_work（没人在场），工具按会话白名单；超过 limit 秒（0 = 不限）停掉它起的后台命令，按 timeout 交回。
        max_steps：这一轮最多几步（None = 全局上限）；最后一步工具收走，只能照已有材料写回复、写明缺什么。
        event：这张单是他这边的事引出的（event_work），模型调用按主动链路档（第 3 档）排，排在事件、闲时的活和他开的目标前面、用户当面和交办后面；其余按闲时档。
        他开口时（T-227）：每一步调模型前停在原地给前台让路（background="low"：步间 step_yield，档位照 tier），他说完从这一步接着做，不从头来；
        让路停着的时间、在模型门里排队的时间都不算进 limit。手机任务跟着这一档派出，遇到他的手机任务让路（phone_center）。"""
        def start() -> asyncio.Task:
            # 在这一轮自己的钟里建任务：模型门排队、步间让路都由入口报成等资源，不算进 limit（11-15 sunny 第二轮）
            return bg.spawn(self.app.agent.run_turn(task, session_id=sid, origin="proactive_work", role="tasks", llm_kind=llm_kind, max_steps=max_steps,
                                                    tier=origins.PROACTIVE if event else origins.IDLE, background="low",
                                                    input_meta={"outside_seen": safety.source_label("background", "后台素材")}),  # 素材是短信 / 通知 / 邮件原文（T-008）
                            name="proactive_work.turn")  # 登记进 jobs.bg：关停、运行中心看得见这一轮，不是没登记的裸任务

        try:
            return await run_clock.run_child(start, limit)
        except run_clock.Overdue:
            self.app.procs.cancel_for(sid)
            return {"status": "timeout", "text": "", "error": f"超过 {limit:g} 秒没做完"}

    async def _act(self, wf: Workflow, w: dict) -> dict:
        """一轮后台 worker（会话 kind=task，工具按 ACT_ALLOW：读 skill、在工作区跑命令做成品、传相册素材 / 存回相册）；做出的文件由回合收尾登记成产物，交付 worker 末行「成品：路径」标的那一份（没标 = 最新登记的）。
        返回 make 同形的 {title, format, summary, artifact}；没做出文件或它判断不值得做时 outcome=NO_CHANGE。"""
        task = prompts.render("steps/proactive_work_act", title=w["brief"]["title"], ask=w["brief"]["ask"], reason=w["brief"].get("reason") or "（无）",
                              material=self._act_material(w), claims=self._claims_text(w), user=self.ws.read("USER.md")[: int(pol("user_md_chars", 1500))] or "（空）",
                              today=self._now_text(), language=i18n.locale_name(self._lang()), **self._say_inputs(w))
        sid = self.app.session_store.new_session("task", title=f"主动产出：{w['brief']['title']}",
                                         context={"proactive_work": w["work_id"], "workflow_run": wf.run_id, "allow": ACT_ALLOW, OWNER_KEY: f"work:{w['work_id']}"})
        t0 = now()
        turn = await self._worker_turn(sid, task, float(pol("act_timeout_s", 3600)), event=self.event_work(w))
        text = str(turn.get("text") or "").strip()
        text, declared = self._split_deliverable(text)
        art = self._act_output(sid, t0, declared)
        wf.code("act", {"session_id": sid, "status": turn.get("status"), "chars": len(text), "artifact_id": art and art["artifact_id"], "error": turn.get("error")},
                status="ok" if art else "failed")
        if text.startswith(("不值得做", "Not worth")) or turn.get("status") == "nothing_to_do":
            return {"outcome": NO_CHANGE, "reason": text.split("：", 1)[-1][:500] or "它判断不值得做"}
        if not art:
            raise StepError(f"没做出文件（{turn.get('status')}：{(turn.get('error') or text)[:300]}）",
                            kind=turn.get("error_kind") or ("timeout" if turn.get("status") == "timeout" else None))
        return {"title": art["title"], "format": art["format"], "summary": text[:1000], "artifact": art}

    @staticmethod
    def _split_deliverable(text: str) -> tuple[str, str]:
        """worker 说明里「成品：<路径>」那一行：摘出来（不进给用户的说明），返回 (说明, 路径)；没有就 (原文, "")。"""
        lines, declared = text.split("\n"), ""
        for i in range(len(lines) - 1, -1, -1):
            if m := DELIVERABLE.match(lines[i]):
                declared = m.group(1).strip().strip("`「」\"'")
                del lines[i]
                break
        return "\n".join(lines).strip(), declared

    def _act_output(self, sid: str, since: float, declared: str = "") -> dict | None:
        """这一轮登记的产物里要交付的那一份：worker 在说明末行标了的那份（路径对得上），没标 / 对不上就取最新登记的。不按文件类型排序，没有默认成品。"""
        rows = self.db.all("SELECT artifact_id, title, kind, path, created_at FROM artifacts WHERE session_id=? AND deleted=0 AND created_at>=? ORDER BY created_at DESC",
                           (sid, since - 1))
        if not rows:
            return None
        want = declared.strip().lstrip("./")
        best = next((r for r in rows if want and (r["path"] == want or r["path"].endswith("/" + want) or want.endswith("/" + r["path"]))), rows[0])
        return {"artifact_id": best["artifact_id"], "path": best["path"], "title": best["title"], "format": Path(best["path"]).suffix.lower().lstrip(".") or best["kind"]}

    def _goal_lines(self) -> str:
        """他进行中的目标各一行（make 这一步的输入）：做出来的东西属于哪个目标由它看着定，不按标题对词（P-21）。"""
        return self.app.goals.brief_lines(limit=int(design.policy("goals").get("goals.brief_limit", 20))) or "（没有）"

    def _pick_goal(self, w: dict, made: dict | None = None) -> tuple[dict | None, bool]:
        """brief.goal_id 指的目标还在就挂它；否则看 make 这一步填的 goal_id（要是他进行中的目标）；都没有 → (None, True) = 挂「主动发现」
        （目标晚到写文件前再建：多步转成自己的目标时就不用把「主动发现」建出来）。返回 (goal 行 | None, 是否主动发现)。"""
        gid = w["brief"].get("goal_id")
        if gid and (g := self.db.one("SELECT * FROM goals WHERE goal_id=?", (gid,))):
            return g, g["goal_id"] == self.discovery_goal_id()
        gid = str((made or {}).get("goal_id") or "").strip()
        if gid and (g := self.db.one("SELECT * FROM goals WHERE goal_id=? AND status='active' AND COALESCE(source,'user_goal')='user_goal'", (gid,))):
            return g, False
        return None, True

    def discovery_goal_id(self) -> str | None:
        gid = self.db.kv_get(DISCOVERY_KV)
        return gid if gid and self.db.one("SELECT 1 AS x FROM goals WHERE goal_id=?", (gid,)) else None

    def discovery_goal(self) -> dict:
        """系统目标「主动发现」：没有（或被用户删了）就建一个；改过名照用。"""
        gid = self.discovery_goal_id()
        if gid:
            return self.db.one("SELECT * FROM goals WHERE goal_id=?", (gid,))
        title, summary = DISCOVERY_TITLE.get(self._lang(), DISCOVERY_TITLE["zh"])
        g = self.app.goals.create(title, summary, source="assistant_tracking")
        self.app.goals.update(g["goal_id"], celebrate=False, status="retired")  # 只当产物的落脚目录，不进目标页：做完的东西在「主动发现」和产物页（FAMILIAR-主动性设计 §7）
        self.db.kv_set(DISCOVERY_KV, g["goal_id"])
        return self.db.one("SELECT * FROM goals WHERE goal_id=?", (g["goal_id"],))

    def _retire_discovery_goal(self) -> None:
        """旧版建的系统目标「主动发现」只跑一次收起来（retired），旧结果卡不再挂「目标：主动发现」；用户自己改回进行中就不再动。"""
        if self.db.kv_get(DISCOVERY_RETIRED_KV):
            return
        try:
            if gid := self.discovery_goal_id():
                if (self.db.one("SELECT status FROM goals WHERE goal_id=?", (gid,)) or {}).get("status") == "active":
                    self.app.goals.update(gid, celebrate=False, status="retired")
            self.db.kv_set(DISCOVERY_RETIRED_KV, "1")
        except Exception:  # 迁移失败不挡启动，下次再试
            log.exception("收起系统目标「主动发现」失败")

    async def _write(self, wf: Workflow, w: dict, made: dict, goal: dict) -> dict:
        """生成文件写进 goals/<slug>/files/（回复结束收集文件时不会扫到，不会挂到别人的回复上），登记产物，校验能打开。"""
        app = self.app
        fmt = made["format"]
        title = builders.BAD_NAME.sub(" ", str(made.get("title") or w["brief"]["title"])).strip()[:80] or w["brief"]["title"]
        spec_keys = builders.SPEC_KEYS.get(fmt, ())
        if fmt in ("docx", "pdf") and not (made.get("content") or (fmt == "pdf" and made.get("html"))):
            raise StepError(f"{fmt} 缺 content")
        if fmt == "pptx" and not made.get("slides"):
            raise StepError("pptx 缺 slides")
        if fmt == "xlsx" and not made.get("sheets"):
            raise StepError("xlsx 缺 sheets")
        if fmt == "md" and not str(made.get("content") or "").strip():
            raise StepError("md 缺 content")
        if fmt == "html" and not (made.get("html") or made.get("content")):
            raise StepError("html 缺 html")
        folder = f"{app.goals.goal_dir(goal)}/files"
        app.ws.path(folder).mkdir(parents=True, exist_ok=True)
        rel = builders.free_rel(app, folder, builders.file_name(title, fmt))
        out = app.ws.path(rel)
        out.touch(exist_ok=False)  # 先占名：并发的工单在 build 线程写完之前会挑到同一个文件名
        spec = None
        try:
            if fmt == "md":
                out.write_text(str(made["content"]).rstrip() + "\n", encoding="utf-8")
            elif fmt == "html":
                html = made.get("html") or f"<!doctype html><html><head><meta charset=\"utf-8\"><title>{title}</title></head><body>{builders.md_html(made['content'])}</body></html>"
                out.write_text(html, encoding="utf-8")
            else:
                spec = {"tool": "create_file", "format": fmt, "title": title, **{k: made[k] for k in spec_keys if made.get(k) not in (None, "")}}
                await builders.build(app, fmt, spec, out)
            self._check_file(out, fmt)
        except BaseException:
            out.unlink(missing_ok=True)
            raise
        kind = {"md": "markdown"}.get(fmt, fmt)
        row = app.artifacts.register(rel, session_id=None, title=title, kind=kind)
        if spec:
            builders.save_spec(app, row["artifact_id"], spec)
        await app.ws.acommit(f"proactive work: {title}")
        wf.code("write", {"artifact_id": row["artifact_id"], "path": rel, "format": fmt, "goal_id": goal["goal_id"]})
        return {"artifact_id": row["artifact_id"], "path": rel, "title": title, "format": fmt}

    @staticmethod
    def _check_file(p, fmt: str) -> None:
        if not p.is_file() or p.stat().st_size == 0:
            raise StepError(f"生成的 {fmt} 文件是空的")
        if fmt in ZIP_FORMATS and not zipfile.is_zipfile(p):
            raise StepError(f"生成的 {fmt} 文件打不开")
        if fmt == "pdf" and not p.read_bytes()[:5].startswith(b"%PDF"):
            raise StepError("生成的 pdf 文件打不开")

    def _source_context(self, w: dict, research: str) -> dict:
        snap = _loads(self.db.one("SELECT claims FROM proactive_work WHERE work_id=?", (w["work_id"],))["claims"], {})
        urls = list(dict.fromkeys(u.rstrip(".,") for u in _URL.findall(research or "")))[:20]
        return {"trigger": w["trigger"], "claims": snap.get("claims", []), "missing_claims": snap.get("missing", []),
                "reason": w["brief"].get("reason") or "", "brief": w["brief"]["ask"], "low_commitment": bool(w["brief"].get("low_commitment")),
                "sources": urls, "made_at": now()}

    # ---------- 失败与日志 ----------
    def _log(self, run_id: str | None, wid: str, outcome: str, reason: str = "") -> None:
        with self.db.write() as c:
            c.execute("INSERT INTO proactive_log(run_id,item_key,outcome,reason,created_at) VALUES(?,?,?,?,?)",
                      (run_id, f"work:{wid}", outcome, reason[:500], now()))

    def _mark_failed(self, wid: str, wf: Workflow | None, err: str, streak: bool = True, code: str = R_ERROR) -> None:
        self._set(wid, FAILED, error=err, reason_code=code, finished_at=now())
        self._log(wf.run_id if wf else None, wid, "failed", err)
        if wf:
            wf.end("failed", err, status="failed")
        if not streak:
            return
        n = max(1, int(pol("fail_streak_max", 3)))
        last = self.db.all("SELECT status FROM proactive_work WHERE status IN ('succeeded','failed','cancelled') AND finished_at IS NOT NULL "
                           "ORDER BY finished_at DESC LIMIT ?", (n,))
        if len(last) >= n and all(r["status"] == "failed" for r in last) and float(self.db.kv_get(PAUSE_KV) or 0) <= now():
            mins = float(pol("fail_pause_minutes", 60))
            self.db.kv_set(PAUSE_KV, str(now() + mins * 60))
            self._log(wf.run_id if wf else None, wid, "paused", f"连续 {n} 张工单失败，暂停 {mins:g} 分钟")
            log.warning("proactive work: %d failures in a row, pausing %g min", n, mins)

    # ---------- 出口卡没出成的补出（G-C1-03） ----------
    def _emit_exit(self, event: str, payload: dict) -> None:
        """做完 / 提议写好了交给出口出卡（proactive_exits 是同步观察者，出错只记日志）：先记一笔待出，出口收完划掉；
        出错留着，例行检查（proactive_exits.housekeep → exits_due）补出。"""
        pend = _loads(self.db.kv_get(EXIT_PENDING_KV), {})
        pend[payload["work_id"]] = {"event": event, "payload": payload, "at": now(), "tries": 0}
        self.db.kv_set(EXIT_PENDING_KV, dumps(pend))
        self.bus.emit(event, payload)

    def exit_settled(self, wid: str | None, failed: bool = False) -> None:
        """出口处理完这张单（failed=True：补出又出错，记一次，到 exit_retry_max 次不再补）。"""
        pend = _loads(self.db.kv_get(EXIT_PENDING_KV), {})
        if not wid or wid not in pend:
            return
        if failed and int(pend[wid].get("tries") or 0) + 1 < max(1, int(pol("exit_retry_max", 3))):
            pend[wid]["tries"] = int(pend[wid].get("tries") or 0) + 1
        else:
            if failed:
                log.error("proactive work %s: 出口卡补了几次都没出成，不再补", wid)
            pend.pop(wid)
        self.db.kv_set(EXIT_PENDING_KV, dumps(pend) if pend else None)

    def exits_due(self) -> list[tuple[str, str, dict]]:
        """出口卡还没出成、记下超过 exit_retry_after_seconds 的：[(work_id, event, payload)]。"""
        cut = now() - float(pol("exit_retry_after_seconds", 60))
        pend = _loads(self.db.kv_get(EXIT_PENDING_KV), {})
        return [(wid, it["event"], it["payload"]) for wid, it in pend.items() if isinstance(it, dict) and float(it.get("at") or 0) <= cut]

    # ---------- 查询（C1'-3 用） ----------
    def source_context(self, artifact_id: str) -> dict | None:
        r = self.db.one("SELECT meta FROM artifacts WHERE artifact_id=?", (artifact_id,))
        return _loads(r["meta"], {}).get("source_context") if r else None

    def list(self, status: str | None = None, goal_id: str | None = None, limit: int = 50) -> list[dict]:
        conds = [(k, v) for k, v in (("status", status), ("goal_id", goal_id)) if v]
        where, args = [f"{k}=?" for k, _ in conds], [v for _, v in conds]
        w = (" WHERE " + " AND ".join(where)) if where else ""
        rows = self.db.all(f"SELECT work_id FROM proactive_work{w} ORDER BY created_at DESC LIMIT ?", (*args, max(1, min(200, int(limit)))))
        return [self._public(self.get(r["work_id"])) for r in rows]

    @staticmethod
    def _public(w: dict) -> dict:
        out = {k: w.get(k) for k in ("work_id", "status", "trigger", "claim_ids", "brief", "goal_id", "artifact_id", "summary", "error", "reason_code", "attempts")}
        for k in ("created_at", "started_at", "finished_at"):
            out[k] = int(w[k] * 1000) if w.get(k) else None
        if w.get("source_context") is not None:
            out["source_context"] = w["source_context"]
        return out


# ---------- RPC（proto/CONTRACT.md「主动产出执行」，归 proactive 模块；工作单本身的 list/get 归 C1'-1）----------


def routes(app) -> "list[Route]":

    async def enqueue(p, conn):
        p = p or {}
        return app.proactive_work.enqueue(p.get("trigger"), p.get("claim_ids") or [], p.get("brief"))

    async def lst(p, conn):
        p = p or {}
        return {"items": app.proactive_work.list(p.get("status"), p.get("goal_id"), int(p.get("limit") or 50)),
                "discovery_goal_id": app.proactive_work.discovery_goal_id()}

    async def get(p, conn):
        return app.proactive_work._public(app.proactive_work.get(str((p or {}).get("work_id") or "")))

    return [
        Route("proactive.enqueue_work", enqueue, owner="U19-proactive", kind="write", audience="internal", category="ops"),
        Route("proactive.work.runs", lst, owner="U19-proactive", kind="read", audience="internal", category="ops"),
        Route("proactive.work.run", get, owner="U19-proactive", kind="write", audience="internal", category="ops")]


def services() -> list:
    from ..base.lifecycle import Service

    return [Service("proactive_work.recover", "U19-proactive", "recover", "proactive_work.recover", recover_only=True),
            Service("proactive_work.attach", "U19-proactive", "recover", "proactive_work.attach", after=("proactive_work.recover",))]
