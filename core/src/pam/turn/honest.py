# 回复和工具记录对得上（bugs-0.3.9.2 N1 / N2 / N6），按记录办事，不经模型：
#   shell_literal(path, content)             file.write 的内容里有 `$(...)` / `${VAR}` / 整段反引号：文件工具不展开 shell，写进去的就是字面量
#   acting(name)                             有后果的工具（跑命令、写文件、对外发送、操作设备）：旧承诺要先问他时不让直接做
#   hollow(text)                             正文去掉表情、标点、空白后什么都不剩（只看结构）
#   call_failed(c)                           一次工具调用失败的原因（成功返回空串）；vet.py 用它整理事实表
#   content_text(c)                          一次结果里的全部文字；带信封的结果按业务层给（没做成 / 没拿到不给正文，有凭据只给凭据）
#
# 信封（base/toolresult 的 transport_ok / business_status / effect / receipt）是成败与「做到了什么」的唯一来源，
# 这里只做它的渲染面：失败原因、结果摘要、最近读到的原文，都不许把「退出码 0 但正文写着报错」当成做到了。
# 回复里「已发送 / 没成功 / 再跑一遍 / 订好了」这类说法和工具记录对不对，不再用正则判（R5）：
# 代码把本轮工具成败、挂的卡整理成事实表，由 vet.py（kind=chat.vet）交给模型自己核对。
from __future__ import annotations

import json
import os
import re
import unicodedata
from typing import Any

from . import outcome

# 工具名清单（不是语言匹配）：memory_source 用它判断一轮里哪些工具结果算「亲眼看到 / 亲手做的」证据
EVIDENCE_TOOLS = ("file.read", "file.write", "file.edit", "exec.run", "exec.log", "device.invoke", "pam.read", "pam.exec", "pam.write", "pam.edit")
RECALL_PREFIX = ("memory.", "pam.memory", "chat.", "context.", "pam.context", "feed.", "idea.", "goal.", "tracking.")
OUTPUT_TOOLS = ("file.read", "exec.run", "exec.log", "device.invoke", "pam.read", "pam.exec", "phone.use")  # "实际读到 / 跑出来的"取最近一次这些的结果
# 业务层没成功 / 没拿到结果：正文不是「读到的内容」，也不许被当成做成了
NOT_DONE_STATUSES = ("failed", "unknown", "partial", "not_run")

_MARK = re.compile(r"<<<[^>\n]*>>>|^来源：.*$", re.M)


def _strings(x: Any) -> list[str]:
    if isinstance(x, str):
        return [x]
    if isinstance(x, dict):
        return [s for v in x.values() for s in _strings(v)]
    if isinstance(x, (list, tuple)):
        return [s for v in x for s in _strings(v)]
    return []


def _content(c: dict) -> list[str]:
    body = _MARK.sub("", c.get("content") or "").strip()
    try:
        return _strings(json.loads(body))
    except ValueError:
        return [body]


# ---------- file.write 里的 shell 语法（N1：content="$(date)"） ----------
_SHELL_SUB = re.compile(r"\$\([^)\n]+\)|\$\{[A-Za-z_]\w*\}|^\s*`[^`\n]+`\s*$", re.M)
_CODE_EXT = {".sh", ".bash", ".zsh", ".fish", ".command", ".py", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".swift", ".rb", ".pl", ".php", ".go", ".rs",
             ".c", ".h", ".cc", ".cpp", ".java", ".kt", ".mk", ".make", ".yml", ".yaml", ".toml", ".json", ".env", ".ps1", ".bat", ".plist", ".md", ".html", ".lua"}
_CODE_NAMES = {"makefile", "dockerfile", "justfile", "procfile", ".bashrc", ".zshrc", ".profile", ".bash_profile", ".zprofile"}


def shell_literal(path: str, content: str) -> str:
    """content 里像要 shell 展开的片段（第一个）；路径是脚本 / 代码 / 配置文件、或内容很长时不管（那是在写代码）。"""
    base = os.path.basename(str(path or "")).lower()
    if base in _CODE_NAMES or os.path.splitext(base)[1] in _CODE_EXT or len(content or "") > 2000:
        return ""
    m = _SHELL_SUB.search(content or "")
    return m.group(0).strip() if m else ""


# ---------- 有后果的工具 ----------
def acting(tools, name: str, args: dict | None = None) -> bool:
    """有后果的工具：不是只读、也没声明「无后果」的（工具注册时自己声明，Tool.read_only / no_consequence）；找不到的工具当有后果。"""
    return not (tools.trait(name, "read_only", args) or tools.trait(name, "no_consequence", args))


def _body(c: dict) -> Any:
    try:
        return json.loads(_MARK.sub("", c.get("content") or "").strip())
    except ValueError:
        return None


def content_text(c: dict) -> str:
    """一次工具调用的结果里的全部文字（去掉来源标记），给事实表取摘要 / 「最近读到的原文」用。
    带信封的按业务层给：有业务凭据（订单状态、短信、证据文件）只给凭据里那段文字，回包里那句 outcome / answer 不是读到的内容；
    业务层写着没做成 / 没拿到结果的，正文一个字的摘要都不给——那半句报错会被当成「查到的东西」。"""
    d = _body(c)
    if isinstance(d, dict):
        rc = d.get("receipt")
        if isinstance(rc, dict) and str(rc.get("text") or "").strip():
            return str(rc["text"]).strip()
        if str(d.get("business_status") or "") in NOT_DONE_STATUSES:
            return ""
    return " ".join(_content(c))


def call_failed(c: dict) -> str:
    """这次调用失败的原因；成功返回空串。status=ok 但结果里写着 error / ok:false / 信封里 business_status=failed|not_run 也算失败。"""
    d = _body(c)
    err = d.get("error") if isinstance(d, dict) else None
    if c.get("status") == "ok" and not outcome.failed(d):  # 成败只由 outcome.failed 判
        return ""
    if isinstance(err, str) and err.strip():
        msg = err
    else:  # 没有原话的 error：信封里的业务说明（「退出码 0，但正文写着 connection failed」）比整段回包更像一句原因
        note = d.get("business_note") if isinstance(d, dict) else None
        msg = note if isinstance(note, str) and note.strip() else \
            (d.get("message") or d.get("detail") if isinstance(d, dict) else None) or (c.get("content") or "")
    msg = re.sub(r"\s+", " ", str(msg or "")).strip()
    return (msg[:120] + "…" if len(msg) > 120 else msg) or "失败"


# ---------- 空回复 / 只有表情（N6） ----------
def hollow(text: str) -> bool:
    """正文去掉表情、标点、空白后什么都不剩。"""
    return not any(unicodedata.category(ch)[0] in "LN" for ch in (text or ""))
