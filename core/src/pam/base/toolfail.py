# 工具失败的原因分类（底座层，只依赖标准库）：base/toolresult 判「成没成」，这里判「为什么不成」。
# 全站只有这一处给失败归因、只有这一处给用户话术：各工具 / 模块 / 运行时代跑只交结构（kind + user_action + retryable + detail），
# 不许各写一句散文，更不许在没查过配置的情况下说「你还没配置」。
#
# 为什么要有这一层（R4）：工具层的 get() 把「模块关着」压成 None，调用点只剩一句「未知工具 X，可用的组：…」——
#   status、kind、模块名都丢了。模型手上没有任何字段能区分「功能没开放」「这类会话不能用」「真没配置」，
#   于是唯一的自洽解释就是「用户没配置」，接着编一段配置教程，再把这件事静默换成一个定时任务。代码不拦、核对不拦、提示词还教它换办法。
#
# 十个 kind（枚举定死，别再新增同义字面量）：
#   ok               做成了
#   module_off       所属功能模块关着，用户在 设置 › 关于 › 开发者选项 里能打开
#   module_hidden    功能没做完（REGISTRY.toml 的 hidden）：用户和模型都打不开，用户解决不了
#   tool_off         工具级开关（pam.tools 的 [modules.tools] / 设置里的工具开关）关着
#   audience_denied  受众 / 深度 / 子 agent 白名单不放行：这类会话里就是没有它
#   unknown_tool     注册表里真没有这个名字（打错字、组还没加载）
#   not_configured   代码真的查过配置项（connectors.configured / password_file）：确实还没连上，用户去设置里连一下就好
#   unavailable      这次调不通（服务连不上、自建程序没被用户确认、被别的闸拦住）：过一会儿 / 用户点一下可能就好
#   failed           这件事本身没做成（命令报错、HTTP 4xx/5xx、工具抛异常）
#   denied           代码或人拦下没执行（审批没通过、白名单、替换任务闸）：不是失败，是没做
#
# 四条硬规矩（验收口径，测试锁住）：
#   1. 只有 not_configured 允许说「去设置里连一下」；只有它和 kind 里带模块名的才可以说「没打开 / 没开放」。
#      module_hidden 与 audience_denied 一律不许出现配置类断言（不是用户少配了什么）。
#   2. retryable=False 的失败，换个查询、换个来源也不会变好；能力类（CAPABILITY）换工具也不会变好。
#   3. 失败的人话只由 guidance() 给：工具结果里叫 user_wording，替换任务闸的备选叫什么也由这里定。
#   4. normalize() 幂等、不抛异常、不动 successful 结果：任何形状（新的 fail 结构 / 旧的 status 词表 / 一句 error 散文）都能吃。
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class Kind(StrEnum):
    OK = "ok"
    MODULE_OFF = "module_off"
    MODULE_HIDDEN = "module_hidden"
    TOOL_OFF = "tool_off"
    AUDIENCE_DENIED = "audience_denied"
    UNKNOWN_TOOL = "unknown_tool"
    NOT_CONFIGURED = "not_configured"
    UNAVAILABLE = "unavailable"
    FAILED = "failed"
    DENIED = "denied"


# 用户这一侧要做什么：打开模块 / 连一下服务 / 再试一次 / 只能被告知 / 什么都不用做
OPEN_MODULE = "open_module"
CONNECT = "connect"
RETRY = "retry"
TELL_USER = "tell_user"
NONE = "none"
ACTIONS = (OPEN_MODULE, CONNECT, RETRY, TELL_USER, NONE)

# 能力类：换工具、换查询、换写法都不会变好，必须用户动手，或由用户选一个新做法（替换任务闸据此拦）
CAPABILITY = frozenset({Kind.MODULE_OFF, Kind.MODULE_HIDDEN, Kind.TOOL_OFF, Kind.AUDIENCE_DENIED, Kind.NOT_CONFIGURED})

_ACTION = {
    Kind.OK: NONE,
    Kind.MODULE_OFF: OPEN_MODULE,
    Kind.MODULE_HIDDEN: TELL_USER,  # 用户打不开：说也没有用，只能照实说做不了
    Kind.TOOL_OFF: OPEN_MODULE,
    Kind.AUDIENCE_DENIED: TELL_USER,
    Kind.UNKNOWN_TOOL: NONE,  # 名字写错 / 组没加载：改名或先 tool_search，不关用户的事
    Kind.NOT_CONFIGURED: CONNECT,
    Kind.UNAVAILABLE: TELL_USER,
    Kind.FAILED: RETRY,
    Kind.DENIED: TELL_USER,
}
_RETRYABLE = {
    Kind.OK: False,
    Kind.MODULE_OFF: False,
    Kind.MODULE_HIDDEN: False,
    Kind.TOOL_OFF: False,
    Kind.AUDIENCE_DENIED: False,
    Kind.UNKNOWN_TOOL: False,
    Kind.NOT_CONFIGURED: False,
    Kind.UNAVAILABLE: True,
    Kind.FAILED: True,
    Kind.DENIED: False,
}


@dataclass(frozen=True)
class Fail:
    """一次失败的归因（结构，不是文案）：kind 说为什么，user_action 说用户这一侧要做什么，retryable 说重发有没有意义，
    detail 是一句给模型看的事实（不带编出来的原因），tool / subject / module 说清是哪件工具、哪个功能、哪个服务。"""

    kind: Kind = Kind.OK
    user_action: str = NONE
    retryable: bool = False
    detail: str = ""
    tool: str = ""
    subject: str = ""  # 能力类必填：模块名 / 受众 / 服务名
    module: str = ""  # 模块 id（模块类失败才有）：调用点据此取模块级结果与提示

    @property
    def ok(self) -> bool:
        return self.kind is Kind.OK

    @property
    def capability(self) -> bool:
        return self.kind in CAPABILITY

    def as_dict(self) -> dict:
        """写进工具结果的形状（JSON 安全）：只放结构，人话在 guidance()。"""
        out: dict[str, Any] = {"kind": str(self.kind), "user_action": self.user_action, "retryable": bool(self.retryable)}
        if self.detail:
            out["detail"] = self.detail
        if self.tool:
            out["tool"] = self.tool
        if self.subject:
            out["subject"] = self.subject
        if self.module:
            out["module"] = self.module
        return out


def make(kind: Kind | str, *, tool: str = "", subject: str = "", module: str = "", detail: str = "",
         user_action: str | None = None, retryable: bool | None = None) -> Fail:
    """造一条失败：user_action / retryable 不传就按键的默认值（默认表是唯一一份，别在工具里另写一套）。"""
    k = _kind(kind)
    action = user_action if user_action in ACTIONS else _ACTION[k]
    return Fail(kind=k, user_action=action, retryable=_RETRYABLE[k] if retryable is None else bool(retryable),
                detail=str(detail or ""), tool=str(tool or ""), subject=str(subject or ""), module=str(module or ""))


def _kind(value: Any) -> Kind:
    try:
        return Kind(str(value))
    except ValueError:
        return Kind.FAILED


def capability(value: Fail | Kind | str) -> bool:
    """是不是能力类失败（换工具解决不了）：替换任务闸与提示词的「停下」分支都问它，不各写一份集合。"""
    k = value.kind if isinstance(value, Fail) else _kind(value)
    return k in CAPABILITY


# ---------- 人话（唯一一套）----------
def waiting(fail: Fail) -> str:
    """用户这一侧要动的那一下（没有要动的返回空串）：设置路径只在这里出现，别再往各工具里抄。"""
    subj = fail.subject or fail.tool
    if fail.user_action == OPEN_MODULE:
        return f"你先去 设置 › 关于 › 开发者选项 里把「{subj}」打开"
    if fail.user_action == CONNECT:
        return f"你先去设置里连一下「{subj}」"
    return ""


def guidance(fail: Fail) -> str:
    """这次失败该怎么对用户说（一句人话，模型照这个说，别自己解释原因）。
    只有 not_configured（代码真查过配置）允许说「去设置里连一下」；module_hidden / audience_denied 一律不往配置上引。"""
    k, subj, tool = fail.kind, fail.subject or fail.tool, fail.tool or fail.subject
    if k is Kind.OK:
        return ""
    if k is Kind.MODULE_OFF:
        return f"「{subj}」这个功能现在是关着的。要用的话得你先到 设置 › 关于 › 开发者选项 把它打开；这一件我先做到这里，不拿别的办法替你凑。"
    if k is Kind.MODULE_HIDDEN:
        return f"「{subj}」这个能力这版还没开放，你在设置里也打不开。这件事今天做不了；不用你去补什么，我也不换别的做法顶替它。"
    if k is Kind.TOOL_OFF:
        return f"「{subj}」这个工具被单独关着（设置里的工具开关）。要用得先打开它；这一件我先停在这里。"
    if k is Kind.AUDIENCE_DENIED:
        return f"这类会话里用不了「{tool}」（现在是 {subj or '当前会话'}）。这一件我换不了手，也不会拿别的做法顶替。"
    if k is Kind.UNKNOWN_TOOL:
        return f"我调的工具名对不上（{tool}），这次没有执行。换个名字、或先加载那一组再调一次就行。"
    if k is Kind.NOT_CONFIGURED:
        return f"「{subj}」还没连上。要用的话你先去设置里连一下「{subj}」，连好了告诉我，我接着做。"
    if k is Kind.UNAVAILABLE:
        return f"「{tool}」这次没调通。过一会儿可以再试一次；还不行的话我照实说卡在哪，不猜原因。"
    if k is Kind.DENIED:
        return f"这一步没有执行（{fail.detail or '被拦下了'}）。要不要换个做法，得你说了算。"
    return "这一步没做成。可以再试一次；还不行我照实说卡在哪，不猜原因。"


def options(fail: Fail) -> list[dict]:
    """替换任务闸的两条备选（代码硬拦时给模型和用户看的）：只有「等你处理」和「先不做」两条，
    不列「我换个工具做」——那正是要被拦下的动作。"""
    first = waiting(fail) or "你先看看这件事还要不要做"
    return [{"id": "wait_user", "label": f"{first}，之后再让我做", "needs": fail.user_action},
            {"id": "drop", "label": "这件事先不做（我不拿别的做法顶替它）", "needs": NONE}]


# ---------- 归一化 ----------
# 旧形状（tools / modules / guard 里 27 种 status 字面量的常见几种）→ Kind。
# 只在结构明说时认；散文里的「功能已关闭 / 未知工具」只按名字认，绝不从措辞猜 hidden 还是 off、更不会猜出 not_configured。
_STATUS = {
    "module_off": Kind.MODULE_OFF, "module_hidden": Kind.MODULE_HIDDEN, "tool_off": Kind.TOOL_OFF,
    "audience_denied": Kind.AUDIENCE_DENIED, "unknown_tool": Kind.UNKNOWN_TOOL, "ok": Kind.OK,
    "not_configured": Kind.NOT_CONFIGURED, "disconnected": Kind.NOT_CONFIGURED, "reauth_required": Kind.NOT_CONFIGURED,
    "missing_config": Kind.NOT_CONFIGURED,
    "unavailable": Kind.UNAVAILABLE, "unreachable": Kind.UNAVAILABLE, "unconfirmed": Kind.UNAVAILABLE,
    "timeout": Kind.UNAVAILABLE, "offline": Kind.UNAVAILABLE, "rejected": Kind.UNAVAILABLE,
    "failed": Kind.FAILED, "error": Kind.FAILED, "not_found": Kind.FAILED, "conflict": Kind.FAILED,
    "invalid": Kind.FAILED, "recurring": Kind.FAILED,
    "denied": Kind.DENIED, "approval_denied": Kind.DENIED, "not_run": Kind.DENIED, "permission_denied": Kind.DENIED,
}
_UNKNOWN_PREFIX = "未知工具 "


def normalize(tool_name: str, raw: Any, *, status: str = "") -> Fail:
    """任意工具结果 → Fail（纯函数、幂等、不抛异常）：已经带 fail 的照抄，带 kind/status 的按表对，只剩一句 error 的算 failed。
    status 是调用点判的成败（"ok" / "error" / "denied"）：它比措辞可信，只在结果本身看不出结论时用来收口，不改已经写明的原因。"""
    if isinstance(raw, Fail):
        return raw
    if not isinstance(raw, dict):
        if status == "ok" or raw is None and not status:
            return make(Kind.OK, tool=tool_name)
        return make(Kind.FAILED, tool=tool_name, detail="工具没有交回结构化结果")
    f = raw.get("fail")
    if isinstance(f, dict) and f.get("kind"):
        return make(f["kind"], tool=str(f.get("tool") or tool_name), subject=str(f.get("subject") or ""),
                    module=str(f.get("module") or ""), detail=str(f.get("detail") or raw.get("error") or ""),
                    user_action=f.get("user_action"), retryable=f.get("retryable"))
    for key in ("kind", "status"):
        if str(raw.get(key) or "") in _STATUS:
            k = _STATUS[str(raw[key])]
            if k is Kind.OK and status in ("error", "denied"):
                k = Kind.DENIED if status == "denied" else Kind.FAILED
            return make(k, tool=tool_name, detail=_detail(raw), subject=str(raw.get("subject") or ""),
                        retryable=False if k is not Kind.FAILED and k is not Kind.UNAVAILABLE else None)
    if raw.get("not_run") and not _detail(raw):  # 拦下没执行（替换任务闸、各种前置闸）：不是失败，是没做
        return make(Kind.DENIED, tool=tool_name, detail="代码拦下没有执行")
    detail = _detail(raw)
    if raw.get("error") or set(raw) == {"error"} or raw.get("ok") is False or raw.get("business_status") in ("failed", "not_run"):
        if detail.startswith(_UNKNOWN_PREFIX):
            return make(Kind.UNKNOWN_TOOL, tool=tool_name, detail=detail)
        return make(Kind.DENIED if status == "denied" else Kind.FAILED, tool=tool_name, detail=detail)
    if status in ("error", "denied"):
        return make(Kind.DENIED if status == "denied" else Kind.FAILED, tool=tool_name, detail=detail or "这一步没有做成")
    return make(Kind.OK, tool=tool_name)


def _detail(raw: dict) -> str:
    for key in ("error", "message", "business_note", "detail"):
        v = raw.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def result(fail: Fail, *, hint: str = "", user_wording: str | None = None, **extra: Any) -> dict:
    """失败结果的规范形状：error 一句事实 + fail 结构 + user_wording（guidance 的唯一出口）+ 可选 hint（给模型的说明）。
    extra 原样并进去（各工具自己的键不变），error 已经给过的以调用点为准。"""
    out: dict[str, Any] = dict(extra)
    if fail.ok:
        return out
    out.setdefault("error", fail.detail or "没有做成")
    out["fail"] = fail.as_dict()
    out["user_wording"] = guidance(fail) if user_wording is None else user_wording
    if hint:
        out.setdefault("hint", hint)
    return out


_VAR = re.compile(r"\{\{(\w+)\}\}")


def render_hint(text: str, **kw: Any) -> str:
    """把 blocks/*.md 分段里的 {{变量}} 填掉（和 prompts.fill 同一套记号）：只依赖标准库，所以这里自带一份，
    免得模块层为了填一个模块名去 import 提示词加载器。"""
    return _VAR.sub(lambda m: str(kw.get(m.group(1), "")), str(text or "")).strip()


def attach(raw: Any, fail: Fail) -> Any:
    """把失败结构挂到已有结果上（不改原有键，只加 fail / user_wording）：成功的结果原样退回，字段集合不膨胀。"""
    if fail.ok or not isinstance(raw, dict):
        return raw
    out = dict(raw)
    out["fail"] = fail.as_dict()
    out.setdefault("user_wording", guidance(fail))
    out.setdefault("error", fail.detail or "没有做成")
    return out
