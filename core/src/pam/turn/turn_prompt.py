# 拼提示词：系统提示词、本轮上下文、历史消息怎么裁剪和装饰、记忆摘要怎么带进去。
# 只读不写，不碰停止 / 排队 / 工具；给模型的每个字与拆出前逐字相同（tests/test_turn_golden.py 把关）。
from __future__ import annotations

import json
import re
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from ..chat import archive_return
from ..model import reasoning as thinkflow
from ..base import design, locale as i18n, steplabel, tail as tailshape
from .. import prompts
from ..guard import safety
from ..mesh.nodes import public_nodes_of
from ..chat import output_prefs
from ..phone import phone_use
from ..runtime import capabilities
from ..initiative import proactive_settings
from . import reply, reply_tools
from .context_assembler import ContextAssembler, TurnContext, window_budget_plan
from ..chat import sidechat
from ..jobs import task_steer
from . import reactions as rx
from ..store.db import dumps, now
from ..mem.memory import UNMERGED, alignment_for_prompt, display_brand, memory_recall_hit, section_body, section_names
from ..chat.persona import model_display, user_call_name
from ..guard.safety import sanitize, wrap_user_context
from ..chat.sessions import meta_of
from ..chat.soul import allowed_moods, tool_max
from ..base.tail import pair_tool_calls
from ..tools import LOADED_KEY
from ..store.workspace import ALIGNMENT_SYNTHESIS, GROUPS_INDEX, PEOPLE_INDEX, identity_body, strip_comments

if TYPE_CHECKING:
    from .agent import Agent
    from ..app import App
    from .venue import Facts

# 会话 kind -> 块集（prompts.LAYOUTS）；块集 -> 工具受众
LAYOUT_BY_KIND = {"main": "user_chat", "side": "side_chat", "feed": "side_chat", "idea": "side_chat", "goal": "side_chat",
                  "subagent": "subagent", "task": "scheduler_worker", "workflow": "subagent"}  # workflow：工作流里的 agent()
WORKER_LAYOUTS = ("scheduler_worker", "goal_loop")  # 没人在场的 worker：定时任务的一次运行、目标 loop 的一圈（pam.loops，run_turn(layout="goal_loop")）
STANDING = ("SOUL.md", "IDENTITY.md", "USER.md", "MEMORY.md", "HEARTBEAT.md", "AGENTS.md", "TOOLS.md")
_SYSTEM_EXAMPLE_TZ = ZoneInfo("Asia/Shanghai")  # 系统提示里的时间示例固定用这个时区，不随用户的时区变（前缀缓存）
_CONNECTOR_STATE_NOTES = {
    "connected": "",
    "not_configured": "（还没设置好）",
    "disconnected": "（用户已在设置里断开，不要使用）",
}
@dataclass(frozen=True)
class OriginSpec:
    """一种回合来源在生命周期里的三件事，必须逐条声明（块1，C1-10 / A:chat-status S02）：
    visible = 这一轮点亮工作状态（端上「正在回复」、并算进 user_busy() 让后台让路）；用户没发话的后台回合一律 False，真发出消息时由消息本身出现。
    buffered = 这一来源的回合整轮不往端上推 delta、确定要发才整条补发（R-D9）；由发起方显式传 buffered=True（键位、抢占语义都跟着它），
    这里写的是常态，漏传时 Agent 会提醒一次（不擅自改这一轮的行为）。
    recoverable = 进程重启后允许自动接着做（R3-17 / DEC-07）；其余来源各有各的账本，自己接回，见 turn_recovery。"""

    visible: bool
    buffered: bool
    recoverable: bool


class UnknownOrigin(ValueError):
    """提交了一个没在 ORIGIN_SPECS 里声明过的回合来源：宁可当场报错，也不猜它该不该亮工作状态。"""


# 回合来源注册表（唯一一处）：以前是 QUIET_ORIGINS 这张「不亮的名单」，漏填一个来源就悄悄点亮工作状态（灵感库就是这么漏的）。
# 现在是白名单：每个来源必须显式写清 (visible, buffered, recoverable)，没登记的来源在提交入口（Agent.run_turn）直接报错。
ORIGIN_SPECS: dict[str, OriginSpec] = {
    # 他当面开口的：主聊天 / 旁聊 —— 亮工作状态，重启后接着做（R3-17：只有这一路的回合由 turn_recovery 接）
    "chat": OriginSpec(visible=True, buffered=False, recoverable=True),
    # 单会话真人参与者：允许触发文字回复，但回合不在进程重启后自动续跑。
    # 工具 schema 与执行入口另有拒绝规则，避免通过 Owner 会话执行动作。
    "participant": OriginSpec(visible=True, buffered=False, recoverable=False),
    # 他从别的入口当面发起的那一轮：上传完接着问（upload）、在产物上追问（artifact）、点了卡片上的「好，去办」（card_confirm）、
    # 通用 user 来源（用户本人发起的输入，jobs/origins.TIER 当面档）。都是他看得见、在等的一轮（旧 QUIET_ORIGINS 里没有它们 = 亮工作状态），
    # 接回各有各的账（上传 / 产物的状态机），不归 turn_recovery 自动续跑 —— 与 block 前行为一致，只是把「为什么」写进声明。
    # 这四个来源同时登记在 llm_kinds.ORIGIN_KIND（→ chat.main，不新增类别），白名单必须覆盖 TIER 那一张表，否则这些入口一提交就报错。
    "user": OriginSpec(visible=True, buffered=False, recoverable=False),
    "upload": OriginSpec(visible=True, buffered=False, recoverable=False),
    "artifact": OriginSpec(visible=True, buffered=False, recoverable=False),
    "card_confirm": OriginSpec(visible=True, buffered=False, recoverable=False),
    # 动态条目里点「聊聊」/ 点子执行 / 跨会话消息 / 空闲通知：用户看得见的回合，但接回各有各的账本（comm.resume、点子与条目的状态机），
    # 不归 turn_recovery 自动续跑 —— 这是本块之前的既有行为，只把「为什么」写进声明，不顺手改去向
    "feed": OriginSpec(visible=True, buffered=False, recoverable=False),
    "idea": OriginSpec(visible=True, buffered=False, recoverable=False),
    "comm": OriginSpec(visible=True, buffered=False, recoverable=False),
    "comm_idle": OriginSpec(visible=True, buffered=False, recoverable=False),
    # 系统自己跑的公开示例（feeds/inspiration）：他没发话，绝不点亮工作状态、也不让后台为它让路；重启不接着做
    "inspiration": OriginSpec(visible=False, buffered=False, recoverable=False),
    # 事件触发（hooks）：外部事件引出的回合，他没在场
    "hook": OriginSpec(visible=True, buffered=False, recoverable=False),
    # 定时任务 / 目标 loop 的一圈 / 子任务 / 工作流步骤 / 主动产出：静默回合，各有各的账本
    "schedule": OriginSpec(visible=False, buffered=False, recoverable=False),
    "subagent": OriginSpec(visible=False, buffered=False, recoverable=False),
    "workflow": OriginSpec(visible=False, buffered=False, recoverable=False),
    "proactive_work": OriginSpec(visible=False, buffered=False, recoverable=False),
    # 投递类回合：整轮 buffered，确定要发才整条出现；被打断时端上什么都收不到
    "workflow_done": OriginSpec(visible=False, buffered=True, recoverable=False),
    "handoff": OriginSpec(visible=False, buffered=True, recoverable=False),
    "proactive": OriginSpec(visible=False, buffered=True, recoverable=False),
    "todo": OriginSpec(visible=False, buffered=True, recoverable=False),
}


def origin_spec(origin: str | None) -> OriginSpec:
    """这一轮来源的声明；没登记过就抛 UnknownOrigin（提交入口 fail-fast，不猜）。"""
    spec = ORIGIN_SPECS.get(origin or "")
    if spec is None:
        raise UnknownOrigin(f"未注册的回合来源 origin={origin!r}：先在 turn_prompt.ORIGIN_SPECS 里声明 (visible, buffered, recoverable)")
    return spec


def origin_visible(origin: str | None) -> bool:
    """这个来源的回合亮不亮工作状态（没登记的来源按不亮：提示词这一侧不因一个笔误就改口径）。"""
    spec = ORIGIN_SPECS.get(origin or "")
    return bool(spec and spec.visible)


def mark_echo(rows: list[dict], uid: str) -> list[dict]:
    """这一轮（uid 之后）带工具调用的助手步骤：把它的思考挂在 _echo 上，to_openai 写成 _reasoning，llm 只对要求交回的服务商发出去。
    更早的轮次一律不带：思考不进下一轮给模型的上下文。"""
    i = next((k for k, r in enumerate(rows) if r["message_id"] == uid), None)
    if i is None:
        return rows
    out = rows[: i + 1]
    for r in rows[i + 1:]:
        if r["role"] == "assistant" and r.get("tool_calls") and '"reasoning"' in (r.get("meta") or ""):
            text = thinkflow.echo_text(meta_of(r))
            if text:
                r = {**r, "_echo": text}
        out.append(r)
    return out


TURN_CONTEXT_OPEN = "<turn-context>"
TURN_CONTEXT_CLOSE = "</turn-context>"


def tag_turn_context(text: str, *, leading: bool = False) -> str:
    """给本轮上下文加上确定的边界标签。默认保留 `# 本轮上下文` 作为第一行（旧读取口径），
    fold 场景把整段包在 `<turn-context>…</turn-context>` 里并放在当前用户消息最前面。
    已经带标签的文本不重复包。"""
    if not text or (TURN_CONTEXT_OPEN in text and TURN_CONTEXT_CLOSE in text):
        return text
    first, sep, rest = text.partition("\n")
    if leading or first.strip() != "# 本轮上下文":
        return f"{TURN_CONTEXT_OPEN}\n{text}\n{TURN_CONTEXT_CLOSE}"
    if not sep:
        return f"{first}\n{TURN_CONTEXT_OPEN}{TURN_CONTEXT_CLOSE}"
    return f"{first}\n{TURN_CONTEXT_OPEN}\n{rest}\n{TURN_CONTEXT_CLOSE}"


def _leading_turn_context(text: str) -> str:
    if not text:
        return text
    if TURN_CONTEXT_OPEN in text and TURN_CONTEXT_CLOSE in text:
        if text.startswith(TURN_CONTEXT_OPEN):
            return text
        first, _, rest = text.partition("\n")
        inner = rest.strip()
        if inner.startswith(TURN_CONTEXT_OPEN):
            inner = inner[len(TURN_CONTEXT_OPEN):].rstrip()
        if inner.endswith(TURN_CONTEXT_CLOSE):
            inner = inner[: -len(TURN_CONTEXT_CLOSE)].strip()
        return f"{TURN_CONTEXT_OPEN}\n{first}\n{inner}\n{TURN_CONTEXT_CLOSE}"
    return f"{TURN_CONTEXT_OPEN}\n{text}\n{TURN_CONTEXT_CLOSE}"


def with_turn_context(rows: list[dict], uid: str, text: str, *, fold: bool = False) -> list[dict]:
    """本轮上下文放在这一轮输入前面，只进发给模型的消息、不入库。
    fold=False：作为一条隐藏 user 行插在 uid 前（默认；适用于所有 OpenAI 风格服务商）。
    fold=True：把带 `<turn-context>` 标签的本轮上下文并进当前用户消息正文最前面，不产生连续 user 角色；
    标签之后的用户原文逐字不变。更早的轮次不带它，历史部分每轮原样不动，前缀缓存才接得上。"""
    if not text:
        return rows
    i = next((k for k, r in enumerate(rows) if r["message_id"] == uid), None)
    if fold and i is not None:
        row = rows[i]
        wrapped = _leading_turn_context(text)
        content = row.get("content")
        if isinstance(content, list):
            parts = [dict(p) if isinstance(p, dict) else p for p in content]
            k = next((j for j, p in enumerate(parts) if isinstance(p, dict) and p.get("type") == "text"), None)
            if k is None:
                parts.insert(0, {"type": "text", "text": wrapped + "\n\n"})
            else:
                parts[k] = {**parts[k], "text": wrapped + "\n\n" + str(parts[k].get("text") or "")}
            merged = {**row, "content": parts, "_turn_folded": True}
        else:
            body = content or ""
            merged = {**row, "content": wrapped + ("\n\n" + body if body else ""), "_turn_folded": True}
        return [*rows[:i], merged, *rows[i + 1:]]
    at = len(rows) if i is None else i
    row = {"message_id": "", "role": "user", "content": tag_turn_context(text),
           "meta": dumps({"hidden": True, "turn_context": True}),
           "tool_calls": None, "tool_call_id": None, "name": None, "created_at": None}
    return rows[:at] + [row] + rows[at:]


def _example_ts(tz: Any) -> float:
    """date_time 块里时间标签示例用的时刻（他的时区里一个固定的上午）。"""
    return datetime(2026, 3, 14, 9, 30, tzinfo=tz).timestamp()


def _file_block(path: str, text: str, lang: str) -> str:
    """S-IJ-9：一个常驻文件一层"用户资料"标记，来源写文件名；里面保留 <file path> 方便按文件引用。内容先清洗。"""
    return wrap_user_context(path, f'<file path="{path}">\n{sanitize(text, lang)}\n</file>', lang, clean=False)


def _time_tagged(row: dict) -> bool:
    """S-TM-1：用户自己发的消息和后台交回（meta.handoff）带时间标签；压缩摘要、表情回应说明、运行时提醒、投递草稿这类隐藏行不带。"""
    m = row.get("meta")
    if isinstance(m, str):
        try:
            m = json.loads(m or "{}")
        except ValueError:
            m = {}
    m = m or {}
    return bool(m.get("handoff")) or not (m.get("hidden") or m.get("compaction"))


def recall_gate(query: str, mp, names=(), past_hit: bool = False) -> str:
    """召回门（P5）：这句话要不要去查记忆。纯代码、不调模型；返回 ""（不查）或原因 "past" / "name"（原因只给计数用）。
    past：A 的触发词已命中（past_hit）；时间指代交给模型判（M45：回合模块不再用词表读人话）。
    name：这句里有人物页的显示名 / 别名或在做的目标标题（提到专名就得查，不靠触发词）。
    不看的：寒暄、代词、纯命令（「帮我定个闹钟」）。"""
    q = (query or "").strip().lower()
    if not q:
        return ""
    if past_hit:
        return "past"
    if mp.get("recall.gate.names", True):
        low = [(x or "").strip().lower() for x in names]
        if any(len(n) >= 2 and n in q for n in low):
            return "name"  # 单字名不比，免得「林」这种撞上任何句子
    return ""


class PromptBuilder:
    def __init__(self, app: "App", agent: "Agent"):
        self.app = app
        self.cfg = agent.cfg
        self.ws = agent.ws
        self.db = agent.db
        self.agent = agent
        self._names: tuple | None = None  # recall_names 的 60 秒缓存：(取的时刻, 专名表)
        self.assembler = ContextAssembler()
        self.last_assembly = None  # 最近一次拼出来的命名块 + manifest（只读观测用）
        self.last_assembly_sid: str | None = None  # last_assembly 属于哪个会话（context.inspect 回退用）
        self.last_assembly_mid: str | None = None  # last_assembly 属于哪条输入消息（context.inspect 校验用）
        self._last_assemblies: dict[str, tuple[str | None, Any]] = {}  # 按会话保存的最近一次正式装配（并行会话互不覆盖）

    def set_last_assembly(self, sid: str, mid: str | None, assembly: Any) -> None:
        """记录指定会话的最近一次正式装配，并同步单槽镜像属性供只读调用方读取。"""
        self._last_assemblies.pop(sid, None)
        self._last_assemblies[sid] = (mid, assembly)
        while len(self._last_assemblies) > 64:
            self._last_assemblies.pop(next(iter(self._last_assemblies)))
        self.last_assembly = assembly
        self.last_assembly_sid = sid
        self.last_assembly_mid = mid

    def clear_last_assembly(self, sid: str) -> None:
        """只清这一个会话的装配；旧单槽属于它时才一起清，免得别的会话的观测被连带抹掉。"""
        self._last_assemblies.pop(sid, None)
        if self.last_assembly_sid == sid:
            self.last_assembly = None
            self.last_assembly_sid = None
            self.last_assembly_mid = None

    def get_last_assembly(self, sid: str) -> tuple[str | None, Any]:
        """取指定会话的装配；缓存未命中时仅当单槽镜像明确属于该会话才返回。"""
        found = self._last_assemblies.get(sid)
        if found is not None:
            return found
        if self.last_assembly_sid == sid:
            return self.last_assembly_mid, self.last_assembly
        return None, None

    def _input_source(self, sid: str, turn_ref: str | None = None) -> dict:  # default-ok: None = 没有本轮输入消息时回退读会话最后一条用户消息（预览/测试）
        """这一轮输入的来源元数据（只读）：点卡 / 浏览器插话等才需要 shared/input_actions 说明。"""
        row = None
        try:
            if turn_ref:
                row = self.db.one("SELECT meta FROM messages WHERE message_id=?", (turn_ref,))
            if row is None and sid:
                row = self.db.one("SELECT meta FROM messages WHERE session_id=? AND role='user' ORDER BY created_at DESC, rowid DESC LIMIT 1", (sid,))
        except (sqlite3.DatabaseError, OSError, ValueError, TypeError, AttributeError):
            row = None
        meta = meta_of(row) if row else {}
        src = meta.get("input") if isinstance(meta, dict) else None
        return src if isinstance(src, dict) else {}

    def fixed_window_plan(self, model: str | None = None) -> dict | None:  # default-ok: None = 使用当前配置的默认 chat 模型（不影响大窗口返回 None）
        """指定（或当前对话默认）模型窗口很小时（<= 48K）返回固定开销预算计划，供系统提示 / 工具 schema 裁剪；大窗口返回 None。"""
        try:
            from ..model import model_profile

            model = model or self.cfg.model_for("chat")
            learned_lookup = getattr(getattr(self.app, "llm", None), "learned_ctx", None)
            learned = learned_lookup(model) if callable(learned_lookup) else None
            window = model_profile.context_window(self.cfg, model, learned)
            if window <= 49152:
                return window_budget_plan(window)
        except (ImportError, AttributeError, TypeError, ValueError, KeyError):
            return None
        return None

    def runtime_files(self, layout: str = "user_chat", sid: str | None = None) -> str:
        """常驻文件全文注入（逆向 B2-3）：不设总字数上限、不整篇省略任何文件（放不下由整轮上下文预算处理）。
        portrait 模式下 MEMORY.md 换成摘要，各部分自己的上限见 memory_digest。
        相处总结只给 memory.toml inject.alignment_layouts 里的会话，注入副本去掉 evidence、按节守上限（M-INJ-3～5）。"""
        ws, mp = self.ws, design.policy("memory")
        parts = []
        strip = design.policy("persona").get("standing.strip_html_comments", True)  # P-FILE-5：模板说明只写在注释里，注入前去掉
        from ..mem.memory_files import persona_rel

        for name in STANDING:
            rel = persona_rel(self.app, sid, name)  # 多 Bot：非主 Bot 的 IDENTITY / SOUL / MEMORY 读 bots/<bot_id>/（主 Bot 不变）
            if name == "MEMORY.md" and rel == name and mp.get("inject.memory_mode", "portrait") == "portrait":
                text = self.memory_digest()  # 整理好的摘要，不是全文（docs/design/portrait.md §E）
            else:
                raw = identity_body(ws.read(rel)) if name == "IDENTITY.md" else ws.read(rel)  # 旋钮 frontmatter 不给模型看（陪伴层 §1.2）
                text = strip_comments(raw) if strip else raw.strip()
                if name in ("USER.md", "MEMORY.md"):
                    text = display_brand(text)
            if not text:
                continue
            parts.append(_file_block(rel, text, i18n.effective(self.app)))
        # 派生的常驻上下文（逆向 H5）：people / groups 索引只放头部（按亲近度，R-REL-26），ALIGNMENT_SYNTHESIS.md（用来校准语气与姿态）
        rp = design.policy("relationships")
        derived = [(PEOPLE_INDEX, rp.get("index.people_head", 12)), (GROUPS_INDEX, rp.get("index.groups_head", 12))] if self.app.modules.enabled("relationships") else []
        if layout in mp.get("inject.alignment_layouts", ["user_chat", "side_chat", "proactive_delivery"]):
            derived.append((ALIGNMENT_SYNTHESIS, 0))
        for rel, head in derived:
            text = strip_comments(ws.read(rel)) if strip else ws.read(rel).strip()
            if not text:
                continue
            if rel == ALIGNMENT_SYNTHESIS:
                text = alignment_for_prompt(text, mp.get("inject.alignment_max_chars", 3000), i18n.effective(self.app))
            if head:
                rows = [ln for ln in text.splitlines() if ln.startswith("- ")]
                more = (f"\n({len(rows) - head} more in {rel})" if i18n.effective(self.app) == "en" else f"\n（还有 {len(rows) - head} 条，见 {rel}）")
                text = "\n".join(rows[:head]) + (more if len(rows) > head else "")
            parts.append(_file_block(rel, text, i18n.effective(self.app)))
        return "\n\n".join(parts)

    def memory_digest(self) -> str:
        """每轮注入的 MEMORY.md（inject.memory_mode=portrait，docs/design/portrait.md §E）：整理好的结果，不是全文。
        画像按主题（≤ inject.portrait_chars；还没有画像时 MEMORY.md 去掉偏好、边界后按行截到 inject.fallback_chars）+ 边界（整节）+ 偏好（和边界合计 ≤ inject.rules_chars）。"""
        mp, lang = design.policy("memory"), i18n.effective(self.app)
        zh = lang != "en"
        factor = 1 if zh else mp.get("page.portrait_en_factor", 3)
        secs = section_names(lang)
        md = strip_comments(self.ws.read("MEMORY.md") or "")
        out = []
        portrait = self.app.portrait.for_prompt(int(mp.get("inject.portrait_chars", 800) * factor))
        if portrait:
            out.append(("## 整体了解（按主题整理）\n" if zh else "## Overall picture (by theme)\n") + portrait)
        else:
            cap, rows, size, more, sec = int(mp.get("inject.fallback_chars", 1200) * factor), [], 0, 0, ""
            for raw in display_brand(md).splitlines():
                ln = raw.strip()
                if ln.startswith("## "):
                    sec = ln[3:].strip()
                if not ln or ln.startswith("# ") or sec in (secs[1], secs[4]):
                    continue
                if not ln.startswith("## ") and size + len(ln) > cap:
                    more += 1
                    continue
                rows.append(ln)
                size += 0 if ln.startswith("## ") else len(ln)
            rows = [ln for i, ln in enumerate(rows) if not ln.startswith("## ") or (i + 1 < len(rows) and not rows[i + 1].startswith("## "))]
            if rows:
                out.append("\n".join(rows) + ((f"\n（还有 {more} 条没放进来）" if zh else f"\n({more} more not shown)") if more else ""))
        bound, prefs = [ln.strip() for ln in section_body(md, secs[4])], [ln.strip() for ln in section_body(md, secs[1])]
        if bound:
            out.append(f"## {secs[4]}\n" + "\n".join(bound))
        room, kept = int(mp.get("inject.rules_chars", 800) * factor) - sum(map(len, bound)), []
        for ln in prefs:
            if len(ln) > room:
                break
            kept.append(ln)
            room -= len(ln)
        if kept:
            out.append(f"## {secs[1]}\n" + "\n".join(kept))
        if not out:
            return ""
        out.append("（这里是整理后的摘要，不是全部记忆。具体的事、原话、日期用 memory.search 查。）" if zh
                   else "(This is a summary, not everything remembered. Use memory.search for specifics, quotes and dates.)")
        return "\n\n".join(out)

    def memory_hits(self, sid: str = "", query: str = "", turn_ref: str | None = None, preview: bool = False) -> str:
        """每轮直接带上的记忆要点（companion §3.4）。
        四类固定槽位，每轮都给：还没整理进 MEMORY.md 的边界、还没整理进 USER.md 的（称呼、时区等）、
        记忆窗口（memory.toml [auto_hits] recent_explicit_window_secs）内他明说「记住」的、7 天内的安排和答应的事。
        四类之外再按**本轮用户原话**补一次相关检索（memory.toml [auto_hits] recall_by_query 灰度键；关掉逐字节回旧行为）：
        命中的 claim 按相关度取 auto_hits.query_hits 条排在最前面，与四类按 claim_id 去重、整节限 query_chars 字；
        四类的语义、条数、顺序都不动。同时「7 天内的安排」也按这条 query 相关度优先（一条都没命中仍是时间序，见 mem.upcoming）。
        原话取本轮输入（build_prompt 传进来的 query 就是这一轮他说的话；预览这类没传时退回会话里最后一条用户消息）。
        四类和相关命中都空时返回「（无）」：context/memory_hits 块不在 prompts.REQUIRES 里，空串会留下一个没有内容的标题。
        sid / query / turn_ref 给了就把这一轮真进 prompt 的几条交给 mem.log_recall 留痕（凭什么进过这次 prompt 靠它回答）；
        turn_ref 不给时按会话里最后一条用户消息算（预览、测试里没有输入消息就不落库）。"""
        mp, mem = design.policy("memory"), self.app.memory
        lang = i18n.effective(self.app)
        zh = lang == "zh"
        q = (query or "").strip() or self.last_user_input(sid)  # 本轮原话：调用方给的这一轮输入优先，没给才去会话里取最后一条
        parts: list[str] = []
        pick: list[dict] = []  # 这一轮真进 prompt 的（按出现顺序，四类各一次）：交给 mem.log_recall
        fence = getattr(mem, "fenced", None)  # P4 读侧围栏（说法在 forget_block.fence_hit）：memory.py 侧还没实现 fenced() 时不过滤，别跨文件补
        keep = lambda c: not (fence and fence(c))  # noqa: E731 —— 他说过别记的说法不进每轮注入（库里留着，记忆页照旧查得到）；要整行给，判断里有墓碑的解禁时间窗
        bl = [c for c in mem.open_claims(("pending", "accepted", "queued", "retry", "stuck")) if c["kind"] == "boundary" and keep(c)]
        if bl:
            pick += bl
            # 每行都走 claim_line：来源分级（他亲口说 / 手机读到 / 他人临时未证实）和日期一起给模型（CORE-ARCH-3）
            parts.append(("边界（还没整理进 MEMORY.md）：\n" if zh else "Boundaries (not yet in MEMORY.md):\n") + "\n".join(f"- [{c['claim_id']}] {mem.claim_line(c)}" for c in bl))
        us = [c for c in mem.open_claims(("pending", "accepted", "queued", "retry", "stuck"), target="user") if c["kind"] != "boundary" and keep(c)]
        if us:  # 称呼、时区这类刚记下、USER.md 还没整理进去的（最多晚一小时）：先每轮给，免得他刚说的名字下一轮就忘
            pick += us[-8:]
            parts.append(("关于他、还没整理进 USER.md 的：\n" if zh else "About him, not yet in USER.md:\n") + "\n".join(f"- [{c['claim_id']}] {mem.claim_line(c)}" for c in us[-8:]))
        cut = now() - mp.get("auto_hits.recent_explicit_window_secs", 7200)
        rx = [c for c in mem.open_claims(UNMERGED, target="memory") if c["explicit"] and c["created_at"] >= cut and c["kind"] != "boundary" and keep(c)]
        if rx:  # 他明说“记住”的、MEMORY.md 还没整理进去的：每轮给，免得常驻的旧 MEMORY.md 或措辞不同的检索盖过新说法
            pick += rx[-8:]
            parts.append(("明确记下（还没整理进 MEMORY.md，如与旧记录冲突以此为准）：\n" if zh
                          else "Explicitly noted (not yet in MEMORY.md; if it conflicts with older entries, this wins):\n")
                         + "\n".join(f"- [{c['claim_id']}] {mem.claim_line(c)}" for c in rx[-8:]))
        up = [c for c in mem.upcoming(query=q) if keep(c)]
        if up:
            pick += up
            parts.append(("7 天内的安排和答应的事：\n" if zh else "Plans and promises in the next 7 days:\n")
                         + "\n".join(f"- [{c['claim_id']}] {mem.claim_line(c)}" for c in up))
        rel = self._query_section(mp, mem, q, pick, zh)  # 四类之外的相关命中：排在最前，和四类去重
        if rel:
            parts.insert(0, rel["text"])
        if not preview:
            self._log_recall(mem, (rel["rows"] if rel else []) + pick, sid, q or query, turn_ref)
        text = "\n\n".join(parts)
        if not text:
            return "（无）" if zh else "(none)"
        # B:safety-diligence S-IJ-9：记忆要点是用户资料，包标记并清洗
        return wrap_user_context("记忆要点", text, lang)  # 来源标签是给模型的协议，中英文实例同一个；调用方只有这一处

    def _query_section(self, mp, mem, query: str, pick: list[dict], zh: bool) -> dict | None:
        """按本轮原话补的那一节（auto_hits.recall_by_query）。返回 {text, rows}：rows 是留痕用的（带真实 score / rank）。
        和四类固定槽位按 claim_id 去重、条数按 auto_hits.query_hits、整节按 auto_hits.query_chars 限长（放不下的整行丢）。
        灰关（recall_by_query = false）、没有原话、或 memory.py 侧还没有 query_hits 时返回 None：注入块与旧行为逐字节相同。"""
        if not mp.get("auto_hits.recall_by_query", True) or not query:
            return None
        fn = getattr(mem, "query_hits", None)  # 老 memory.py 没有这个方法：退回纯四类，不动别的
        if fn is None:
            return None
        taken = {c.get("claim_id") for c in pick}
        limit, room = int(mp.get("auto_hits.query_hits", 3)), int(mp.get("auto_hits.query_chars", 600))
        lines, rows, used = [], [], 0
        for h in fn(query, top_k=max(limit * 2, limit + 3)):  # 多取几条：和四类去重之后还要够 limit
            if h["claim_id"] in taken:
                continue
            line = f"- [{h['claim_id']}] {h['text']}"
            if used + len(line) > room:  # 预算放不下这一行：整行丢，不截半句
                break
            taken.add(h["claim_id"])
            used += len(line)
            lines.append(line)
            rows.append({"claim_id": h["claim_id"], "ref": h["claim_id"], "score": h.get("score"), "rank": len(rows) + 1})
            if len(lines) >= limit:
                break
        if not lines:
            return None
        head = ("和这轮说的有关（按本轮原话检索，相关度从高到低）：\n" if zh
                else "Related to what he just said (ranked by relevance, best first):\n")
        return {"text": head + "\n".join(lines), "rows": rows}

    def last_user_input(self, sid: str) -> str:
        """会话里最后一条用户消息的原文（_save_input 在 build_prompt 之前写好）。没有会话 / 没有消息就是空串。"""
        if not sid:
            return ""
        r = self.db.one("SELECT content FROM messages WHERE session_id=? AND role='user' ORDER BY created_at DESC, rowid DESC LIMIT 1", (sid,))
        return (r["content"] or "") if r else ""

    def _log_recall(self, mem, pick: list[dict], sid: str, query: str, turn_ref: str | None = None) -> None:
        """P6 注入留痕（一轮一条）：这一轮哪几条记忆进了 prompt。memory.py 侧没有 log_recall 就什么也不做；
        每行带真实的 score / rank（相关命中 = 检索分和名次；四类直给的 score 记 1.0、rank 是它在注入块里的行序），
        以后诊断「这次为什么没带那一条」靠它回答，不再整列 NULL。
        turn_ref 是这一轮的输入消息 id（_save_input 在 build_prompt 之前写好；没传就按最后一条用户消息算）。"""
        fn = getattr(mem, "log_recall", None)
        if fn is None or not pick or not sid:
            return
        if not turn_ref:
            r = self.db.one("SELECT message_id FROM messages WHERE session_id=? AND role='user' ORDER BY created_at DESC, rowid DESC LIMIT 1", (sid,))
            turn_ref = r["message_id"] if r else None
        rows = [{"at": now(), "session_id": sid, "turn_ref": turn_ref, "query": query,
                 "ref": c.get("claim_id") or c.get("ref"), "claim_id": c.get("claim_id"),
                 "score": 1.0 if c.get("score") is None else c.get("score"),
                 "rank": c.get("rank") if c.get("rank") is not None else i, "injected": True}
                for i, c in enumerate(pick, 1)]
        try:
            fn(rows, session_id=sid, turn_ref=turn_ref, query=query)  # at / ref / claim_id / score / rank 在行里，sid / turn_ref / query 走参数
        except TypeError:  # 那边的签名还没落地：不影响这一轮
            return

    def _recall_hit(self, query: str, triggers: list[str], mp) -> bool:
        """触发词匹配（A 的匹配器在 mem/memory.py）：那边加了 mute 参数就用上，还是旧签名就按原口径比。"""
        try:
            return memory_recall_hit(query, triggers, mp.get("recall.mute", ""))
        except TypeError:  # 旧签名：memory.py 侧的 A-1 还没落地
            return memory_recall_hit(query, triggers)

    def recall_names(self) -> list[str]:
        """召回门的专名：人物页上的显示名 / 别名 + 他在做的目标标题。名单缓存 60 秒——people_graph.view 自己按目录 mtime
        缓存，目标列表不缓存（目标几百个时每轮 rebuild 不划算）。同时失效：人物页改写、目标变动最多晚一分钟。"""
        if self._names and time.monotonic() - self._names[0] < 60:
            return self._names[1]
        out: list[str] = []
        try:
            from ..mem import people_graph

            v = people_graph.view(self.app.relationships)
            out = [r["display_name"] for r in v["people"].values()] + [n for ns in v["alias"].values() for n in ns]
        except (AttributeError, KeyError, OSError):  # 人物关系关着 / 名单还没建：只认目标标题，不影响这一轮
            out = []
        out += [g["title"] for g in self.app.goals.own("active")]
        got = [n for n in (str(x or "").strip() for x in out) if len(n) >= 2]
        self._names = (time.monotonic(), got)
        return got

    def todo_text(self, sid: str) -> str:
        """注入下一轮的清单：goals.toml todo.inject_finished=false 时只给 pending / in_progress / blocked（已完成的会被重做）。"""
        r = self.db.one("SELECT items FROM todos WHERE session_id=?", (sid,))
        items = json.loads(r["items"]) if r else []
        if not design.policy("goals").get("todo.inject_finished", False):
            items = [i for i in items if i.get("status") not in ("completed", "cancelled")]
        return "\n".join(f"- [{i['status']}] {i['text']}" for i in items) or "（无）"

    def layout_for(self, sid: str, override: str | None = None) -> str:
        return override or LAYOUT_BY_KIND.get(self.app.session_store.session(sid)["kind"], "side_chat")

    def participant_rows(self, rows: list[dict]) -> list[dict]:
        """参与者只看到共享会话的文字与安全折叠工具摘要，不回放原始工具往返。"""
        hidden_inputs = {row.get("message_id") for row in rows
                         if row.get("role") == "user" and meta_of(row).get("hidden") and row.get("message_id")}
        visible_replies = {row.get("reply_to") for row in rows
                           if row.get("role") == "assistant" and isinstance(row.get("content"), str)
                           and row["content"].strip() and not meta_of(row).get("hidden") and row.get("reply_to")}
        results: dict[str, dict] = {}
        for row in rows:
            if row.get("role") != "tool" or not isinstance(row.get("tool_call_id"), str):
                continue
            results[row["tool_call_id"]] = meta_of(row)
        visible = []
        for row in rows:
            if row.get("role") not in ("user", "assistant"):
                continue
            content = row.get("content")
            meta = meta_of(row)
            if meta.get("hidden") or meta.get("compaction") or meta.get("turn_context"):
                continue
            text = content if isinstance(content, str) else ""
            if row.get("role") == "assistant" and row.get("tool_calls"):
                if row.get("reply_to") in hidden_inputs and row.get("reply_to") not in visible_replies:
                    continue
                try:
                    calls = json.loads(row["tool_calls"]) if isinstance(row["tool_calls"], str) else row["tool_calls"]
                except (TypeError, ValueError):
                    calls = []
                summaries = []
                if isinstance(calls, list):
                    lang = i18n.effective(self.app)
                    for call in calls:
                        if not isinstance(call, dict):
                            continue
                        function = call.get("function")
                        call_id = call.get("id")
                        if not isinstance(function, dict) or not isinstance(call_id, str):
                            continue
                        name = function.get("name")
                        if not isinstance(name, str) or not name:
                            continue
                        try:
                            args = json.loads(function.get("arguments") or "{}")
                        except (TypeError, ValueError):
                            args = {}
                        if not isinstance(args, dict):
                            continue
                        shown_name, silent = self.app.tools.call_info(name, args)
                        if silent:
                            continue
                        shown_args = self.app.redactor.redact_obj(args, lang)
                        result = results.get(call_id, {})
                        status = str(result.get("status") or "cancelled")
                        web = result.get("web") if isinstance(result.get("web"), dict) else None
                        if not web:
                            from ..tools.web import steps as websteps

                            web = websteps.step(shown_name, args)
                            if web:
                                web = self.app.redactor.redact_obj(web, lang)
                        summaries.append(steplabel.label(
                            shown_name,
                            shown_args if isinstance(shown_args, dict) else {},
                            status=status,
                            web=web if isinstance(web, dict) else None,
                            lang=lang,
                        ))
                if summaries:
                    trace = "执行过程：\n" + "\n".join(f"- {label}" for label in summaries if label)
                    if trace != "执行过程：":
                        text = (text.rstrip() + "\n\n" + trace).strip()
            if not text.strip():
                continue
            # HTTP Participant history renders only the message text. Drop attachment/source
            # metadata and reply targets so model formatting cannot reveal hidden material. Tool
            # rows contribute only the same bounded step label shown in the collapsed Owner trace.
            visible.append({
                "message_id": row.get("message_id"),
                "role": row["role"],
                "content": text,
                "meta": "{}",
                "created_at": row.get("created_at"),
                "tool_calls": None,
                "tool_call_id": None,
                "name": None,
                "reply_target": None,
            })
        return visible

    def build_system(self, sid: str, query: str, goal_id: str | None, extra: str = "", layout: str | None = None,
                     origin: str = "chat", venue_facts: "Facts | None" = None, preview: bool = False) -> str:
        """系统提示和本轮上下文连成一段：看这一轮模型拿到的全部指令时用。发给模型的是 build_prompt 分开的两份。"""
        system, turn = self.build_prompt(sid, query, goal_id, extra, layout, origin, venue_facts, preview=preview)
        return system + ("\n\n" + turn if turn else "")

    def _note_done(self, get, clear, pending: list | None) -> None:
        """一次性说明用完了：清掉标记。有 pending 就只登记，等模型真收到了再清；清的时候标记值没变才清（这期间又记了新的，留给下一轮）。
        get / clear 由调用处用字面键写（kv 键要在调用处看得出前缀，登记与属主检查才读得到）。"""
        val = get()
        if pending is None:
            clear()
        else:
            pending.append(lambda: clear() if get() == val else None)

    def _connectors_catalog(self, app: "App", *, static: bool = True) -> str:
        """静态目录去掉实时连接状态；实时 connected / not_configured / disconnected 进本轮 runtime-context。"""
        text = app.connectors.prompt_list()
        if not static:
            return text
        for note in _CONNECTOR_STATE_NOTES.values():
            if note:
                text = text.replace(note, "")
        return text

    def _runtime_live_text(self, app: "App") -> str:
        """本轮实时事实（连接器连接状态、手机 / Mac 在线状态）：只进本轮上下文，不进系统提示。"""
        lines: list[str] = []
        if app.modules.enabled("connectors"):
            try:
                rows = [c for c in app.connectors.visible() if c.get("include_in_prompt")]
            except (AttributeError, KeyError, TypeError, ValueError):
                rows = []
            if rows:
                def _state_text(row: dict) -> str:
                    state = str(row.get("state") or "")
                    note = _CONNECTOR_STATE_NOTES.get(state, "")
                    return f"{row.get('name') or row.get('id')}（{row.get('id')}）={state}{note}"

                lines.append("外部服务此刻的连接状态：" + "；".join(
                    _state_text(c) for c in rows))
        try:
            nodes = public_nodes_of(app.nodes)
        except (AttributeError, KeyError, TypeError, ValueError):
            nodes = []
        if any(n.get("platform") == "macos" for n in nodes):
            online = any(n.get("platform") == "macos" and (n.get("online") or n.get("silent")) for n in nodes)
            lines.append("他的 Mac 此刻：" + ("在线" if online else "不在线") + "（以设备清单为准）")
        if any(n.get("platform") in ("windows", "linux") for n in nodes):
            online = any(n.get("platform") in ("windows", "linux") and (n.get("online") or n.get("silent")) for n in nodes)
            lines.append("他的电脑此刻：" + ("在线" if online else "不在线") + "（以设备清单为准）")
        if phone_use.phone_paired(app):
            state, node = phone_use.phone_state(app)
            lines.append("手机通道此刻：" + state + (f"（{node.get('node_id')}）" if node else ""))
        return "\n".join(f"- {x}" for x in lines)

    def build_prompt(self, sid: str, query: str, goal_id: str | None, extra: str = "", layout: str | None = None,
                     origin: str = "chat", venue_facts: "Facts | None" = None, pending: list | None = None,
                     turn_ref: str | None = None, preview: bool = False, fold_turn_context: bool | None = None,  # default-ok: turn_ref=None 回退读会话最后一条用户消息（预览/测试）；fold_turn_context=None 表示不折叠本轮上下文（正式回合由 agent 显式传）
                     model: str | None = None) -> tuple[str, str]:  # default-ok: None = 使用当前配置的默认 chat 模型（正式回合传选中模型）
        """返回 (系统提示, 本轮上下文)。系统提示只含长期不变的块，轮与轮逐字节相同才能命中推理服务的前缀缓存；
        记忆检索、相关目标、清单、现在几点、本轮指令这些每轮都变的进本轮上下文，由 _loop 放在这一轮输入前面（docs/design/prompt-prefix.md）。
        extra：只管这一轮的附加说明（子代理和工作流的系统说明），进本轮上下文；会话自带的 context.extra 留在系统提示。
        pending：「只提醒这一次」的说明（刚压缩过 / 被打断续跑 / 上一轮卡住）要清掉的标记；给了就只往里记待清动作，由回合在第一次模型回复成功后统一执行（_confirm_notes），
        这一轮在模型回话前就失败时下一轮还会再提醒；不给（预览等不真发的场合）就当场清。
        venue_facts：这一轮设备 / 环境的实时事实（pam.venue.decide，run_turn 开头算好放在 ctx.turn["venue"]），有就写成本轮指令；去哪做由模型定。
        turn_ref：这一轮的输入消息 id（ctx.turn["input_id"]），注入留痕按它挂在轮上；不给就按会话最后一条用户消息算。"""
        if origin == "participant":
            # 不读 Owner workspace、memory、goals 或 session-bound prompt variables。
            lang = i18n.effective(self.app)
            participant_vars = {
                "identity_name": "Familiar",
                "crisis_line": safety.crisis_line(lang),
                "max_bubbles": reply.max_segments(),
                "long_task_ack": prompts.render("blocks/shared/long_task_ack_text").strip(),
            }
            rendered_system = tuple(prompts.rendered("participant_chat", participant_vars, set(), context=False))
            system = "\n\n".join(text for _, text in rendered_system)
            assembly = self.assembler.assemble(TurnContext(
                layout="participant_chat", origin=origin, lang=lang,
                vars=participant_vars, system_text=system, rendered_system=rendered_system,
                rendered_turn=(),
                extra={"session_id": sid, "fold_turn_context": fold_turn_context},
            ))
            if not preview:
                self.set_last_assembly(sid, turn_ref, assembly)
            return assembly.system_text, assembly.turn_text
        if preview and pending is None:
            pending = []  # 预览只登记待清动作、不落地（_note_done 会放进这个列表等回合确认）
        app, cfg = self.app, self.cfg
        gl = app.goals
        s = self.app.session_store.session(sid)
        layout = self.layout_for(sid, layout)
        gp = design.policy("goals")
        thread_gid = s["context"].get("goal_id") if layout == "side_chat" else None  # 目标讨论线程：会话绑了目标
        thread = gl.thread_item(thread_gid) if thread_gid else ""
        goals = gl.relevant(query, limit=gp.get("goals.relevant_limit", 3), goal_id=goal_id or s["context"].get("goal_id"), pinned_only=bool(thread))
        tz = app.tasks.tz
        depth = s.get("depth") or 0
        lang = i18n.effective(self.app)  # 一个实例只服务一种语言版本
        prefs = proactive_settings.prefs_for_model(app)  # 受管块按当前 policy 现算（proactive-ui），文件里过时或被删也不影响
        now_text = safety.now_text(tz, lang)
        tz_text = str(getattr(tz, "key", None) or tz)
        time_tag_example = safety.time_tag(_example_ts(tz), tz, lang)
        device_tag_example = safety.device_tag_example(_example_ts(tz), tz, lang)
        tz_label = safety.tz_prompt_label(lang)
        tz_fixed_note = safety.fixed_offset_note(tz, lang)
        kw = {
            "chat_model": model_display(cfg.upstream_of(cfg.model_for("chat"))),  # 给用户说的模型名，不露内部 id（P-WHO-5）
            "identity_name": bot["name"] if (bot := app.bots.bot_of_session(sid)) else app.persona.identity()["name"],  # 多 Bot：非主 Bot 用自己的名字
            "user_call_name": user_call_name(app.ws.read("USER.md"), lang),  # 陪伴层 P1
            "runtime_files": self.runtime_files(layout, sid),
            # B:safety-diligence：现在（星期按语言，S-TM-10）、时间标签示例、密钥清单与遮盖词、危机热线、USER.md 时区行标签
            "now": now_text, "tz": tz_text,
            # 示例用固定时刻：系统提示里不能有随分钟变的字
            "time_tag_example": time_tag_example, "device_tag_example": device_tag_example,  # S-TM-11：动态示例进本轮上下文
            "tz_label": tz_label,  # 和 tz_from_user_md 认的行首同一个 policy 值
            "tz_fixed_note": tz_fixed_note,  # G-C8-19：USER.md 写成「UTC-5」时提醒改成城市
            "secret_patterns": safety.secret_patterns(lang), "secret_mask": safety.mask(lang), "crisis_line": safety.crisis_line(lang),
            "memory_hits": self.memory_hits(sid, query, turn_ref, preview=preview),
            "no_record": app.forget.no_record(),  # blocks/user_chat/memory：记忆页「不再记的话题」，只在他遗忘时变，不破前缀缓存
            "goal_thread": thread,
            # 进行中的目标都给：钉住的、话里对得上词的带全文，其余各一行（G-08：和哪个有关由模型自己看，不靠关键词替它挑）
            "goals": "\n\n".join(x for x in (*(gl.scope_item(g) for g in goals if not thread),
                                             gl.scope_brief(tuple(g["goal_id"] for g in goals), int(gp.get("goals.brief_limit", 20)))) if x) or "（无）",
            "tracking": gl.tracking_context(tuple(g["goal_id"] for g in goals)) or "（无）",  # 只在 tracking.enabled 时有块用它
            "todo": self.todo_text(sid),
            "brief": app.briefs.text(sid, turn_ref),
            "task_title_max": gp.get("tasks.title_max_chars", 120),
            "extra": s["context"].get("extra") or "", "turn_extra": extra,
            "depth": depth,
            # 分叉旁聊（sidechat S-14）：this_chat_forked 代替 this_chat
            **sidechat.fork_vars(s["context"], i18n.effective(self.app)),
            # 子 agent 还能不能往下派：blocks/subagent/spawn_coordinator.md 或 spawn_leaf.md（层数上限 policies/subagent.toml max_depth）
            "spawn_rule": prompts.load("blocks/subagent/spawn_coordinator" if depth < min(2, int(design.policy("subagent").get("max_depth", 2)))
                                       else "blocks/subagent/spawn_leaf").strip(),
            "proactive_preferences": wrap_user_context("PROACTIVE_PREFERENCES.md", prefs, lang) if prefs else "（无）",
            "max_sentences": int(proactive_settings.pol().get("card.message_max_sentences", 3)),  # 主动发进聊天的一条话最多几句（present.md）
            "proactive_settings": proactive_settings.summary(app) if layout == "user_chat" else "",
            "proactive_pending": app.proactive.pending_media() if layout == "user_chat" else "",  # 还没判的相册素材：他问起能接上
            "approvals_pending": reply_tools.approvals_pending_text(app, sid) if layout in ("user_chat", "side_chat") else "",  # 这个会话里在等用户确认的审批卡（M65）
            "open_replies": reply_tools.open_items_text(app, sid) if layout in ("user_chat", "side_chat") else "",
            "tasks_in_flight": task_steer.context_text(app, sid) if layout in ("user_chat", "side_chat") else "",  # 在途的手机 / 浏览器任务：话是不是给任务的由模型看着它判断（M46）
            # S-IJ-9：skill 和连接器的描述可能来自学到的或第三方装的文件，条目包"用户资料"标记并清洗；列表后面的系统说明行留在标记外
            "skills_list": safety.wrap_list("skills/", app.skills.prompt_list() + app.skills.catalog_line() if app.modules.enabled("skills") else "（无）", lang),  # 模块关着：列表为空
            # 连接器的静态目录（去掉实时连接状态）进系统提示；实时状态进本轮 runtime-context。
            "connectors_list": safety.wrap_list("connectors/", self._connectors_catalog(app, static=True) if app.modules.enabled("connectors") else "（无）", lang),
            "skills_connectors_off": "" if app.modules.enabled("skills") or app.modules.enabled("connectors") else "1",
            **safety.marker_vars(),  # injection 块里的标记词跟 policy 走（S-IJ-8/9，F31）
            # B:self-improvement：相处总结指针块（有总结才拼）、目标线索块（有验证过的线索才拼，SI-STU-9）、教训条数上限（SI-QM-4）
            "alignment_present": "1" if app.ws.read(ALIGNMENT_SYNTHESIS).strip() else "",
            "goal_leads": app.studying.leads_text() if layout == "user_chat" else "",
            "lessons_max": design.policy("self_improvement").get("lessons.max_items", 30),
            # 没答心跳但连接还在的也算连着（用到时会先试一次）：这块不跟着心跳抖，系统提示的前缀才稳
            "mac_online": "1" if app.modules.enabled("computer_use") and any(n.get("platform") in ("macos", "windows", "linux") and (n.get("online") or n.get("silent")) for n in public_nodes_of(app.nodes)) else "",
            "mac_paired": "1" if app.modules.enabled("computer_use") and any(n.get("platform") in ("macos", "windows", "linux") for n in public_nodes_of(app.nodes)) else "",
            "phone_paired": "1" if phone_use.phone_paired(app) else "",  # 在不在线都算：上下线不改系统提示
            # 这一轮每个领域走哪条通道（CORE-ARCH-1，pam.runtime.capabilities）：按这一轮真挂上的工具 + 模块开关现算，
            # 替掉以前写死在 shared/tools.md 里的「某能力没开放」静态文案。只依赖配置与挂载（不跟在线状态抖），系统提示照样逐轮字节相同。
            "capability_manifest": capabilities.render_layout(app, layout, depth, session_id=sid) if "shared/tools" in prompts.LAYOUTS[layout] else "",
            # W2-T5：本轮只读运行态快照只进主聊天 / 旁聊的本轮上下文（不破系统提示前缀）
            "supervisor_snapshot": capabilities.render_supervisor(app, sid, lang) if layout in ("user_chat", "side_chat") else "",
            "runtime_context": self._runtime_live_text(app),
        }
        from ..workflows import prompt_vars as workflow_vars

        kw.update(output_prefs.prompt_vars(app))  # 产出偏好：拼 shared/output_cards 还是 shared/output_documents
        kw.update(workflow_vars(app))  # shared/workflows 的规模数字（块归 workflows 模块，关着框架不拼）
        kw["max_bubbles"] = reply.max_segments()  # shared/formatting 里「最多几个气泡」：和拆分用同一个数（message_breaks.max_segments）
        kw["soul_moods"] = ("、" if lang == "zh" else ", ").join(allowed_moods())  # soul.expression / soul.tag_reminder（affect.allowed）
        kw["soul_tool_max"] = tool_max()  # soul.expression 里 avatar.set_state 每轮次数（tool.max_per_turn）
        rp = rx.pol()  # reactions.guide 的变量（B:react-core §6.1）；level=off 或会话类型不在 assistant.sessions 时整块不拼
        rlevel = str(rp.get("assistant.level", "normal"))
        kw["reaction_level_text"] = rp.get(f"assistant.level_text.{rlevel}", "")
        kw["care_emoji"] = rp.get("assistant.care_emoji", "🫶")
        kw["ack_emoji"] = " 或 ".join(rp.get("assistant.ack_emoji", rx.ACK))
        kw["reaction_palette"] = " ".join(rp.get("assistant.palette", rx.PALETTE)) if rlevel != "ack" else kw["ack_emoji"]  # ack 档只放行“收到”表情
        on = rlevel != "off" and rx.SESSION_CLASS.get(s["kind"]) in rp.get("assistant.sessions", ["main", "side"])
        detached = layout in (*WORKER_LAYOUTS, "proactive_delivery")  # 没人在等回话：不写“我接下了”（Muse task_acknowledgment 只用于直接对话）
        ack = "detached" if detached else "react" if on and layout in ("user_chat", "side_chat") else "text"
        kw["long_task_ack"] = prompts.render(f"blocks/shared/long_task_ack_{ack}", ack_emoji=kw["ack_emoji"]).strip()  # message_breaks 第 4 条（RS-21）
        skip = set() if on else {"shared/reactions"}
        mod_skip = self.app.modules.skip_blocks()  # 关着的功能模块拥有的提示块（pam.modules：browser_routing、soul、goals…）
        skip |= mod_skip
        # 系统提示只放静态 / 配置块：时间示例、时区、固定偏移提醒等动态值只进本轮上下文的 time-context。
        sys_time = {
            "tz": "以本轮上下文里的「时间与时区」为准",
            "time_tag_example": safety.time_tag(_example_ts(_SYSTEM_EXAMPLE_TZ), _SYSTEM_EXAMPLE_TZ, lang),
            "device_tag_example": safety.device_tag_example(_example_ts(_SYSTEM_EXAMPLE_TZ), _SYSTEM_EXAMPLE_TZ, lang),
            "tz_label": tz_label,
            "tz_fixed_note": "",
        }
        system_kw = {**kw, **sys_time}
        rendered_system = tuple(prompts.rendered(layout, system_kw, skip or None, context=False))
        system = "\n\n".join(text for _, text in rendered_system)
        extra_system: list[str] = []
        inp_src = self._input_source(sid, turn_ref)
        # shared/input_actions 只在用户点了卡 / 从浏览器窗口插话时才需要（普通打字输入省掉 ~1.2k 字符）。
        # 它放本轮上下文（turn-directives）而不是 static system：打字与点卡轮次的 system_prefix_sha256 保持一致，前缀缓存不断。
        inp_actions = ""
        if layout in ("user_chat", "side_chat") and (inp_src.get("via") in ("click", "browser_steer") or inp_src.get("ref")):
            inp_actions = prompts.render("blocks/shared/input_actions").strip()
        if origin == "idea":
            extra_system.append(prompts.render("idea_execute").strip())
        if s["context"].get("agent_type"):
            from ..tools.subagent.subagents import type_note

            extra_system.append(type_note(s["context"]["agent_type"], lang, s["context"].get("extra_allow"), s["context"].get("allow")))
        extra_system = [x for x in extra_system if x]
        if extra_system:
            system += "\n\n" + "\n\n".join(extra_system)
        plan = self.fixed_window_plan(model)
        chat_like = layout in ("user_chat", "side_chat", *WORKER_LAYOUTS, "proactive_delivery")
        # 只有用户自己写的这一句才跟他的语言：user_chat / side_chat 且不是 Core 起的回合。todo 续跑、点子执行（idea_execute.md）的
        # 隐藏输入是中文模板，定时任务、主动投递、子 agent、管线步骤的输入也不是他的话，一律固定用实例语言（B:reply-style RS-15）
        direct = layout in ("user_chat", "side_chat") and origin_visible(origin) and origin != "idea"
        if direct:
            names = ["output_language"]
            if lang == "en":
                names.append("output_language_en")  # 用户直接对话：默认英文，但用户用别的语言写时跟着他（B:reply-style RS-15）
        else:
            names = ["output_language_system"]
        if lang == "en" and chat_like:
            names.append("output_language_en_phrasing")  # 中文示范句的英文说法（RS-15）
        mp = design.policy("memory")  # companion §3.4：提到过去（触发词）追加 memory_recall；实质性回合另加一条 recollection_reminder（M-TD-2）
        gate = ""  # 召回门（P5）：这句话要不要查记忆。命不命中都算一次，只是 C 的开关还靠它（recollection_gated，默认关）
        if layout in mp.get("recall.layouts", ["user_chat", "side_chat"]):
            past = self._recall_hit(query, mp.get("recall.triggers", []), mp)
            gate = recall_gate(query, mp, self.recall_names(), past)
            if past:
                names.append("memory_recall")
            if self._recall_hit(query, mp.get("recall.recommend_triggers", []), mp):  # 并列，不再 elif：「上次你推荐的那家」两块都要
                names.append("memory_recall_recommend")  # M-SRC-6 / Muse K7：推荐前也查
        # C（P5）：默认照旧每轮给（recollection_gated=false）；开关打开后只在召回门命中时给，省 141 token/轮
        if layout in mp.get("recall.recollection_layouts", ["user_chat", "side_chat"]) and (gate or not mp.get("recall.recollection_gated", False)) \
                and len(re.sub(r"\s+", "", query or "")) >= mp.get("auto_hits.min_query_chars", 4):
            names.append("recollection_reminder")  # M-TD-2 / Muse K9：拿不准先查、细节照原样、估计说明是估计；寒暄、确认不加
        if layout in mp.get("recall.handoff_layouts", ["proactive_delivery"]):
            names.append("memory_handoff")  # M-TD-1 / Muse K9：交接（主动投递）前先看 MEMORY.md 再查
        venue_td: list[str] = []
        if venue_facts is not None and layout in ("user_chat", "side_chat", *WORKER_LAYOUTS):
            from . import venue

            venue_td.append(venue.render(venue_facts, detached=layout in WORKER_LAYOUTS))
        if layout in ("user_chat", "side_chat"):
            names.append("diligence_reminder")  # S-TD-1：标识逐字抄、查完照样简短
            if design.policy("soul").get("prompt.tag_reminder", True):
                names.append("soul_tag")
        if layout == "subagent":
            names.append("subagent_task")
        if self.db.kv_get(f"compacted:{sid}"):
            names.append("after_compaction")
            self._note_done(lambda: self.db.kv_get(f"compacted:{sid}"), lambda: self.db.kv_set(f"compacted:{sid}", None), pending)
        resume = tailshape.directive(self.db.kv_get(f"resume:{sid}") or tailshape.NONE)
        if resume:  # 上一轮被重启 / 接管打断（recover_turns 记的）：只提醒这一次
            names.append(resume)
            self._note_done(lambda: self.db.kv_get(f"resume:{sid}"), lambda: self.db.kv_set(f"resume:{sid}", None), pending)
        extra_td = venue_td + list(self.app.persona.directives(sid, layout))  # 执行环境（pam.venue）；签名 emoji 冷却、常驻文件外部改动通知（B:persona）
        stuck = self.db.kv_get(f"stuck:{sid}") if layout in ("user_chat", "side_chat") and direct else None
        if stuck:  # 上一轮卡住没解决（N15）：只提醒这一次
            self._note_done(lambda: self.db.kv_get(f"stuck:{sid}"), lambda: self.db.kv_set(f"stuck:{sid}", None), pending)
            try:
                st = json.loads(stuck)
                extra_td = list(extra_td) + [prompts.render("blocks/turn_directives/stuck_carryover", tool=st["name"], n=st["n"], cmd=st["cmd"], error=st["err"]).strip()]
            except (ValueError, KeyError):
                pass
        names = [n for n in names if f"turn_directives/{n}" not in mod_skip]
        td = prompts.turn_directives(names, {"locale": i18n.locale_name(lang), "soul_moods": kw["soul_moods"]}, extra_td)
        if lang == "en" and not direct:
            td += "\n- " + i18n.lang_instruction("en")  # 和 output_language_system 同向（固定英文），直接对话不加，免得和“跟着他”打架
        if inp_actions:
            td = f"{td}\n\n{inp_actions}" if td else inp_actions
        rendered_turn = tuple(prompts.rendered(layout, kw, skip or None, context=True))
        turn_body = "\n\n".join(x for x in ("\n\n".join(text for _, text in rendered_turn), td) if x)
        turn = tag_turn_context((prompts.load("blocks/context/head").strip() + "\n\n" + turn_body) if turn_body else "")
        assembly = self.assembler.assemble(TurnContext(
            layout=layout, origin=origin, lang=lang, vars=kw, system_vars=system_kw,
            skip=frozenset(skip), directives=td, system_extras="\n\n".join(extra_system),
            system_text=system, turn_text=turn, rendered_system=rendered_system, rendered_turn=rendered_turn, plan=plan,
            extra={"session_id": sid, "fold_turn_context": fold_turn_context, "turn_ref": turn_ref, "model": model},
        ))
        if not preview:
            self.set_last_assembly(sid, turn_ref, assembly)
        return assembly.system_text, assembly.turn_text

    def decorate(self, rows: list[dict], layout: str, labels: set[str] | None = None) -> list[dict]:
        """只在发给模型时改写（库里正文不变）：每条可见用户消息前加 [u……]（RC-QUOTE-5；不按「最近 N 条」滑动，否则每轮都改写一条旧消息、历史接不上前缀缓存），
        引用了某条的用户消息前加引用行（RC-QUOTE-2），模型自己引用过的那段把 [[reply:…]] 放回开头（RC-QUOTE-9）。"""
        if layout not in ("user_chat", "side_chat"):
            return rows
        p = rx.pol()
        vis = [r for r in rows if r["role"] == "user" and ((r["content"] or "").strip() or json.loads(r["meta"] or "{}").get("attachments"))
               and not json.loads(r["meta"] or "{}").get("hidden")]  # 只发了附件的也加标签（可以点、可以引用）
        labeled = {r["message_id"] for r in vis} if p.get("label.enabled", True) else set()
        out = []
        for r in rows:
            tgt, mid = r.get("reply_target"), r["message_id"]
            if r["role"] == "user" and (mid in labeled or tgt) and mid in {v["message_id"] for v in vis}:
                head = [f"[{rx.label(mid)}]"] if mid in labeled else []
                if head and labels is not None:
                    labels.add(rx.label(mid))
                ql = self.app.reactions.quote_line(tgt) if tgt else ""
                if ql:
                    head.append(ql)
                if head:
                    r = {**r, "content": " ".join(head) + "\n" + r["content"], "_head": True}  # to_openai 把时间标签放在同一行（S-TM-1）
            elif r["role"] == "assistant" and tgt and r["content"]:
                r = {**r, "content": f"[[reply:{rx.label(tgt)}]]\n" + r["content"]}
            if r["role"] == "assistant" and "[[widget:" in (r["content"] or "") and (notes := self._card_refs(r["content"])):
                r = {**r, "content": r["content"] + "\n" + notes}
            src = json.loads(r["meta"] or "{}").get("input") if r["role"] == "user" else None
            if src and src.get("ref"):
                r = {**r, "content": "Input source: " + json.dumps(src, ensure_ascii=False) + "\n" + r["content"]}
            out.append(r)
        return out

    def _card_refs(self, text: str) -> str:
        """回复里挂的主动产出卡背后的产物（presentations.card_refs）：卡是后台做的，这里补给模型，他接着说「再做一版」时找得到原产物。"""
        from ..chat.presentations import TOKEN, card_refs

        lang, out = i18n.effective(self.app), []
        for pid in dict.fromkeys(TOKEN.findall(text)):
            try:
                p = self.app.presentations.get(pid)
            except KeyError:
                continue
            if s := card_refs(p["kind"], p["data"], lang):
                out.append(s)
        return "\n".join(out)

    @staticmethod
    def _joins_prev(r: dict, prev: dict | None, out: list[dict]) -> bool:
        """同一步拆出的后续段才拼回上一段：segment>0、上一行也是没带工具调用的助手消息，并且两行的 step 和 reply_to 相同
        （SH-F5：只看 segment 时，上一轮的最后一段会和下一轮的第二段拼在一起）。"""
        seg = meta_of(r).get("segment")
        if not (isinstance(seg, int) and seg > 0 and out and out[-1]["role"] == "assistant" and not out[-1].get("tool_calls")):
            return False
        if prev is None or prev.get("role") != "assistant":
            return False
        return meta_of(prev).get("step") == meta_of(r).get("step") and prev.get("reply_to") == r.get("reply_to")

    @staticmethod
    def to_openai(rows: list[dict], uploads: Any = None, lang: str = "zh", tz: Any = None) -> list[dict]:
        """uploads（app.uploads）给了才处理附件：每条带附件的用户消息后补说明行；最近 window.max_context_images 条带图消息的图片全部附上（更早的图只留说明行）。
        tz 给了且 policy time_tag.enabled 时，每条 user 行（后台交回带、隐藏的运行时行不带，见 _time_tagged）前加时间标签（S-TM-1）；只进发给模型的消息，不入库。"""
        from ..ingest.uploads import IMAGE_FAILED, describe

        from .context_window import keep_newest_images

        rows = keep_newest_images(rows, int(design.policy("context").get("window.max_context_images", 4)), lang)
        metas = [json.loads(r.get("meta") or "{}") if uploads is not None else {} for r in rows]
        tag = tz is not None and design.policy("safety").get("time_tag.enabled", True)
        out: list[dict] = []
        for i, r in enumerate(rows):
            folded_prefix = ""
            if r["role"] == "user" and r.get("_turn_folded") and isinstance(r.get("content"), str) and TURN_CONTEXT_CLOSE in r["content"]:
                body = r["content"]
                end = body.rfind(TURN_CONTEXT_CLOSE) + len(TURN_CONTEXT_CLOSE)
                folded_prefix, rest = body[:end], body[end:]
                if rest.startswith("\n\n"):
                    rest = rest[2:]
                r = {**r, "content": rest}
            pre = ""
            if r["role"] == "user" and tag and r.get("created_at") and _time_tagged(r):
                m = metas[i] if uploads is not None else meta_of(r)
                at = safety.tag_ts(r["created_at"], tz)  # 冻结模式下换成冻结的现在（仅测试模式）；消息的 created_at 不动
                dev = safety.device_tag(at, tz, m.get("client_tz"), lang)  # S-TM-11：设备在别的时区时补一个设备时间
                pre = safety.time_tag(at, tz, lang) + (" " + dev if dev else "") + "\n"
                if r.get("_head"):  # 有 [u……] 头：标签接在头后面同一行，正文仍从第二行起
                    first, _, rest = (r["content"] or "").partition("\n")
                    r, pre = {**r, "content": rest}, first + " " + pre
            atts = metas[i].get("attachments") or []
            if r["role"] == "user" and atts:
                lines, blocks = [], []
                for a in atts:
                    line = describe(a, lang, uploads=uploads)
                    if a.get("kind") == "image" and not a.get("image_omitted"):
                        checker = getattr(uploads, "image_restricted", None)
                        hidden = bool(callable(checker) and checker(a))
                        b = None if hidden else uploads.image_block(a)
                        if b:
                            blocks.append(b)
                        elif not hidden:
                            line += IMAGE_FAILED.get(lang, IMAGE_FAILED["zh"])
                    lines.append(line)
                text = pre + "\n".join([x for x in [r["content"] or ""] if x] + lines)
                if folded_prefix:
                    text = folded_prefix + "\n\n" + text
                out.append({"role": "user", "content": [{"type": "text", "text": text}, *blocks] if blocks else text})
                continue
            if folded_prefix:
                tail = pre + (r["content"] or "")
                out.append({"role": "user", "content": folded_prefix + ("\n\n" + tail if tail else "")})
                continue
            if pre:
                out.append({"role": "user", "content": pre + (r["content"] or "")})
                continue
            if r["role"] == "tool":
                out.append({"role": "tool", "tool_call_id": r["tool_call_id"], "content": r["content"]})
            elif r["role"] == "assistant" and PromptBuilder._joins_prev(r, rows[i - 1] if i else None, out):
                # 同一步拆出的后续段（<message_break/>）：拼回上一段，模型看到的还是自己原来的一条输出
                prev = out[-1]
                prev["content"] = (prev["content"] or "") + "\n\n" + reply.MARK + "\n\n" + (r["content"] or "")
                if r["tool_calls"]:
                    prev["tool_calls"] = json.loads(r["tool_calls"])
            elif r["role"] == "assistant" and r["tool_calls"]:
                out.append({"role": "assistant", "content": r["content"] or "", "tool_calls": json.loads(r["tool_calls"]),
                            **({"_reasoning": r["_echo"]} if r.get("_echo") else {})})  # 本轮工具往来的思考：llm 按服务商决定交回还是去掉
            elif r["role"] == "assistant":
                out.append({"role": "assistant", "content": archive_return.strip_app_links(r["content"])})  # 端内链接带内部 id，不给模型
            elif r["role"] in ("user", "system"):
                out.append({"role": r["role"], "content": r["content"]})
        # 工具结果紧跟调用；停止 / 重启 / 接管时没结果的调用补 interrupted；孤立 tool 消息（compaction 边界）丢掉
        return pair_tool_calls(out, lang)

    def _filter_intake_rows(self, rows: list[dict], uid: str, intake_seq: int | None, turn_id: str | None = None) -> list[dict]:  # default-ok: None = 未按 turn_id 附加过滤（老调用方与按边界过滤的测试）
        """并发入站历史边界（D1）：只保留入站水位（session_seq <= intake_seq）之前的历史，外加本轮自己的输入、
        回复、工具往返与并入指令；并发兄弟请求晚于该边界才落库的未完成/新消息不继承。"""
        if intake_seq is None or not rows or not any("session_seq" in r for r in rows):
            return rows
        own_ids: set[str] = {str(uid)} if uid else set()

        def _meta(row: dict) -> dict:
            try:
                return meta_of(row)
            except (ValueError, TypeError, AttributeError):
                return {}

        own_calls: set[str] = set()
        uid_seq: int | None = None
        for r in rows:
            if uid and r.get("message_id") == uid:
                try:
                    uid_seq = int(r.get("session_seq"))
                except (TypeError, ValueError):
                    uid_seq = None
                break
        # 迭代到不动点：本轮输入 -> 助手回复（reply_to）-> 工具结果（tool_call_id）-> 后续回复。
        changed = True
        while changed:
            changed = False
            for r in rows:
                rid = r.get("message_id")
                if rid in own_ids and r.get("tool_calls"):
                    try:
                        calls = json.loads(r["tool_calls"]) if isinstance(r["tool_calls"], str) else r["tool_calls"]
                    except (ValueError, TypeError):
                        calls = []
                    for call in calls if isinstance(calls, list) else []:
                        if isinstance(call, dict) and isinstance(call.get("id"), str) and call["id"] not in own_calls:
                            own_calls.add(call["id"])
                            changed = True
                if rid in own_ids:
                    continue
                meta = _meta(r)
                steer = meta.get("steer") if isinstance(meta.get("steer"), dict) else None
                own_hidden = bool(meta.get("reaction_note") or meta.get("subagent_send")
                                  or meta.get("runtime") in ("credential_masked",))
                if (r.get("reply_to") in own_ids
                        or (isinstance(r.get("tool_call_id"), str) and r["tool_call_id"] in own_calls)
                        or (turn_id and isinstance(steer, dict) and steer.get("turn_id") == turn_id)
                        or own_hidden):
                    own_ids.add(str(rid))
                    changed = True
        out: list[dict] = []
        for r in rows:
            try:
                seq = int(r.get("session_seq") or 0)
            except (TypeError, ValueError):
                seq = 0
            if seq <= int(intake_seq):
                out.append(r)
                continue
            if r.get("message_id") in own_ids:
                out.append(r)
                continue
            # 本轮输入准备阶段写入的隐藏说明（表情回应摘录）紧邻 uid 之前，属于这一轮自己的输入上下文。
            if uid_seq is not None and seq < uid_seq and _meta(r).get("reaction_note"):
                out.append(r)
        return out

    # 出处：nanoMuse nanomuse/agent/core.py context_messages（GPL-3.0-or-later）；改为读库行，本轮输入掉出窗口时从本轮输入起全取（T-163）
    def step_rows(self, sid: str, uid: str, *, intake_seq: int | None = None, turn_id: str | None = None) -> list[dict]:  # default-ok: None = 未按 turn_id 附加过滤（老调用方与按边界过滤的测试）
        """每步发给模型的历史：最近 window.max_context_messages 条（policies/context.toml，默认 80）。
        窗口被截断时不从工具交互中间开始：起点往后推到下一条用户消息。
        一轮里工具调用多到本轮输入掉出窗口时，改从本轮输入起全取（输入不能丢，T-163）。
        intake_seq：本轮入站历史边界（D1）；给了就过滤并发兄弟请求晚于边界落库的消息，本轮自己的消息始终保留。"""
        window_size = int(design.policy("context").get("window.max_context_messages", 80))
        fetch_limit = window_size
        if intake_seq is not None:
            try:
                extra = self.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id=? AND compacted=0 AND session_seq>?",
                                    (sid, int(intake_seq)))
                fetch_limit = window_size + int((extra or {}).get("n") or 0)
            except (sqlite3.DatabaseError, OSError, TypeError, ValueError):
                fetch_limit = window_size
        rows = self.app.session_store.history(sid, limit=fetch_limit)
        if not uid or any(r["message_id"] == uid for r in rows):
            if len(rows) < window_size:
                return self._filter_intake_rows(rows, uid, intake_seq, turn_id)
            first_user = next((i for i, r in enumerate(rows) if r["role"] == "user"), None)
            if first_user is not None:
                return self._filter_intake_rows(rows[first_user:], uid, intake_seq, turn_id)
            # 窗口里没有用户消息（只发生在不带本轮输入的调用）：至少不以孤立的工具结果开头
            first_non_tool = next((i for i, r in enumerate(rows) if r["role"] != "tool"), len(rows))
            return self._filter_intake_rows(rows[first_non_tool:], uid, intake_seq, turn_id)
        u = self.db.one("SELECT created_at FROM messages WHERE message_id=?", (uid,))
        if not u:
            return self._filter_intake_rows(rows, uid, intake_seq, turn_id)
        return self._filter_intake_rows(
            self.db.all("SELECT * FROM messages WHERE session_id=? AND compacted=0 AND created_at>=? ORDER BY created_at, rowid", (sid, u["created_at"])),
            uid, intake_seq, turn_id)

    def unload_idle_groups(self, sid: str, kept: list) -> None:
        """聊天会话压缩时把加载过的工具组卸掉，只留压缩后还留着的那几轮里用过的组，其余之后用到再 tool_search 加载。
        主聊天是一条一直用下去的会话，不卸的话加载过的组每一步都带着（线上主聊天攒了十来个工具、两万多字）。放在压缩这一下，
        是因为这时前缀缓存本来就要重建，不多断一次。后台会话（子 agent、定时任务、目标循环）的组是开跑时按白名单预加载的，不动。"""
        if self.app.session_store.session(sid)["kind"] not in ("main", "side"):
            return
        have = self.app.tools.loaded(self.app, sid)
        if not have:
            return
        used: set[str] = set()
        for r in kept:
            try:
                calls = json.loads(r["tool_calls"] or "[]")
            except ValueError:
                continue
            for c in calls or []:
                if not isinstance(c, dict):
                    continue
                t, _ = self.app.tools.resolve(str((c.get("function") or {}).get("name") or c.get("name") or ""))
                if t is not None:
                    used.add(t.group)
        keep = sorted(have & used)
        self.db.kv_set(LOADED_KEY + sid, json.dumps(keep) if keep else None)
