# 出处：nanoMuse nanomuse/coding/agents.py（GPL-3.0-or-later，commit f86708a）——_clean / TAG_RE / USER_QUERY_RE / _text_of / slug_to_path 及各家行解析的骨架
# 把各家 agent 会话记录的一行（或一个 JSON 文件）还原成统一的消息：用户打的字、助手回复、工具调用（含改代码的内容）、工具结果。
#   其余各家字段对照 C0 逆向报告补齐（Orca / Multica 只借字段结构，不含其代码）。
# 消息：{role: user|assistant|tool|result, text, ts, tool?, files?, code?}；会话级信息（sid、cwd、model、branch）写进调用方给的 st。
from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from typing import Any, Callable
from urllib.parse import unquote

TAG_RE = re.compile(r"<(timestamp|system_reminder|system-reminder|attached_files|user_info|git_status|environment_context|app-context|"
                    r"multi_agent_role|permissions[^>]*|open_and_recently_viewed_files|agent_transcripts|agent_skills|rules|"
                    r"user_rules|always_applied_workspace_rules|available_skills|available_subagent_types|manually_attached_skills|"
                    r"system_notification|attached_files_and_context|cursor_commands|mcp_file_system|terminal_files_information)>.*?</\1>",
                    re.S)
USER_QUERY_RE = re.compile(r"<user_query>(.*?)</user_query>", re.S)
EDIT_TOOL = re.compile(r"(?i)(edit|write|patch|str_?replace|create_file|notebook|apply_diff|insert)")
PATCH_FILE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", re.M)
PATH_KEYS = ("file_path", "path", "target_file", "filePath", "file", "notebook_path", "filename")
CODE_KEYS = ("new_string", "content", "contents", "code_edit", "patch", "new_str", "diff", "code", "input", "text")
TOOL_INPUT_CAP = 16000
RESULT_CAP = 2000
ASSISTANT = frozenset({"assistant", "model", "gemini", "ai", "bot"})
USER = frozenset({"user", "human"})


def clean(text: str) -> str:
    """用户消息还原成他打的字：去掉 IDE 包的上下文标签"""
    if not text:
        return ""
    m = USER_QUERY_RE.search(text)
    if m:
        text = m.group(1)
    text = TAG_RE.sub("", text)
    return re.sub(r"<[a-z_-]+>\s*</[a-z_-]+>", "", text).strip()


def title(text: str, limit: int = 80) -> str:
    line = " ".join((text or "").split())
    return line if len(line) <= limit else line[: limit - 1] + "…"


def iso(s: Any) -> float:
    if isinstance(s, (int, float)):
        return float(s) / 1000 if s > 1e11 else float(s)
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return 0.0


def slug_to_path(slug: str, plat: str | None = None, is_dir: Callable[[str], bool] | None = None) -> str:
    """``Users-me-app`` → ``/Users/me/app``（存在的目录才合并带连字符的段）；Windows ``C-Users-me`` / ``C--Users-me`` → ``C:\\Users\\me``"""
    import os

    is_dir = is_dir or (lambda p: os.path.isdir(p))
    plat = plat or sys.platform
    parts = slug.strip("-").split("-") if plat != "win32" else slug.split("-")
    sep = "\\" if plat == "win32" else "/"
    path, i = "", 0
    if plat == "win32" and len(parts) > 1 and re.fullmatch(r"[A-Za-z]", parts[0]):
        path = parts[0].upper() + ":"
        i = 2 if parts[1] == "" else 1
    start = i
    while i < len(parts):
        chosen = None
        for j in range(len(parts), i, -1):
            cand = path + sep + "-".join(parts[i:j])
            if is_dir(cand):
                chosen = (cand, j)
                break
        if chosen is None:
            return path + sep + "-".join(parts[i:]) if i > start else slug
        path, i = chosen
    return path if i > start else slug


def _cap(s: str, n: int) -> str:
    return s if len(s) <= n else s[:n] + f"…（截断，原长 {len(s)} 字）"


def text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        return text_of(content.get("text") or content.get("content") or "")
    if isinstance(content, list):
        out = []
        for c in content:
            if isinstance(c, str):
                out.append(c)
            elif isinstance(c, dict) and c.get("type") in (None, "text", "input_text", "output_text") and isinstance(c.get("text"), str):
                out.append(c["text"])
        return "\n".join(out)
    return ""


def _args(raw: Any) -> Any:
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError:
            return raw
    return raw


def tool_msg(name: str, args: Any, ts: float = 0.0) -> dict:
    """一次工具调用；改文件的工具额外给 files / code（代码变更候选）。
    所有明确出现的文件路径（含 Read 这类只读工具）都进 privacy_files，供整会话隐私判断；展示用 files 仍只记改动。"""
    args = _args(args)
    name = str(name or "tool")
    msg: dict[str, Any] = {"role": "tool", "tool": name, "ts": ts}
    files: list[str] = []
    explicit: list[str] = []
    code = ""
    if isinstance(args, dict):
        explicit = [args[k].strip() for k in PATH_KEYS if isinstance(args.get(k), str) and args[k].strip()]
        files = explicit[:1]
        for e in args.get("edits") or []:  # MultiEdit
            if isinstance(e, dict) and isinstance(e.get("new_string"), str):
                code += e["new_string"] + "\n"
        code = code or next((str(args[k]) for k in CODE_KEYS if isinstance(args.get(k), str) and args.get(k)), "")
        body = json.dumps(args, ensure_ascii=False)
    else:
        body = str(args or "")
        if PATCH_FILE.search(body):
            code = body
    if not files and code:
        files = PATCH_FILE.findall(code)
    msg["text"] = _cap(body, TOOL_INPUT_CAP)
    refs = list(dict.fromkeys([*explicit, *(f.strip() for f in files if isinstance(f, str) and f.strip()), *PATCH_FILE.findall(code)]))
    if EDIT_TOOL.search(name) and (files or code):
        clean = list(dict.fromkeys([*(f.strip() for f in files if isinstance(f, str) and f.strip()), *explicit]))
        msg["files"] = clean[:20]
        msg["code"] = _cap(code, TOOL_INPUT_CAP)
    if refs:
        msg["privacy_files"] = refs
    return msg


def result_msg(content: Any, ts: float = 0.0) -> dict | None:
    """工具结果只留前 RESULT_CAP 字；不写原长：客户端上传前已把结果截到 LINE_CAP（line_rules），写了原长两边就对不上"""
    t = text_of(content) if not isinstance(content, str) else content
    t = (t or "").strip()
    return {"role": "result", "text": t if len(t) <= RESULT_CAP else t[:RESULT_CAP] + "…（截断）", "ts": ts} if t else None


def _user(text: str, ts: float, raw: bool = False) -> dict | None:
    t = clean(text)
    if not t or (not raw and t.startswith("<")):
        return None
    return {"role": "user", "text": t, "ts": ts}


def _assistant(text: str, ts: float) -> dict | None:
    t = (text or "").strip()
    return {"role": "assistant", "text": t, "ts": ts} if t else None


def _blocks(role: str, content: Any, ts: float, raw_user: bool = False) -> list[dict]:
    """Claude / Cursor 风格的 content：字符串或 text / tool_use / tool_result 块"""
    if isinstance(content, str):
        m = _user(content, ts, raw_user) if role == "user" else _assistant(content, ts)
        return [m] if m else []
    out: list[dict] = []
    texts: list[str] = []
    for c in content or []:
        if not isinstance(c, dict):
            continue
        t = c.get("type")
        if t in ("text", "input_text", "output_text") and isinstance(c.get("text"), str):
            texts.append(c["text"])
        elif t in ("tool_use", "tool-call", "tool_call", "function_call"):
            out.append(tool_msg(c.get("name") or c.get("toolName") or "", c.get("input") or c.get("arguments") or c.get("args"), ts))
        elif t in ("tool_result", "tool-result"):
            if r := result_msg(c.get("content") or c.get("output"), ts):
                out.append(r)
    if texts:
        joined = "\n".join(texts)
        m = _user(joined, ts, raw_user) if role == "user" else _assistant(joined, ts)
        if m:
            out.insert(0, m)
    return out


def _meta(st: dict, **kv: Any) -> None:
    for k, v in kv.items():
        if v and not st.get(k):
            st[k] = str(v)


# ---------- 各家一行 ----------
def _dsh(o: dict, st: dict) -> list[dict]:
    """DSH（DeepSeek Harness）的会话事件流：一行一个事件 {type, seq, time(ms), data}。
    只取人打的字和模型回的话：user/message（data.content 是 text / image 块）与 assistant/message（data.message.content），
    system/message、request/*（整份请求头、上下文）、turn|step 边界的记账行一概不看。会话级信息在首行 type="session"（cwd / id）。"""
    t = o.get("type")
    data = o.get("data") if isinstance(o.get("data"), dict) else {}
    ts = iso(o.get("time"))
    if t == "session":
        _meta(st, sid=o.get("id"), cwd=o.get("cwd"))
        return []
    if t == "user/message":
        if (data.get("source") or {}).get("kind") == "subagent":  # 子 agent 的注入消息：不是人打的字
            return []
        m = _user(text_of(data.get("content")), ts)
        return [m] if m else []
    if t == "assistant/message":
        msg = data.get("message") if isinstance(data.get("message"), dict) else {}
        src = msg.get("source") if isinstance(msg.get("source"), dict) else {}
        _meta(st, model=msg.get("model") or src.get("model"))
        return _blocks("assistant", msg.get("content"), ts)
    if t == "tool/call":  # 一次工具调用：name + arguments（改代码的工具会额外给出 files / code）
        return [tool_msg(data.get("name") or "", data.get("arguments"), ts)]
    if t == "tool/result":  # 工具结果：只留前 RESULT_CAP 字
        msg = data.get("message") if isinstance(data.get("message"), dict) else {}
        r = result_msg(msg.get("content"), ts)
        return [r] if r else []
    return []


def _claude(o: dict, st: dict) -> list[dict]:
    t = o.get("type")
    if t not in ("user", "assistant") or o.get("isMeta") or o.get("isSidechain"):
        return []
    msg = o.get("message") if isinstance(o.get("message"), dict) else {}
    _meta(st, sid=o.get("sessionId"), cwd=o.get("cwd"), branch=o.get("gitBranch"), model=msg.get("model"))
    if o.get("entrypoint") == "sdk-cli":  # claude -p / SDK：别的程序或 agent 派出去的会话，不是人开的
        st.setdefault("spawned", "sdk")
    ts = iso(o.get("timestamp"))
    human = o.get("humanInput") if isinstance(o.get("humanInput"), dict) else None  # Qoder：人打的字单独放
    if t == "user" and human and isinstance(human.get("text"), str):
        m = _user(human["text"], ts)
        rest = [x for x in _blocks("user", msg.get("content"), ts) if x["role"] != "user"]
        return ([m] if m else []) + rest
    return _blocks(t, msg.get("content"), ts)


def _codex(o: dict, st: dict) -> list[dict]:
    t, p = o.get("type"), o.get("payload")
    if not isinstance(p, dict):
        return []
    ts = iso(o.get("timestamp"))
    if t == "session_meta":
        _meta(st, sid=p.get("id") or p.get("session_id"), cwd=p.get("cwd"), branch=(p.get("git") or {}).get("branch") if isinstance(p.get("git"), dict) else "")
        sub = (p.get("source") or {}).get("subagent") if isinstance(p.get("source"), dict) else None
        if isinstance(sub, dict):  # 子 agent 线程：归到父会话
            spawn = sub.get("thread_spawn") if isinstance(sub.get("thread_spawn"), dict) else {}
            st.setdefault("parent", str(spawn.get("parent_thread_id") or "?"))
        elif p.get("originator") == "codex_exec" or p.get("source") == "exec":  # codex exec：程序派出去的
            st.setdefault("spawned", "exec")
        return []
    if t == "turn_context":
        _meta(st, cwd=p.get("cwd"), model=p.get("model"))
        return []
    if t != "response_item":
        return []
    k = p.get("type")
    if k == "message":
        role = p.get("role")
        if role == "user":
            m = _user(text_of(p.get("content")), ts)
        elif role == "assistant":
            m = _assistant(text_of(p.get("content")), ts)
        else:
            m = None
        return [m] if m else []
    if k in ("function_call", "custom_tool_call"):
        return [tool_msg(p.get("name") or "", p.get("arguments") if k == "function_call" else p.get("input"), ts)]
    if k == "local_shell_call":
        return [tool_msg("shell", p.get("action"), ts)]
    if k in ("function_call_output", "custom_tool_call_output"):
        out = p.get("output")
        if isinstance(out, dict):
            out = out.get("content") or out.get("output")
        r = result_msg(out, ts)
        return [r] if r else []
    return []


def _cursor(o: dict, st: dict) -> list[dict]:
    role = o.get("role")
    if role not in ("user", "assistant"):
        return []
    msg = o.get("message") if isinstance(o.get("message"), dict) else {}
    return _blocks(role, msg.get("content"), iso(o.get("timestamp")), raw_user=True)


def _pi(o: dict, st: dict) -> list[dict]:
    t = o.get("type")
    if t == "session":
        _meta(st, sid=o.get("id"), cwd=o.get("cwd"))
        return []
    if t == "model_change":
        _meta(st, model=o.get("modelId"))
        return []
    if t != "message" or not isinstance(o.get("message"), dict):
        return _generic(o, st)
    m = o["message"]
    role, ts = m.get("role"), iso(o.get("timestamp") or m.get("timestamp"))
    if role in ("toolResult", "tool"):
        r = result_msg(m.get("content"), ts)
        return [r] if r else []
    if role not in ("user", "assistant"):
        return []
    out = _blocks(role, m.get("content"), ts)
    for c in m.get("content") if isinstance(m.get("content"), list) else []:
        if isinstance(c, dict) and c.get("type") == "toolCall":
            out.append(tool_msg(c.get("name") or "", c.get("arguments"), ts))
    return out


def _grok(o: dict, st: dict) -> list[dict]:
    t, ts = o.get("type"), iso(o.get("timestamp"))
    if t == "user":
        m = _user(text_of(o.get("content")), ts)
        return [m] if m else []
    if t == "assistant":
        _meta(st, model=o.get("model_id"))
        out = [m] if (m := _assistant(text_of(o.get("content")), ts)) else []
        for c in o.get("tool_calls") or []:
            if isinstance(c, dict):
                out.append(tool_msg(c.get("name") or "", c.get("arguments"), ts))
        return out
    if t == "tool_result":
        r = result_msg(o.get("content"), ts)
        return [r] if r else []
    return []


def _copilot(o: dict, st: dict) -> list[dict]:
    t, d, ts = o.get("type"), o.get("data") if isinstance(o.get("data"), dict) else {}, iso(o.get("timestamp"))
    if t == "session.start":
        _meta(st, sid=d.get("sessionId"))
    elif t == "session.model_change":
        _meta(st, model=d.get("newModel"))
    elif t == "user.message":
        m = _user(str(d.get("content") or d.get("transformedContent") or ""), ts)
        return [m] if m else []
    elif t == "assistant.message":
        out = [m] if (m := _assistant(str(d.get("content") or ""), ts)) else []
        for c in d.get("toolRequests") or []:
            if isinstance(c, dict):
                out.append(tool_msg(c.get("name") or "", c.get("arguments"), ts))
        return out
    elif t == "tool.execution_complete":
        r = result_msg((d.get("result") or {}).get("content") if isinstance(d.get("result"), dict) else d.get("result"), ts)
        return [r] if r else []
    return []


def _antigravity(o: dict, st: dict) -> list[dict]:
    t, ts = str(o.get("type") or ""), iso(o.get("timestamp") or o.get("created_at"))
    body = text_of(o.get("content") or o.get("text") or o.get("message") or "")
    if t == "USER_INPUT":
        m = _user(body, ts)
        return [m] if m else []
    if t == "PLANNER_RESPONSE" and str(o.get("source") or "MODEL") == "MODEL" and str(o.get("status") or "DONE") == "DONE":
        m = _assistant(body, ts)
        return [m] if m else []
    return []


def _kimi(o: dict, st: dict) -> list[dict]:
    t = o.get("type")
    if t == "context.append_message" and isinstance(o.get("message"), dict):
        m = o["message"]
        origin = m.get("origin") if isinstance(m.get("origin"), dict) else {}
        if m.get("role") == "user" and origin.get("kind") == "user":
            u = _user(text_of(m.get("content")), iso(o.get("timestamp")))
            return [u] if u else []
        return []
    if t == "content.part" and isinstance(o.get("part"), dict) and o["part"].get("type") == "text":
        st["_kimi_buf"] = str(st.get("_kimi_buf") or "") + str(o["part"].get("text") or "")
        return []
    if t == "step.end" and st.get("_kimi_buf"):
        m = _assistant(st.pop("_kimi_buf"), iso(o.get("timestamp")))
        return [m] if m else []
    return []


def _generic(o: dict, st: dict) -> list[dict]:
    msg = o.get("message") if isinstance(o.get("message"), dict) else o
    role = str(msg.get("role") or o.get("role") or o.get("type") or "").lower()
    ts = iso(o.get("timestamp") or msg.get("timestamp") or o.get("ts"))
    _meta(st, sid=o.get("sessionId") or o.get("session_id"), cwd=o.get("cwd"))
    if role in USER:
        return _blocks("user", msg.get("content") if "content" in msg else msg.get("text"), ts)
    if role in ASSISTANT:
        out = _blocks("assistant", msg.get("content") if "content" in msg else msg.get("text"), ts)
        for c in msg.get("tool_calls") or []:
            if isinstance(c, dict):
                f = c.get("function") if isinstance(c.get("function"), dict) else c
                out.append(tool_msg(f.get("name") or "", f.get("arguments") or f.get("input"), ts))
        return out
    if role in ("tool", "tool_result", "toolresult", "function"):
        r = result_msg(msg.get("content") or msg.get("output"), ts)
        return [r] if r else []
    return []


def workbuddy_text(obj: dict) -> str:
    role = obj.get("role")
    if obj.get("type") != "message" or role not in ("user", "assistant"):
        return ""
    provider = obj.get("providerData")
    if role == "user":
        for meta in (obj, provider):
            if not isinstance(meta, dict):
                continue
            if (meta.get("startsNewUserRequest", True) is not True or meta.get("isMeta")
                    or meta.get("isSubAgent") or meta.get("teammateMessage")
                    or meta.get("__codebuddyInteractionType") in ("notification", "schedule")
                    or meta.get("__codebuddyInitiator") == "agent"):
                return ""
    blocks = obj.get("content")
    if not isinstance(blocks, list):
        return ""
    kind = "input_text" if role == "user" else "output_text"
    return "\n".join(block["text"] for block in blocks if isinstance(block, dict)
                     and block.get("type") == kind and isinstance(block.get("text"), str)).strip()


WORKBUDDY_TYPES = ("message", "session-meta", "function_call", "function_call_result", "reasoning", "model-usage")


def _workbuddy(obj: dict, st: dict) -> list[dict]:
    if obj.get("type") not in WORKBUDDY_TYPES:
        return []
    provider = obj.get("providerData")
    _meta(st, sid=obj.get("sessionId"), cwd=obj.get("cwd"),
          model=provider.get("model") if isinstance(provider, dict) else None)
    stamp = obj.get("timestamp")
    if type(stamp) is not int or not 0 < stamp < 253402300800000 or obj["type"] == "session-meta":
        return []
    from ..annual_report.parsers.workbuddy import billing_event
    event = billing_event(obj, len(st.get("usage_rounds", ())))
    if event is not None:
        key, model, usage = event
        _meta(st, model=model)
        # 按原始顺序保留快照，跨批次和跨年都由同一 Ledger 在裁年后归并。
        data = None
        if usage is not None:
            data = [usage.input, usage.cached_input, usage.cache_write, usage.output, usage.reasoning,
                    usage.evidence.reported, usage.evidence.derived, usage.evidence.raw_input]
        st.setdefault("usage_rounds", []).append([stamp / 1000, key, model, data])
    text = workbuddy_text(obj)
    if not text:
        return []
    msg = (_user if obj["role"] == "user" else _assistant)(text, stamp / 1000)
    return [msg] if msg else []


LINE_PARSERS: dict[str, Callable[[dict, dict], list[dict]]] = {
    "workbuddy": _workbuddy,
    "claude": _claude, "qoder": _claude, "codebuddy": _claude, "droid": _claude,
    "codex": _codex, "cursor": _cursor, "pi": _pi, "openclaw": _pi, "grok": _grok, "copilot": _copilot,
    "antigravity": _antigravity, "kimi": _kimi, "muse": _generic, "dsh": _dsh,
}


# ---------- 客户端上传前的裁剪（agents.ingest.plan 下发） ----------
# Core 不在那台机器上时，客户端按这里的规则只上传解析器会用到的部分：keep 是几组「字段路径 → 允许的值」，一行满足其中一组就留（没有 keep = 全留）；
# drop 是解析器不看、又常常很大的顶层字段；cap_in 是工具结果所在的块（某个对象的 type 或 role 在 cap_in 里），块里的字符串截到 cap 字——
# 解析器对工具结果本来只取前 RESULT_CAP 字。用户和助手说的话、工具参数（含写入的代码）不截。
# 改了解析器读的字段要同步改这里：tests/test_agent_ingest_remote.py 用样本校验「裁剪后解析 == 原样解析」。
LINE_CAP = RESULT_CAP * 2  # 留余量：结果会先 strip，截在 RESULT_CAP+1 碰上空白就少了截断标记
_CLAUDE_KEEP = [{"type": ["user", "assistant"]}]
_BLOCK_RESULTS = ["tool_result", "tool-result"]
LINE_KEEP: dict[str, list[dict[str, list[str]]]] = {
    "workbuddy": [{"type": list(WORKBUDDY_TYPES)}],
    "claude": _CLAUDE_KEEP, "qoder": _CLAUDE_KEEP, "codebuddy": _CLAUDE_KEEP, "droid": _CLAUDE_KEEP,
    "codex": [{"type": ["session_meta", "turn_context"]},
              {"type": ["response_item"], "payload.type": ["message", "function_call", "custom_tool_call", "local_shell_call",
                                                           "function_call_output", "custom_tool_call_output"]}],
    "cursor": [{"role": ["user", "assistant"]}],
    "grok": [{"type": ["user", "assistant", "tool_result"]}],
    "copilot": [{"type": ["session.start", "session.model_change", "user.message", "assistant.message", "tool.execution_complete"]}],
    "antigravity": [{"type": ["USER_INPUT", "PLANNER_RESPONSE"]}],
    "kimi": [{"type": ["context.append_message", "content.part", "step.end"]}],
}
LINE_DROP: dict[str, list[str]] = {a: ["toolUseResult", "snapshot"] for a in ("claude", "qoder", "codebuddy", "droid")}
CAP_IN: dict[str, list[str]] = {
    **{a: _BLOCK_RESULTS for a in ("claude", "qoder", "codebuddy", "droid", "cursor")},
    "codex": ["function_call_output", "custom_tool_call_output"],
    "pi": ["toolResult", "tool"], "openclaw": ["toolResult", "tool"],
    "grok": ["tool_result"], "copilot": ["tool.execution_complete"],
}


def line_rules(agent: str) -> dict:
    return {"keep": LINE_KEEP.get(agent) or [], "drop": LINE_DROP.get(agent) or [], "cap_in": CAP_IN.get(agent) or [], "cap": LINE_CAP}


def _at(o: Any, path: str) -> Any:
    for k in path.split("."):
        if not isinstance(o, dict):
            return None
        o = o.get(k)
    return o


def _capped(o: Any, n: int, zones: list[str], inside: bool = False) -> Any:
    if isinstance(o, str):
        return o[:n] if inside and len(o) > n else o
    if isinstance(o, list):
        return [_capped(x, n, zones, inside) for x in o]
    if isinstance(o, dict):
        inside = inside or o.get("type") in zones or o.get("role") in zones
        return {k: _capped(v, n, zones, inside) for k, v in o.items()}
    return o


def trim_line(agent: str, obj: Any) -> Any | None:
    """客户端那一步的参考实现（Swift / TS 照这个写，测试也用它）：不要的行回 None，要的行去掉 drop 字段、工具结果块里的字符串截到 cap"""
    if not isinstance(obj, dict):
        return None
    rules = line_rules(agent)
    if rules["keep"] and not any(all(_at(obj, k) in vs for k, vs in g.items()) for g in rules["keep"]):
        return None
    return _capped({k: v for k, v in obj.items() if k not in rules["drop"]}, rules["cap"], rules["cap_in"])


def parse_line(agent: str, obj: Any, st: dict) -> list[dict]:
    if not isinstance(obj, dict):
        return []
    try:
        return LINE_PARSERS.get(agent, _generic)(obj, st)
    except (AttributeError, TypeError, ValueError):  # 一行字段形状不对就跳过，不影响整份
        return []


def parse_json_doc(agent: str, doc: Any, st: dict) -> list[dict]:
    """整份 JSON 的会话（Gemini chats、Hermes、Cline *.messages.json）：返回全部消息，调用方按下标增量"""
    if isinstance(doc, dict):
        _meta(st, sid=doc.get("sessionId") or doc.get("session_id") or doc.get("id"), cwd=doc.get("cwd") or doc.get("projectPath"),
              model=doc.get("model"))
        msgs = doc.get("messages") or doc.get("history") or []
    else:
        msgs = doc if isinstance(doc, list) else []
    out: list[dict] = []
    for m in msgs:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or m.get("type") or "").lower()
        ts = iso(m.get("timestamp") or m.get("ts"))
        content = m.get("content") if "content" in m else (m.get("parts") or m.get("text"))
        if role in USER:
            out.extend(_blocks("user", content, ts))
        elif role in ASSISTANT:
            out.extend(_blocks("assistant", content, ts))
            for c in m.get("tool_calls") or m.get("toolCalls") or []:
                if isinstance(c, dict):
                    f = c.get("function") if isinstance(c.get("function"), dict) else c
                    out.append(tool_msg(f.get("name") or "", f.get("arguments") or f.get("args"), ts))
        elif role == "tool":
            if r := result_msg(content, ts):
                out.append(r)
    return out


def grok_cwd(path: str) -> str:
    """Grok 把 cwd URL 编码成会话组目录名：<sessions>/<%2FUsers%2F…>/<id>/chat_history.jsonl"""
    parts = path.replace("\\", "/").split("/")
    return unquote(parts[-3]) if len(parts) >= 3 and "%2F" in parts[-3].upper() else ""


# ---------- 分段：一个用户回合（用户消息 + 之后的回复与工具）一段 ----------
def segment(st: dict, msgs: list[dict], *, seen_at: float) -> list[dict]:
    """喂进新消息，返回已经结束的段（下一条用户消息到来时上一段结束）；没结束的留在 st['pending']"""
    from ..mem.privacy_scope import resolve_path

    done: list[dict] = []
    pending = st.setdefault("pending", [])
    cwd = st.get("cwd")

    def canon(f: str) -> str:
        return resolve_path(f, cwd) or f

    def canon_list(vals: Any) -> list[str]:
        return list(dict.fromkeys(canon(f) for f in vals if isinstance(f, str) and f))

    if cwd:
        for key in ("files", "privacy_files"):
            vals = st.get(key)
            if isinstance(vals, list):
                st[key] = canon_list(vals)
        for m in pending:
            if not isinstance(m, dict):
                continue
            for key in ("files", "privacy_files"):
                vals = m.get(key)
                if isinstance(vals, list):
                    m[key] = canon_list(vals)
    files = st.get("files")
    if not isinstance(files, list):
        files = []
        st["files"] = files
    privacy_files = st.get("privacy_files")
    if not isinstance(privacy_files, list):
        privacy_files = []
    privacy_files = list(dict.fromkeys([*(f for f in privacy_files if isinstance(f, str)), *(f for f in files if isinstance(f, str))]))
    st["privacy_files"] = privacy_files
    seen_privacy = set(privacy_files)
    seen_files = set(f for f in files if isinstance(f, str))
    for m in msgs:
        if cwd:
            for key in ("files", "privacy_files"):
                vals = m.get(key)
                if isinstance(vals, list):
                    m[key] = canon_list(vals)
        if m["role"] == "user" and pending:
            done.append(_close(st))
            pending = st["pending"]
        if m["role"] == "user":
            st["seg"] = int(st.get("seg", -1)) + 1
            st["part"] = 0
            st["turns"] = int(st.get("turns", 0)) + 1
            st.setdefault("title", title(m["text"]))
        elif "seg" not in st:
            st["seg"] = 0
            st.setdefault("part", 0)
        pending.append(m)
        if m["role"] == "tool":
            tools = st.setdefault("tools", {})
            tools[m["tool"]] = tools.get(m["tool"], 0) + 1
            found = [*canon_list(m.get("files") or []), *canon_list(m.get("privacy_files") or [])]
            for f in found:
                if not isinstance(f, str) or not f:
                    continue
                if f not in seen_privacy:
                    privacy_files.append(f)
                    seen_privacy.add(f)
                if f not in seen_files and len(files) < 200:
                    files.append(f)
                    seen_files.add(f)
        ts = m.get("ts") or 0
        if ts:
            st["first_ts"] = min(float(st.get("first_ts") or ts), ts)
            if ts > float(st.get("last_ts") or 0):
                # 只在消息时间前进时记录它首次被采集的时刻。重复读取、收尾都不能把它推迟。
                st["last_ts"] = ts
                st["last_ts_seen_at"] = seen_at
    return done


def flush(st: dict) -> list[dict]:
    """会话结束 / 闲置够久：把没结束的段也交出去（同一回合之后再来内容算第 part+1 片）"""
    return [_close(st)] if st.get("pending") else []


def _close(st: dict) -> dict:
    seg = {"index": int(st.get("seg", 0)), "part": int(st.get("part", 0)), "msgs": st["pending"]}
    st["pending"] = []
    st["part"] = seg["part"] + 1
    return seg
