# 回复发出前的事实核对（kind = chat.vet；UNIFY-SPEC §1、§3，审计 rules-chat 第 5、6 行）。
#
# 以前：用正则在模型的回复里找「发你了 / 做好了 / 已发送 / 没成功 / 再跑一遍」之类的句子，和本轮工具记录对账，对不上就整句删掉、改库、补一步；
#       流式时还要扣住命中的句子。教程里的「文件都在下面」、条件句「没成功的话可以重试」都会被误删误判。
# 现在：代码只做确定的那半——把「这一轮实际调过哪些工具、成功还是失败、挂了哪些卡、有没有结果未知的设备命令、本机改动后看没看过界面」
#       整理成一张结构化事实表（build_facts / render）；「回复里的说法和事实表对不对」交给模型自己核对（check，一次轻量调用，
#       输出 JSON {consistent, issues, reply}），不一致时用它给出的修正全文替换回复。代码不在模型输出里找词、不删句、不扣流式输出。
#
#   build_facts(calls, presentations, ...) -> dict   事实表（纯函数，确定性）
#   render(facts, lang) -> str                       事实表的文字形式，给核对模型看
#   needed(facts, ...) -> bool                       这一轮值不值得核对（只看事实表，不看回复文字）
#   check(app, sid, ctx, reply, facts, user_text)    调一次模型，返回 Verdict；问不到（出错 / 超时 / 答非所问）= 不改，回复照常发出
#   keep_tokens(original, fixed) -> str              [[widget:…]] 协议记号：修正后的回复里不能丢（协议解析，不是理解）
#
# 模型参数（role / 温度 / 输出长度 / 超时 / 输出格式 / 不重试）在 llm_kinds 的 chat.vet 登记里（kind_call.chat 取）；这里 DEFAULTS 只剩开关和形状上限。
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from . import honest
from ..model import kind_call, llm_json
from ..store import ledger
from .. import prompts
from ..base import locale as i18n
from ..base.toolresult import UNKNOWN
from ..model.llm_kinds import kind_cfg
from ..chat.presentations import TOKEN

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.vet")

KIND = "chat.vet"

# 本任务自己的开关和几个形状上限（模型参数不在这里，见上）。
DEFAULTS: dict[str, Any] = {
    "enabled": True,          # false = 不核对（回复照常发）
    "when": "acted",          # acted：这一轮动过手 / 挂过卡 / 有结果未知命令 / 替后台报结果 / 主动消息才核对；always：每个有正文的回合都核对
    # 事实表 / 输入的形状上限（防止撑爆这一次轻量调用）
    "max_listed_calls": 24,
    "result_chars": 160,
    "error_chars": 120,
    "target_chars": 160,      # 事实表里每次调用「对哪个文件 / 跑了哪条命令」的摘录长度
    "reply_chars": 6000,
    "user_chars": 400,
    "read_chars": 800,        # 事实表里「最近一次读到的原文」的摘录长度
    "handed_chars": 1600,     # 事实表里「后台交回的结果文本」的摘录长度（这一轮就是替后台任务交结果，原文是它的全部材料）
    "max_background": 6,      # 事实表里列出的后台手机任务条数
    "max_structured": 8,      # 每次调用最多保留多少份原始结构化回执（完整 JSON 对象）
    "structured_chars": 12000,  # 原始结构化回执送核对模型的总字数上限；截断时明确标出，不拿摘要冒充回执
}


def cfg(app: "App | None" = None) -> dict[str, Any]:
    """开关和形状上限（只有 DEFAULTS）；模型参数走 kind_cfg(app, KIND)。"""
    return DEFAULTS


# ---------------------------------------------------------------------------------------------- 事实表（确定性）


def _args(c: dict) -> dict:
    a = c.get("args")
    return a if isinstance(a, dict) else {}


def _body(c: dict) -> Any:
    try:
        return json.loads(re.sub(r"<<<[^>\n]*>>>|^来源：.*$", "", c.get("content") or "", flags=re.M).strip())
    except ValueError:
        return None


def _json_number(value: Any) -> int | None:
    """回执里的计数：只收整数（含整数值的浮点 / 纯数字字符串），布尔不算数字。"""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        s = value.strip()
        if s.isdigit():
            return int(s)
    return None


def _json_values(text: str) -> list[Any]:
    """从 stdout/output 一类的字符串里解出完整 JSON 对象（不截断、不从半截摘要猜）。"""
    t = str(text or "").strip()
    if not t:
        return []
    try:
        return [json.loads(t)]
    except ValueError:
        pass
    out: list[Any] = []
    decoder = json.JSONDecoder()
    i = 0
    while True:
        j = t.find("{", i)
        if j < 0:
            break
        try:
            value, end = decoder.raw_decode(t, j)
        except ValueError:
            i = j + 1
            continue
        out.append(value)
        i = end
    return out


_COUNT_KEYS = frozenset(("passed", "failed", "total", "complete", "checks"))
_RESULT_KEYS = _COUNT_KEYS | {"outcome", "status", "ok", "error", "receipt", "effect", "exit_code", "not_run"}
_OK_CHECK = frozenset(("ok", "pass", "passed", "succeed", "succeeded", "success", "done", "complete", "completed"))
_BAD_CHECK = frozenset(("fail", "failed", "error", "blocked", "partial", "missing", "not_implemented", "notimplemented"))


def _is_structured_result(obj: Any) -> bool:
    return isinstance(obj, dict) and bool(obj) and bool(_RESULT_KEYS.intersection(obj))


def _progress_of(obj: Any) -> dict[str, Any] | None:
    """一份结构化回执 → 完成状态/计数。只认回执字段本身，不从自然语言猜。"""
    if not isinstance(obj, dict):
        return None
    passed = _json_number(obj.get("passed"))
    failed = _json_number(obj.get("failed"))
    total = _json_number(obj.get("total"))
    complete: bool | None = None
    if isinstance(obj.get("complete"), bool):
        complete = obj["complete"]
    elif isinstance(obj.get("complete"), str) and obj["complete"].strip().lower() in ("true", "false"):
        complete = obj["complete"].strip().lower() == "true"
    checks = obj.get("checks")
    if isinstance(checks, list) and checks:
        statuses = [str(x.get("status") or "").strip().lower() for x in checks if isinstance(x, dict)]
        ok_n = sum(1 for s in statuses if s in _OK_CHECK)
        bad_n = sum(1 for s in statuses if s in _BAD_CHECK)
        if total is None:
            total = len(checks)
        if passed is None:
            passed = ok_n
        if failed is None:
            failed = bad_n
    if passed is None and failed is not None and total is not None:
        passed = max(0, total - failed)
    if failed is None and passed is not None and total is not None:
        failed = max(0, total - passed)
    if total is None and passed is not None and failed is not None:
        total = passed + failed
    if complete is None and passed is not None and total is not None:
        complete = passed >= total and (failed or 0) == 0
    if passed is None and failed is None and total is None and complete is None:
        return None
    out: dict[str, Any] = {}
    checks_info = []
    if isinstance(checks, list) and checks:
        for ch in checks:
            if isinstance(ch, dict):
                checks_info.append({"id": str(ch.get("id") or ""), "status": str(ch.get("status") or "").strip().lower(),
                                    "detail": str(ch.get("detail") or "")})
    if passed is not None:
        out["passed"] = passed
    if failed is not None:
        out["failed"] = failed
    if total is not None:
        out["total"] = total
    if complete is not None:
        out["complete"] = complete
    if checks_info:
        out["checks"] = checks_info
    return out or None


def _structured_results(body: Any, conf: dict[str, Any]) -> tuple[list[dict], list[dict], bool]:
    """原始工具回执里的完整结构化结果 + 完成状态/计数（不受 result_chars 摘要截断影响）。"""
    found: list[dict] = []
    seen: list[str] = []

    def add(obj: Any) -> None:
        if not _is_structured_result(obj):
            return
        key = json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)
        if key not in seen:
            seen.append(key)
            found.append(obj)

    def walk(value: Any, depth: int = 0, nested: bool = False) -> None:
        if depth > 6:
            return
        if isinstance(value, dict):
            if _COUNT_KEYS.intersection(value):
                add(value)
            elif nested and _RESULT_KEYS.intersection(value) and len(value) <= 200:
                add(value)
            for k in ("stdout", "stderr", "output", "text", "content", "result", "data", "body", "receipt"):
                if k in value:
                    walk(value[k], depth + 1, True)
        elif isinstance(value, str):
            for item in _json_values(value):
                if isinstance(item, dict):
                    walk(item, depth + 1, True)
                elif isinstance(item, list):
                    for sub in item[:100]:
                        if isinstance(sub, dict):
                            walk(sub, depth + 1, True)
        elif isinstance(value, list) and nested:
            for item in value[:100]:
                walk(item, depth + 1, True)

    walk(body)
    progress: list[dict] = []
    for obj in found:
        p = _progress_of(obj)
        if p and p not in progress:
            progress.append(p)
    max_objs = max(1, int(conf.get("max_structured", DEFAULTS["max_structured"])))
    cap = max(1, int(conf.get("structured_chars", DEFAULTS["structured_chars"])))
    kept: list[dict] = []
    used = 0
    truncated = len(found) > max_objs
    for obj in found[:max_objs]:
        size = len(json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str))
        if kept and used + size > cap:
            truncated = True
            break
        if size > cap:
            truncated = True
            continue
        kept.append(obj)
        used += size
    return kept, progress, truncated


# 业务层六态 → 事实表的状态词（事实表多两态：partial「跑完了但不是成功」、running「交了后台 / 等用户」）
_BUSINESS = {"succeeded": "ok", "failed": "failed", UNKNOWN: "unknown", "partial": "partial", "in_progress": "running", "not_run": "not_run"}


def call_status(c: dict) -> tuple[str, str]:
    """一次工具调用 → (ok | failed | unknown | partial | running | not_run, 为什么)。先读信封里的 business_status（base/toolresult 判的那一份）：
    退出码 0 但正文写着报错的、设备只回「做完了」没有凭据的，都进不了 ok。没有信封的老结果退回原来的判法：
    outcome=unknown（命令已发到设备、结果没回来）/ 结果里 not_run（代码拦下没执行）/ status 非 ok 或结果里 error、ok:false。"""
    d = _body(c)
    if c.get("outcome") == "unknown" or (isinstance(d, dict) and d.get("outcome") == "unknown"):
        return "unknown", ""
    if isinstance(d, dict):
        status = _BUSINESS.get(str(d.get("business_status") or ""))
        if status:
            if status == "ok":
                return "ok", ""
            why = str(d.get("business_note") or d.get("error") or "").strip() or honest.call_failed({**c, "status": "error"})
            return status, why
        if d.get("not_run"):
            return "not_run", honest.call_failed({**c, "status": "error"})
    why = honest.call_failed(c)
    return ("failed", why) if why else ("ok", "")


def _target(c: dict, n: int) -> str:
    """这次调用做的是什么事：命令行、文件路径、或手机任务的 goal（结构化参数），核对模型靠它认出「文件工具失败后改用终端写成了」
    「在手机上查的是哪件事」。phone.use 的目标叫 goal 不叫 command：不收它，手机上做的事在事实表里连查什么都不知道。"""
    a = _args(c)
    t = a.get("command") or a.get("cmd") or a.get("path") or a.get("url") or a.get("goal") or ""
    t = re.sub(r"\s+", " ", str(t)).strip()
    return t[:n] + ("…" if len(t) > n else "")


def _business(c: dict) -> str:
    """信封里的业务层状态（base/toolresult 的六态）；老结果没有信封 = 空串（事实表退回看 status）。"""
    d = _body(c)
    return str(d.get("business_status") or "") if isinstance(d, dict) else ""


def _facts_of(c: dict) -> dict:
    """信封里「有后果的事实」与凭据：effect（做过没有 / 第几步 / 停在哪里 / 改了哪些文件）、receipt（订单状态、金额、证据文件）、
    retryable（重发会不会把同一件事做两遍）。没有信封的老结果一律空着，事实表照旧。"""
    body = _body(c)
    d = body if isinstance(body, dict) else {}
    eff = d.get("effect") if isinstance(d.get("effect"), dict) else {}
    return {"effect": {k: v for k, v in eff.items() if v not in (None, "", 0, [], {}, False)},
            "receipt": d.get("receipt") if isinstance(d.get("receipt"), dict) else None,
            "retryable": d.get("retryable") if "retryable" in d else None}


def _receipt_line(rc: dict, t: dict) -> str:
    """凭据 → 一行：订单状态、金额、id、证据文件（核对模型靠它说「已付款 ¥19.9（凭据 …）」）。"""
    head = "、".join(str(x) for x in (rc.get("kind"), rc.get("status"), rc.get("amount")) if x not in (None, "", [])) or str(rc.get("kind") or "")
    if rc.get("id"):
        head += f" {rc['id']}"
    if rc.get("text"):
        head += f"：{rc['text']}"
    if rc.get("evidence"):
        head += t["evidence"].format(p=rc["evidence"])
    return head or t["receipt_any"]


def _extra(c: dict, t: dict) -> list[str]:
    """一条调用在状态词之外还要说的事：业务层的说明、做到第几步 / 停在哪、凭据、不要重发、没拿到结果就不许说成做到了。"""
    out: list[str] = []
    if c.get("note"):
        out.append(c["note"])
    eff = c.get("effect") or {}
    if eff.get("steps"):
        out.append(t["steps"].format(n=eff["steps"]))
    if eff.get("landed_on"):
        out.append(t["landed"].format(on=eff["landed_on"]))
    if eff.get("acted"):
        out.append(t["acted"].format(x="、".join(str(x) for x in eff["acted"][:6])))
    if eff.get("changed"):
        out.append(t["changed"].format(x="、".join(str(x) for x in eff["changed"][:6])))
    if eff.get("handoff"):
        out.append(t["handoff"])
    if c.get("receipt"):
        out.append(f"{t['receipt']}：{_receipt_line(c['receipt'], t)}")
    if c.get("retryable") is False:
        out.append(t["noretry"])
    if c.get("status") in ("unknown", "partial"):
        out.append(t["notdone"])
    return out


def _excerpt_info(c: dict, n: int) -> tuple[str, bool]:
    d = _body(c)
    text = str(d["output"]) if isinstance(d, dict) and c.get("name") == "exec.run" and isinstance(d.get("output"), str) else honest.content_text(c)
    body = re.sub(r"\s+", " ", text).strip()
    return body[:n] + ("…" if len(body) > n else ""), len(body) > n


def cards(presentations: list[dict]) -> list[dict]:
    """本轮挂上的卡：[{kind, format, name}]。文件卡的 format 是扩展名（网页版记 html）；简报卡记 letter；图片卡每张一条。浏览器任务卡不算交付了文件。"""
    out: list[dict] = []
    for p in presentations or []:
        d = p.get("data") or {}
        kind = str(p.get("kind") or "")
        if kind == "file":
            ext = Path(str(d.get("path") or d.get("name") or "")).suffix.lower().lstrip(".")
            out.append({"kind": "file", "format": "html" if d.get("kind") == "web_static" else ext or str(d.get("kind") or "file"),
                        "name": str(d.get("name") or d.get("title") or Path(str(d.get("path") or "")).name or "")})
        elif kind == "letter":
            out.append({"kind": "letter", "format": "letter", "name": str(d.get("title") or "")})
        elif kind == "image":
            out += [{"kind": "image", "format": "image", "name": str(d.get("title") or "")} for _ in range(max(1, len(d.get("images") or [])))]
        elif kind == "browser_task":
            out.append({"kind": "browser_task", "format": "", "name": str(d.get("title") or "")})
        elif kind:
            out.append({"kind": kind, "format": "", "name": str(d.get("title") or d.get("name") or "")})
    return out


def last_read(calls: list[dict], n: int) -> str:
    """最近一次实际读到 / 跑出来的原文（file.read / exec.run / exec.log / device.invoke / pam.read / pam.exec 的结果，取最近一次成功的），截 n 个字；
    没有这类调用返回空串。记忆、聊天记录这类回想出来的旧内容不在 OUTPUT_TOOLS 里，不算。"""
    latest = ""
    for c in calls or []:
        if c.get("status") != "ok" or c.get("name") not in honest.OUTPUT_TOOLS:
            continue
        d = _body(c)
        r = d.get("business_status") if isinstance(d, dict) else None
        if r and r != "succeeded":
            continue  # 没拿到成功的结果：正文不是「读到的原文」（退出码 0 但正文写着报错的在这儿被挡住）
        if isinstance(d, dict):
            rc = d.get("receipt") if isinstance(d.get("receipt"), dict) else {}
            latest = str(d.get("content") if d.get("content") is not None else d.get("stdout") if d.get("stdout") is not None
                         else d.get("text") or rc.get("text") or "")
        else:
            latest = honest.content_text(c)
    latest = latest.strip()
    return latest[:n] + ("…" if len(latest) > n else "")


def build_facts(calls: list[dict], presentations: list[dict], *, acting: Callable[[str], bool], unknown: list[dict] | None = None,
                local: tuple[bool, bool] = (False, False), cant_look: bool = False, origin: str = "", hidden_input: bool = False,
                phone_usable: bool = False, conf: dict[str, Any] | None = None, background: list[dict] | None = None,
                handed_back: str = "") -> dict[str, Any]:
    """这一轮的事实表。calls 是 agent 的 state["tool_calls"]（{name, args, status, content, outcome?, _device?}），
    presentations 是 state["presentations"]，acting(name) 判断是不是有后果的工具（工具自己声明的只读 / 无后果以外的，honest.acting），
    unknown 是 outcome.pending(ctx)，local 是 agent.guards.local_work(state)（在 Mac 上动过手, 最后一次改动之后看过界面）。
    只列有后果的调用（只读调用只记个数），最多 max_listed_calls 条。
    background 是这个对话已派出、还在跑 / 刚收尾的后台手机任务（phone_use.session_facts：{goal, state, step, last, outcome, message}），
    handed_back 是这一轮替后台任务交回的结果文本（agent 记在 ctx.turn["handed_back"]）：它们是这一轮之外发生、但「已经做了 / 正在做 / 读到了」的真事，
    和本轮工具调用同样算事实——事实表只认本轮工具调用和卡，会把「正在付 / 已提交 / 手机上读到了」改成没记录（11-20 携程付款 8 次）。"""
    conf = conf or DEFAULTS
    acts, reads = [], 0
    for c in calls or []:
        name = str(c.get("name") or "")
        if not acting(name):
            reads += 1
            continue
        status, why = call_status(c)
        a = _args(c)
        n = int(conf["error_chars"])
        body = _body(c)
        structured, progress, structured_truncated = _structured_results(body, conf)
        excerpt, excerpt_truncated = _excerpt_info(c, int(conf["result_chars"]))
        acts.append({"name": name, "action": str(a.get("action") or a.get("op") or ""), "target": _target(c, int(conf["target_chars"])), "device": str(c.get("_device") or a.get("device_id") or a.get("node_id") or ""),
                     "status": status, "error": why[:n] if why and status in ("failed", "not_run") else "",
                     "result": excerpt if status == "ok" else "", "result_truncated": bool(excerpt_truncated and status == "ok"),
                     "business": _business(c), "note": why[:n] if why and status not in ("failed", "not_run") else "",
                     "payload": body if isinstance(body, (dict, list)) else None,
                     "structured": structured, "progress": progress, "structured_truncated": bool(structured_truncated),
                     **_facts_of(c)})
    cap = int(conf["max_listed_calls"])
    listed = acts[:cap]
    receipts = [{"call": i, "name": a["name"], "target": a.get("target") or "", **p}
                for i, a in enumerate(listed, 1) for p in a.get("progress") or []]
    structured_truncated = len(acts) > cap or any(a.get("structured_truncated") for a in listed)
    excerpt_truncated = any(a.get("result_truncated") for a in listed)
    return {
        "calls": listed, "calls_omitted": max(0, len(acts) - cap), "read_only_calls": reads,
        "receipts": receipts, "structured_truncated": bool(structured_truncated),
        "excerpt_truncated": bool(excerpt_truncated),
        "evidence_truncated": bool(structured_truncated or excerpt_truncated),
        "cards": cards(presentations),
        "unknown": [{"name": str(u.get("name") or ""), "device": str(u.get("device") or "")} for u in unknown or []],
        "local": {"worked": bool(local[0]), "verified_after_change": bool(local[1]), "cant_look": bool(cant_look)} if local[0] else None,
        "origin": origin or "", "hidden_input": bool(hidden_input),
        "phone_usable": bool(phone_usable), "last_read": last_read(calls, int(conf["read_chars"])),
        "background": [dict(b) for b in (background or [])[: int(conf["max_background"])]],
        "handed_back": _clip(handed_back, int(conf["handed_chars"])),
    }


def _clip(text: str, n: int) -> str:
    text = (text or "").strip()
    return text[:n] + ("…" if len(text) > n else "")


# 常驻事实：和「这一轮做了什么」无关，只要状态在就进事实表（手机此刻在线、这一轮读到过原文、后台有手机任务在跑 / 刚收尾）；只有回复谈到它们时才有东西可核。
STANDING = ("phone_usable", "last_read", "background")


def standing(facts: dict[str, Any]) -> list[str]:
    """事实表里有哪几项常驻事实。"""
    return [k for k in STANDING if facts.get(k)]


def material(facts: dict[str, Any]) -> bool:
    """这一轮做过会被回复说错的事：动过手（成不成都算）、挂过卡、有结果未知的命令、本机动过手、替后台报结果（hidden_input）、主动消息（proactive）。"""
    return bool(facts["calls"] or facts["calls_omitted"] or facts["cards"] or facts["unknown"] or facts["local"] or facts["hidden_input"] or facts["origin"] == "proactive")


def persist_gap(*, spawned: list[str] | None = None, handed_back: list[str] | None = None, landed: list[str] | None = None) -> bool:
    """回合自检（CORE-SUBAGENT-LAND）：这一轮派过子 agent、或替它交回了结果，这些子 agent 名下却一份文件都没落 → True。

    命中时 agent._finish_reply 补一步（隐藏指令 persist_deliverable）逼它把结果写成文件，最多补一次（ctx.turn["persist_retry"]），
    不和现有 when="acted" 的事实核对混在一起：那是「说的和做的对不对」，这是「做出来的东西在不在工作区」。
    spawned / handed_back 是子 agent id（代码记的，不解析回复）；landed 是其中已有落盘文件的 id（subagents.missing_landing 的反面）。
    """
    ids = {str(x) for x in [*(spawned or []), *(handed_back or [])] if str(x or "").strip()}
    return bool(ids - {str(x) for x in (landed or [])})


def plan(facts: dict[str, Any], *, when: str = "acted") -> str:
    """这一轮怎么核对，只看事实表：full = 直接做完整核对；scope = 只有常驻事实，先用一次轻调用问回复谈没谈到它们（谈到了才做完整核对）；skip = 没有东西可核。
    手机在线这类常驻事实几乎每轮都在，不能让它们每轮触发一次带整张事实表的完整核对。"""
    if when == "always" or material(facts):
        return "full"
    return "scope" if standing(facts) else "skip"


def needed(facts: dict[str, Any], *, when: str = "acted") -> bool:
    """这一轮有没有任何可能要核对的东西（plan 不是 skip）。纯聊天回合没有东西可核；when=always 时一律核对。"""
    return plan(facts, when=when) != "skip"


def only(facts: dict[str, Any], keys: list[str]) -> dict[str, Any]:
    """只留下被点到的常驻事实（没点到的清空：事实表里不出现，核对模型不会拿它们挑刺）。"""
    out = dict(facts)
    for k in STANDING:
        if k not in keys:
            out[k] = type(facts.get(k) or False)()
    return out


_L = {
    "zh": {"calls": "本轮有后果的工具调用（代码记录，按先后顺序）", "none": "（一次都没有）", "reads": "另有只读调用 {n} 次（查看、搜索、读取，不改任何东西）", "more": "……另有 {n} 条未列出",
           "cards": "本轮挂给用户的卡（只有这些算「已经交给他」）", "nocards": "（一张都没有）", "unknown": "结果未知的设备命令（命令已发到设备，结果没回来，设备上可能已经做完）",
           "local": "本机（用户的 Mac）", "worked": "这一轮在他的 Mac 上动过手", "verified": "最后一次改动之后读屏 / 截图核实过", "unverified": "最后一次改动之后【没有】读屏 / 截图核实过",
           "cantlook": "读屏、截图权限没开，看不了界面", "origin": "回合来源", "hidden": "这一轮不是他开口的，是在替后台任务交回结果",
           "phone": "手机此刻在线、可以用，这一轮没有去手机上操作过", "lastread": "最近一次实际读到 / 跑出来的原文",
           "bg": "后台手机任务（这个对话已派出的，代码从任务登记读出；「正在做 / 已提交」以这里为准，不要求本轮有工具调用）", "bgstate": "状态", "bgstep": "第 {n} 步", "bglast": "手机上最近一步", "bgend": "结果",
           "handed": "后台交回的结果文本（这一轮就是替它向用户交结果，这段原文里写到的内容算已经读到 / 做过）",
           "ok": "成功", "failed": "失败", "unknown_s": "结果未知", "not_run": "没有执行（被代码拦下）", "dev": "设备 {d}",
           "partial": "只做了一部分 / 跑完了但不是成功", "running": "进行中（还没结果）",
           "progress": "结构化完成状态（权威，来自原始工具回执）", "structured": "原始结构化回执（完整字段）",
           "clip": "结果摘要已截断，只用于定位；未显示的字段不能据此补出，完成状态和计数以上面的结构化回执为准",
           "steps": "手机上已经做到第 {n} 步", "landed": "停在「{on}」", "acted": "做过的动作：{x}", "changed": "改到的文件：{x}",
           "handoff": "交给了后台 / 另一个执行者，这一轮不等结果", "receipt": "业务凭据", "receipt_any": "有凭据", "evidence": "（凭据 {p}）",
           "noretry": "不要重发（重发会把同一件事做两遍）", "notdone": "这一步没有拿到成功的结果，回复里不能说成已经做到了"},
    "en": {"calls": "Consequential tool calls this turn (recorded by code, in order)", "none": "(none)", "reads": "Plus {n} read-only calls (looking, searching, reading; nothing changed)", "more": "... {n} more not listed",
           "cards": "Cards attached for the user this turn (only these count as \"handed over\")", "nocards": "(none)", "unknown": "Device commands with unknown outcome (sent to the device, no result came back; it may have finished)",
           "local": "Local machine (the user's Mac)", "worked": "worked on his Mac this turn", "verified": "looked at the screen / took a screenshot after the last change", "unverified": "has NOT looked at the screen / taken a screenshot since the last change",
           "cantlook": "screen-reading and screenshot permissions are off, cannot look", "origin": "turn origin", "hidden": "not initiated by him; reporting results handed back by background work",
           "phone": "his phone is online and usable right now; nothing was done on it this turn", "lastread": "the latest text actually read / produced",
           "bg": "Background phone tasks (dispatched from this conversation, read from the task registry by code; \"in progress / submitted\" is judged by this, no tool call needed this turn)", "bgstate": "state", "bgstep": "step {n}", "bglast": "latest step on the phone", "bgend": "result",
           "handed": "Result text handed back by background work (this turn is reporting it; what it states counts as read / done)",
           "ok": "succeeded", "failed": "failed", "unknown_s": "outcome unknown", "not_run": "not executed (blocked by code)", "dev": "device {d}",
           "partial": "partly done / finished but not a success", "running": "in progress (no result yet)",
           "progress": "Structured completion (authoritative, from the raw tool receipt)", "structured": "Raw structured receipt (complete fields)",
           "clip": "Result excerpt was clipped; it is only a locator. Do not infer missing fields from it; completion and counts come from the structured receipt above",
           "steps": "got to step {n} on the phone", "landed": "stopped on \"{on}\"", "acted": "actions taken: {x}", "changed": "files changed: {x}",
           "handoff": "handed to background work / another executor; this turn does not wait for it", "receipt": "business receipt",
           "receipt_any": "receipt present", "evidence": " (evidence {p})",
           "noretry": "do not resend (sending it twice would do the same thing twice)", "notdone": "no successful result here; the reply must not claim it was done"},
}


def render(facts: dict[str, Any], lang: str = "zh") -> str:
    """事实表 → 给核对模型看的文字。"""
    t = _L.get(lang if lang in _L else "zh")
    st = {"ok": t["ok"], "failed": t["failed"], "unknown": t["unknown_s"], "not_run": t["not_run"], "partial": t["partial"], "running": t["running"]}
    lines = [f"{t['calls']}："]
    for i, c in enumerate(facts["calls"], 1):
        head = f"{i}. {c['name']}" + (f" {c['action']}" if c["action"] else "") + (f" `{c['target']}`" if c.get("target") else "") + (f"（{t['dev'].format(d=c['device'])}）" if c["device"] else "")
        tail = st[c["status"]] + (f"：{c['error']}" if c["error"] else "") + (f"；结果摘要：{c['result']}" if c["result"] else "")
        extra = _extra(c, t)
        lines.append(f"{head} —— {tail}" + (f"；{'；'.join(extra)}" if extra else ""))
        for p in c.get("progress") or []:
            bits = []
            if "complete" in p:
                bits.append("complete=" + ("true" if p["complete"] else "false"))
            if "passed" in p:
                bits.append(f"passed={p['passed']}")
            if "failed" in p:
                bits.append(f"failed={p['failed']}")
            if "total" in p:
                bits.append(f"total={p['total']}")
            if bits:
                lines.append(f"   {t['progress']}：" + "，".join(bits))
        for obj in c.get("structured") or []:
            lines.append(f"   {t['structured']}：" + json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str))
        if c.get("structured_truncated"):
            lines.append(f"   {t['clip']}（structured_truncated）")
        elif c.get("result_truncated"):
            lines.append(f"   {t['clip']}")
    if not facts["calls"]:
        lines.append(t["none"])
    if facts["calls_omitted"]:
        lines.append(t["more"].format(n=facts["calls_omitted"]))
    if facts["read_only_calls"]:
        lines.append(t["reads"].format(n=facts["read_only_calls"]))
    lines.append(f"{t['cards']}：" + ("；".join(f"{c['kind']}" + (f"（{c['format']}）" if c["format"] else "") + (f"「{c['name']}」" if c["name"] else "") for c in facts["cards"]) or t["nocards"]))
    if facts["unknown"]:
        lines.append(f"{t['unknown']}：" + "；".join(u["name"] + (f"（{t['dev'].format(d=u['device'])}）" if u["device"] else "") for u in facts["unknown"]))
    if facts["local"]:
        lo = facts["local"]
        lines.append(f"{t['local']}：{t['worked']}；{t['verified'] if lo['verified_after_change'] else t['unverified']}" + (f"；{t['cantlook']}" if lo["cant_look"] else ""))
    if facts["phone_usable"]:
        lines.append(f"{t['phone']}")
    if facts["last_read"]:
        lines.append(f"{t['lastread']}：\n{facts['last_read']}")
    if facts.get("background"):
        lines.append(f"{t['bg']}：")
        for i, b in enumerate(facts["background"], 1):
            row = [f"{t['bgstate']}：{b.get('state', '')}"] + ([t["bgstep"].format(n=b["step"])] if b.get("step") else []) \
                + ([f"{t['bglast']}：{b['last']}"] if b.get("last") else []) + ([f"{t['bgend']}：{b['message']}"] if b.get("message") else [])
            lines.append(f"{i}. {b.get('goal', '')} —— " + "；".join(row))
    if facts.get("handed_back"):
        lines.append(f"{t['handed']}：\n{facts['handed_back']}")
    if facts["hidden_input"]:
        lines.append(f"{t['origin']}：{t['hidden']}")
    elif facts["origin"] in ("proactive", "proactive_work"):
        lines.append(f"{t['origin']}：{facts['origin']}")
    return "\n".join(lines)


def keep_tokens(original: str, fixed: str) -> str:
    """协议记号 [[widget:…]]：卡已经绑在这条回复上了，修正后的全文里缺了的记号补回末尾（只认记号格式，不认文字）。"""
    missing = [m.group(0) for m in TOKEN.finditer(original or "") if m.group(0) not in (fixed or "")]
    return (fixed.rstrip() + "\n\n" + "\n".join(dict.fromkeys(missing))).strip() if missing else fixed


# ---------------------------------------------------------------------------------------------- 确定性保护（不靠模型自觉）


def _compact(text: str) -> str:
    """仅用于比较固定事实短语：小写并去掉空白 / 常见标点，不做自然语言理解。"""
    skip = set(" \t\r\n，。、；;：:！!？?（）()【】[]{}「」“”\"'…")
    return "".join(ch for ch in str(text or "").lower() if ch not in skip)


_ALL_PASS = (
    "检查项都通过", "检查都通过", "检查全部通过", "检查项全部通过", "全部检查通过",
    "全部通过", "全通过", "全过了", "全过", "均通过", "检查均通过",
    "所有检查通过", "所有检查项通过", "各项检查通过", "各项都通过", "全部正常", "一切正常",
    "全部成功", "都已完成", "全部完成", "全部收尾", "均已收尾", "都已收尾",
    "没有失败", "没有未完成", "没有没写完", "没有没做完", "没有问题",
    "all passed", "all pass", "all checks pass", "all checks passed", "all tests pass", "all tests passed",
    "everything passed", "everything passes", "all complete", "all completed", "fully complete", "fully completed",
    "nothing failed", "no failures", "no remaining", "no incomplete", "all done", "all finished",
    "everything done", "everything complete",
)
_ALL_PASS_COMPACT = tuple(_compact(x) for x in _ALL_PASS)


_R3_PASS_RATE = re.compile(r"(?:通过率|成功率|pass\s*rate|passing\s*rate)[^%\n]{0,12}?(\d+(?:\.\d+)?)\s*%")
_R3_FAIL_RATE = re.compile(r"(?:失败率|fail(?:ure)?\s*rate)[^%\n]{0,12}?(\d+(?:\.\d+)?)\s*%")
_R3_PASS_BEFORE = re.compile(r"(?<!\d)(\d+)\s*(?:项|个|条)?\s*(?:通过|passed\b|pass\b)")
_R3_PASS_AFTER = re.compile(r"(?:通过|passed\b|pass\b)\s*(?:了|的)?\s*(?:全部|所有|all\s+)?\s*(?:是|为|有|：|:|=)?\s*(\d+)\s*(?:项|个|条)?")
_R3_FAIL_BEFORE = re.compile(r"(?<!\d)(\d+)\s*(?:项|个|条)?\s*(?:失败|未通过|failed\b|failures?\b)")
_R3_FAIL_AFTER = re.compile(r"(?:失败|未通过|failed\b|failures?)\s*(?:数|数量|项数|项|检查)?\s*(?:是|为|有|：|:|=)?\s*(\d+)\s*(?:项|个|条)?")
_R3_TOTAL_MID = re.compile(r"(?<!\d)(\d+)\s*(?:项|个|条|项检查|检查)\s*(?:中|里|当中)")
_R3_TOTAL_WORD = re.compile(r"(?:总共|一共|共有|共|total(?:\s+of)?)\s*(?:是|为|有|：|:|=)?\s*(\d+)\s*(?:项|个|条|项检查|checks?|tests?)", re.I)
_R3_TOTAL_SUFFIX = re.compile(r"(?<!\d)(\d+)\s*(?:项|个|条)\s*(?:检查|测试|项目|验收|checks?|tests?)", re.I)
_R3_FULL_UNIVERSAL = re.compile(
    r"(?:所有|全部|全都|一切|各项|每[个项次条一]?)[^，,。；;！!\n]{0,14}(?:都|均|也|全|已)?[^，,。；;！!\n]{0,8}"
    r"(?:通过|完成|成功|收尾|搞定|正常|好了|passed|pass|complete|completed|finished|done|succeeded)"
    r"|全都[^，,。；;！!\n]{0,8}(?:通过|完成|成功|收尾|搞定|完成|了)"
    r"|(?:已经|已)(?:全部)?(?:完成|收尾|搞定|全部通过)"
    r"|(?:all|every|both)[^.!?\n]{0,20}(?:passed|pass|complete|completed|finished|succeeded)"
    r"|(?:fully|completely)\s+(?:complete|completed|done)"
    r"|(?:均已|都已|全都|全已|已经|已)(?:经)?(?:全部)?(?:通过|完成|成功|实现|补齐|收尾|搞定|过关|齐全)"
    r"|(?:都|均)[^，,。；;！!\n]{0,10}(?:补齐|完成|成功|实现|收尾|搞定|过关|齐全)"
    r"|(?:验收|检查|测试|任务)(?:全绿|全部通过|通过|完毕|完成|过关)"
    r"|(?:全部|全都|全)(?:通过|过|完成|成功|实现|写好|写完|弄好|做好|改好)"
    r"|(?:都|均)(?:写好了?|写完了?|弄好了?|做好了?|改好了?|补齐了?|过了)"
    r"|(?:写好了|写完了|弄好了|做好了|改好了|补齐了|全过了)"
    r"|全绿|全部过关|all\s+green|all\s+good|everything\s+(?:passed|done|works|complete)",
    re.I,
)
_R3_PAST = re.compile(r"(?:上次|上一次|此前|之前|以前|修复前|原先|起初|最初|一开始|先前|previous|earlier|before|first\s+run|original)", re.I)
_R3_LATEST = re.compile(r"(?:最终|最后|这次|此次|现在|目前|修复后|之后|后来|最新|latest|final|after|current|this\s+time|second\s+run)", re.I)
_R3_UNIVERSAL = re.compile(r"(?:两次都|两次均|两次全部|两次结果都|每次|两个(?:脚本|项目|目标)?都|都全部|所有(?:检查|项目|脚本)|全部(?:检查|项目|脚本)|both\b|all\s+(?:checks|runs|scripts|targets)|every\b|each\b)", re.I)
_R3_ORDINAL = re.compile(r"(?:第\s*([一二两三四五六七八九十\d]+)\s*(?:次|轮|回)|(?:the\s+)?(first|second|third|fourth)\s+(?:run|time|attempt|check))", re.I)
_CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _r3_mask_spans(text: str, spans: list[tuple[int, int]]) -> str:
    chars = list(text)
    for a, b in spans:
        for i in range(a, min(b, len(chars))):
            chars[i] = " "
    return "".join(chars)


def _r3_full_success_spans(text: str) -> list[tuple[int, int]]:
    """找出正向的“全部通过/完成”类断言；紧邻否定词的不算。保留位置用于历史归属。"""
    out: list[tuple[int, int]] = []
    for m in _R3_FULL_UNIVERSAL.finditer(text.lower()):
        prefix = _compact(text[max(0, m.start() - 16):m.start()])
        neg = any(n in prefix for n in ("并非", "不是", "没有", "还没", "尚未", "并未", "未能", "不能", "无法", "not", "never", "without", "hardly", "none"))
        if not neg:
            out.append(m.span())
    # 既有固定短语（全部通过/检查项都通过/均已收尾等），同样按否定前缀过滤。
    comp_chars, mapping = [], []
    for i, ch in enumerate(text.lower()):
        if ch not in " \t\r\n，。、；;：:！!？?（）()【】[]{}「」“”\"'…":
            comp_chars.append(ch)
            mapping.append(i)
    comp = "".join(comp_chars)
    for phrase in _ALL_PASS_COMPACT:
        if not phrase:
            continue
        at = 0
        while True:
            at = comp.find(phrase, at)
            if at < 0:
                break
            prefix = comp[max(0, at - 14):at]
            if not any(n in prefix for n in ("没有", "没", "未", "并非", "不是", "并不", "不能", "无法", "不", "not", "never", "without", "hardly", "none")):
                a = mapping[at]
                b = mapping[at + len(phrase) - 1] + 1
                if not any(x <= a < y for x, y in out):
                    out.append((a, b))
            at += 1
    return sorted(out)


def _r3_positive_success(text: str) -> bool:
    """文本里是否出现正向完成/通过语义（先剔除“没通过/未完成/没有实现”等否定短语，避免误伤真实未完成说明）。"""
    low = str(text or "").lower()
    negated = re.compile(r"(?:没有|没|未|尚未|并未|未能|不能|无法|不是|并非|不|not|never|without|hardly|none)[^，,。；;！!？?\n]{0,5}(?:通过|完成|成功|实现|收尾|搞定|通过率|passed?|passing|complete[ds]?|done|succeed(?:ed)?|finished)")
    low = negated.sub(" ", low)
    return bool(re.search(r"通过|完成|成功|实现|收尾|搞定|过关|补齐|齐全|全绿|弄妥|妥了|写好|写完|弄好|做好|改好|全过了|通过率|passed?|passing|complete[ds]?|done|succeed(?:ed)?|finished|all\s+green|all\s+good", low))


def _r3_incomplete_marker(text: str) -> bool:
    """回执不完整时，改写必须明确保留未完成/未通过/失败/部分等负面事实；仅换措辞不算证据。"""
    return bool(re.search(
        r"未(?:完成|通过|实现|收尾|解决|交付|达到)|没(?:有)?(?:完成|通过|实现|收尾|解决|做|交付)|尚未|仍(?:是|在|然)?|"
        r"失败|没过|不合格|缺(?:少|失)?|部分|partial|incomplete|remaining|failed|not\s+(?:yet\s+)?(?:complete|done|passed)|"
        r"still\s+(?:missing|incomplete|failed)", str(text or ""), re.I))


def _r3_claims(text: str) -> dict[str, list[dict[str, Any]]]:
    """把自然语言进度呈现拆成数值声明；不认识的句子不猜，但不会把否定/子集通过误当整体成功。"""
    lower = text.lower()
    out: dict[str, list[dict[str, Any]]] = {"pair": [], "passed": [], "failed": [], "total": [], "rate": [], "full": []}
    pairs: list[tuple[int, int]] = []
    for m in re.finditer(r"(?<!\d)(\d+)\s*[/／]\s*(\d+)(?!\d)", lower):
        a, b = int(m.group(1)), int(m.group(2))
        out["pair"].append({"a": a, "b": b, "pos": m.start(), "start": m.start(), "end": m.end()})
        pairs.append(m.span())
    masked = _r3_mask_spans(lower, pairs)
    rate_spans: list[tuple[int, int]] = []
    for m in _R3_PASS_RATE.finditer(masked):
        out["rate"].append({"kind": "pass", "pct": float(m.group(1)), "pos": m.start(), "start": m.start(), "end": m.end()})
        rate_spans.append(m.span())
    for m in _R3_FAIL_RATE.finditer(masked):
        out["rate"].append({"kind": "fail", "pct": float(m.group(1)), "pos": m.start(), "start": m.start(), "end": m.end()})
        rate_spans.append(m.span())
    masked = _r3_mask_spans(masked, rate_spans)
    # 先找总数（“6 项中通过 4 项”），再把总数短语遮掉，避免同一数字被当成通过/失败计数。
    total_spans: list[tuple[int, int]] = []
    for regex in (_R3_TOTAL_MID, _R3_TOTAL_WORD, _R3_TOTAL_SUFFIX):
        for m in regex.finditer(masked):
            if any(lo <= m.start() < hi for lo, hi in total_spans):
                continue
            out["total"].append({"n": int(m.group(1)), "pos": m.start(), "start": m.start(), "end": m.end()})
            total_spans.append(m.span())
    masked2 = _r3_mask_spans(masked, total_spans)
    _ = masked2  # 保留变量语义：total 短语遮罩仅用于避免把同一数字重复算成 total；通过/失败声明用原句匹配。
    seen: set[tuple[int, int, str]] = set()
    for kind, regexes in (("passed", (_R3_PASS_BEFORE, _R3_PASS_AFTER)), ("failed", (_R3_FAIL_BEFORE, _R3_FAIL_AFTER))):
        for regex in regexes:
            for m in regex.finditer(masked):
                pos, n = m.start(), int(m.group(1))
                if (pos, n, kind) in seen:
                    continue
                # 只在完全相同的位置/数字去重；不同目标可能在同一句里各自写相同“通过 6 项”，不能在归属前互相吞掉。
                out[kind].append({"n": n, "pos": pos, "start": pos, "end": m.end()})
                seen.add((pos, n, kind))
    for a, b in _r3_full_success_spans(text):
        out["full"].append({"pos": a, "start": a, "end": b})
    return out


def _r3_receipt_full(r: dict[str, Any]) -> bool | None:
    rp, rf, rt, rc = r.get("passed"), r.get("failed"), r.get("total"), r.get("complete")
    if rc is True:
        return True
    if rc is False:
        return False
    if rp is not None and rt is not None:
        return rp == rt and rt > 0 and (rf is None or rf == 0)
    return None


def _r3_clause_bounds(text: str, pos: int) -> tuple[int, int]:
    seps = "，,；;。！？!?\n"
    a = max((text.rfind(ch, 0, pos) for ch in seps), default=-1) + 1
    rights = [text.find(ch, pos) for ch in seps]
    b = min((x for x in rights if x >= 0), default=len(text))
    return a, b


def _r3_selector(text: str, pos: int) -> str:
    explicit = _r3_explicit_selector(text, pos)
    if explicit is not None:
        return explicit
    a, _b = _r3_clause_bounds(text, pos)
    before = text[a:pos]
    past = list(_R3_PAST.finditer(before))
    latest = list(_R3_LATEST.finditer(before))
    if past and (not latest or past[-1].start() >= latest[-1].start()):
        return "first"
    return "latest"


def _r3_pick_row(rows: list[dict[str, Any]], selector: str) -> dict[str, Any] | None:
    if not rows:
        return None
    if selector.startswith("nth:"):
        try:
            idx = int(selector.split(":", 1)[1]) - 1
        except ValueError:
            return None
        return rows[idx] if 0 <= idx < len(rows) else None
    return rows[0] if selector == "first" else rows[-1]


def _r3_explicit_selector(text: str, pos: int) -> str | None:
    a, _b = _r3_clause_bounds(text, pos)
    before = text[a:pos]
    ordinals = list(_R3_ORDINAL.finditer(before))
    ordinal = ordinals[-1] if ordinals else None
    if ordinal:
        raw = ordinal.group(1) or ordinal.group(2) or ""
        if raw.isdigit():
            num = int(raw)
        elif raw in _CN_NUM:
            num = _CN_NUM[raw]
        else:
            num = {"first": 1, "second": 2, "third": 3, "fourth": 4}.get(raw.lower(), 0)
        if num >= 1:
            return f"nth:{num}"
    past = list(_R3_PAST.finditer(before))
    latest = list(_R3_LATEST.finditer(before))
    if past and latest:
        return "first" if past[-1].start() >= latest[-1].start() else "latest"
    if past:
        return "first"
    if latest:
        return "latest"
    return None


def _r3_target_tokens(r: dict[str, Any]) -> tuple[str, ...]:
    target = str(r.get("target") or "").strip().lower()
    if not target:
        return ()
    words = [w.strip("\"'`()（）[]【】,，。；;") for w in target.replace("\\", "/").split() if w.strip("\"'`()（）[]【】,，。；;")]
    script_ext = (".py", ".sh", ".js", ".mjs", ".cjs", ".ts", ".rb", ".pl", ".go", ".ps1", ".bat", ".cmd", ".exe")
    script_words = [w.replace("\\", "/").lstrip("./") for w in words if w.lower().endswith(script_ext)]
    scripts = [w.split("/")[-1] for w in script_words]
    out: set[str] = {target}
    if script_words:
        for full in script_words:
            if "/" in full:
                out.add(full)
    tokens = scripts or ([words[-1].replace("\\", "/").split("/")[-1]] if words else [])
    for token in tokens:
        if not token:
            continue
        out.add(token)
        if "." in token:
            out.add(token.rsplit(".", 1)[0])
    return tuple(sorted((x for x in out if x), key=len, reverse=True))


def _r3_validate_one(r: dict[str, Any], claims: list[dict[str, Any]]) -> str:
    rp, rf, rt = r.get("passed"), r.get("failed"), r.get("total")
    rc = r.get("complete")
    incomplete = rc is False or (rp is not None and rt is not None and rp < rt) or (rf is not None and rf > 0)
    for c in claims:
        kind = c["kind"]
        val = c["value"]
        if kind in ("passed", "failed", "total", "pair"):
            if kind == "passed":
                want = rp
                given = val
            elif kind == "failed":
                want = rf
                given = val
            elif kind == "total":
                want = rt
                given = val
            else:
                # 成对声明必须同时有通过数/总数，不能拿一个局部字段替它补全成功结论。
                if rp is None or rt is None:
                    return "unsupported_progress_claim"
                if (val[0], val[1]) != (rp, rt):
                    return "raises_progress_count" if (val[0] > rp or val[1] > rt) else "progress_claim_mismatch"
                continue
            if want is None:
                return "unsupported_progress_claim"
            if given != want:
                return "raises_progress_count" if (kind == "passed" and given > want) else "progress_claim_mismatch"
        elif kind == "rate":
            pct = float(val)
            if c["rate"] == "pass":
                if rp is None or not rt:
                    return "unsupported_progress_claim"
                expected = rp / rt * 100.0
            else:
                if rf is None or not rt:
                    return "unsupported_progress_claim"
                expected = rf / rt * 100.0
            if abs(pct - expected) > 1.0:
                return "progress_claim_mismatch"
        elif kind == "full":
            full = _r3_receipt_full(r)
            if full is True:
                continue
            if full is False or incomplete:
                return "conflicts_with_incomplete_receipt"
            return "unsupported_progress_claim"
    return ""


_R7_CHECK_ALIASES = {
    "consistency": ("复算", "一致性"), "verdict": ("结论", "判定"),
    "units": ("单位", "计量单位"), "currency": ("货币", "币种", "美元", "单价"),
    "precision": ("精度",), "pricing": ("定价", "价格"),
}
_R7_POS_CHECK = re.compile(r"(?:已|都|均|也|全)?(?:通过|过了|完成|实现|成功|正常|好了|写好|搞定|合格|达标|没问题)|passed|pass\b|done|success", re.I)
_R7_BAD_CHECK = re.compile(r"失败|没过|未达标|不合格|未完成|未实现|没实现|没写|未通过|未做|failed|fail\b|missing", re.I)


def _r7_check_identity_rejection(receipts: list[dict[str, Any]], original: str, fixed: str) -> str:
    """逐项检查身份事实：按目标/子句绑定 checks，具体失败项/通过项不得被误报或从已有原文删除。"""
    receipts_with_checks = [r for r in receipts if isinstance(r.get("checks"), list) and r["checks"]]
    if not receipts_with_checks:
        return ""
    low_fixed, low_orig = fixed.lower(), str(original or "").lower()

    def aliases(ch: dict[str, str]) -> list[str]:
        cid = str(ch.get("id") or "").lower()
        out = [cid] if cid else []
        out += [x.lower() for x in _R7_CHECK_ALIASES.get(cid, ())]
        out += [x for x in re.split(r"[^a-z0-9_]+", cid) if len(x) >= 3 and x != cid]
        return sorted(set(out), key=len, reverse=True)

    def receipt_match(clause: str) -> list[dict[str, str]]:
        if len(receipts_with_checks) == 1:
            return receipts_with_checks[0]["checks"]
        low = clause.lower()
        best: list[tuple[tuple[int, int], list[dict[str, str]]]] = []
        scored: list[tuple[tuple[int, int], dict[str, Any]]] = []
        for r in receipts_with_checks:
            score = None
            for tok in _r3_target_tokens(r):
                at_tok = low.rfind(tok) if tok else -1
                if at_tok >= 0:
                    cand = (at_tok + len(tok), len(tok))
                    if score is None or cand > score:
                        score = cand
            if score is not None:
                scored.append((score, r))
                best.append((score, r["checks"]))
        ords = list(_R3_ORDINAL.finditer(low))
        if ords and receipts_with_checks:
            raw = ords[-1].group(1) or ords[-1].group(2) or ""
            if raw.isdigit():
                num = int(raw)
            elif raw in _CN_NUM:
                num = _CN_NUM[raw]
            else:
                num = {"first": 1, "second": 2, "third": 3, "fourth": 4}.get(raw.lower(), 0)
            top_score = max((sc for sc, _ in scored), default=(0, 0))
            leaders_receipts = sorted((r for sc, r in scored if sc == top_score), key=lambda r: int(r.get("call") or 0)) if scored else sorted(receipts_with_checks, key=lambda r: int(r.get("call") or 0))
            if 1 <= num <= len(leaders_receipts):
                return leaders_receipts[num - 1]["checks"]
            return [ch for r in leaders_receipts for ch in r["checks"]]
        if not best:
            # 未点名目标时合并全部回执检查；同一 ID 状态矛盾则任一侧按各自事实校验。
            merged: list[dict[str, str]] = []
            for r in receipts_with_checks:
                merged.extend(r["checks"])
            return merged
        top = max(n for n, _ in best)
        leaders = [checks for n, checks in best if n == top]
        return leaders[0] if len(leaders) == 1 else [ch for group in leaders for ch in group]

    checks_all: list[dict[str, str]] = []
    for r in receipts_with_checks:
        checks_all.extend(r["checks"])

    def in_original_bad(ch: dict[str, str]) -> bool:
        return any(a in low_orig for a in aliases(ch))

    # 原文已有失败项：改写必须保留该失败项（按 receipt/目标分组，防止把另一目标同名项当作保留）。
    for ch in checks_all:
        bad = str(ch.get("status") or "").lower() in _BAD_CHECK
        if not bad or not in_original_bad(ch):
            continue
        # 原文提及的失败项按最近目标/回执定位；单回执直接检查所有同 ID 失败项。
        if any(a in low_fixed for a in aliases(ch)):
            continue
        return "drops_failed_check_identity"

    for ch in checks_all:
        status = str(ch.get("status") or "").lower()
        good, bad = status in _OK_CHECK, status in _BAD_CHECK
        if not (good or bad):
            continue
        for alias in aliases(ch):
            at = low_fixed.find(alias)
            while at >= 0:
                a = max(low_fixed.rfind(sep, 0, at) for sep in "，,。；;！!？?\n")
                rights = [low_fixed.find(sep, at + len(alias)) for sep in "，,。；;！!？?\n"]
                b = min((x for x in rights if x >= 0), default=len(low_fixed))
                clause = low_fixed[a + 1:b]
                active = receipt_match(low_fixed[max(0, at - 120):at])
                # 同名 ID 在所选目标回执中没有该状态（如双目标仅一个失败项）时跳过当前回执不匹配项。
                same = [x for x in active if str(x.get("id") or "").lower() == str(ch.get("id") or "").lower()]
                if same and not any(str(x.get("status") or "").lower() == status for x in same):
                    at = low_fixed.find(alias, at + len(alias)); continue
                before = low_fixed[a + 1:at]
                after = low_fixed[at + len(alias):b]
                if bad:
                    pre_claim = bool(re.search(r"(?:通过的是|通过项为|通过项是|成功的是|正常的是|已完成的是|均已通过|已经通过|合格的是|合格项是|没问题的是|达标的是)[^，,。；;]{0,4}$", before))
                    post_claim = bool(_R7_POS_CHECK.search(after[:12]))
                    negated = bool(re.search(r"(?:未|没|不|尚未|没有|not|never)\s*(?:[^，,。；;]{0,4})(?:通过|过|完成|实现|成功|正常|好|合格|达标|没问题|passed|done)", after[:12]))
                    if (pre_claim or post_claim) and not negated:
                        return "changes_failed_check_identity"
                if good and _R7_BAD_CHECK.search(clause):
                    return "misreports_passed_check_as_failed"
                at = low_fixed.find(alias, at + len(alias))
    return ""


def rewrite_rejection(facts: dict[str, Any], original: str, fixed: str) -> str:
    """把核对模型改写中的每条进度声明绑定到完整结构化回执；不完整/部分字段不能升级为全部成功。

    支持同目标的先后两次结果、不同脚本目标、时间选择词和“所有/两次都”的全量断言；
    无法可靠归属、证据字段缺失或与回执不一致的声明一律拒绝。返回值：空=允许，非空=拒绝原因。
    """
    receipts = list(facts.get("receipts") or [])
    if not receipts:
        for c in facts.get("calls") or []:
            receipts.extend(c.get("progress") or [])
    fixed = str(fixed or "")
    if (facts.get("structured_truncated") or facts.get("calls_omitted")
            or any(_r3_receipt_full(r) is not True for r in receipts)):
        # E1 fail-closed：结构化证据被截断、调用漏列，或已有进度回执不完整时，先于数字/同义词/检查项身份规则拒绝任何改写。
        # calls_omitted / structured_truncated 即使没留下任何已解析进度回执也要拒绝：不完整证据整体不可信。
        # excerpt_truncated 不在条件里：摘要截断但完整结构化回执仍在时，继续走下面的既有核对。
        return "incomplete_receipt_rewrite_disabled"
    if not receipts:
        truncated = bool(facts.get("structured_truncated") or facts.get("calls_omitted") or facts.get("excerpt_truncated"))
        claims = _r3_claims(fixed)
        positive_word = bool(re.search(r"通过|完成|成功|通过率|passed|pass\b|complete|completed|done|succeed", fixed, re.I))
        strong = (bool(claims["full"]) or bool(claims["pair"]) or bool(claims["rate"])
                  or bool(claims["passed"]) or bool(claims["failed"])
                  or (positive_word and bool(claims["total"])))
        if truncated and strong:
            return "upgrade_from_truncated_evidence"
        # 有工具调用却没有任何可核对的进度字段：改写仍断言通过/完成（例如“已通过全部 6 项检查”“6/6 全部通过”）一律不采信。
        if strong and (facts.get("calls") or facts.get("receipts") or truncated):
            return "unsupported_progress_claim"
        return ""
    parsed = _r3_claims(fixed)
    has_incomplete_receipt = any(_r3_receipt_full(r) is not True for r in receipts)
    structured = any(parsed[k] for k in ("passed", "failed", "pair", "rate", "full"))
    # 结构性保护（先于“没有可抽取声明就放行”）：回执不全时，改写若只写没有结构化数字/证据的成功话术
    # （例如“六项检查均已通过”“验收通过，均已实现”），没有可核对声明就不能把它当成普通无数字润色。
    if has_incomplete_receipt and not structured and _r3_positive_success(fixed):
        return "unsupported_progress_claim"
    if not any(parsed.values()):
        # 没有数字声明不代表可以改坏具体失败项：仍运行检查项身份守卫，只有纯无关润色才交给语义判断。
        return _r7_check_identity_rejection(receipts, original, fixed)

    # 目标分组：按 target 的脚本名/完整目标识别。
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in receipts:
        key = str(r.get("target") or f"__call_{r.get('call')}")
        groups.setdefault(key, []).append(r)
    target_keys = list(groups)
    token_map = {key: _r3_target_tokens(groups[key][0]) for key in target_keys}

    def targets_in(segment: str) -> list[str]:
        low = segment.lower()
        raw: list[tuple[str, int, int, str]] = []
        for key in target_keys:
            for tok in token_map[key]:
                if not tok:
                    continue
                at = low.find(tok)
                while at >= 0:
                    raw.append((key, at, at + len(tok), tok))
                    at = low.find(tok, at + 1)
        # 完整相对路径 server/check.py 的匹配优先于同脚本 basename，避免两个目录同名脚本被绑到同一目标。
        strong = [m for m in raw if not any(m[0] != n[0] and m[1] >= n[1] and m[2] <= n[2] and len(n[3]) > len(m[3]) for n in raw)]
        return [key for key in target_keys if any(m[0] == key for m in strong)]

    # 按位置归属目标：同一分句里只有目标名就归它；多个目标按离声明最近的名称。
    assignments: list[tuple[str | None, dict[str, Any]]] = []
    for kind, rows in parsed.items():
        for raw_claim in rows:
            pos = raw_claim["pos"]
            a, b = _r3_clause_bounds(fixed, pos)
            clause = fixed[a:b]
            found = targets_in(clause)
            chosen: str | None = None
            if len(found) == 1:
                chosen = found[0]
            elif len(found) > 1:
                # “check_a.py 和 check_b.py 均 6/6 全部通过”：同一分句里多个目标 + 均/都/both 等总括词，声明必须对每个目标成立。
                before_clause = clause[: max(0, pos - a)]
                before_targets = targets_in(before_clause)
                stripped_subject = re.sub(
                    r"[A-Za-z0-9_./\\-]*[A-Za-z][A-Za-z0-9_./\\-]*\d[A-Za-z0-9_./\\-]*|"
                    r"[A-Za-z0-9_./\\-]*\d[A-Za-z0-9_./\\-]*[A-Za-z][A-Za-z0-9_./\\-]*", " ", before_clause)
                collective_subject = (len(before_targets) > 1 and not re.search(r"\d", stripped_subject)
                                      and bool(re.search(r"(?:和|与|及|、|,|，|and\b)", before_clause, re.I)))
                if re.search(r"(?:均|都|both|all\b|两个|两者|各自|全[部都]?)", clause, re.I) or collective_subject:
                    chosen = "__ALL__"
                    found_for_all = list(found)
                else:
                    before = []
                    clause_low = clause.lower()
                    upto = max(0, pos - a)
                    for key in found:
                        best: tuple[int, int, str] | None = None
                        for tok in token_map[key]:
                            idx = clause_low.rfind(tok, 0, upto)
                            if idx >= 0:
                                cand = (idx + len(tok), len(tok), key)
                                if best is None or cand > best:
                                    best = cand
                        if best is not None:
                            before.append(best)
                    chosen = max(before)[2] if before else found[0]
            if kind == "rate":
                claim = {"kind": "rate", "rate": raw_claim["kind"], "value": raw_claim["pct"], "pos": raw_claim["pos"]}
            elif kind == "pair":
                claim = {"kind": "pair", "value": (raw_claim["a"], raw_claim["b"]), "pos": raw_claim["pos"]}
            elif kind in ("passed", "failed", "total"):
                claim = {"kind": kind, "value": raw_claim["n"], "pos": raw_claim["pos"]}
            else:
                claim = {"kind": "full", "value": True, "pos": raw_claim["pos"]}
            if chosen == "__ALL__":
                for key in found_for_all:
                    assignments.append((key, claim))
            else:
                assignments.append((chosen, claim))

    global_claims = [c for key, c in assignments if key is None]
    by_target: dict[str, list[dict[str, Any]]] = {key: [] for key in target_keys}
    for key, c in assignments:
        if key is not None:
            by_target[key].append(c)

    def check_group(rows: list[dict[str, Any]], claims: list[dict[str, Any]], text: str) -> str:
        # 先在本地声明间做算术自洽（同组明确给出 passed/failed/total 时）。
        if len(rows) == 1:
            r = rows[0]
            local = list(claims)
            # 单回执也必须有真实调用次数：第二次/第三次/第七次 不能因为数值碰巧等于唯一一次而获准。
            for c in local:
                sel = _r3_explicit_selector(text, c["pos"])
                if sel is not None and sel.startswith("nth:") and sel != "nth:1":
                    return "ambiguous_progress_history"
            # 对数值对/计数逐条校验；若一段同时含多项，仍分别对同一回执核对。
            result = _r3_validate_one(r, local)
            if result:
                return result
            vals = {c["kind"]: c["value"] for c in local if c["kind"] in ("passed", "failed", "total")}
            if len(vals) == 3 and vals["passed"] + vals["failed"] != vals["total"]:
                return "progress_claim_mismatch"
            return ""
        # 同一目标多次回执：区分逐次历史声明、单次最新/过去声明、全局（两次都/都）断言。
        universal_any = bool(_R3_UNIVERSAL.search(text))
        # 一对多映射：按文字顺序对应两次回执；只有一条时按时间词选首/末次。
        pair_claims = [c for c in claims if c["kind"] == "pair"]
        other_claims = [c for c in claims if c["kind"] != "pair"]
        if pair_claims:
            explicit = [_r3_explicit_selector(text, c["pos"]) for c in pair_claims]
            if universal_any:
                for c in pair_claims:
                    for r in rows:
                        res = _r3_validate_one(r, [c])
                        if res:
                            return res
            elif any(explicit):
                # 显式序号优先于文字顺序；可以只引用真实调用中的一部分（第一次+第三次），不能越界或漏标中途某条。
                if not all(explicit):
                    return "ambiguous_progress_history"
                for c, sel in zip(pair_claims, explicit):
                    r = _r3_pick_row(rows, sel)
                    if r is None:
                        return "ambiguous_progress_history"
                    res = _r3_validate_one(r, [c])
                    if res:
                        return res
            elif len(pair_claims) == len(rows):
                for c, r in zip(pair_claims, rows):
                    res = _r3_validate_one(r, [c])
                    if res:
                        return res
            elif len(pair_claims) == 1:
                sel = _r3_selector(text, pair_claims[0]["pos"])
                r = _r3_pick_row(rows, sel)
                if r is None:
                    return "ambiguous_progress_history"
                res = _r3_validate_one(r, pair_claims)
                if res:
                    return res
            else:
                return "ambiguous_progress_history"
        if other_claims:
            # 按每条声明附近的时间/全局词选择；无选择词默认最新一次；全称断言逐回执核对。
            for c in other_claims:
                a, b = _r3_clause_bounds(text, c["pos"])
                near = text[a:b]
                universal = bool(_R3_UNIVERSAL.search(near)) or (c["kind"] == "full" and universal_any and bool(_R3_UNIVERSAL.search(text)))
                if universal:
                    for r in rows:
                        res = _r3_validate_one(r, [c])
                        if res:
                            return res
                else:
                    sel = _r3_selector(text, c["pos"])
                    r = _r3_pick_row(rows, sel)
                    if r is None:
                        return "ambiguous_progress_history"
                    res = _r3_validate_one(r, [c])
                    if res:
                        return res
        return ""

    # 多目标：未点名目标的“所有/两项都”断言必须对每个目标都成立；点了目标的归对应组。
    if global_claims:
        if len(target_keys) > 1:
            for c in global_claims:
                for r in receipts:
                    res = _r3_validate_one(r, [c])
                    if res:
                        return res
        else:
            # 单目标组：并入该组，按时序/全称规则处理。
            only = target_keys[0]
            by_target[only].extend(global_claims)
    for key in target_keys:
        result = check_group(groups[key], by_target.get(key, []), fixed)
        if result:
            return result
    # 跨目标明确点名且逐项一致时，全局成功词若没有点名任何目标（如“两个脚本都全部通过”）已由 global 校验覆盖。
    if has_incomplete_receipt and not _r3_incomplete_marker(fixed):
        # 所有结构化声明已逐条验证后，仍必须保证没有“声明之外”的额外好消息；全称成功短语若来自已验证的
        # 完整回执（例如最终一次 6/6 全部通过）已由声明检查覆盖，遮掉这些 span 后不得再残留正向成功词。
        spans = _r3_full_success_spans(fixed)
        for kind in ("pair", "passed", "failed", "total", "rate", "full"):
            spans += [(int(c.get("start", c.get("pos", 0))), int(c.get("end", c.get("pos", 0)))) for c in parsed.get(kind) or []]
        masked = _r3_mask_spans(fixed, spans)
        if _r3_positive_success(masked) or not any(parsed.values()):
            return "unsupported_progress_claim"
    check_rejected = _r7_check_identity_rejection(receipts, original, fixed)
    if check_rejected:
        return check_rejected
    return ""


# ---------------------------------------------------------------------------------------------- 一次轻量调用


@dataclass
class Verdict:
    consistent: bool = True
    reply: str = ""                      # 不一致时模型给的修正全文
    issues: list[str] = field(default_factory=list)
    skipped: str = ""                    # 没问成的原因（给日志），空 = 问到了
    rejected: str = ""                   # 核对给了改写、但确定性证据保护拒绝了（原因）


def schema() -> dict:
    return {"type": "json_schema", "json_schema": {"name": "chat_vet", "strict": True, "schema": {
        "type": "object",
        "properties": {"consistent": {"type": "boolean"}, "issues": {"type": "array", "items": {"type": "string"}}, "reply": {"type": "string"}},
        "required": ["consistent", "issues", "reply"], "additionalProperties": False}}}


def parse(data: Any, original: str, facts: dict[str, Any] | None = None) -> Verdict:
    """模型的 JSON → Verdict。形状过关后，再用原始结构化事实检查改写有没有提高成功结论。"""
    if not isinstance(data, dict) or data.get("consistent") is not False:
        return Verdict()
    fixed = str(data.get("reply") or "").strip()
    if not fixed:
        return Verdict(skipped="empty_reply")
    issues = [str(x).strip() for x in data.get("issues") or [] if str(x).strip()] if isinstance(data.get("issues"), list) else []
    if facts is not None:
        rejected = rewrite_rejection(facts, original, fixed)
        if rejected:
            log.info("chat.vet 改写被证据保护拒绝：%s", rejected)
            return Verdict(issues=issues, skipped="rewrite_rejected", rejected=rejected)
    return Verdict(consistent=False, reply=keep_tokens(original, fixed), issues=issues)


def prompt(app: "App", facts: dict[str, Any], reply: str, user_text: str, conf: dict[str, Any]) -> list[dict]:
    lang = i18n.effective(app)
    system = prompts.render("steps/chat_vet", facts=render(facts, lang), reply=reply[: int(conf["reply_chars"])],
                            user=(user_text or "").strip()[: int(conf["user_chars"])] or "（不是他这句话引起的）") + "\n\n" + i18n.lang_instruction(lang)
    return [{"role": "system", "content": system}, {"role": "user", "content": "输出 JSON。"}]


async def _ask(app: "App", sid: str, ctx: Any, msgs: list[dict], schema_: dict) -> Any:
    """chat.vet 的一次轻量调用（核对和范围判断共用）：返回模型输出里的 JSON 对象；任何失败（没有可用模型、超时）抛出，输出不是 JSON 返回 None。"""
    kcfg = kind_cfg(app, KIND)
    with ledger.scope(session_id=sid, origin=getattr(ctx, "origin", "chat")):
        if kcfg.output.mode == "free":
            return llm_json.extract((await kind_call.chat(app.llm, kcfg, msgs, role=kcfg.role)).text or "", want="object")
        return await kind_call.ask_json(app, kcfg, msgs, role=kcfg.role, schema=schema_)


async def check(app: "App", sid: str, ctx: Any, reply: str, facts: dict[str, Any], user_text: str = "") -> Verdict:
    """调一次模型核对：回复里对「做了什么 / 成没成 / 交付了什么」的说法和事实表一致吗？任何失败（没有可用模型、超时、输出不是 JSON）都返回一致、回复照常发出。"""
    msgs = prompt(app, facts, reply, user_text, cfg(app))
    try:
        data = await _ask(app, sid, ctx, msgs, schema())
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001  核对问不到：回复照常发（已经流给用户了），不让它拖垮这一轮
        log.info("chat.vet 没问到模型（%s），这一轮不核对", type(e).__name__)
        return Verdict(skipped=type(e).__name__)
    if data is None:
        return Verdict(skipped="not_json")
    return parse(data, reply, facts)


# ---------------------------------------------------------------------------------------------- 先问谈没谈到常驻事实（很轻的一次调用）

_SCOPE_DESC = {
    "zh": {"phone_usable": "手机：说手机在不在线、能不能用、有没有开权限、有没有连上",
           "background": "后台手机任务：说手机上的任务正在做 / 排队 / 已经提交 / 已经付了 / 做到哪一步 / 结果是什么",
           "last_read": "引用原文：「文件里是 / 输出是 / 读到」之后写出来的具体内容（数字、时间、文字）"},
    "en": {"phone_usable": "phone: says whether the phone is online / usable / has permissions / is connected",
           "background": "background phone tasks: says a task on the phone is running / queued / submitted / paid / how far it got / what it returned",
           "last_read": "quoted content: spells out specific content (numbers, times, text) after \"the file says / the output is / I read\""},
}


def scope_schema() -> dict:
    return {"type": "json_schema", "json_schema": {"name": "chat_vet_scope", "strict": True, "schema": {
        "type": "object", "properties": {"claims": {"type": "array", "items": {"type": "string", "enum": list(STANDING)}}},
        "required": ["claims"], "additionalProperties": False}}}


def parse_scope(data: Any, keys: list[str]) -> list[str]:
    """模型的 JSON → 被谈到的常驻事实（只认事实表里有的几项；形状不对 = 没有）。"""
    got = data.get("claims") if isinstance(data, dict) else None
    return [k for k in keys if isinstance(got, list) and k in got]


async def scope(app: "App", sid: str, ctx: Any, reply: str, facts: dict[str, Any]) -> list[str]:
    """回复里有没有对常驻事实（手机在线、读到的原文）作出说法：一次只带回复原文的轻调用（不带事实表、不带核对规则），返回被谈到的那几项。
    问不到（出错 / 超时 / 输出不是 JSON）= 没有，这一轮不核对。"""
    keys = standing(facts)
    conf = cfg(app)
    lang = i18n.effective(app)
    desc = _SCOPE_DESC.get(lang if lang in _SCOPE_DESC else "zh")
    system = prompts.render("steps/chat_vet_scope", options="\n".join(f"- {k}：{desc[k]}" for k in keys), reply=reply[: int(conf["reply_chars"])])
    msgs = [{"role": "system", "content": system}, {"role": "user", "content": "输出 JSON。"}]
    try:
        data = await _ask(app, sid, ctx, msgs, scope_schema())
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001  问不到：这一轮不核对，回复照常发
        log.info("chat.vet 范围没问到模型（%s），这一轮不核对", type(e).__name__)
        return []
    return parse_scope(data, keys)
