# 其他 agent 会话解析器（C0 设计 §2.1 B、用户 §10 #4：全文含代码片段进 observations，摘要分三类）：
# Claude Code（~/.claude/projects/*/*.jsonl）、Codex（~/.codex/sessions/**/rollout-*.jsonl）、Cursor agent transcripts、通用 {role, content} 记录
# → 一次会话三条观察：kind=session_intent（用户亲手打的话，去掉 IDE 注入的上下文标签）、kind=session_project（项目目录、分支、用到的工具、
# 跑过的命令、涉及的语言）、kind=session_code（改了哪些文件 + 改动片段）。代码片段里的密钥由 observation() 统一抹掉。
# 用法：parse("/Users/me/.claude/projects/x/abc.jsonl", agent="claude_code") 或 parse({"records": [...], "agent": "codex", "session_id": "..."})
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Any

from . import clip, observation, stamp, tidy, to_epoch

INTENT_CHARS = 12000
CODE_CHARS = 16000
SNIPPET_CHARS = 1200
# IDE / CLI 注入、不是人打的整块标签（剥离后剩下的才算用户意图）
INJECTED = ("system-reminder", "system_reminder", "user_info", "attached_files", "environment_context", "user_instructions", "rules",
            "agent_skills", "available_skills", "agent_transcripts", "git_status", "open_and_recently_viewed_files", "project_layout",
            "timestamp", "system-communication", "local-command-stdout", "local-command-stderr", "local-command-caveat", "command-message",
            "ide_selection", "ide_opened_file", "ide_diagnostics", "image_files", "manually_attached_skills", "terminal_files_information",
            "always_applied_workspace_rules", "cursor_commands", "mcp_instructions", "dynamic_tool_catalog", "available_subagent_types")
UNWRAP = ("user_query", "command-args", "command-name", "user_message")
_BLOCK = re.compile(r"(?is)<(" + "|".join(re.escape(t) for t in INJECTED) + r")\b[^>]*>.*?</\1>")
_UNWRAP = re.compile(r"(?is)</?(?:" + "|".join(re.escape(t) for t in UNWRAP) + r")\b[^>]*>")
EDIT_TOOLS = {"edit", "multiedit", "write", "strreplace", "str_replace", "str_replace_editor", "str_replace_based_edit_tool", "create_file",
              "write_file", "apply_patch", "notebookedit", "editnotebook", "search_replace", "edit_file"}
SHELL_TOOLS = {"bash", "shell", "exec", "exec_command", "run_terminal_cmd", "local_shell", "terminal"}
_PATCH_FILE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", re.M)


def strip_injected(text: str) -> str:
    """去掉 IDE 注入的整块上下文（system-reminder、user_info、attached_files…），保留 <user_query> 里人打的字。"""
    return tidy(_UNWRAP.sub("", _BLOCK.sub("", text or "")))


def _records(raw: Any) -> tuple[list[dict], dict]:
    meta: dict = {}
    if isinstance(raw, dict):
        meta = {k: v for k, v in raw.items() if k != "records"}
        raw = raw.get("records") if "records" in raw else raw.get("path")
    if isinstance(raw, (str, Path)):
        p = Path(str(raw)).expanduser()
        meta.setdefault("path", p.as_posix())
        meta.setdefault("session_id", p.stem)
        recs = []
        with p.open(encoding="utf-8", errors="replace") as f:
            for ln in f:
                ln = ln.strip()
                if ln:
                    try:
                        v = json.loads(ln)
                    except ValueError:
                        continue
                    if isinstance(v, dict):
                        recs.append(v)
        return recs, meta
    return [r for r in raw or [] if isinstance(r, dict)], meta


def _blocks(content: Any) -> list[dict]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if isinstance(content, dict):
        return [content]
    return [b for b in content or [] if isinstance(b, dict)]


def _args(v: Any) -> dict:
    if isinstance(v, dict):
        return v
    if isinstance(v, str):
        try:
            x = json.loads(v)
            return x if isinstance(x, dict) else {"input": v}
        except ValueError:
            return {"input": v}
    return {}


def events(recs: list[dict]) -> tuple[list[dict], dict]:
    """各家格式 → 统一事件 [{role, text?, tool?, args?, ts}] + 会话元数据 {cwd, branch, started, model}。"""
    out, meta = [], {}
    for r in recs:
        ts = to_epoch(r.get("timestamp") or r.get("created_at") or r.get("time"))
        if ts:
            meta["started"] = min(meta.get("started") or ts, ts)
            meta["ended"] = max(meta.get("ended") or ts, ts)
        for k in ("cwd", "gitBranch"):
            if r.get(k):
                meta["cwd" if k == "cwd" else "branch"] = r[k]
        t = r.get("type")
        p = r.get("payload") if isinstance(r.get("payload"), dict) else None
        if t == "session_meta" and p:  # Codex
            meta["cwd"] = p.get("cwd") or meta.get("cwd")
            meta["branch"] = ((p.get("git") or {}).get("branch")) or meta.get("branch")
            continue
        if t == "turn_context" and p:
            meta["cwd"] = p.get("cwd") or meta.get("cwd")
            meta["model"] = p.get("model") or meta.get("model")
            continue
        if t == "response_item" and p:  # Codex
            pt = p.get("type")
            if pt == "message":
                for b in _blocks(p.get("content")):
                    if b.get("text"):
                        out.append({"role": p.get("role"), "text": b["text"], "ts": ts})
            elif pt in ("function_call", "custom_tool_call", "local_shell_call"):
                out.append({"role": "assistant", "tool": str(p.get("name") or pt), "args": _args(p.get("arguments") or p.get("input") or p.get("action")), "ts": ts})
            continue
        if t in ("event_msg", "summary", "file-history-snapshot"):
            continue
        msg = r.get("message") if isinstance(r.get("message"), dict) else r
        role = msg.get("role") or r.get("role") or t
        if role not in ("user", "assistant", "human"):
            continue
        if msg.get("model"):
            meta["model"] = msg["model"]
        for b in _blocks(msg.get("content") if "content" in msg else msg.get("text")):
            bt = b.get("type")
            if bt in ("text", "input_text", "output_text", None) and b.get("text"):
                out.append({"role": "user" if role == "human" else role, "text": b["text"], "ts": ts})
            elif bt == "tool_use":
                out.append({"role": "assistant", "tool": str(b.get("name") or ""), "args": _args(b.get("input")), "ts": ts})
    return out, meta


def _cmd(args: dict) -> str:
    c = args.get("command") or args.get("cmd") or args.get("input") or ""
    if isinstance(c, list):
        c = c[-1] if c and c[0] in ("bash", "sh", "zsh") else " ".join(map(str, c))
    return str(c).strip()


_SKIP_TOKENS = {"cd", "sudo", "env", "nice", "time", "exec", "lockf", "-n", "-t", "&&", "15", "7200"}


def _toolchain(cmd: str) -> list[str]:
    """命令里出现的工具：每段（&& ; |）取第一个不是 cd / nice / sudo / 变量赋值的词。"""
    out = []
    for seg in re.split(r"&&|\|\||;|\|", cmd):
        for tok in seg.strip().split():
            if tok in _SKIP_TOKENS or "=" in tok.split("/")[0] or tok.startswith("-") or tok.isdigit() or tok.startswith("/tmp"):
                continue
            out.append(PurePosixPath(tok).name)
            break
    return out


def _edit(tool: str, args: dict) -> list[tuple[str, str]]:
    """(文件, 改动片段)。apply_patch 按补丁里的 *** Update File 拆。"""
    if tool == "apply_patch" or (str(args.get("input") or "").startswith("*** Begin Patch")):
        patch = str(args.get("input") or args.get("patch") or "")
        return [(f.strip(), clip(patch, SNIPPET_CHARS)) for f in _PATCH_FILE.findall(patch)] or ([("（补丁）", clip(patch, SNIPPET_CHARS))] if patch else [])
    path = str(args.get("file_path") or args.get("path") or args.get("target_file") or args.get("notebook_path") or args.get("filename") or "")
    if not path:
        return []
    if args.get("edits"):
        snip = "\n".join(f"- {clip(str(e.get('old_string') or ''), 200)}\n+ {clip(str(e.get('new_string') or ''), 400)}" for e in args["edits"] if isinstance(e, dict))
    elif "new_string" in args or "new_str" in args:
        snip = f"- {clip(str(args.get('old_string') or args.get('old_str') or ''), 300)}\n+ {clip(str(args.get('new_string') or args.get('new_str') or ''), 800)}"
    else:
        snip = clip(str(args.get("content") or args.get("contents") or args.get("file_text") or args.get("new_source") or ""), SNIPPET_CHARS)
    return [(path, snip)]


def _rel(path: str, cwd: str) -> str:
    if cwd and path.startswith(cwd.rstrip("/") + "/"):
        return path[len(cwd.rstrip("/")) + 1:]
    return path


def parse(raw: Any, *, agent: str = "", tz=None) -> list[dict]:
    recs, meta0 = _records(raw)
    evs, meta = events(recs)
    meta = {**meta, **{k: v for k, v in meta0.items() if v and k not in ("records",)}}
    agent = agent or str(meta.get("agent") or "agent")
    sid = str(meta.get("session_id") or "")
    cwd = str(meta.get("cwd") or "")
    project = PurePosixPath(cwd).name if cwd else ""
    started, ended = meta.get("started"), meta.get("ended")
    head = f"{agent} 会话" + (f"（项目 {project}" + (f"，分支 {meta['branch']}" if meta.get("branch") else "") + "）" if project else "") + \
           (f"，{stamp(started, tz)} 开始" if started else "")
    said = []
    for e in evs:
        if e["role"] == "user" and e.get("text"):
            t = strip_injected(e["text"])
            if t and not t.startswith(("Caveat:", "[Request interrupted")):
                said.append(t)
    tools, cmds, chain, edits, langs = Counter(), [], Counter(), {}, Counter()
    for e in evs:
        if not e.get("tool"):
            continue
        name = e["tool"]
        low = name.lower().split(".")[-1].split("__")[-1]
        tools[name] += 1
        if low in SHELL_TOOLS or name == "local_shell_call":
            c = _cmd(e["args"])
            if c:
                cmds.append(clip(c.replace("\n", " "), 200))
                chain.update(_toolchain(c))
                if c.lstrip().startswith("apply_patch") or "*** Begin Patch" in c:
                    for f, s in _edit("apply_patch", {"input": c[c.find("*** Begin Patch"):]}):
                        edits.setdefault(f, []).append(s)
        elif low in EDIT_TOOLS:
            for f, s in _edit(low, e["args"]):
                edits.setdefault(f, []).append(s)
    for f in edits:
        ext = PurePosixPath(f).suffix.lower()
        if ext:
            langs[ext] += 1
    ents = ([{"type": "project", "value": project}] if project else []) + ([{"type": "app", "value": agent}])
    ref = f"file://{meta['path']}" if meta.get("path") else None
    out = []
    base = f"{agent}:{sid or (started or '')}"
    if said:
        text = head + f"\n用户在这次会话里说了 {len(said)} 段：\n" + "\n---\n".join(said)
        out.append(observation("session_intent", text, ended or started, ents, raw_ref=ref, dedup_key=f"intent:{base}:{len(said)}", max_chars=INTENT_CHARS))
    if tools or cwd:
        lines = [head]
        if cwd:
            lines.append(f"项目目录：{cwd}")
        if meta.get("model"):
            lines.append(f"模型：{meta['model']}")
        if tools:
            lines.append("用到的工具：" + "、".join(f"{n}×{c}" for n, c in tools.most_common(20)))
        if chain:
            lines.append("命令行工具：" + "、".join(f"{n}×{c}" for n, c in chain.most_common(20)))
        if langs:
            lines.append("改动涉及的文件类型：" + "、".join(f"{x}×{c}" for x, c in langs.most_common(10)))
        if cmds:
            lines.append("跑过的命令（前 30 条）：\n" + "\n".join(f"$ {c}" for c in cmds[:30]))
        out.append(observation("session_project", "\n".join(lines), ended or started, ents, raw_ref=ref, dedup_key=f"project:{base}:{sum(tools.values())}"))
    if edits:
        parts = [head + f"\n改了 {len(edits)} 个文件："]
        for f, snips in edits.items():
            parts.append(f"## {_rel(f, cwd)}（{len(snips)} 处）\n" + "\n".join(snips[:3]))
        out.append(observation("session_code", "\n".join(parts), ended or started,
                               ents + [{"type": "file", "value": _rel(f, cwd)} for f in list(edits)[:40]], raw_ref=ref,
                               dedup_key=f"code:{base}:{sum(len(v) for v in edits.values())}", max_chars=CODE_CHARS))
    return out
