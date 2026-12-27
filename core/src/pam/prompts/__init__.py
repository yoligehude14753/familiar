# 提示词：blocks/<面>/<块>.md 积木按会话类型（LAYOUTS）拼成系统提示；steps/<步骤>.md 是后台管线步骤的任务说明。
# 用法：prompts.assemble("user_chat", vars)；prompts.turn_directives(["output_language"], vars)；prompts.render("steps/ideas_plan", **kw)
# 模板变量写作 {{key}}；缺的变量渲染成空串。块序依据逆向文档 B2（主聊天）/ B3（子 agent）/ E0（管线步骤）/ E4（投递回合）。
# 文本都经 pam.design.text 读：<data_dir>/design/ 下的同名文件优先，按 mtime 热加载，下一轮拼提示就生效（登记见 REGISTRY.toml）。
from __future__ import annotations

import logging
import re
import sqlite3
from typing import Callable

from ..base import design

log = logging.getLogger("pam.prompts")

# 会话类型 -> 块序（相对 blocks/ 的路径）。0.3.9.5 起照 nanoMuse 的写法收成一份短提示（约为原来的四分之一）：
# 一节管一件事，每条写「什么情况用哪个工具」；细则放进工具说明和 skill，不在这里堆特例。
# 系统提示 + 工具定义要轮与轮逐字节相同，推理服务才能复用前缀缓存（docs/design/prompt-prefix.md）：
# LAYOUTS 只放长期不变的块，几天才变一次的（skill 列表、Mac 在不在线、常驻文件）放在最后（_STANDING）；
# 每轮都变的数据（记忆检索、相关目标、清单、现在几点、本轮指令）在 CONTEXT 里，拼成本轮输入前面的一条上下文消息。
_CHAT_HEAD = ["user_chat/who_you_are", "user_chat/who_you_work_for"]
_DOING = ["shared/workspace", "shared/tools", "shared/vision", "shared/artifacts", "shared/output_cards", "shared/output_documents", "shared/sources", "shared/subagents", "shared/phone_routing", "shared/browser_routing"]
_CHAT_TAIL = ["shared/action_policy", "shared/presentations", "shared/date_time", "user_chat/background_handoffs", "shared/workflows", "shared/approvals", "shared/safety", "shared/hard_stops",
              "shared/writing_style", "shared/formatting", "shared/reactions", "shared/soul", "shared/pupu_persona"]
_STANDING = ["shared/skills_connectors", "user_chat/alignment_pointer", "shared/local_device", "shared/runtime_files"]
LAYOUTS: dict[str, list[str]] = {
    # 主聊天：你是谁 → 人设文件怎么用 → 怎么做事（工具、读图、交付、子 agent、手机、网页）→ 记忆与人物 → 手头的事、任务理解、目标 → 定时与主动
    #   → 动作分级、卡片 → 日期 → 后台交回 → 审批、安全、底线 → 怎么回复（风格、格式、表情、形象）→ 上下文 → skill、相处总结、Mac、常驻文件
    "user_chat": [*_CHAT_HEAD, "user_chat/persona_files", *_DOING,
                  "user_chat/memory", "user_chat/relationships", "user_chat/goals_and_todo", "user_chat/task_brief", "user_chat/goals",
                  "user_chat/tracking", "user_chat/recurring_work", "user_chat/proactivity",
                  *_CHAT_TAIL, "user_chat/managing_context", *_STANDING],
    "side_chat": [*_CHAT_HEAD, "side_chat/this_chat", "side_chat/this_chat_forked", "side_chat/persona_files", *_DOING,
                  "user_chat/memory", "user_chat/relationships", "user_chat/goals_and_todo", "side_chat/todo", "user_chat/task_brief", "user_chat/goals",
                  "user_chat/tracking", "user_chat/recurring_work",
                  *_CHAT_TAIL, "side_chat/managing_context", *_STANDING],
    "subagent": ["subagent/who_you_are", "user_chat/who_you_work_for", "subagent/persona_files", "shared/workspace",
                 "shared/tools", "shared/artifacts", "shared/output_cards", "shared/output_documents", "shared/sources", "subagent/memory", "shared/person_records",
                 "shared/safety_detached", "shared/hard_stops", "shared/date_time_detached", "subagent/reporting_back",
                 "shared/skills_connectors", "shared/local_device", "shared/runtime_files"],
    "scheduler_worker": ["scheduler_worker/who_you_are", "user_chat/who_you_work_for", "scheduler_worker/persona_files",
                         "shared/workspace", "shared/tools", "shared/artifacts", "shared/output_cards", "shared/output_documents",
                         "shared/phone_routing_detached", "shared/browser_routing_detached", "scheduler_worker/memory", "shared/person_records", "shared/safety_detached",
                         "shared/hard_stops", "shared/date_time_detached", "shared/approvals_detached", "shared/action_policy",
                         "scheduler_worker/detached_rules", "shared/writing_style", "shared/formatting", "scheduler_worker/how_this_run_ends",
                         "shared/skills_connectors", "shared/runtime_files"],
    # 目标 loop 的一圈（pam.loops）：块集同定时任务 worker，身份、规矩、收尾换成 loop 的（这一圈不是全部、状态写回、平时不出声）
    "goal_loop": ["goal_loop/who_you_are", "user_chat/who_you_work_for", "scheduler_worker/persona_files",
                  "shared/workspace", "shared/tools", "shared/artifacts", "shared/output_cards", "shared/output_documents",
                  "shared/phone_routing_detached", "shared/browser_routing_detached", "scheduler_worker/memory", "shared/person_records", "shared/safety_detached",
                  "shared/hard_stops", "shared/date_time_detached", "shared/approvals_detached", "shared/action_policy",
                  "goal_loop/rules", "shared/writing_style", "goal_loop/how_this_round_ends",
                  "shared/skills_connectors", "shared/runtime_files"],
    # 管线步骤：你在做什么 → 基本规矩（证据 handle 放依据字段、给他看的字段不带内部词、外部内容是数据、诚实 no-op）→ 人物记录 → 管线系统图 → 本步任务 → 怎么交结果
    "pipeline_step": ["pipeline_step/who_you_are", "pipeline_step/ground_rules", "pipeline_step/person_records", "pipeline_step/system",
                      "pipeline_step/task", "pipeline_step/finish"],
    # 投递回合：这一轮是什么 → 主聊天的身份、记忆、卡片、安全与风格 → 要不要发 → 怎么说 → 相处总结、常驻文件
    "proactive_delivery": ["proactive_delivery/intro", *_CHAT_HEAD,
                           "shared/workspace", "shared/tools", "shared/sources", "user_chat/memory",
                           "user_chat/relationships", "user_chat/goals_and_todo",
                           "shared/action_policy", "shared/presentations", "shared/date_time",
                           "shared/safety", "shared/hard_stops", "shared/writing_style", "shared/formatting", "shared/soul", "shared/pupu_persona",
                           "proactive_delivery/handoff", "proactive_delivery/present", "user_chat/alignment_pointer", "shared/runtime_files"],
    "participant_chat": ["participant/who_you_are", "participant/safety", "shared/hard_stops",
                         "shared/writing_style", "shared/formatting"],
}

# 会话类型 -> 本轮上下文消息的块序（每轮现算，放在这一轮输入的前面，不进系统提示、不入库）
CONTEXT: dict[str, list[str]] = {
    "user_chat": ["context/now", "context/time_context", "context/runtime_context", "context/new_events", "context/memory_hits", "context/todo", "context/brief", "context/goals", "user_chat/goal_leads", "context/tracking",
                  "context/proactivity", "context/open_items", "runtime/tasks_in_flight", "runtime/approvals_pending", "runtime/supervisor_snapshot"],
    "side_chat": ["context/now", "context/time_context", "context/runtime_context", "context/extra", "context/memory_hits", "context/todo", "context/brief", "context/goal_thread", "context/goals", "context/tracking", "context/open_items", "runtime/tasks_in_flight", "runtime/approvals_pending", "runtime/supervisor_snapshot"],
    "subagent": ["context/now", "context/time_context", "context/runtime_context", "context/extra", "context/memory_hits"],
    "scheduler_worker": ["context/now", "context/time_context", "context/runtime_context", "context/memory_hits", "context/goals"],
    "goal_loop": ["context/now", "context/time_context", "context/runtime_context", "context/memory_hits", "context/goals"],
    "pipeline_step": [],
    "proactive_delivery": ["context/now", "context/time_context", "context/runtime_context", "context/memory_hits", "context/todo", "context/goals"],
    "participant_chat": [],
}

# 按 policy 开关条件拼的块：块 -> (领域, 键)，值为 false 时 assemble 跳过（B:goals-tasks-prompts，tracking 默认关，见 docs/design/goals.md）
CONDITIONS: dict[str, tuple[str, str]] = {
    "user_chat/tracking": ("goals", "tracking.enabled"),
    "context/tracking": ("goals", "tracking.enabled"),
    "context/new_events": ("events_context", "new_events.enabled"),  # 本轮「新到事件」指向行，可关（关掉 = 一个字节都不加）
}

# 按变量有没有内容拼的块：块 -> 变量名，变量为空时 assemble 跳过（B:self-improvement：没有相处总结就不拼指针块，没有目标线索就不拼线索块）
REQUIRES: dict[str, str] = {
    "user_chat/alignment_pointer": "alignment_present",
    "user_chat/goal_leads": "goal_leads",
    "side_chat/this_chat_forked": "forked",  # 分叉出来的旁聊（sidechat S-14）
    "shared/phone_routing": "phone_paired",  # 配对过安卓手机才拼「他的手机」（没手机的用户每轮不带这块，phone.use 也不下发）
    "shared/phone_routing_detached": "phone_paired",
    "shared/local_device": "mac_paired",  # 配过 Mac 就拼「在他自己的 Mac 上做事」；此刻在不在线看本轮运行态事实（不随上下线改系统提示，bugs-0.3.9.1 M8–M12）
    "context/extra": "turn_extra",
    "context/goal_thread": "goal_thread",  # 会话绑了目标（目标讨论线程）才拼
    "context/proactivity": "proactive_settings",
    "context/open_items": "open_replies",
    "runtime/approvals_pending": "approvals_pending",
    "runtime/tasks_in_flight": "tasks_in_flight",
    "runtime/supervisor_snapshot": "supervisor_snapshot",
    "context/time_context": "tz",
    "context/runtime_context": "runtime_context",
    "shared/output_cards": "output_cards",  # 产出偏好（pam.output_prefs）：卡片和网页 / 文档二选一
    "shared/output_documents": "output_documents",
}

# 与 REQUIRES 相反：变量有内容时跳过（分叉旁聊用 this_chat_forked 代替 this_chat）
EXCLUDES: dict[str, str] = {
    "side_chat/this_chat": "forked",
    "shared/skills_connectors": "skills_connectors_off",  # 技能和连接器都关着就不拼（不再提 skill_search / connector_search，G-C4-11）
}

_VAR = re.compile(r"\{\{(\w+)\}\}")


def load(name: str) -> str:
    return design.text(f"{name}.md")


def fill(text: str, kw: dict) -> str:
    return _VAR.sub(lambda m: str(kw.get(m.group(1), "")), text)


def render(name: str, **kw: object) -> str:
    return fill(load(name), kw)


def enabled(block: str) -> bool:
    """CONDITIONS 里登记的块按 policy 开关决定拼不拼；没登记的一律拼。"""
    cond = CONDITIONS.get(block)
    return cond is None or bool(design.policy(cond[0]).get(cond[1], False))


def _hours_text(hours: float) -> str:
    return str(int(hours)) if float(hours).is_integer() else f"{float(hours):g}"


def _new_events_block() -> str:
    """本轮「新到事件」的指向行（数据在 tools/context.new_events，文字在 blocks/context/new_events.md）。
    产品设计是模型自己查（blocks/shared/tools.md：短信、通知、订单这些实时事实必须先调工具），所以这里只给条数、窗口和该调哪个工具，
    不带通知原文：原文由模型调 context{action: "notifications"} 拿。没有新事件、开关关着、数据源关着、拿不到当前 App
    （预览 / 只拼提示不跑回合）都返回空串——一个字节都不加。不写库，不动审计时间戳；窗口只经 base.clock.window_now()。

    这一行只是提示，不能因为它让一轮拼不出去：拿不到 App（进程里还没有 App、或上一次测试 / 上一台 Core 的 App 已关库）
    或查库出错，一律当「没有新事件」返回空串。"""
    from ..model.concurrency import current

    app = current()
    if app is None or getattr(getattr(app, "db", None), "_closed", False):  # 没有当前 App / 那个 App 的库已经关了
        return ""
    try:
        from ..tools.context import new_events  # 数据口径和 context.notifications 同一处，不在这里抄第二份 SQL

        pol = design.policy("events_context")
        hours = float(pol.get("new_events.hours", 2))
        got = new_events(app, hours=hours, limit=int(pol.get("new_events.scan_limit", 500)))
    except (sqlite3.DatabaseError, ValueError, TypeError, OSError, RuntimeError):
        log.debug("新到事件指向行查库失败，这一轮不加", exc_info=True)
        return ""
    if not got.get("count"):
        return ""
    apps = [str(x) for x in got.get("apps") or [] if x][:int(pol.get("new_events.max_apps", 3))]
    tpl, cap = load("blocks/context/new_events"), int(pol.get("new_events.max_chars", 240))

    def render(names: list[str]) -> str:
        return fill(tpl, {"new_events_count": got["count"], "new_events_hours": _hours_text(hours),
                          "new_events_apps": f"（{'、'.join(names)}）" if names else ""}).strip()

    text = render(apps)
    if apps and len(text) > cap:
        # 超字符上限先丢 App 名（唯一可省的那段）：硬截会把「回答前先调 context{action: "notif」截成半句，
        # 模型照着这半句拼工具调用比没有这一行更糟。保住条数 + 窗口 + 工具名这条能照着做的指向。
        text = render([])
    return text[:cap]  # 还超就硬截：来源再多也不展开（6J 已有 3 条篇幅超限）


# 本轮现算的块（内容不给 kw 传：拼装时按当前 App 现查库）。没登记的就是 blocks/<名>.md 按 kw 渲染。
LIVE: dict[str, Callable[[], str]] = {"context/new_events": _new_events_block}

# 虚拟块（不落 .md 文件）：动态的时间 / 时区事实只进本轮上下文，系统提示里的日期规则保持逐字节稳定。
VIRTUAL: dict[str, str] = {
    "context/time_context": (
        "# 时间与时区\n"
        "- 他的时区是 {{tz}}。每条消息前的时间标签例如 {{time_tag_example}}，用的是他现在所在地的时区（跟着他最近在用的设备，手机在线时以手机为准）；"
        "标签后面还跟着设备时间时（例如 {{device_tag_example}}），这条是从另一个时区的设备上发的：他说\"现在\"\"今晚\"\"8 点\"按那台设备当地的时间理解。\n"
        "- 他说出长期住在或工作在哪个时区时，用 memory.note 记下来，target=user，text 里写\"{{tz_label}}<IANA 名>\"，例如\"{{tz_label}}America/Vancouver\"。{{tz_fixed_note}}"
    ),
    "context/runtime_context": "{{runtime_context}}",
}


def _block(name: str, kw: dict) -> str:
    live = LIVE.get(name)
    if live:
        return live()
    template = VIRTUAL.get(name)
    return fill(template if template is not None else load(f"blocks/{name}"), kw)


def rendered(layout: str, kw: dict, skip: set[str] | None = None, *, context: bool = False) -> list[tuple[str, str]]:
    """按块序返回这轮真正拼进去的 (块名, 文本)：系统块或本轮上下文块（不含标题 / 本轮指令）。"""
    if context:
        names = CONTEXT.get(layout, [])
    else:
        if layout not in LAYOUTS:
            raise KeyError(f"未知会话类型 {layout}，可选 {sorted(LAYOUTS)}")
        names = LAYOUTS[layout]
    out: list[tuple[str, str]] = []
    for b in names:
        if not enabled(b) or b in (skip or ()) or (b in REQUIRES and not kw.get(REQUIRES[b])) \
                or (b in EXCLUDES and kw.get(EXCLUDES[b])):
            continue
        text = _block(b, kw).strip()
        if text:
            out.append((b, text))
    return out


def _join(blocks: list[str], kw: dict, skip: set[str] | None) -> str:
    parts = []
    for b in blocks:
        if not enabled(b) or b in (skip or ()) or (b in REQUIRES and not kw.get(REQUIRES[b])) \
                or (b in EXCLUDES and kw.get(EXCLUDES[b])):
            continue
        text = _block(b, kw).strip()
        if text:
            parts.append(text)
    return "\n\n".join(parts)


def assemble(layout: str, kw: dict, skip: set[str] | None = None) -> str:
    """skip：这次不拼的块（如 reactions.assistant.level="off" 时的 shared/reactions）。"""
    if layout not in LAYOUTS:
        raise KeyError(f"未知会话类型 {layout}，可选 {sorted(LAYOUTS)}")
    return _join(LAYOUTS[layout], kw, skip)


def context(layout: str, kw: dict, skip: set[str] | None = None, directives: str = "") -> str:
    """本轮上下文消息：CONTEXT[layout] 的块 + 本轮指令（turn_directives 的结果）。都为空时返回空串。"""
    body = "\n\n".join(x for x in (_join(CONTEXT.get(layout, []), kw, skip), directives) if x)
    return (load("blocks/context/head").strip() + "\n\n" + body) if body else ""


def pipeline_map(workflow: str) -> str:
    """管线系统图（逆向 H8：每个 SI 管线有 system/pipeline.md 说明全流程与本步位置）；没有就空。"""
    try:
        return load(f"pipelines/{workflow}").strip()
    except (FileNotFoundError, OSError):
        return ""


def turn_directives(names: list[str], kw: dict, extra: list[str] | None = None) -> str:
    """每轮追加的指令（逆向 B2 第 17 项）。extra：调用方已按自己的变量渲染好的指令行（如 persona 的改动通知、emoji 冷却）。"""
    lines = [fill(load(f"blocks/turn_directives/{n}"), kw).strip() for n in names] + list(extra or [])
    lines = [x for x in lines if x]
    return ("# 本轮指令\n" + "\n".join(f"- {x}" for x in lines)) if lines else ""


def blocks_of(layout: str) -> list[str]:
    return list(LAYOUTS[layout]) + list(CONTEXT.get(layout, []))


# 跨会话通信 session_comm（docs/design/collab.md §2.4）：comm_inbound 接在「安全和隐私」后面；模块关着时由 app.modules.skip_blocks 拿掉（owns prompts）
for _lay, _after in (("user_chat", "shared/safety"), ("side_chat", "shared/safety"), ("subagent", "shared/safety_detached")):
    if "shared/comm_inbound" not in LAYOUTS[_lay]:
        LAYOUTS[_lay].insert(LAYOUTS[_lay].index(_after) + 1, "shared/comm_inbound")
