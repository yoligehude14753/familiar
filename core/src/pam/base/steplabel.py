# 工具步骤的一行人话摘要（设计 docs/design/trace.md）：代码按工具种类和参数生成，不另调模型。
# 模板在 policies/trace.toml [steps]：先按「显示名.动作参数」（message.use.send）找，再按显示名（file.read）、组名（file）；
# 再没有用 [steps.default] 配人话名（[steps.names]），人话名也没有就只说「正在处理」「处理了」——屏幕上不出现工具的内部名。
# 没做成的步骤（error / denied / cancelled）用 failed 或 [steps.status] 的说法，error 后面接一句原因（取自结果里的 error，去掉异常类名、截一句）。
# 例：「正在搜索：上海天气」「读了：网页标题」「没发出去：小周 · 对方没有开通私信」。
# 参数里取值前已脱敏（调用方传 shown_args / 入库的 tool_calls）；@title / @url 取联网步骤（websteps）里的页面标题和网址，@name 取路径的文件名。
# 用法：steplabel.label("web_search", {"query": "x"}, lang="zh") -> "正在搜索：x"；status="ok" / "error" 给做完 / 没做成的说法（旧写法 done=True 同 ok）。
from __future__ import annotations

import json
import re
from pathlib import PurePosixPath
from urllib.parse import urlparse

from . import design

FAILED = ("error", "denied", "cancelled")


def _pick(key: str, args: dict, web: dict | None, device: str) -> str:
    web = web or {}
    if key == "@title":
        return str(web.get("title") or "")
    if key == "@url":
        u = str(web.get("url") or args.get("url") or "")
        p = urlparse(u)
        return (p.netloc + (p.path if p.path not in ("", "/") else "")) if p.netloc else u
    if key == "@name":
        path = str(args.get("path") or args.get("file") or "")
        return PurePosixPath(path.replace("\\", "/")).name or path
    if key == "@device":
        return device
    v = args.get(key)
    if isinstance(v, list):
        return "、".join(str(x) for x in v if isinstance(x, (str, int, float)) and not isinstance(x, bool))
    if isinstance(v, (str, int, float)) and not isinstance(v, bool):
        return str(v)
    return ""


def _fill(tpl: str, x: str) -> str:
    if x:
        return tpl.replace("{x}", x)
    return re.sub(r"\s*[：:]\s*\{x\}", "", tpl).replace("{x}", "").strip()


def reason(result) -> str:
    """没做成的原因，一句话：结果里的 error（没有就 reason / message）；异常类名去掉，只留第一句，截到 [steps] reason_chars。
    result 可以是 dict，也可以是存下来的结果文本（JSON 或纯文字）。"""
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError:
            m = re.search(r'"error"\s*:\s*"((?:[^"\\]|\\.)*)', result)
            result = {"error": m.group(1)} if m else {"error": result}
    if not isinstance(result, dict):
        return ""
    s = next((str(result[k]) for k in ("error", "reason", "message") if isinstance(result.get(k), str) and result[k].strip()), "")
    s = re.sub(r"^\s*[A-Za-z_][\w.]*(Error|Exception|Exit)\s*[:：]\s*", "", s.strip())
    s = re.split(r"(?<=[。！？!?])|\n|(?<=\.)\s", s, maxsplit=1)[0].strip().rstrip("。.")
    limit = int(design.policy("trace").raw("steps.reason_chars", 40))
    return s[:limit] + "…" if len(s) > limit else s


def label(name: str, args: dict | None, *, done: bool = False, status: str | None = None, why: str = "", web: dict | None = None,
          lang: str = "zh", device: str = "", pol=None) -> str:
    pol = pol if pol is not None else design.policy("trace")
    tools = pol.raw("steps.tool", {}) or {}
    a = args if isinstance(args, dict) else {}
    state = status or ("ok" if done else "running")
    kind = "running" if state == "running" else "done" if state == "ok" else "failed"
    group = name.split(".", 1)[0]
    act = a.get("action") if isinstance(a.get("action"), str) else ""
    spec = (tools.get(f"{name}.{act}") if act else None) or tools.get(name) or tools.get(group)
    i = 1 if lang == "en" else 0
    limit = int(pol.raw("steps.max_chars", 48))
    st = pol.raw("steps.status", {}) or {}
    status_tpl = st.get(state) or (st.get("error") if kind == "failed" else None)
    if spec:
        x = next((v for v in (_pick(k, a, web, device) for k in spec.get("args") or []) if v.strip()), "")
        tpl = spec.get(kind) or (status_tpl if kind == "failed" else None) or ["", ""]
    else:
        names = pol.raw("steps.names", {}) or {}
        x = (names.get(name) or names.get(group) or ["", ""])[i]
        tpl = status_tpl if kind == "failed" else (pol.raw("steps.default", {}) or {}).get(kind)
        tpl = tpl or ["{x}", "{x}"]
    if kind == "failed" and state != "error" and status_tpl:  # 没批准 / 停下了：说法以状态为准，不说「没做成」
        tpl = status_tpl
    x = re.sub(r"\s+", " ", x).strip()
    if len(x) > limit:
        x = x[:limit] + "…"
    out = _fill(tpl[i] if len(tpl) > i else tpl[0], x)
    if state == "error" and why.strip():
        out += " · " + why.strip()
    return out
