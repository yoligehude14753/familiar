# 段 → observation 行（C0-1 observations 表的形状）。会话全文含代码片段进 agent.transcript；
# 另给 C0-5 Summarizer 三类摘要候选：agent.intent（用户意图）、agent.project（项目与工具链，一个会话一条）、agent.code_change（代码变更）。
# content_hash = sha256(source|会话|kind|片序号|正文)：重读、重放、回填与 hook 同时到都不会重复。
from __future__ import annotations

import hashlib
import time
from typing import Any

from ..guard.credentials import redact_secrets
from ..mem.privacy_scope import SESSION_ENTITY, resolve_path
from .sources import NAMES

TRANSCRIPT_CAP = 32000  # 一条 observation 的正文上限；更长的段拆成多片，不截掉
KINDS = ("agent.transcript", "agent.intent", "agent.project", "agent.code_change", "agent.toolchain")


def redact(text: str) -> str:
    """会话里常见的密钥形状先抹掉（和邮件短信同一份规则：credentials.SECRET_PATTERNS）；进模型前 C0-5 还会再过 looks_secret"""
    return redact_secrets(text or "", "[redacted]")


def chash(*parts: Any) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8", "replace")).hexdigest()


def _line(m: dict) -> str:
    if m["role"] == "tool":
        head = f"[tool {m.get('tool')}]" + (f" {', '.join(m['files'])}" if m.get("files") else "")
        return f"{head}\n{m.get('text') or ''}"
    return f"[{m['role']}] {m.get('text') or ''}"


def _row(source: str, kind: str, text: str, ts: float, raw_ref: str, sid: str, entities: list[Any], part: Any,
         device_id: str | None, session_meta: dict | None) -> dict:
    text = redact(text)
    if session_meta and session_meta.get("paths_redacted"):
        raw_ref = session_meta["session_file"] + raw_ref[len(raw_ref.split("#", 1)[0]):]
    ents = ([session_meta] if session_meta else []) + [e for e in entities if e][:50]
    return {"source": source, "kind": kind, "observed_at": ts or time.time(), "text": text, "entities": ents,
            "raw_ref": raw_ref, "device_id": device_id, "content_hash": chash(source, sid, kind, part, text)}


def _session_meta(agent: str, st: dict, raw_ref: str, device_id: str | None, extra: list[str] | None = None) -> dict:
    """给每条派生观察带上完整会话隐私上下文：cwd、全量文件（不截断）、设备 / 来源 / 会话身份。
    Summarizer / 隐私范围只拿 observation 自身就足以判断整条会话是否受限。"""
    cwd = str(st.get("cwd") or "")
    vals: list[Any] = []
    for key in ("privacy_files", "files"):
        if isinstance(st.get(key), list):
            vals.extend(st[key])
    for m in st.get("pending") or []:
        if isinstance(m, dict):
            for key in ("files", "privacy_files"):
                if isinstance(m.get(key), list):
                    vals.extend(m[key])
    vals.extend(extra or [])
    files = list(dict.fromkeys(p for f in vals if isinstance(f, str) and f and (p := (resolve_path(f, cwd) or f))))
    sid = str(st.get("sid") or "")
    masked = st.get("masked_session_file")
    return {"type": SESSION_ENTITY, "value": sid or raw_ref or agent, "agent": agent, "sid": sid, "cwd": cwd,
            "device_id": device_id or "", "session_file": masked or raw_ref.split("#", 1)[0], "files": files,
            **({"paths_redacted": True} if masked else {})}


def _split(text: str, cap: int = TRANSCRIPT_CAP) -> list[str]:
    if len(text) <= cap:
        return [text]
    out, buf = [], ""
    for line in text.split("\n"):
        while len(line) > cap:
            if buf:
                out.append(buf)
                buf = ""
            out.append(line[:cap])
            line = line[cap:]
        if len(buf) + len(line) + 1 > cap:
            out.append(buf)
            buf = ""
        buf = f"{buf}\n{line}" if buf else line
    if buf:
        out.append(buf)
    return out


def segment_rows(agent: str, st: dict, seg: dict, raw_ref: str, mtime: float, device_id: str | None = None) -> list[dict]:
    source, sid, ws = f"agent:{agent}", str(st.get("sid") or ""), str(st.get("cwd") or "")
    msgs = seg["msgs"]
    ts = next((float(m["ts"]) for m in msgs if m.get("ts")), 0.0) or mtime
    ref = f"{raw_ref}#seg{seg['index']}.{seg['part']}"
    files = [f for m in msgs for f in (m.get("files") or [])]
    seg_files = [f for m in msgs for key in ("files", "privacy_files") for f in (m.get(key) or []) if isinstance(f, str)]
    meta = _session_meta(agent, st, raw_ref, device_id, seg_files)
    ents = [ws, *dict.fromkeys(files)]
    head = f"{NAMES.get(agent, agent)} · {ws or '未知目录'}" + (f" · 会话 {sid}" if sid else "")
    rows = []
    body = "\n\n".join(_line(m) for m in msgs)
    pieces = _split(body)
    for i, piece in enumerate(pieces):
        tag = f"{seg['index']}.{seg['part']}.{i}"
        rows.append(_row(source, "agent.transcript", f"{head}\n\n{piece}", ts, ref if len(pieces) == 1 else f"{ref}.{i}", sid, ents, tag,
                         device_id, meta))
    asks = [m["text"] for m in msgs if m["role"] == "user"]
    if asks:
        rows.append(_row(source, "agent.intent", f"{head}\n\n" + "\n\n".join(asks), ts, ref, sid,
                         [ws, {"type": "agent_turn", "value": sid or agent, "user_texts": [redact(a) for a in asks]}],
                         f"{seg['index']}.{seg['part']}", device_id, meta))
    edits = [m for m in msgs if m["role"] == "tool" and (m.get("files") or m.get("code"))]
    if edits:
        text = "\n\n".join(f"{', '.join(m.get('files') or ['(未标文件)'])} ← {m.get('tool')}\n{m.get('code') or m.get('text') or ''}" for m in edits)
        for i, piece in enumerate(_split(f"{head}\n\n{text}")):
            rows.append(_row(source, "agent.code_change", piece, ts, ref, sid, ents, f"{seg['index']}.{seg['part']}.{i}", device_id, meta))
    return rows


def project_row(agent: str, st: dict, raw_ref: str, mtime: float, device_id: str | None = None) -> dict | None:
    """一个会话一条「项目与工具链」：目录、分支、模型、标题、用到的工具和改过的文件"""
    if not st.get("turns") and not st.get("tools"):
        return None
    source, sid, ws = f"agent:{agent}", str(st.get("sid") or ""), str(st.get("cwd") or "")
    tools = sorted((st.get("tools") or {}).items(), key=lambda kv: -kv[1])
    lines = [f"agent：{NAMES.get(agent, agent)}", f"工作目录：{ws or '未知'}"]
    for key, label in (("branch", "分支"), ("model", "模型"), ("title", "第一句")):
        if st.get(key):
            lines.append(f"{label}：{st[key]}")
    lines.append(f"用户回合：{int(st.get('turns') or 0)}")
    if tools:
        lines.append("工具：" + "、".join(f"{k}×{v}" for k, v in tools[:30]))
    if st.get("files"):
        lines.append("改过的文件：" + "、".join(st["files"][:60]))
    text = "\n".join(lines)
    meta = _session_meta(agent, st, raw_ref, device_id)
    summary = {"type": "agent_session", "value": sid or agent, "model": redact(st.get("model") or ""),
               "turns": int(st.get("turns") or 0), "first_ts": st.get("first_ts"), "last_ts": st.get("last_ts")}
    return _row(source, "agent.project", text, float(st.get("last_ts") or mtime), raw_ref, sid,
                [ws, summary, *(st.get("files") or [])[:20]], "project", device_id, meta)
