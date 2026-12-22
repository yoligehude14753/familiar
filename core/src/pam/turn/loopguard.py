# 同一件事原地打转（bugs-0.3.9.2 N2 / 0.3.9.1 M8）：T5 里同一条 swiftc 加 kill / open 在 Mac 上跑了 42 次、12 分钟没交付，
# 报错一直是同一行「redefinition of module 'SwiftBridging'」。42 次里大多 status=ok、exit_code=0（`| head`、`| grep -c` 吞了退出码），
# 报错只在 stdout / stderr 里，所以不能只数"失败状态"。这里按记录办事，不经模型：
#   after(ctx, name, args, out)  每次有动作的工具调用之后记一笔；同一工具上同一个报错（或近似参数、结果不变）累计到 repeat_warn 次
#                                 返回 ("warn", 说明)：补一条隐藏提醒，要它换思路或停下说卡在哪；提醒之后又来 repeat_stop - repeat_warn 次
#                                 返回 ("stop", 说明)：补一条隐藏提醒，那个重复的调用从此不执行（只封这一条，不封整个工具）
#                                 不报错的同一处（同一份结果反复读）累计到 repeat_stop 一样叫停，只是 failing 为 False（结束时不写「卡在报错上」）；
#                                 每一处（工具 + 参数 + 结果）各自提醒、各自叫停，先卡死一个工具不挡别的工具被认出来
#   blocked(ctx, name, args)     已经 stop 的这一处再来近似调用（同一工具、参数近似、同一页）：不执行；又来两次才让下一步只能写回复
#   正常轮询（exec.poll、各种 status）结果不变不算重复，翻页（offset / page / cursor 不同）不算同一处（T-164）
#   doing(name, args, ...)       工具卡上显示的一行"在跑什么"（命令摘要 + 第几次），端上不再只看到「正在处理…」
#   stuck(ctx)                   这一轮卡住的摘要（停止汇报、下一轮的本轮指令用）
# 参数见 policies/tools.toml [loop]。
from __future__ import annotations

import hashlib
import json
import re
from typing import TYPE_CHECKING, Any

from ..base import design

if TYPE_CHECKING:
    from ..base.tool_api import ToolContext

_DROP_ARGS = ("step", "yield_ms", "timeout_ms", "timeout_s", "max_chars")
# 翻页参数：只差这些的两次调用是在往下翻，不是原地重复（数字归一会把 page=2 和 page=3 归成一样，所以单独比原值）
PAGE_ARGS = ("offset", "page", "cursor", "start", "skip", "after", "before", "since", "until", "page_token", "next", "next_offset", "from", "line", "ref", "scroll")
# 轮询：等后台命令、设备、产物、任务跑完，结果一样、输出里带报错字样都是正常的；只有轮询这次调用本身失败才算
POLL_TOOLS = {"exec.poll", "exec.log", "exec.list", "device.state", "artifact.status", "cron.status", "cron.runs", "workflow.runs", "feed.status", "subagent.list"}
POLL_ACTIONS = ("poll", "status", "wait", "progress", "runs")
_ERR = re.compile(r"(?i)(?:\berror\b\s*[:：]|\bfatal\b\s*[:：]|\bexception\b|traceback \(most recent|no such file or directory|command not found|"
                  r"permission denied|not permitted|cannot (?:find|open|access)|failed\b|报错|失败|错误[:：])")
_NUM = re.compile(r"\d+")


def pol() -> dict:
    return design.policy("tools")


def _on() -> bool:
    return bool(pol().get("loop.enabled", True))


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", _NUM.sub("#", s or "")).strip()


def _key_text(args: dict) -> str:
    a = {k: v for k, v in (args or {}).items() if k not in _DROP_ARGS}
    return _norm(json.dumps(a, sort_keys=True, ensure_ascii=False, default=str))


def _tokens(s: str) -> set[str]:
    return set(re.findall(r"[\w./~$#-]+", s))


def similar(a: str, b: str) -> bool:
    if a == b:
        return True
    x, y = _tokens(a), _tokens(b)
    if not x or not y:
        return False
    return len(x & y) / len(x | y) >= float(pol().get("loop.similarity", 0.8))


def _body(content: str) -> str:
    """工具结果的原文：外部内容标记（<<<…>>>）与来源行拆掉。"""
    return re.sub(r"<<<[^>\n]*>>>|^来源：.*$", "", content or "", flags=re.M).strip()


def _texts(content: str) -> tuple[str, Any, dict]:
    """工具结果 → (报错相关的文字, exit_code, 结构化结果)。外部内容标记、JSON 包装都拆掉。"""
    body = _body(content)
    try:
        d = json.loads(body)
    except ValueError:
        return body, None, {}
    if not isinstance(d, dict):
        return body, None, {}
    parts = [str(d.get(k) or "") for k in ("error", "stderr", "stdout", "content", "output") if d.get(k)]
    return "\n".join(parts), d.get("exit_code"), d


_FAIL_OUTCOMES = ("failed", "infeasible", "timeout", "cancelled")  # 契约 outcome 里「没做成」的那几个取值
_FAIL_BUSINESS = ("failed", "not_run")  # base/toolresult 六态里「没做成」的那两态


def _struct_sig(d: dict) -> str:
    """结果里结构化写明的没做成：ok=false、outcome 的失败取值、业务层信封、手机那一件的 no_rerun（同一个 goal 已经收尾）、
    等他确认的 paused。回包正文一个字都不提失败的靠这一层认出来，不然同一处能一直原地重跑。"""
    if not d:
        return ""
    if d.get("ok") is False:
        return "ok=false"
    outcome = str(d.get("outcome") or "")
    if outcome in _FAIL_OUTCOMES:
        return f"outcome={outcome}"
    business = str(d.get("business_status") or "")
    if business in _FAIL_BUSINESS:
        return f"business={business}"
    if d.get("no_rerun"):
        return "no_rerun"
    if d.get("paused"):
        return f"paused={d.get('reason') or '-'}"
    return ""


def error_sig(content: str, status: str = "ok") -> str:
    """这次结果里的报错：第一行像报错的话（数字归一）；正文没写但结构化里写着没做成、退出码非 0、状态失败也各记一条。空串 = 没看出失败。"""
    text, code, d = _texts(content)
    for line in text.splitlines():
        if _ERR.search(line):
            return _norm(line)[:160]
    if sig := _struct_sig(d):
        return sig
    if code not in (None, 0, "0"):
        return f"exit={code}"
    if status not in ("ok",):
        return _norm(text.splitlines()[0] if text else status)[:160]
    return ""


def polling(name: str) -> bool:
    return name in POLL_TOOLS or name.rsplit(".", 1)[-1] in POLL_ACTIONS


def _page(args: dict) -> str:
    a = args or {}
    p = {k: a[k] for k in PAGE_ARGS if k in a}
    inner = a.get("params") if isinstance(a.get("params"), dict) else {}  # device.invoke 的翻页在 params 里
    p.update({f"params.{k}": inner[k] for k in PAGE_ARGS if k in inner})
    return json.dumps(p, sort_keys=True, ensure_ascii=False, default=str)


def _out_sig(content: str) -> str:
    """这次结果的指纹：有报错相关的文字就对它哈希；一个字都没有的（结构化回包）对整个回包哈希——
    否则正文为空的结果全是同一个 sha1("")，不同的结果会被当成「结果每次都一样」。"""
    text, _, _ = _texts(content)
    return hashlib.sha1(_norm(text or _body(content)).encode()).hexdigest()[:12]


def _state(ctx: "ToolContext") -> dict:
    return ctx.turn.setdefault("loop", {"hist": [], "warned": [], "stopped": []})


def _same(e: dict, cur: dict) -> bool:
    """同一处：同一个报错（哪怕命令前后多了 kill / ls / md5）；或都失败、参数近似；没失败的只认参数一字不差、结果也不变（批量处理 a1、a2… 不算）。"""
    if e["name"] != cur["name"] or e.get("page") != cur.get("page"):  # 翻到别的页不算同一处
        return False
    if cur["err"] and e["err"] == cur["err"]:
        return True
    if e["err"] and cur["err"]:
        return similar(e["key"], cur["key"])
    return e["raw"] == cur["raw"] and e["out"] == cur["out"]


def after(ctx: "ToolContext", name: str, args: dict, out: dict, lang: str) -> tuple[str, str] | None:
    if not _on():
        return None
    st = _state(ctx)
    cur = {"name": name, "key": _key_text(args), "raw": json.dumps({k: v for k, v in (args or {}).items() if k not in _DROP_ARGS}, sort_keys=True, ensure_ascii=False, default=str),
           "err": error_sig(out.get("content") or "", out.get("status") or "ok"),
           "out": _out_sig(out.get("content") or ""), "cmd": summary(name, args, 120), "page": _page(args)}
    if polling(name):
        if (out.get("status") or "ok") == "ok":  # 正常轮询：结果没变、输出里有报错字样都不记
            return None
        cur["err"] = cur["err"] or f"status={out.get('status')}"
    st["hist"].append(cur)
    same = [e for e in st["hist"] if _same(e, cur)]
    n = len(same)
    warn_at, stop_at = int(pol().get("loop.repeat_warn", 3)), int(pol().get("loop.repeat_stop", 5))
    if not 1 <= warn_at < stop_at:  # 覆盖文件写反（停在提醒之前）：两项都按默认（G-D33-23）
        from ..conf.config_check import warn

        warn(f"policies/tools.toml loop.repeat_warn / repeat_stop = {warn_at} / {stop_at} 写错了（要正整数且 repeat_stop > repeat_warn）；已按默认 3 / 5 运行")
        warn_at, stop_at = 3, 5
    failing = bool(cur["err"])
    if not (failing or n >= warn_at):
        return None
    info = {"name": name, "err": cur["err"], "cmd": cur["cmd"], "n": n, "failing": failing, "raw": cur["raw"], "out": cur["out"]}
    here = {"key": cur["key"], "page": cur["page"]}
    if any(_same_family(s, cur) for s in st["stopped"]):  # 这一处已经叫停过：别的工具 / 同一工具的别的用法照常记、照常提醒
        return None
    warned = next((w for w in st["warned"] if _same_family(w, cur)), None)
    if warned is not None:
        if n < stop_at:  # 提醒过、还没到叫停的次数：不重复提醒
            return None
        st["stopped"].append({**info, **here})
        return "stop", render("stop", info, lang)
    if n < warn_at:
        return None
    st["warned"].append({**info, **here})
    return "warn", render("warn", info, lang)


def _same_family(w: dict, cur: dict) -> bool:
    """提醒过 / 叫停过的那一处和这次调用是不是同一处：同一工具上同一个报错；没报错的（参数一字不差、结果也不变）也算；或同一工具参数近似。"""
    if w.get("name") != cur["name"]:
        return False
    return ((bool(w.get("err")) and w["err"] == cur["err"])
            or (w.get("raw") == cur["raw"] and w.get("out") == cur["out"])
            or similar(w.get("key", ""), cur["key"]))


def blocked(ctx: "ToolContext", name: str, args: dict, lang: str) -> str | None:
    """叫停之后只封住那个重复的调用（同一工具、参数近似、同一页），别的调用和同一工具的别的用法照常执行。
    被封的调用又来 loop.blocked_stop 次（默认 2）才让下一步只能写回复。"""
    st = ctx.turn.get("loop") or {}
    key, page = _key_text(args), _page(args)
    s = next((x for x in st.get("stopped") or [] if x["name"] == name and x.get("page", page) == page and similar(x.get("key", ""), key)), None)
    if s is None:
        return None
    st["blocked"] = st.get("blocked", 0) + 1
    if st["blocked"] >= int(pol().get("loop.blocked_stop", 2)):
        ctx.turn["force_last"] = True
    from .. import prompts

    return prompts.render("blocks/runtime/stuck_on_stop", n=s["n"]).strip()


def stuck(ctx: "ToolContext") -> dict | None:
    """这一轮卡在哪：最后叫停的那一处，还没有叫停的退到提醒过的那一处。"""
    st = ctx.turn.get("loop") or {}
    return (st.get("stopped") or st.get("warned") or [None])[-1]


def render(kind: str, info: dict, lang: str) -> str:
    from .. import prompts

    return prompts.render(f"blocks/runtime/loop_{kind}", tool=info["name"], n=info["n"], cmd=info["cmd"],
                          error=info["err"] or ("结果每次都一样" if lang == "zh" else "the result is the same every time")).strip()


def summary(name: str, args: dict, limit: int = 60) -> str:
    a = args or {}
    x = a.get("command") or ((a.get("params") or {}).get("command") if isinstance(a.get("params"), dict) else "") or a.get("path") or a.get("url") or ""
    x = re.sub(r"\s+", " ", str(x)).strip()
    return x[:limit] + ("…" if len(x) > limit else "")


def repeats(ctx: "ToolContext", name: str, args: dict) -> int:
    """这次调用之前，本轮已经跑过几次近似的（同一工具、参数近似）。"""
    key = _key_text(args)
    return sum(1 for e in (ctx.turn.get("loop") or {}).get("hist", []) if e["name"] == name and similar(e["key"], key))


DOING_TOOLS = ("exec.run", "device.invoke", "file.write", "file.edit", "computer", "artifact.create_app", "artifact.create_web", "artifact.edit", "artifact.revert")
ARTIFACT_VERBS = {"artifact.create_app": ("做网页应用", "Building web app"), "artifact.create_web": ("做网页", "Building web page"),
                  "artifact.edit": ("改", "Editing"), "artifact.revert": ("换回", "Reverting")}


def _artifact_what(name: str, a: dict, zh: bool) -> str:
    if name in ("artifact.create_app", "artifact.create_web"):
        return str(a.get("title") or "")
    if name == "artifact.revert":
        return (f"第 {a.get('version')} 版" if zh else f"version {a.get('version')}") if a.get("version") is not None else ""
    edits = a.get("edits") if isinstance(a.get("edits"), list) else []
    names = [str(f.get("path") or "") for f in a.get("files") or [] if isinstance(f, dict)] if isinstance(a.get("files"), list) else []
    names += [str(e.get("file") or e.get("path") or "") for e in edits if isinstance(e, dict)]
    names = [n for n in dict.fromkeys([str(a.get("file") or ""), *names]) if n]
    return "、".join(names[:3]) if names else ("产物" if zh else "artifact")


def doing(name: str, args: dict, device: str, nth: int, lang: str) -> str:
    """工具卡上的"在跑什么"：在哪台设备上、跑的命令前 60 字，第 2 次起带次数。不是命令类工具返回空串。"""
    if not any(name == t or name.startswith(t + ".") for t in DOING_TOOLS):
        return ""
    zh = lang == "zh"
    what = _artifact_what(name, args or {}, zh) if name in ARTIFACT_VERBS else summary(name, args)
    if not what:
        return ""
    verb = ARTIFACT_VERBS[name][0 if zh else 1] if name in ARTIFACT_VERBS else \
        {"file.write": "写" if zh else "Writing", "file.edit": "改" if zh else "Editing"}.get(name, "运行" if zh else "Running")
    where = (f"在 {device} 上" if zh else f" on {device}") if device else ""
    times = (f"（第 {nth} 次）" if zh else f" (time {nth})") if nth > 1 else ""
    return f"{where}{verb}：{what}{times}" if zh else f"{verb}{where}: {what}{times}"
