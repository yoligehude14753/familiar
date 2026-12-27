# 浏览器 agent（逆向 §3.1）：每个浏览器任务一个专用循环，只能用本窗口的工具（observe/act/tabs/files/cooldown/request_input/report，
# 以及 login / pay / bot_challenge 三个专家）；用户接管期间暂停，交还后提示先重新 observe；以 browser.report 结束一轮并把结果交回主 agent。
# 登录专家不碰密码（本产品没有密码凭证库）：已登录就确认，否则请用户接管 noVNC 自己登录；结账专家只做到“填好待用户确认”，提交走付款审批；
# bot_challenge 专家清除验证码与机器人检查。三个专家异步运行（asyncio.Task），结果作为 [专家结果] user 消息自动回流。
# 正式版（edition.human_verification_only）不派 bot_challenge：人机验证一律由 browser.human_verification 交给用户本人，提示词用 *_human_verification.md。
# 提示词与工具描述在 prompts/browser/{worker,login,checkout,bot_challenge,tool_descs}.md（注册表 tools.browser_*，每个任务现取、可热改）；步数与结果长度读
# policies/tools.toml [browser]。以用户名义对外提交（发帖、评论、报名…）走 browser.submit，先弹 ask 审批卡。
# 用法：await BrowserWorker(manager, entry).run(instruction) -> report dict
from __future__ import annotations

from ..base.outcome import OperationFailed, OutcomeUnknown

import asyncio
import json
import logging
import re
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable
from urllib.parse import urlparse

from ..base import design, locale as i18n
from ..store import ledger
from .. import prompts
from ..model import model_gate, thinking
from ..phone import pay_facts
from ..jobs import JobProgress
from ..runtime import vars as vars_
from ..base import loop_contract
from ..base.loop_contract import SESSION_OWNER, LoopContext, LoopSignal
from ..base.tool_api import Tool, ToolContext, canonical, wire_name
from . import edition
from .runtime import ActionRefused
from .step_loop import BrowserStep

if TYPE_CHECKING:
    from .manager import BrowserManager, Entry

log = logging.getLogger("pam.browser.agent")
ROLE = "subagent"
DESCS = "browser/tool_descs.md"
_HEAD = re.compile(r"^## +([a-z_]+(?:\.[a-z_]+)?)\s*$", re.M)


CAPPED = "步数用完了，不能再操作页面"


def max_steps() -> int:
    """policies/tools.toml browser.max_steps。策略文件覆盖里写了的优先，没写时旧环境变量 PAM_BROWSER_MAX_STEPS，再是包内默认值（runtime.vars.policy_value）。"""
    return int(vars_.policy_value("tools", "browser.max_steps", 30, "PAM_BROWSER_MAX_STEPS"))


def specialist_steps() -> int:
    return int(vars_.policy_value("tools", "browser.specialist_steps", 20, "PAM_BROWSER_SPECIALIST_STEPS"))


def _sections(text: str) -> dict[str, str]:
    parts = _HEAD.split(text)
    return {parts[i]: parts[i + 1].strip() for i in range(1, len(parts) - 1, 2) if parts[i + 1].strip()}


def desc(name: str) -> str:
    """tools.browser_tool_descs 里 `## <工具名>` 那一节（当前生效的版本）；覆盖文件缺这一节时用包内默认文本并记警告。"""
    got = _sections(design.text(DESCS)).get(name)
    if got:
        return got
    default = _sections((design.PROMPTS_DIR / DESCS).read_text(encoding="utf-8")).get(name)
    if default is None:
        raise KeyError(f"{DESCS} 没有 ## {name}")
    log.warning("%s 的覆盖文件缺 ## %s，用包内默认文本", DESCS, name)
    return default


HUMAN_VERIFICATION_PROMPTS = {"worker": "worker_human_verification", "login": "login_human_verification",
                              "checkout": "checkout_human_verification"}


def prompt_file(name: str) -> str:
    """正式版的 worker / login / checkout 用 <name>_human_verification.md（人机验证交给用户）；其余、以及日常版用原文件。"""
    if name in HUMAN_VERIFICATION_PROMPTS and edition.human_verification_only():
        return HUMAN_VERIFICATION_PROMPTS[name]
    return name


def system(name: str, **kw: str) -> str:
    """prompts/browser/<name>.md 填好 {{变量}}；worker{task_id, tab, files}、login{instruction, account}、
    bot_challenge{instruction}、checkout{instruction, checkout}。末尾接底线块。"""
    text = prompts.fill(design.text(f"browser/{prompt_file(name)}.md"), kw).strip()
    if design.policy("safety").get("browser.hard_stops", True):
        # 浏览器 agent 不和人对话：去掉含 {{crisis_line}} 的那条（自伤时怎么接住人），其余底线照拼
        block = "\n".join(x for x in prompts.load("blocks/shared/hard_stops").splitlines() if "{{crisis_line}}" not in x)
        text += "\n\n" + prompts.fill(block, {}).strip()
    if design.policy("safety").get("browser.anti_phishing", True):  # S-IJ-14：填表、付款、验证码前核对域名
        text += "\n\n" + prompts.load("blocks/shared/anti_phishing_detached").strip()
    return text

ID = {"type": "string", "minLength": 1, "pattern": "^[A-Za-z][A-Za-z0-9:_-]*$"}
STR = {"type": "string"}


def obj(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


# 浏览器动作的后果（模型按页面判断，代码只看这个字段分流；缺或不认识一律按 submit 送审）
PAY_PASSES = 3  # 提交订单之后的收银台上放行几下（选支付方式、确认付款），和手机同一个上限
EFFECTS = ("pay", "submit", "send", "register", "none")
EFFECT_DESC = ("这一步点下去 / 按下去的后果，click、hold、mouse_down、mouse_up、press（Enter / 空格）必填：pay = 订单成立或钱出去；"
               "submit = 以用户名义对外提交表单、申请、预约；send = 发出评论、回复、消息、帖子；register = 注册账号；none = 以上都不是。"
               "按按钮上的字不一定看得出后果，按页面实际判断。")
EFFECT_ONE = {"type": "string", "enum": list(EFFECTS), "description": "目标按钮 / 按键点下去的后果：pay / submit / send / register / none（browser.submit 收到 pay 会拒绝）"}

# ---------- 工具 schema（结构照 Muse binary-strings/tools，文字自写） ----------
ACT_ITEM = {"type": "object", "properties": {
    "kind": {"type": "string", "enum": ["navigate", "back", "forward", "reload", "click", "fill", "set_checked", "select", "press", "scroll", "hover",
                                        "drag", "hold", "mouse_down", "mouse_move", "mouse_up", "wait", "program"]},
    "url": {"type": "string", "pattern": "^https?://", "description": "navigate：要打开的地址"},
    "ref": {**ID, "description": "当前 view 里的元素引用（如 e13）。click/fill/hover/scroll 可同时给 look 作后备"},
    "look": {"type": "string", "description": "没有引用时用文字描述目标；把目标上的可见文字放在引号里，如 点 “加入购物车” 按钮"},
    "within": {**ID, "description": "配合 look：只在这个元素里找"},
    "button": {"type": "string", "enum": ["left", "middle", "right"]},
    "count": {"type": "integer", "enum": [1, 2], "description": "click：2 = 双击"},
    "text": {"type": "string", "description": "fill：要输入的文字；wait：等待出现/消失的文字"},
    "mode": {"type": "string", "enum": ["replace", "append"]},
    "entry": {"type": "string", "enum": ["typing", "paste"], "description": "fill：typing 逐键输入，paste 整段粘贴；不填按默认方式"},
    "checked": {"type": "boolean"},
    "key": {"type": "string", "description": "press：单个字符或 Enter/Tab/Escape/Backspace/Delete/Space/Arrow*/Home/End/PageUp/PageDown；组合键放 modifiers"},
    "modifiers": {"type": "array", "items": {"type": "string", "enum": ["Shift", "Control", "Alt", "Meta"]}, "uniqueItems": True},
    "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
    "pages": {"type": "number", "exclusiveMinimum": 0, "description": "scroll：滚几屏"},
    "from_look": STR, "from_within": ID, "to_look": STR, "to_within": ID,
    "duration_ms": {"type": "integer", "minimum": 1, "maximum": 15000},
    "dx": {"type": "number"}, "dy": {"type": "number"},
    "condition": {"type": "string", "enum": ["visible", "hidden"]},
    "timeout_ms": {"type": "integer", "minimum": 1, "maximum": 60000},
    "value": {"type": "string", "description": "select：选项的 value"},
    "source": {"type": "string", "description": "program：JS 代码，定义 step(frame) 返回原生指针步骤"},
    "effect": {"type": "string", "enum": list(EFFECTS), "description": EFFECT_DESC},
}, "required": ["kind"], "additionalProperties": False}

# 正式版的动作项：没有过验证专家，也就没有 program（像素程序）这一种
ACT_ITEM_HUMAN_VERIFICATION = {**ACT_ITEM, "properties": {
    **{k: v for k, v in ACT_ITEM["properties"].items() if k != "source"},
    "kind": {**ACT_ITEM["properties"]["kind"], "enum": [k for k in ACT_ITEM["properties"]["kind"]["enum"] if k != "program"]},
}}


def fix_args(schema: dict, a: Any) -> dict:
    """模型把数组 / 对象参数写成了字符串（本机小模型常见：actions 整段是一串 JSON，后面还粘着 intent）：按 schema 解回来，
    解不回来的原样留给下面报错。browser.act 另收单个动作的平铺写法（kind / ref / text 直接放顶层，browser-use 那种一步一个动作）。"""
    a = dict(a) if isinstance(a, dict) else {}
    props = schema.get("properties", {})
    for k, v in list(a.items()):
        want = props.get(k, {}).get("type")
        if want in ("array", "object") and isinstance(v, str):
            try:
                val, end = json.JSONDecoder().raw_decode(v.strip())
            except ValueError:
                continue
            a[k] = [val] if want == "array" and isinstance(val, dict) else val
            for m in re.finditer(r'"(\w+)"\s*:\s*"((?:[^"\\]|\\.)*)"', v.strip()[end:]):  # 粘在后面的兄弟参数（"intent": "…"）
                if m.group(1) in props and m.group(1) not in a:
                    a[m.group(1)] = m.group(2)
    if "actions" in props:
        if isinstance(a.get("actions"), dict):
            a["actions"] = [a["actions"]]
        if not a.get("actions") and a.get("kind"):
            a["actions"] = [{k: a.pop(k) for k in list(a) if k in ACT_ITEM["properties"]}]
        if isinstance(a.get("actions"), list) and a["actions"] and all(isinstance(x, dict) for x in a["actions"]):
            a.setdefault("intent", "操作页面")
    return a


def bad_args(schema: dict, a: dict) -> str | None:
    """解回来之后还不对的：告诉模型哪个参数该是什么形状（不让它看到 AttributeError）。
    必填的没给（tab 除外：exec 在这一步之后按当前页补）也在这里拦：不拦的话处理函数里 a["instruction"] 抛 KeyError，
    exec 把它当成 browser_failure 交给模型（还会被 manager 当成浏览器坏了、把整个任务标成受阻），模型看到的是 "KeyError: 'instruction'" 而不是缺哪个参数。"""
    props = schema.get("properties", {})
    for k in schema.get("required", []):
        v = a.get(k)
        if k != "tab" and (v is None or (isinstance(v, str) and props.get(k, {}).get("minLength") and not v.strip())):
            return f"缺少必填参数 {k}"
    for k, spec in props.items():
        v = a.get(k)
        if v is None:
            continue
        if spec.get("type") == "array" and not (isinstance(v, list) and all(isinstance(x, dict) for x in v) if spec.get("items", {}).get("type") == "object"
                                                else isinstance(v, list)):
            return f"{k} 要是数组，例如 {k}=[{{\"kind\": \"click\", \"ref\": \"e3\"}}]；不要把整个数组写成一串字符串" if k == "actions" else f"{k} 要是数组"
        if spec.get("type") == "object" and not isinstance(v, dict):
            return f"{k} 要是对象"
    return None


OBSERVE = obj({"tab": ID, "view": {"type": "string", "enum": ["auto", "text", "element"]}, "query": {"type": "string", "minLength": 1},
               "fields": {"type": "array", "items": {"type": "string", "enum": ["text", "value", "href", "image_url", "role", "name", "state"]},
                          "minItems": 1, "uniqueItems": True},
               "listen": {"type": "integer", "minimum": 1, "maximum": 600}, "ref": ID,
               "image": {"type": "object", "properties": {
                   "source": {"type": "object", "properties": {
                       "screenshot": {"type": "string"}, "result": {"type": "string"}, "images": {"type": "array", "items": {"type": "integer"}}},
                       "additionalProperties": False},
                   "crop": {"type": "object", "properties": {"x": {"type": "number"}, "y": {"type": "number"},
                            "width": {"type": "number"}, "height": {"type": "number"}}, "required": ["x", "y", "width", "height"]},
                   "scale": {"type": "number", "minimum": 0.25, "maximum": 4},
                   "annotations": {"type": "array", "items": {"type": "object", "properties": {
                       "label": {"type": "string"},
                       "outline": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}},
                       "points": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}}},
                       "additionalProperties": False}}},
                   "additionalProperties": False}}, ["tab"])
ACT = obj({"tab": ID, "intent": {"type": "string", "minLength": 1, "description": "这些动作在做什么，几个字，显示在用户的浏览器卡片上"},
           "actions": {"type": "array", "items": ACT_ITEM, "minItems": 1}, "listen": {"type": "integer", "minimum": 1, "maximum": 600}},
          ["tab", "intent", "actions"])
ACT_HUMAN_VERIFICATION = {**ACT, "properties": {**ACT["properties"], "actions": {**ACT["properties"]["actions"], "items": ACT_ITEM_HUMAN_VERIFICATION}}}
FILES = obj({"tab": ID, "kind": {"type": "string", "enum": ["upload", "download", "pdf"]},
             "target": {"type": "string", "description": "upload：文件输入框引用；download：下载控件引用（省略 = 保存当前打开的图片/PDF）"},
             "files": {"type": "array", "items": STR, "description": "upload：授权给本任务的文件 id"},
             "prefer_css_page_size": {"type": "boolean"}}, ["tab", "kind"])
TABS = obj({"kind": {"type": "string", "enum": ["list", "open", "select", "close"]}, "url": {"type": "string", "pattern": "^https?://"},
            "tab": ID, "ref": ID}, ["kind"])
COOLDOWN = obj({"tab": ID, "seconds": {"type": "integer", "minimum": 1, "maximum": 600}}, ["tab", "seconds"])
SUBMIT = obj({"tab": ID, "intent": {"type": "string", "minLength": 1, "description": "一句话：以用户名义要做什么，例如 在小红书这篇笔记下发表评论"},
              "fields": {"type": "array", "minItems": 1, "items": obj({"label": {"type": "string", "minLength": 1}, "value": STR}, ["label", "value"]),
                         "description": "要提交的每一项（已用 browser.act 填好），审批卡上照此显示"},
              "submit_ref": ID, "submit_look": STR,
              "submit_key": {"type": "string", "enum": ["Enter"], "description": "没有提交按钮、要在输入框里按回车提交时用；配合 submit_ref 指向那个输入框"},
              "submit_effect": EFFECT_ONE},
             ["tab", "intent", "fields"])
REQUEST_INPUT = obj({"question": {"type": "string", "minLength": 1}, "context": STR,
                     "reason": {"type": "string", "enum": ["sign_in", "verification_code", "captcha", "payment", "approval",
                                                           "missing_information", "decision", "user_action", "other"]}}, ["question"])
ASK_FILES = obj({"text": {"type": "string", "description": "卡上给用户看的说明：网页要哪种文件、拿来做什么"},
                 "options": {"type": "array", "items": obj({"source": {"type": "string", "enum": ["artifact", "upload", "device"]},
                                                          "label": {"type": "string", "description": "这个选项上的字"}}, ["source"]),
                             "description": "用户从哪里选：artifact = Familiar 做出来的产物；upload = 用户传给过 Familiar 的文件；device = 从用户这台设备选"},
                 "cancel_label": {"type": "string", "description": "「不传」那个选项上的字"}}, ["text", "options", "cancel_label"])
REPORT = obj({"status": {"type": "string", "enum": ["completed", "needs_input", "blocked"]}, "summary": {"type": "string", "minLength": 1},
              "reason": {"type": "string", "enum": ["sign_in", "verification_code", "captcha", "payment", "approval", "missing_information", "decision", "user_action", "other",
                                                    "ai_agent_refused", "ip_blocked", "rate_limited", "sign_in_required", "sign_in_rejected",
                                                    "not_available", "site_error", "site_unreachable", "approval_denied", "browser_failure",
                                                    "order_unconfirmed", "killed", "model_unavailable"]},
              "products": {"type": "array", "items": {"type": "object"}},
              "artifacts": {"type": "array", "items": STR, "uniqueItems": True},
              "retained_tabs": {"type": "array", "items": ID, "uniqueItems": True},
              "outcome": {"type": "string", "enum": ["placed", "not_placed", "unknown"]},
              "site": {"type": "string", "description": "登录前停下时登录页所在站点"}}, ["status", "summary"])
LOGIN = obj({"tab": ID, "instruction": {"type": "string", "minLength": 1}, "account_hint": STR}, ["tab", "instruction"])
PAY = obj({"tab": ID, "instruction": {"type": "string", "minLength": 1}, "checkout": ID}, ["tab", "instruction"])
CHECKOUT_PREPARE = obj({"tab": ID, "status": {"type": "string", "enum": ["draft", "ready"]}, "summary": STR, "merchant_name": STR,
                        "line_item_names": {"type": "array", "items": STR}, "final_amount_minor": {"type": "integer", "minimum": 0},
                        "currency": STR, "record_only": {"type": "boolean"}}, ["tab", "status", "summary"])
CHECKOUT_SUBMIT = obj({"tab": ID, "checkout": ID, "submit_ref": ID, "submit_look": STR, "submit_effect": EFFECT_ONE}, ["tab", "checkout"])


# ---------- 专家调用与专家内部工具 schema ----------
BOT_CHALLENGE_CALL = obj({"tab": ID, "instruction": {"type": "string", "minLength": 1}}, ["tab", "instruction"])
HUMAN_VERIFICATION = obj({"tab": ID}, ["tab"])
SPECIALISTS = obj({}, [])
STEER_SPECIALIST = obj({"specialist": {"type": "string", "minLength": 1}, "message": {"type": "string", "minLength": 1}}, ["specialist", "message"])
KILL_SPECIALIST = obj({"specialist": {"type": "string", "minLength": 1}}, ["specialist"])
LOGIN_ADVANCE = obj({
    "tab": ID,
    "status": {"type": "string", "enum": ["authenticated", "form", "provider", "code", "challenge", "user_control", "rejected", "locked", "unknown"]},
    "evidence": STR,
    "account": STR,
    "username_field": {**ID, "description": "当前 view 里可编辑的用户名框 ref；没有、只读、禁用则留空"},
    "password_field": {**ID, "description": "当前 view 里可编辑的密码框 ref"},
    "provider_button": {**ID, "description": "第三方登录控件的 ref"},
    "code_sent_to": STR,
    "previous_attempt": {"type": "string", "enum": ["rejected", "none", "unknown"]},
    "message": STR,
}, ["tab", "status", "evidence"])
BC_ASSESS = obj({
    "tab": ID,
    "status": {"type": "string", "enum": ["interactive", "managed", "environment_error", "ip_blocked", "bot_wall", "rate_limited", "denied", "clear", "unknown"]},
    "evidence": STR,
    "guide": {"type": ["string", "null"], "description": "最贴近的指南名（如 slider-puzzle）"},
    "retry_after": {"type": ["string", "null"]},
}, ["tab", "status", "evidence"])
BC_GUIDE = obj({"guide": {"type": "string", "minLength": 1}}, ["guide"])
BC_RECOVER = obj({"tab": ID, "action": {"type": "string", "enum": ["reload_page", "replace_environment"]}}, ["tab", "action"])



def tool(name: str, params: dict, lang: str = "zh") -> dict:
    # {{card_language}}：browser.submit 的 intent / label 上审批卡，按实例语言写（cards-approval：英文渠道包不混中文标签）
    section = "browser.act_human_verification" if name == "browser.act" and edition.human_verification_only() else name
    text = prompts.fill(desc(section), {"card_language": "英文" if lang == "en" else "中文"})
    return {"type": "function", "function": {"name": wire_name(name), "description": f"[{name}] {text}", "parameters": params}}


PLANNER_TOOLS = {
    "browser.observe": OBSERVE, "browser.act": ACT, "browser.tabs": TABS, "browser.files": FILES,
    "browser.submit": SUBMIT, "browser.cooldown": COOLDOWN, "browser.request_input": REQUEST_INPUT, "browser.ask_files": ASK_FILES,
    "browser.report": REPORT, "browser.login": LOGIN, "browser.pay": PAY,
    "browser.bot_challenge": BOT_CHALLENGE_CALL, "browser.specialists": SPECIALISTS,
    "browser.steer_specialist": STEER_SPECIALIST, "browser.kill_specialist": KILL_SPECIALIST,
}
LOGIN_TOOLS = {
    "browser.observe": OBSERVE, "browser.act": ACT, "browser.tabs": TABS, "browser.cooldown": COOLDOWN,
    "browser.report": REPORT, "browser.request_input": REQUEST_INPUT,
    "browser.bot_challenge": BOT_CHALLENGE_CALL, "login.advance": LOGIN_ADVANCE,
}
BOT_CHALLENGE_TOOLS = {
    "browser.observe": OBSERVE, "browser.act": ACT, "browser.tabs": TABS, "browser.cooldown": COOLDOWN,
    "browser.report": REPORT,
    "bot_challenge.assess": BC_ASSESS, "bot_challenge.guide": BC_GUIDE, "bot_challenge.recover": BC_RECOVER,
}
CHECKOUT_TOOLS = {
    "browser.observe": OBSERVE, "browser.act": ACT, "browser.tabs": TABS,
    "browser.report": REPORT, "browser.request_input": REQUEST_INPUT,
    "browser.login": LOGIN, "browser.bot_challenge": BOT_CHALLENGE_CALL,
    "checkout.prepare": CHECKOUT_PREPARE, "checkout.submit": CHECKOUT_SUBMIT,
}
# 正式版：人机验证不派过验证专家，交给用户本人（browser.human_verification）；browser.act 不带 program
PLANNER_TOOLS_HUMAN_VERIFICATION = {
    **{n: s for n, s in PLANNER_TOOLS.items() if n != "browser.bot_challenge"}, "browser.act": ACT_HUMAN_VERIFICATION,
    "browser.human_verification": HUMAN_VERIFICATION,
}
LOGIN_TOOLS_HUMAN_VERIFICATION = {
    **{n: s for n, s in LOGIN_TOOLS.items() if n != "browser.bot_challenge"}, "browser.act": ACT_HUMAN_VERIFICATION,
    "browser.human_verification": HUMAN_VERIFICATION,
}
CHECKOUT_TOOLS_HUMAN_VERIFICATION = {
    **{n: s for n, s in CHECKOUT_TOOLS.items() if n != "browser.bot_challenge"}, "browser.act": ACT_HUMAN_VERIFICATION,
    "browser.human_verification": HUMAN_VERIFICATION,
}


def planner_tools() -> dict[str, dict]:
    return PLANNER_TOOLS_HUMAN_VERIFICATION if edition.human_verification_only() else PLANNER_TOOLS


def login_tools() -> dict[str, dict]:
    return LOGIN_TOOLS_HUMAN_VERIFICATION if edition.human_verification_only() else LOGIN_TOOLS


def checkout_tools() -> dict[str, dict]:
    return CHECKOUT_TOOLS_HUMAN_VERIFICATION if edition.human_verification_only() else CHECKOUT_TOOLS


# 不碰页面的工具：用户接管期间照常执行；其余一律不执行（Loop.exec）
NO_PAGE_TOOLS = frozenset({"browser.report", "browser.request_input", "browser.specialists", "browser.steer_specialist",
                           "browser.kill_specialist", "checkout.prepare", "bot_challenge.assess", "bot_challenge.guide"})
TOOK_OVER_NOTE = "用户操作了浏览器，这一步没有执行。交还后页面可能已经变了：先 observe 当前 tab，再决定下一步。"
# 终止工具：四种会话都是 browser.report（request_input 在 planner 里也结束本轮，保留现有行为）

class Stop(Exception):
    """report / request_input 结束本轮。"""

    def __init__(self, report: dict):
        self.report = report


class Loop:
    """一个工具循环（浏览器 agent 或专家），共用：暂停接管、写转写、调模型、执行工具。"""

    def __init__(self, mgr: "BrowserManager", entry: "Entry", system: str, tools: dict[str, dict], steps: int, label: str):
        self.mgr, self.entry, self.app = mgr, entry, mgr.app
        self.system, self.tools, self.max_steps, self.label = system, tools, steps, label
        from ..base.locale import effective

        self.schemas = [tool(n, p, effective(self.app)) for n, p in tools.items()]
        self.msgs: list[dict] = []
        self._specialists: dict[str, dict] = {}
        self._specialist_id: str | None = None
        self._depth = 0  # planner=0，专家=1，子专家=2
        self._inbox: list[str] = []
        self._screenshots: list[str] = []  # 仅本轮使用，不把本机路径交给模型

    async def vision_pinned_model(self, kcfg, msgs: list[dict]) -> str | None:
        """上下文里有截图而配的模型看不了图：回落到能看图的模型（phone_vision，与手机任务同一套）。"""
        from ..phone import phone_vision

        return await phone_vision.pinned_model(self.app, kcfg, msgs)

    async def vision_chat(self, kcfg, msgs: list[dict], **kwargs):
        """带截图的一次模型调用（phone_vision.kind_chat），步循环与收尾共用。"""
        from ..phone import phone_vision

        return await phone_vision.kind_chat(self.app, kcfg, msgs, **kwargs)

    def _allowed_schemas(self, kcfg) -> list[dict]:
        """kind 的 allowed_tools 是 None = 全部给（现状）；否则只给名单里的（工具名按 browser.xxx 或线上名认），browser.report 始终保留——去掉它就没法结束这一轮。"""
        if kcfg.allowed_tools is None:
            return self.schemas
        ok = set(kcfg.allowed_tools)
        keep = [sch for n, sch in zip(self.tools, self.schemas) if n == "browser.report" or ok & {n, canonical(n), sch["function"]["name"]}]
        if len(keep) < len(self.schemas):
            log.info("browser.agent allowed_tools 收窄：%s", [sch["function"]["name"] for sch in keep])
        return keep

    def log(self, role: str, content: str = "", **kw) -> None:
        sid = self.entry.task.worker_session_id
        if sid:
            self.app.session_store.add_message(sid, role, content, meta={"browser": self.label, **kw.pop("meta", {})}, **kw)

    async def run(self, instruction: str) -> dict:
        if any(m.get("role") == "user" and isinstance(m.get("content"), str) and CAPPED in m["content"] for m in self.msgs):
            # 同一窗口上一轮是步数用完收的尾：那句「不能再操作页面」还在上下文里，不说明的话这一轮一步不做就又报「步数已用尽」（T3 连跑）
            instruction = "[运行时] 这是新的一轮，步数重新算，可以继续操作页面：先 observe 当前 tab，从上次停下的地方接着做。\n\n" + instruction
        self.msgs.append({"role": "user", "content": instruction})
        self.log("user", instruction)
        prog = JobProgress(self.app, self.entry.task.task_id, "browser", total=self.max_steps)  # job.progress：第几步 / 上限
        try:
            try:
                out = await self._run(prog)
            finally:
                # planner 收尾整棵专家树；专家只收尾自己启动的孩子。
                try:
                    await self._cancel_children()
                finally:
                    self._inject_finished()
        except BaseException as e:
            prog.finish("failed", error=f"{type(e).__name__}")
            raise
        prog.finish("done" if out.get("status") == "completed" else "failed", outcome=out.get("status"))
        return out

    async def _run(self, prog: JobProgress) -> dict:
        """由公共驱动 run_loop 推进（hooks 见 step_loop.BrowserStep）：DONE 交回 report，CANCEL 是被终止，SKIP 是步数用完走收尾步。"""
        hooks = BrowserStep(self, prog)
        ctx = LoopContext(SESSION_OWNER, self.entry.task.task_id, self.max_steps,
                          cancel_requested=lambda: self.entry.task.kill_requested)
        try:
            signal = await loop_contract.run_loop(hooks, ctx)
        finally:
            # 即使终止或取消，也补齐整个 assistant 的工具结果，不能留下悬空 tool_call。
            hooks.close_batch()
        if signal is LoopSignal.DONE:
            return hooks.report
        if signal is LoopSignal.CANCEL:
            return {"status": "blocked", "reason": "killed", "summary": "浏览器任务被专家终止"}
        return await self._wrap_up()

    def _take_steer_notes(self) -> None:
        """manager 的 steer 给 planner；专家各读自己的 inbox，避免抢走父循环的指令。
        取走时按指令携带的 source_message_id 回执 delivered（回执只认来源用户消息 id，不按正文对账）。"""
        if self._specialist_id is None:
            taken: list[str] = []
            while self.entry.task.steer_queue:
                cmd = self.entry.task.steer_queue.pop(0)
                self.entry.task.touch()
                note = f"[专家指挥] {cmd.get('command', '')}"
                if cmd.get("args"):
                    note += f"：{json.dumps(cmd['args'], ensure_ascii=False)}"
                self.msgs.append({"role": "user", "content": note})
                meta = {"steer_id": cmd["id"]}
                if cmd.get("source_message_id"):
                    meta["source_message_id"] = str(cmd["source_message_id"])
                self.log("user", note, meta=meta)
                if cmd.get("source_message_id"):
                    taken.append(str(cmd["source_message_id"]))
            if taken and self.entry.task.on_delivered is not None:
                self.entry.task.on_delivered(taken)
        while self._inbox:
            note = f"[专家指挥] {self._inbox.pop(0)}"
            self.msgs.append({"role": "user", "content": note})
            self.log("user", note, meta={"specialist": self._specialist_id})

    def _same_again(self, name: str, args: dict, out):
        """同一个调用连着第 3 次拿到同一个结果：在结果里提醒换做法（T3 连跑：点完「查询」不等结果，同一句 observe 连发 40 多次把步数耗光）。
        主 agent 有 loopguard，浏览器 agent 之前没有；browser-use 也是发现重复动作就插一句提醒。"""
        try:
            key = json.dumps([name, args, {k: v for k, v in out.items() if k != "screenshot"} if isinstance(out, dict) else out], ensure_ascii=False, sort_keys=True, default=str)
        except (TypeError, ValueError):
            return out
        last, n = getattr(self, "_again", ("", 0))
        n = n + 1 if key == last else 1
        self._again = (key, n)
        if n >= 3 and isinstance(out, dict):
            out = {**out, "repeat": f"这一步已经连着做了 {n} 次，结果一模一样，再做还是一样。页面可能还在加载（用 browser.act 的 wait 等几秒）、要找的东西不在这个 query 里"
                                    "（不带 query 整页 observe，或滚动）；换一个做法，确实做不下去就 browser.report 照实说。"}
        return out

    async def _wrap_up(self) -> dict:
        """步数用完：再给一次只能调 browser.report 的机会，把已经看到的结果和卡在哪交回；不给的话前面查到的全丢，父 agent 只能重跑。"""
        cap = {"status": "blocked", "reason": "browser_failure", "summary": f"浏览器 agent 已到 {self.max_steps} 步上限仍未完成。"}
        if "browser.report" not in self.tools:
            return cap
        from ..base.locale import effective

        note = (f"[运行时] {CAPPED}。现在只调用 browser.report：status=blocked、reason=browser_failure，"
                "summary 写清已经在页面上看到的具体结果（车次、时间、价格、名称、链接照原样抄）和卡在哪一步；什么都没查到就照实说。")
        self.msgs.append({"role": "user", "content": note})
        self.log("user", note, meta={"hidden": True})
        try:
            from ..model.llm_kinds import kind_cfg

            kcfg = kind_cfg(self.app, "browser.wrapup")  # 工具固定只有 browser.report，不看 allowed_tools
            msgs = [{"role": "system", "content": self.system}] + self.msgs
            pin = await self.vision_pinned_model(kcfg, msgs)
            with model_gate.serving("browser"), ledger.scope(session_id=self.entry.task.worker_session_id, origin="browser"):
                res = await self.vision_chat(kcfg, msgs, role=ROLE, model=pin or None,
                                             tools=[tool("browser.report", self.tools["browser.report"], effective(self.app))],
                                             think=thinking.browser_steps())
        except Exception:  # 收尾调不通就按原样报上限
            log.exception("browser wrap-up")
            return cap
        for tc in res.tool_calls:
            if canonical(tc.name) != "browser.report":
                continue
            a = tc.args() or {}
            got = str(a.get("summary") or "").strip()
            if got:
                self.log("assistant", "", tool_calls=[{"id": tc.id, "type": "function", "function": {"name": tc.name, "arguments": tc.arguments}}],
                         meta={"model": res.model, "step": self.max_steps})
                keep = {k: v for k, v in a.items() if k in ("products", "artifacts", "retained_tabs", "site") and v not in (None, "", [])}
                return {**cap, **keep, "summary": f"{cap['summary']}已经看到的：{got}"}
        return cap

    def _tool_msg(self, call_id: str, name: str, out: Any) -> None:
        content = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, default=str)
        cap = int(design.policy("tools").get("browser.result_max_chars", 9000))
        if len(content) > cap:
            content = content[:cap] + "…（截断；用 observe 的 query 取需要的部分）"
        self.msgs.append({"role": "tool", "tool_call_id": call_id, "content": content})
        self.log("tool", content, tool_call_id=call_id, name=name)

    def _queue_screenshot(self, shot: dict) -> None:
        if design.policy("tools").get("browser.vision", False) and shot.get("path"):
            self._screenshots.append(str(shot["path"]))

    def _flush_screenshots(self) -> None:
        paths, self._screenshots = self._screenshots, []
        for path in dict.fromkeys(paths):
            self._maybe_attach_screenshot(path)

    def _maybe_attach_screenshot(self, shot_path: str) -> None:
        """整个 assistant 的工具都返回后才追加图片；本机路径只在本轮暂存。"""
        if not shot_path or shot_path == "/dev/null":
            return
        try:
            import base64
            p = Path(shot_path)
            if not p.is_file() or p.stat().st_size > 2_000_000:  # 超 2MB 不附
                return
            b64 = base64.b64encode(p.read_bytes()).decode()
            self.msgs.append({"role": "user", "content": [
                {"type": "text", "text": "[截图]"},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
            ]})
        except Exception:  # noqa: BLE001
            pass  # 读不了就跳过，不影响主流程

    # ---------- 共享专家记录：planner 和直接 caller 都能收到结果 ----------
    async def _launch_specialist(self, kind: str, loop_cls: type, a: dict, instruction: str) -> dict:
        if self._depth >= 2:
            return {"error": "specialist_depth_limit", "detail": "专家最多两层，请先 report，把任务交回 caller。"}
        busy = self._tab_busy(a.get("tab"))
        if busy:
            return busy
        sid = f"s{len(self._specialists) + 1}"
        child = loop_cls(self.mgr, self.entry, a)
        child._specialists = self._specialists
        child._specialist_id, child._depth = sid, self._depth + 1
        self._specialists[sid] = {"task": asyncio.create_task(child.run(instruction)), "kind": kind, "tab": a.get("tab"),
                                  "parent": self._specialist_id, "depth": child._depth, "report": None,
                                  "inbox": child._inbox, "delivered": set()}
        return {"specialist": sid, "kind": kind, "status": "running", "note": "结果会自动回来，不要轮询"}

    @staticmethod
    def _specialist_report(sp: dict) -> dict | None:
        if sp["task"].done() and sp["report"] is None:
            try:
                sp["report"] = sp["task"].result()
            except asyncio.CancelledError:
                sp["report"] = {"status": "blocked", "reason": "killed", "summary": "被终止"}
            except Exception as e:  # noqa: BLE001  既有异常边界，吞错数量由 ratchet_swallow 限制
                sp["report"] = failure_report(e, "zh", prefix="专家出错")
        return sp["report"]

    def _collect_finished(self) -> list[dict]:
        results = []
        for sid, sp in self._specialists.items():
            if self._specialist_id is not None and sp["parent"] != self._specialist_id:
                continue
            if not sp["task"].done() or self._specialist_id in sp["delivered"]:
                continue
            report = self._specialist_report(sp)
            sp["delivered"].add(self._specialist_id)
            results.append({"specialist": sid, "kind": sp["kind"], "tab": sp["tab"], **report})
        return results

    def _inject_finished(self) -> bool:
        results = self._collect_finished()
        for res in results:
            note = f"[专家结果] {res['kind']}({res['specialist']})：{json.dumps(res, ensure_ascii=False, default=str)}"
            self.msgs.append({"role": "user", "content": note})
            self.log("user", note, meta={"hidden": True, "specialist": res["specialist"]})
        return bool(results)

    def _running_specialists(self) -> list[asyncio.Task]:
        return [sp["task"] for sp in self._specialists.values()
                if (self._specialist_id is None or sp["parent"] == self._specialist_id) and not sp["task"].done()]

    def _has_running_specialists(self) -> bool:
        return bool(self._running_specialists())

    def _waiting_on_user(self) -> bool:
        return self._has_running_specialists() and self.entry.task.status in ("needs_user", "user_controlled")

    async def _idle_while_user(self) -> None:
        t = self.entry.task
        while self._waiting_on_user() and not t.kill_requested and not self._inbox and not (self._specialist_id is None and t.steer_queue):
            try:
                await asyncio.wait_for(self._wait_first_specialist(), 1.0)
            except asyncio.TimeoutError:
                pass

    async def _wait_first_specialist(self) -> None:
        running = self._running_specialists()
        if running:
            await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)

    async def _cancel_children(self) -> None:
        children = [sp["task"] for sp in self._specialists.values()
                    if self._specialist_id is None or sp["parent"] == self._specialist_id]
        for task in children:
            if not task.done() and not task.cancelling():
                task.cancel()
        if children:
            cleanup = asyncio.gather(*children, return_exceptions=True)
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                await cleanup
                raise

    def _tab_busy(self, tab: str | None) -> dict | None:
        # 同 tab 的 parent 保留在记录里，最深、仍在运行的专家持有操作权。
        owner = next(((sid, sp) for sid, sp in reversed(list(self._specialists.items()))
                      if sp["tab"] == tab and not sp["task"].done()), None)
        if owner and owner[0] != self._specialist_id:
            return {"error": "tab_busy", "specialist": owner[0], "tab": tab,
                    "detail": "这个 tab 已交给专家；等结果回来或停止专家后再操作，其他 tab 仍可使用。"}
        return None

    async def t_browser_login(self, a: dict) -> Any:
        return await self._launch_specialist("login", LoginSpecialist, a, f"在 tab {a['tab']} 上：{a['instruction']}")

    async def t_browser_pay(self, a: dict) -> Any:
        return await self._launch_specialist("checkout", CheckoutSpecialist, a, f"在 tab {a['tab']} 上：{a['instruction']}")

    async def t_browser_bot_challenge(self, a: dict) -> Any:
        return await self._launch_specialist("bot_challenge", BotChallengeSpecialist, a, f"在 tab {a['tab']} 上：{a['instruction']}")

    async def t_browser_human_verification(self, a: dict) -> Any:
        tab = a["tab"]
        self.entry.verification_tab = tab
        self.entry.took_over = False
        why = self.mgr.text("own_captcha")
        if self.entry.target == "phone":
            raise Stop({"status": "needs_input", "reason": "captcha", "summary": self.mgr.text("phone_captcha")})
        rt = await self.mgr.runtime(self.entry)
        if rt.active != tab:
            await rt.tabs_op({"kind": "select", "tab": tab})
        if await self.mgr.ask_user_takeover(self.entry, why) != "released":
            raise Stop({"status": "needs_input", "reason": "captcha", "summary": why})
        self.entry.verification_tab = None
        return {"state": "user_returned", "view": self._slim(await rt.view(tab)),
                "note": "请核对当前页面；交还浏览器不代表验证成功，也不代表批准付款。"}

    async def t_browser_specialists(self, a: dict) -> Any:
        out = []
        for sid, sp in self._specialists.items():
            report = self._specialist_report(sp) or {}
            out.append({"specialist": sid, "kind": sp["kind"], "tab": sp["tab"],
                        "status": report.get("status", "failed") if sp["task"].done() else "running",
                        "last_step": str(report.get("summary", ""))[:120]})
        return {"specialists": out}

    async def t_browser_steer_specialist(self, a: dict) -> Any:
        sid = a["specialist"]
        sp = self._specialists.get(sid)
        if not sp:
            return {"error": f"没有专家 {sid}；可用 {list(self._specialists)}"}
        if sp["task"].done():
            return {"error": f"专家 {sid} 已结束，不能再 steer"}
        sp["inbox"].append(a["message"])
        self.entry.changed.set()  # 中断 cooldown，让专家下一轮读到指令
        return {"steered": sid, "queued": len(sp["inbox"])}

    async def t_browser_kill_specialist(self, a: dict) -> Any:
        sid = a["specialist"]
        sp = self._specialists.get(sid)
        if not sp:
            return {"error": f"没有专家 {sid}"}
        if not sp["task"].done() and not sp["task"].cancelling():
            sp["task"].cancel()
        await asyncio.shield(asyncio.gather(sp["task"], return_exceptions=True))
        self._specialist_report(sp)  # report 和是否已回流分开，killed 也只交一次
        return {"killed": sid}

    async def exec(self, name: str, a: dict) -> Any:
        if self.entry.verification_tab and name not in ("browser.human_verification", "browser.observe"):
            raise Stop({"status": "needs_input", "reason": "captcha", "summary": self.mgr.text("phone_captcha" if self.entry.target == "phone" else "own_captcha")})
        if name not in self.tools:
            return {"error": f"这里没有工具 {name}；可用：{list(self.tools)}"}
        h: Callable[[dict], Awaitable[Any]] | None = getattr(self, "t_" + name.replace(".", "_"), None)
        if h is None:
            return {"error": f"{name} 未实现"}
        if self.entry.task.user_controls and name not in NO_PAGE_TOOLS:
            # 接管前已经发出的那一步（模型调用还在路上时用户点了接管）：不碰页面，交还后重新看页面再定
            return {"error": "user_took_over", "detail": TOOK_OVER_NOTE}
        a = fix_args(self.tools[name], a)
        bad = bad_args(self.tools[name], a)
        if bad:
            return {"error": "bad_arguments", "detail": bad}
        # 网页弹出了文件选择框（Familiar 操作时）：第一步不执行，返回 file_chooser=pending 让专家决定要不要 ask_files；卡出了就等到有结果
        if (held := await self.mgr.file_chooser_step(self.entry, name, can_ask="browser.ask_files" in self.tools, page_tool=name not in NO_PAGE_TOOLS)) is not None:
            return held
        try:
            if "tab" in self.tools[name].get("properties", {}):
                # tabs list / 直接开新页不读现有 tab；其他省略 tab 的操作固定到本次检查的 active。
                new_or_list = name == "browser.tabs" and (a.get("kind") == "list" or (a.get("kind") == "open" and not a.get("ref")))
                tab = a.get("tab")
                if tab is None and not new_or_list:
                    tab = (await self.mgr.runtime(self.entry)).active
                    a = {**a, "tab": tab}
                if tab is not None:
                    busy = self._tab_busy(tab)
                    if busy:
                        return busy
            self.mgr.bus_activity(self.entry, name, a)
            return await h(a)
        except Stop:
            raise
        except ActionRefused as e:
            return {"error": e.reason, "detail": e.detail}
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("browser tool %s", name)
            return {"error": "browser_failure", "detail": f"{type(e).__name__}: {str(e)[:400]}"}

    # ---------- 共用工具 ----------
    def _slim(self, view: dict) -> dict:
        v = dict(view)
        shot = v.pop("screenshot", None)
        if shot:
            self._queue_screenshot(shot)
            self.mgr.record_step(self.entry, self.mgr.view_title(v), shot, v)
            v["screenshot"] = {"action_id": shot["action_id"], "note": "截图已存档，卡片上可见"}
        return v

    async def t_browser_observe(self, a: dict) -> Any:
        rt = await self.mgr.runtime(self.entry)
        image_spec = a.get("image")
        listen_sec = a.get("listen")

        # image 参数：裁剪/缩放/标注截图
        if image_spec:
            img_result = await rt.observe_image(a.get("tab"), image_spec)
            if img_result.get("error"):
                return img_result
            self._queue_screenshot(img_result)
            img_result = {k: v for k, v in img_result.items() if k != "path"}
            # 附上 image 处理结果，仍返回当前 view（除非是纯粹看保存的图）
            source = image_spec.get("source") or {}
            if source.get("screenshot") or source.get("result"):
                # 看保存的图：不刷新页面
                return {"image": img_result}
            v = await rt.view(a.get("tab"), a.get("view") or "auto", a.get("query"), a.get("ref"), a.get("fields"))
            v = self._slim(v)
            v["image"] = img_result
            return v

        if listen_sec:
            listen_result = await rt.listen(a.get("tab"), int(listen_sec))
            v = await rt.view(a.get("tab"), a.get("view") or "auto", a.get("query"), a.get("ref"), a.get("fields"))
            v["listen_result"] = listen_result
            return self._slim(v)
        else:
            v = await rt.view(a.get("tab"), a.get("view") or "auto", a.get("query"), a.get("ref"), a.get("fields"))
            return self._slim(v)

    async def _paid_for(self, rt, tab: str | None) -> bool:
        """这一页是不是用户在付款卡上批过的那一笔的后续（提交订单之后的收银台）。只有结账专家有。"""
        return False

    async def _page_text(self, rt, tab: str | None) -> str:
        try:
            v = await rt.view(tab, "text")
        except Exception:  # 读不到页面按读不到金额处理
            log.exception("page text read")
            return ""
        v.pop("screenshot", None)
        return str(v.get("text") or v.get("content") or "")

    def _wanted_amounts(self) -> list[tuple[int, str]]:
        """任务里记下、还没付的订单金额：页面上出现它，这一页就是付款页（结账专家记 checkout.prepare 的实付金额）。"""
        return [(co["final_amount_minor"], str(co.get("currency") or "")) for co in self.entry.checkouts.values()
                if co.get("status") in ("ready", "draft") and isinstance(co.get("final_amount_minor"), int)]

    async def _gate_step(self, rt, a: dict) -> tuple[str | None, str, dict | None, bool]:
        """browser.act 这一串里要不要拦、拦的话走哪条送审路：返回 (去向, 说明, 这一串结束时鼠标在哪, 是不是因为缺 effect)。
        去向：pay = 下单 / 付款（只有 checkout.submit 一条路）；submit = 以用户名义对外提交 / 发送（走 browser.submit 审批卡）；None = 照做。
        依据是模型给每个会落下后果的动作（click / hold / mouse_down / mouse_up，press Enter / 空格）标的 effect：
        pay / submit / send → 拦；register → 照做（_register_step 记下来收尾告诉用户）；none → 照做，但下面两条页面结构保护仍然生效，取更严的；
        缺 effect 或取值不认识 → 当 submit 拦。一串里有一步是 pay 就整串按 pay 拦。
        页面结构保护（只看元素类型和位置，不读文字）：① 填了字的评论框 / 表单里的无文字按钮（纯图标）；
        ② 表单里的 type=submit 按钮（submit_form_buttons）；③ 在填了字、不是搜索框的输入框里按回车。
        登录专家和 bot_challenge 专家不拦。看不到页面结构（运行时不支持 submit_probe）时只看 effect。"""
        pointer = getattr(self, "_pointer", None)
        if self.label in ("login", "bot_challenge"):
            return None, "", pointer, False
        form_btn = bool(design.policy("tools").get("browser.submit_form_buttons", True)) and self.label != "checkout"
        probe = getattr(rt, "submit_probe", None)
        tab = a.get("tab")
        pending = False  # 这一串前面 fill 过非搜索框（还没执行，页面上看不到字）
        self._picker_fills = []
        self._surface = None
        pay: str | None = None
        sub: tuple[str, bool] | None = None
        for step in a.get("actions") or []:
            k = step.get("kind")
            if k in ("mouse_move", "mouse_down", "hold") and step.get("look") and hasattr(rt, "pointer_of"):
                pointer = await rt.pointer_of(tab, step) or pointer
            if k == "fill":
                info = await probe(tab, step) if probe else None
                pending = pending or not (info and (info.get("search") or info.get("picker")))
                if info and info.get("picker"):
                    self._picker_fills.append(step)
                    step["picker"] = True  # 运行时填完补一个真实按键：候选列表多半在 keyup 里过滤，整段 fill 不触发（12306 会选成第一项「北京北」）
                continue
            key = str(step.get("key") or "")
            if k not in ("click", "hold", "mouse_down", "mouse_up") and not (k == "press" and key in ("Enter", " ", "Space")):
                continue
            eff = step.get("effect")
            known = isinstance(eff, str) and eff in EFFECTS
            info = await probe(tab, step, pointer) if probe else None
            lab = re.sub(r"\s+", " ", (info or {}).get("label") or "").strip() or str(step.get("look") or step.get("ref") or "")
            # 付款判定不靠模型标的 effect：模型标 pay，或者这一页是付款页、点的又是会扣款的按钮（页面事实，pay_facts.pay_point），都按付款拦
            if eff == "pay" or (probe and pay_facts.pay_point(info, lab, await self._on_pay_surface(rt, tab), eff)):
                if await self._paid_for(rt, tab):
                    continue
                pay = pay or lab
            elif eff in ("submit", "send") or not known:
                sub = sub or (lab, not known)
            elif eff == "register" or not info:
                continue
            elif info.get("button"):
                boxed = self.label != "checkout" and (info.get("composer") or (pending and info.get("composer_box")))  # 结账表单不是评论框
                if boxed and (not (info.get("label") or "").strip() or (form_btn and info.get("submit"))):
                    sub = sub or (lab or "发送", False)
            elif k == "press" and key == "Enter" and info.get("editable") and not info.get("search") and not info.get("picker") and self.label != "checkout":
                if info.get("composer") or pending or info.get("value"):
                    sub = sub or ("回车提交", False)
        if pay:
            return "pay", pay, pointer, False
        if sub:
            return "submit", sub[0], pointer, sub[1]
        return None, "", pointer, False

    async def _on_pay_surface(self, rt, tab: str | None) -> bool:
        """这一串动作开始时的页面是不是付款页（一串里只读一次页面，读不到按「不是」处理，付款点仍要过 effect 这一层）。"""
        if getattr(self, "_surface", None) is None:
            text = await self._page_text(rt, tab)
            self._surface = pay_facts.pay_surface(text, self._wanted_amounts() if text else None)  # 读不到页面文字就没有金额可对照
        return self._surface

    async def _register_step(self, rt, a: dict) -> dict[int, str]:
        """这一串里模型标了 effect=register 的点击：{步序号: 表单里填的手机号或邮箱}。表单里还没填号的（只是点进注册页）不算。"""
        found: dict[int, str] = {}
        account = getattr(rt, "account_of", None)
        if account is None:
            return found
        for i, step in enumerate(a.get("actions") or []):
            if step.get("kind") != "click" or step.get("effect") != "register" or not (step.get("ref") or step.get("look")):
                continue
            acct = await account(a.get("tab"), step)
            if acct:
                found[i] = acct
        return found

    async def _own_field(self, rt, tab: str | None, out: dict) -> None:
        """有一步碰到只由用户本人输的框（密码 / 验证码 / 实名证件银行卡，runtime 拒绝 user_only_field）：请用户接管自己输；
        没法接管（后台任务、没人在）就让 agent 用 needs_input 交回去。"""
        hit = next((r for r in out.get("results") or [] if r.get("reason") == "user_only_field"), None)
        if not hit:
            return
        if hit.get("field") == "captcha":
            out.update(await self.t_browser_human_verification({"tab": tab or rt.active}))
            return
        field = hit.get("field") if hit.get("field") in ("password", "code", "identity") else "password"
        got = await self.mgr.ask_user_takeover(self.entry, self.mgr.text(f"own_{field}"))
        if got == "released":
            out["note"] = ("这一格由用户本人输：已请用户操作，用户输好交还了。先 observe 看页面，再接着做；不要往这个框里填，也不要读它的值。")
            out["view"] = self._slim(await rt.view(tab))
        else:
            out["note"] = ("密码、验证码、实名证件和银行卡号由用户本人在页面上输，Familiar 不代输；现在没法请用户操作"
                           f"（{got}）。用 browser.report status=needs_input reason=user_action 说清要用户在哪个网站输什么，其余能做的先做完。")

    async def t_browser_act(self, a: dict) -> Any:
        if self.label != "bot_challenge" and any(s.get("kind") == "program" for s in a.get("actions") or []):
            return {"error": "unsupported", "detail": "program 仅供过验证专家使用；普通页面请改用 ref/look 动作。"}
        rt = await self.mgr.runtime(self.entry)
        verdict, hit, pointer, missing = await self._gate_step(rt, a)
        if verdict == "pay":
            how = ("内容填好后用 checkout.submit，它会先出付款卡请用户确认" if self.label == "checkout"
                   else "交给结账专家（browser.pay），由它出付款卡请用户确认")
            return {"error": "needs_approval", "detail": f"“{hit}”是下单 / 付款这一步（模型标了 effect=pay，或者当前页是付款页、这是会扣款的按钮），browser.act 不做这一步。{how}；这一串动作一步都没执行。"}
        if verdict:
            where = "checkout.submit" if self.label == "checkout" else "browser.submit"
            if missing:
                what = (f"“{hit}”这一步没有标 effect（或取值不是 {' / '.join(EFFECTS)}），按以用户名义对外提交处理。"
                        "它如果其实不会付款、提交、发送，重发这一串并给每个点击 / 按键标 effect=none")
            else:
                what = "在输入框里按回车会把填好的内容提交出去" if hit == "回车提交" else f"“{hit}”是以用户名义对外提交的一步"
            return {"error": "needs_approval", "detail": f"{what}，browser.act 不做这一步。要提交就先把内容填好，再用 {where}，"
                                                          "它会先请用户确认；这一串动作一步都没执行。"}
        regs = await self._register_step(rt, a)
        site = rt.page(a.get("tab")).url if regs else ""
        self.mgr.set_activity(self.entry, a.get("intent") or "")
        out = await rt.act({**a, "own_code_ok": self.label == "bot_challenge"})
        self._pointer = pointer
        done = {r.get("index") for r in out.get("results") or [] if r.get("status") == "done"}
        for i, acct in regs.items():
            if i in done:
                self.mgr.registered(self.entry, site, acct)
        out["view"] = self._slim(out["view"])
        await self._own_field(rt, a.get("tab"), out)
        steps = a.get("actions") or []
        picks = [steps.index(s) for s in getattr(self, "_picker_fills", []) if s in steps]
        if picks and not any(x.get("kind") in ("click", "press") for x in steps[max(picks) + 1:]):
            out["note"] = ("填的是选择框（出发站、日期这类带候选的输入框）：只打字页面多半不认。接着从弹出的候选里点那一项，或按回车确认，"
                           "再 observe 看框里是不是成了选中的值、候选层收起了，再往下点。")
        return out

    async def t_browser_tabs(self, a: dict) -> Any:
        rt = await self.mgr.runtime(self.entry)
        out = await rt.tabs_op(a)
        if "view" in out:
            out["view"] = self._slim(out["view"])
        return out

    async def t_browser_cooldown(self, a: dict) -> Any:
        sec = min(int(a.get("seconds") or 1), int(design.policy("tools").get("browser.cooldown_max_s", 600)))
        why = await self.mgr.cooldown(self.entry, sec)
        rt = await self.mgr.runtime(self.entry)
        return {"waited": why, "view": self._slim(await rt.view(a.get("tab")))}

    async def t_browser_report(self, a: dict) -> Any:
        if self._has_running_specialists():
            return {"error": "还有专家在工作，先等它们结束或用 browser.kill_specialist 停掉再 report"}
        if any(self._specialist_id not in sp["delivered"] for sp in self._specialists.values()
               if self._specialist_id is None or sp["parent"] == self._specialist_id):
            return {"error": "先接收专家结果，再调用 browser.report"}
        raise Stop({k: v for k, v in a.items() if v not in (None, "", [])})

    async def t_browser_ask_files(self, a: dict) -> Any:
        return await self.mgr.ask_files(self.entry, a)

    async def t_browser_request_input(self, a: dict) -> Any:
        qid = "question_" + uuid.uuid4().hex[:16]
        raise Stop({"status": "needs_input", "reason": a.get("reason") or "decision",
                    "summary": a["question"] + (f"\n背景：{a['context']}" if a.get("context") else ""), "question_id": qid})



def failure_report(ex: BaseException, lang: str = "zh", prefix: str = "浏览器出错", started: bool = True) -> dict:
    """浏览器任务异常结束时的报告：模型调用失败（LLMError）、云电脑没起来（started=False：Xvfb / websockify / Chromium 缺了或起不来）和
    做到一半浏览器出错分开写。模型类用 pam.model_errors 的说明，并写明「是模型连不上，不是云电脑坏了」；没起来的写明是环境问题、重派也不会好
    （10-29 heyi：「缺少 websockify」被原样转述、主 agent 连派三次一样失败）；原始错误放进 detail（只进 handoff 和日志，主 agent 不必转述）。"""
    from ..model.llm import LLMError
    from ..model.model_errors import explain

    if isinstance(ex, LLMError):
        info = explain(ex, lang)
        note = ("This is the model service failing, not the cloud computer. " if lang == "en" else "是模型服务没有成功，不是云电脑坏了。")
        return {"status": "blocked", "reason": "model_unavailable", "summary": note + info["message"],
                "error_kind": info["kind"], "detail": info["detail"][:300]}
    if not started and getattr(ex, "code", None) == "browser_preparing":  # 本机核第一次用浏览器、还在下载（browser/install.py）：不是坏了
        note = (f"The browser is still being prepared: it has to be downloaded before its first use ({ex}). Nothing is broken and nobody needs to fix anything; "
                "tell the user the browser is being prepared and how much is downloaded, and to ask again once it's done. If the task only needs page text, read it with web_fetch."
                if lang == "en" else
                f"浏览器还在准备：第一次用要先下载浏览器（{ex}）。不是坏了，也不用找人修：告诉用户正在准备浏览器、已下载多少，下好了再叫一次；只需要读网页文字的改用 web_fetch。")
        return {"status": "blocked", "reason": "browser_unavailable", "summary": note, "detail": str(ex)[:300], "cause": str(ex).strip()[:200],
                "cause_code": "browser_preparing"}
    if not started:  # 修法只写日志和排障文档，卡片上不放脚本路径和组件名（browser.manager.UNAVAILABLE）
        log.warning("云电脑没能启动：%s。修法：在这台服务器上跑 core/scripts/install_browser_linux.sh（装 Xvfb、x11vnc、websockify、Chromium），"
                    "磁盘满了先清空间；详见 docs/troubleshooting.md「云电脑」", str(ex)[:300])
        note = ("The cloud computer could not start (an environment problem on the server, not the website). Retrying the same task will fail the same way; "
                "tell the user the cloud computer is unavailable right now and, if the task only needs page text, read it with web_fetch instead."
                if lang == "en" else
                "云电脑没能启动（服务器环境问题，不是网站的问题）。再派同样的任务只会一样失败；告诉用户云电脑现在用不了，只需要读网页文字的就改用 web_fetch。")
        return {"status": "blocked", "reason": "browser_unavailable", "summary": note, "detail": f"{type(ex).__name__}: {str(ex)[:300]}",
                "cause": str(ex).strip()[:200], "cause_code": getattr(ex, "code", None)}
    return {"status": "blocked", "reason": "browser_failure", "summary": f"{prefix}：{type(ex).__name__}: {str(ex)[:300]}"}

class BrowserWorker(Loop):

    async def t_browser_files(self, a: dict) -> Any:
        rt = await self.mgr.runtime(self.entry)
        if a.get("kind") == "upload":
            page = rt.page(a.get("tab"))
            names = [Path(self.entry.granted[f]["path"]).name for f in a.get("files") or [] if f in self.entry.granted]
            # 上传 = 把用户的文件交给外部站点，按“对外发送”出卡（cards-approval CA-01）
            ok = await self.mgr.approve(self.entry, "browser.files", {"kind": "upload", "files": a.get("files"), "names": names, "url": page.url, "action": a}, "ask")
            if not ok:
                return {"outcome": "declined", "note": "用户没有批准上传，什么都没传；不要再试，没有这些文件也继续，或在 report 里说明。"}
        return await rt.files(a, {k: v["path"] for k, v in self.entry.granted.items()})

    async def t_browser_submit(self, a: dict) -> Any:
        """以用户名义对外提交：先弹 ask 审批卡（站点、要做的事、要提交的内容），批准后才点提交按钮；拒绝或超时不点。"""
        if not (a.get("submit_ref") or a.get("submit_look")):
            return {"error": "needs_reference", "detail": "给出最终提交按钮（或按回车提交的那个输入框）的 submit_ref 或 submit_look"}
        rt = await self.mgr.runtime(self.entry)
        if a.get("submit_effect") == "pay":  # 下单 / 付款不走这张卡（它能放权）：付款只有结账专家的 checkout.submit 一条路
            return {"error": "needs_payment_approval", "outcome": "not_submitted",
                    "detail": "目标标了 effect=pay（下单 / 付款），browser.submit 不做这一步，什么都没提交。交给结账专家（browser.pay），由它出付款卡请用户确认。"}
        page = rt.page(a.get("tab"))
        fields = [{"label": str(f.get("label") or ""), "value": str(f.get("value") or "")} for f in a.get("fields") or []]
        sep = ": " if i18n.effective(self.app) == "en" else "："
        payload = {"domain": (urlparse(page.url).hostname or "").lower(), "url": page.url, "intent": a["intent"], "fields": fields,
                   "submission": "\n".join(f"{f['label']}{sep}{f['value']}" for f in fields), "action": a}
        if not await self.mgr.approve(self.entry, "browser.submit", payload, "ask"):
            return {"outcome": "not_submitted", "note": "用户没有批准，什么都没提交。不要换别的办法再点；report blocked(approval_denied) 或 needs_input 说明。"}
        if self.entry.task.user_controls:
            return {"outcome": "not_submitted", "error": "user_took_over", "note": TOOK_OVER_NOTE}
        step = {"kind": "press", "key": "Enter", "ref": a.get("submit_ref"), "look": a.get("submit_look")} if a.get("submit_key") == "Enter" \
            else {"kind": "click", "ref": a.get("submit_ref"), "look": a.get("submit_look")}
        self.mgr.set_activity(self.entry, a["intent"])
        out = await rt.act({"tab": a.get("tab"), "intent": a["intent"], "actions": [{k: v for k, v in step.items() if v}]})
        for action in out.get("results", []):
            if action.get("status") == "refused":
                raise OperationFailed("refused", str(action.get("reason") or action))
            if action.get("status") == "unknown":
                raise OutcomeUnknown("unknown", str(action))
        out["view"] = self._slim(out["view"])
        return {"outcome": "submitted", "note": "已点提交。在页面上核对是否真的发出或提交成功，再 report；看不到成功提示就照实说结果不明。", **out}

    def __init__(self, mgr, entry):
        files = "".join(f"\n授权文件：{fid}（{g['purpose']}）" for fid, g in entry.granted.items())
        sysmsg = system("worker", task_id=entry.task.task_id, tab="t1", files=files)
        super().__init__(mgr, entry, sysmsg, planner_tools(), max_steps(), "browser")
        self.msgs = entry.history


class LoginSpecialist(Loop):
    """登录专家：本产品没有密码凭证库，不能填密码，验证码也由用户本人输。
    login.advance 按 status 处理：authenticated 确认登录；form/provider/code 请用户接管；
    challenge 提示调 bot_challenge（正式版请用户接管）；user_control 报 needs_input；rejected/locked 报 blocked。
    登录专家不受 _gate_step 拦截（保持：不看 effect）。"""

    def __init__(self, mgr, entry, a: dict):
        acc = f"\n账号：{a['account_hint']}" if a.get("account_hint") else ""
        super().__init__(mgr, entry, system("login", instruction=a["instruction"], account=acc), login_tools(), specialist_steps(), "login")

    async def t_login_advance(self, a: dict) -> Any:
        status = a.get("status", "unknown")
        tab = a.get("tab")
        rt = await self.mgr.runtime(self.entry)

        if status == "authenticated":
            # 已登录：记下证据，专家随后 report completed
            return {"state": "signed_in", "evidence": a.get("evidence", ""), "note": "已确认登录，用 browser.report completed 报告账号证据"}

        if status in ("form", "provider"):
            # 需要用户亲自登录 -> 请用户接管
            got = await self.mgr.ask_user_takeover(self.entry, self.mgr.text("sign_in"))
            if got == "released":
                v = await rt.view(tab)
                return {"state": "user_returned", "view": self._slim(v), "note": "用户已交还浏览器，重新判断是否登录成功"}
            # unavailable / timed_out
            domain = urlparse(rt.page(tab).url).hostname or ""
            return {"state": "needs_input", "reason": "sign_in", "site": domain,
                    "note": f"用户没有操作（{got}），用 browser.report needs_input reason=sign_in site={domain}"}

        if status == "code":
            # 验证码由用户本人在页面上输（产品定义旅程 4）：只请接管，不代填、不用别处给的码
            got = await self.mgr.ask_user_takeover(self.entry, self.mgr.text("own_code"))
            if got == "released":
                return {"state": "user_returned", "note": "用户已交还浏览器，请 observe 判断登录是否成功。"}
            domain = urlparse(rt.page(tab).url).hostname or ""
            return {"state": "needs_input", "reason": "verification_code", "site": domain}

        if status == "challenge":
            if edition.human_verification_only():
                return await self.t_browser_human_verification({"tab": tab})
            return {"state": "challenge", "note": "页面有人机验证，调 browser.bot_challenge 处理"}

        if status == "user_control":
            return {"state": "needs_input", "reason": "user_action", "note": "passkey/安全密钥/推送批准等需要用户本人，report needs_input reason=user_action"}

        if status == "rejected":
            return {"state": "rejected", "message": a.get("message") or a.get("evidence", ""), "note": "登录被拒，用 browser.report blocked 并写网站原话"}

        if status == "locked":
            return {"state": "locked", "message": a.get("message") or a.get("evidence", ""), "note": "账号被锁或限流，report blocked 并写网站原话"}

        # unknown / 其他
        return {"state": "unknown", "status": status, "note": "无法判断，observe 再看一遍或 report"}



class BotChallengeSpecialist(Loop):
    """过验证专家：清除验证码、机器人检查和拦截。不受 _gate_step 拦截（验证按钮常叫“提交”“Verify”）。"""

    def __init__(self, mgr, entry, a: dict):
        super().__init__(mgr, entry, system("bot_challenge", instruction=a["instruction"]),
                         BOT_CHALLENGE_TOOLS, specialist_steps(), "bot_challenge")

    async def t_bot_challenge_assess(self, a: dict) -> Any:
        """记录当前验证状态，返回状态映射 + 指南。"""
        status = a.get("status", "unknown")
        tab = a.get("tab")
        evidence = a.get("evidence", "")
        retry_after = a.get("retry_after")
        guide_name = a.get("guide")

        # 记录到 entry 的 challenges 列表
        from ..store.db import now as db_now
        challenges = getattr(self.entry, "challenges", None)
        if challenges is None:
            self.entry.challenges = []
            challenges = self.entry.challenges
        challenges.append({"time": db_now(), "tab": tab, "status": status, "evidence": evidence[:500], "retry_after": retry_after})

        # 状态映射
        state_map = {
            "interactive": "ready", "unknown": "ready",
            "managed": "running", "rate_limited": "running",
            "clear": "cleared",
            "ip_blocked": "blocked", "bot_wall": "blocked", "denied": "blocked", "environment_error": "blocked",
        }
        state = state_map.get(status, "ready")
        result = {"state": state, "status": status, "evidence": evidence}
        if retry_after:
            result["retry_after"] = retry_after
        # 带 guide 时附指南文本
        if guide_name:
            result["guide"] = self._read_guide(guide_name)
        return result

    def _read_guide(self, name: str) -> dict:
        """读 prompts/browser/bot_challenge_guides.md 的 ## <名字> 一节。"""
        try:
            text = design.text("browser/bot_challenge_guides.md")
        except FileNotFoundError:
            return {"name": name, "available": False, "text": ""}
        # 指南名含连字符，用正则切
        pat = re.compile(r"^## +" + re.escape(name) + r"\s*$", re.M)
        m = pat.search(text)
        if not m:
            return {"name": name, "available": False, "text": ""}
        start = m.end()
        # 下一个 ## 或文件末尾
        nxt = re.search(r"^## ", text[start:], re.M)
        body = text[start:start + nxt.start()].strip() if nxt else text[start:].strip()
        return {"name": name, "available": True, "text": body}

    async def t_bot_challenge_guide(self, a: dict) -> Any:
        return self._read_guide(a["guide"])

    async def t_bot_challenge_recover(self, a: dict) -> Any:
        action = a.get("action")
        tab = a.get("tab")
        if action == "reload_page":
            rt = await self.mgr.runtime(self.entry)
            await rt.act({"tab": tab, "intent": "刷新页面", "actions": [{"kind": "reload"}]})
            v = await rt.view(tab)
            return {"action": "reload_page", "done": True, "view": self._slim(v)}
        if action == "replace_environment":
            # 本产品只有一条网络路由，拒绝并说明
            return {"action": "replace_environment", "done": False, "refused": True,
                    "reason": "no_route", "note": "本产品只有一条网络路由，无法换环境"}

class CheckoutSpecialist(Loop):
    def __init__(self, mgr, entry, a: dict):
        co = f"\n延续结账：{a['checkout']}" if a.get("checkout") else ""
        super().__init__(mgr, entry, system("checkout", instruction=a["instruction"], checkout=co), checkout_tools(), specialist_steps(), "checkout")

    async def t_checkout_prepare(self, a: dict) -> Any:
        co = self.mgr.record_checkout(self.entry, a)
        note = ("已记录为 ready：订单已填好，只差最终提交。除非任务明确要求下单，否则停在这里 report needs_input(reason=payment)。"
                if a["status"] == "ready" else "已记录草稿。")
        return {"checkout": co["checkout_id"], "status": co["status"], "terms": co, "note": note}

    async def _paid_for(self, rt, tab: str | None) -> bool:
        """这一页是不是用户批过的那一单提交之后的收银台：订单身份（商家、商品、金额、来源任务，pay_facts.order_identity）记在提交那一刻，
        金额只是身份的一部分。放行是有限的：同一个标签页、此后没有记过新的订单、页面上还是这一单的金额、只放有限几下（选支付方式 → 付），用完作废。
        收银台常在支付宝这类别的域名上，所以不比域名。"""
        done = [co for co in self.entry.checkouts.values() if co.get("status") == "submitted" and not co.get("consumed")]
        if not done:
            return False
        order = done[-1]
        keys = list(self.entry.checkouts)
        if keys.index(order["checkout_id"]) != len(keys) - 1 or order.get("tab") != tab:
            return False  # 之后又记了新订单（同价也一样），或者不在提交那个标签页：这一页不属于已提交的那一单
        text = await self._page_text(rt, tab)
        if pay_facts.check({"amount_minor": order.get("final_amount_minor"), "currency": order.get("currency")}, text)[0] != "ok":
            return False
        if order.get("order_id") != self._order_id(order):
            return False  # 提交之后记录被改过（商家、商品、金额变了）：不是批过的那一单
        order["passes"] = int(order.get("passes") or 0) + 1
        if order["passes"] >= PAY_PASSES:
            order["consumed"] = True
        return True

    def _order_id(self, co: dict) -> str:
        return pay_facts.order_identity(co.get("merchant_name"), co.get("line_item_names"), co.get("final_amount_minor"), self.entry.task.task_id)

    async def t_checkout_submit(self, a: dict) -> Any:
        co = self.entry.checkouts.get(a["checkout"])
        if not co or co["status"] != "ready":
            return {"error": "invalid_state", "detail": "先用 checkout.prepare(status=ready) 记录好条款"}
        if co.get("tab") != a["tab"] or co.get("record_only"):
            return {"outcome": "not_submitted", "error": "invalid_state", "detail": "只能提交同一标签页里允许提交的订单"}
        if not (a.get("submit_ref") or a.get("submit_look")):
            return {"outcome": "not_submitted", "error": "needs_reference", "detail": "给出最终提交按钮的 submit_ref 或 submit_look"}
        rt = await self.mgr.runtime(self.entry)
        page = rt.page(a["tab"])
        approved_url = page.url
        amount, cur, items = co.get("final_amount_minor"), str(co.get("currency") or ""), co.get("line_item_names") or []
        # 出卡前读一遍页面：读不到金额、或页面上没有记下的这个金额，不出卡（批的必须是页面上那一笔）
        text = await self._page_text(rt, a["tab"])
        state, why = pay_facts.check({"amount_minor": amount, "currency": cur}, text)
        if state != "ok":
            co["status"] = "draft"
            if state == "unread":
                return {"outcome": "not_submitted", "error": "amount_unreadable",
                        "note": f"{why}，没有出付款卡、没有提交。滚动到看得见「合计 / 实付」的位置后重新 checkout.prepare；还是读不到就 report needs_input(reason=payment)，让用户在页面上自己核对付款。"}
            return {"outcome": "not_submitted", "error": "amount_mismatch",
                    "note": f"{why}，没有出付款卡、没有提交。按页面上的实付金额和商品重新 checkout.prepare(status=ready) 再 checkout.submit。"}
        body = pay_facts.norm(text)
        seen_items = [x for x in items if str(x).strip() and pay_facts.norm(str(x)) in body]
        payload = {"merchant": co.get("merchant_name"), "amount_minor": amount, "currency": co.get("currency"),
                   "items": items, "summary": co.get("summary"), "url": approved_url, "action": a}
        if not await self.mgr.approve(self.entry, "checkout.submit", payload, "payment"):
            co["status"] = "declined"
            return {"outcome": "not_submitted", "note": "用户没有批准付款，订单没有提交。report needs_input(reason=payment) 或 blocked(approval_denied)。"}
        if self.entry.task.user_controls:
            return {"outcome": "not_submitted", "error": "user_took_over", "note": TOOK_OVER_NOTE}
        # 批准之后、点提交之前重读：金额或批准时看得到的商品对不上就不点，回到 prepare 重新出卡
        state, why = pay_facts.check({"amount_minor": amount, "currency": cur}, await self._page_text(rt, a["tab"]), seen_items)
        try:
            current_page = rt.page(a["tab"])
        except ActionRefused:
            current_page = None
        if current_page is not page or page.url != approved_url or self.entry.checkouts.get(a["checkout"]) is not co:
            state, why = "changed", "订单页或订单记录已换"
        if self.entry.task.user_controls:
            co["status"] = "changed"
            return {"outcome": "not_submitted", "error": "user_took_over", "note": TOOK_OVER_NOTE}
        if state != "ok":
            co["status"] = "changed"
            return {"outcome": "not_submitted", "error": "changed_after_approval",
                    "note": f"批准之后页面变了：{why}。没有提交，用户批的那一笔作废。按页面现在的内容重新 checkout.prepare(status=ready) 再 checkout.submit（会重新出卡给用户批）。"}
        step = {"kind": "click", "ref": a.get("submit_ref"), "look": a.get("submit_look")}
        # An interrupted click may already have reached the merchant; do not enable cashier continuation or retry it automatically.
        co["status"] = "submission_unknown"
        self.mgr.set_activity(self.entry, self.mgr.text("submit"))
        out = await rt.act({"tab": a["tab"], "intent": self.mgr.text("submit"), "actions": [{k: v for k, v in step.items() if v}]})
        out["view"] = self._slim(out["view"])
        if not any(result.get("status") == "done" for result in out.get("results") or []):
            return {"outcome": "unknown", "note": "未确认提交动作成功。先核对商家页面的订单状态，不要重复提交。", **out}
        co["status"] = "submitted"
        co["order_id"] = self._order_id(co)  # 提交这一刻记下是哪一单
        return {"outcome": "submitted", "note": "已提交。在商家页面上核对订单确认后再 report outcome=placed；看不到确认就 outcome=unknown。", **out}


def gate_tool(name: str, approval: str) -> Tool:
    """sentinel.gate 用的工具描述（付款类不生成 always 授权）。"""
    async def _noop(app, ctx: ToolContext, a: dict):  # pragma: no cover
        return None

    return Tool(name, name, {"type": "object"}, _noop, approval=approval, scope_fields=("url",))
