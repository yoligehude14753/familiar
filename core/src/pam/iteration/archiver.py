# 会话归档器（Group §2.2 抽象 3 第 4 阶段 / §4.2 T-121）：把一个会话的原文落成脱离 Familiar 也能纯文本阅读的 JSONL。
#
# 干什么（R-02 / R-06 的落地）：
#   1) 原文不摘要：`messages` 表逐行落成 `msg` / `tool` 行，最后一行是 `end`；首行 `meta` 写会话身份与分片号。
#   2) L3 只脱敏工具参数：工具入参里的凭据换成 `hsurr:<规则>` 替身（复用 `pam.share_sync.sensitive_gate`
#      的 `redact_tool_args`；那个模块还没落地时用本模块的最小键名规则兜底）。正文照原样落盘——
#      L2 正文命中是敏感闸的「阻断」裁决（拦下不入账；WP-02 之后不再有「降级 private」这一步），不是归档器该改写的。
#   3) 超 `BULK_BYTES` 自动分片：`sess_<id>.part1.jsonl` / `.part2.jsonl`…，每片自带 `meta` 首行与 `end`
#      末行并标注 `part: n/m`；单片不分时文件名就是 `sess_<id>.jsonl`。
#   4) 更新 `.familiar/sessions/index.json`（`id/it_id/visibility/summary/bytes` 五件套 + 分片与路径）。
#      索引里的 visibility 是 `sessions` 表 `context.visibility` 的**派生快照**（合法值只剩 `team` / `redacted`，
#      唯一读取口径是 chat.session_store.resolve_session_visibility）。访客只读端点（entry/shared_http）
#      与时间线（group_core/fixture_io）都按它判「正文要不要换占位」；单会话 Private 已下线（WP-02 / REV-03），
#      所以没有任何路径会把它改成 private。
#
# 用法：
#   from pam.iteration.archiver import archive_session, read_index
#   first = archive_session(db, "sess_20261211_02", project_root)       # Path，第一片
#   idx = read_index(project_root)["sessions"]["sess_20261211_02"]["bytes"]
#
# 依赖：`pam.store.db` 的 sessions / messages 两张只读表；`pam.share_sync.sensitive_gate`（可选，缺失即降级）；
#       只用标准库，不写数据库、不发事件（入账由 pipeline.py 的第 7 阶段做）。
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from ..base.oscompat import safe_id  # 归档文件名安全字符只有一份
from .project_paths import relativize_text, relativize_value  # 「记录里怎么存项目内路径」只有一份

ARCHIVE_SCHEMA = 1
"""归档文件自身的格式版本（`meta` 首行的 `schema`）。和 project.json 的 schema 是两件事。"""

SESSIONS_DIR = "sessions"
INDEX_NAME = "index.json"
BULK_BYTES = 8 << 20
"""单片上限（8 MiB）：与 `share_sync.bundle.BULK_BYTES` 同一口径，超了就按 `part n/m` 切开。"""

SUMMARY_MAX = 200
"""索引里的摘要上限（字）：索引是给人扫的目录，不是会话原文的替代品。"""

LINE_KINDS = ("meta", "msg", "tool", "end")

SECRET_ARG_KEYS: frozenset[str] = frozenset({
    "password", "passwd", "pwd", "passphrase", "secret", "token", "access_token", "refresh_token",
    "api_key", "apikey", "authorization", "cookie", "set-cookie", "private_key", "client_secret",
    "session_key", "bearer",
})
"""参数名本身就是凭据线索：值整体换成替身，键名保留（`share_sync.sensitive_gate.SECRET_ARG_KEYS` 的同一批）。"""

_SECRET_VALUE_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"sk-[A-Za-z0-9_\-]{8,}"), "openai_key"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "aws_key"),
    (re.compile(r"ghp_[A-Za-z0-9]{20,}"), "github_key"),
    (re.compile(r"xox[baprs]-[A-Za-z0-9\-]{10,}"), "slack_key"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "private_key"),
)
"""兜底用的值特征（敏感闸不在时）：只认最典型的几种，宁可漏也不乱改正文。"""

SURROGATE = "hsurr:"


# ---------------------------------------------------------------- 小工具


def _now(now: Callable[[], float] | None) -> float:
    return (now or time.time)()


def _iso(ts: Any, *, now: Callable[[], float] | None = None) -> str:
    """epoch 秒 / ISO 串 → 本地时区 ISO 串；解析不了就用「此刻」。"""
    if isinstance(ts, str) and ts:
        try:
            return _dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).isoformat(timespec="seconds")
        except ValueError:
            return _dt.datetime.fromtimestamp(_now(now)).astimezone().isoformat(timespec="seconds")
    try:
        value = float(ts)
    except (TypeError, ValueError):
        value = _now(now)
    return _dt.datetime.fromtimestamp(value).astimezone().isoformat(timespec="seconds")


def file_stem(session_id: str) -> str:
    """归档文件名主干：`sess_<id>`。会话号本身已经以 `sess_` 开头时不再叠一层（`sess_02.jsonl`）。"""
    sid = safe_id(session_id)
    return sid if sid.startswith("sess_") else f"sess_{sid}"


def _json_obj(raw: Any) -> Any:
    """库里的 TEXT 列 → Python 对象；坏 JSON 当空，不抛。"""
    if raw is None or raw == "":
        return None
    if isinstance(raw, (dict, list, int, float, bool)):
        return raw
    try:
        return json.loads(str(raw))
    except (ValueError, TypeError):
        return None


def _clip(text: Any, limit: int = SUMMARY_MAX) -> str:
    s = str(text or "").strip().replace("\r\n", "\n").replace("\n", " ")
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _encode(obj: Mapping[str, Any]) -> bytes:
    return (json.dumps(dict(obj), ensure_ascii=False, separators=(",", ":"), default=str) + "\n").encode("utf-8")


def _atomic_write(path: Path, data: bytes) -> Path:
    """tmp + fsync + os.replace：崩在半路也不会留半份归档。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    try:
        written = 0
        while written < len(data):
            written += os.write(fd, data[written:])
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)
    return path


def familiar_dir(project_root: str | os.PathLike[str]) -> Path:
    """项目元数据目录（`.familiar`）。"""
    return Path(project_root) / ".familiar"


def sessions_dir(project_root: str | os.PathLike[str]) -> Path:
    return familiar_dir(project_root) / SESSIONS_DIR


def index_path(project_root: str | os.PathLike[str]) -> Path:
    return sessions_dir(project_root) / INDEX_NAME


def archive_path(project_root: str | os.PathLike[str], session_id: str) -> Path:
    """会话归档的主文件（单片时就是它；分片时是第一片）。"""
    return sessions_dir(project_root) / f"{file_stem(session_id)}.jsonl"


# ---------------------------------------------------------------- L3 脱敏


def _shared_gate() -> Any:
    """`share_sync.sensitive_gate` 在就用它（R-06：只准有一份脱敏规则）；不在/半成品就返回 None。"""
    try:
        from pam.share_sync import sensitive_gate
    except Exception:  # noqa: BLE001  import 期的任何问题都退到本地兜底
        return None
    factory = getattr(sensitive_gate, "SensitiveGate", None)
    if not callable(factory):
        return None
    try:
        return factory()
    except Exception:  # noqa: BLE001  规则文件写坏了也不该让归档失败
        return None


def _minimal_redact(value: Any, path: str = "args") -> Any:
    """兜底脱敏：键名像凭据就整值换替身，字符串里命中值特征只换命中的那一段。"""
    if isinstance(value, Mapping):
        out: dict[Any, Any] = {}
        for key, item in value.items():
            k = str(key)
            if k.strip().lower() in SECRET_ARG_KEYS and isinstance(item, str) and item:
                out[key] = f"{SURROGATE}arg_{k.lower().replace('-', '_')}"
            else:
                out[key] = _minimal_redact(item, f"{path}.{k}")
        return out
    if isinstance(value, (list, tuple)):
        seq = [_minimal_redact(v, f"{path}[{i}]") for i, v in enumerate(value)]
        return tuple(seq) if isinstance(value, tuple) else seq
    if isinstance(value, str):
        out = value
        for rx, rule in _SECRET_VALUE_RULES:
            out = rx.sub(f"{SURROGATE}{rule}", out)
        return out
    return value


def redact_tool_args(args: Any, gate: Any = None) -> Any:
    """工具参数过 L3：优先共享敏感闸，缺失时走本模块最小规则。返回新对象，不改入参。"""
    g = gate if gate is not None else _shared_gate()
    if g is not None:
        fn = getattr(g, "redact_tool_args", None) or getattr(g, "redact_args", None)
        if callable(fn):
            try:
                return fn(args)
            except Exception:  # noqa: BLE001  闸自己炸了（规则写坏）：退到最小规则，别丢归档
                pass
    return _minimal_redact(args)


def _relativize_body(body: list[dict[str, Any]], project_root: str | os.PathLike[str]) -> list[dict[str, Any]]:
    """项目根前缀换成相对（只动 `text` 与工具 `args`）：正文照原样落盘的规矩不变，改的只是路径写法。"""
    out: list[dict[str, Any]] = []
    for row in body:
        item = dict(row)
        if isinstance(item.get("text"), str) and item["text"]:
            item["text"] = relativize_text(item["text"], project_root)
        if item.get("args") is not None:
            item["args"] = relativize_value(item["args"], project_root)
        out.append(item)
    return out


# ---------------------------------------------------------------- 读会话


def _load_session(db: Any, session_id: str) -> dict[str, Any]:
    row = db.one(
        "SELECT session_id, kind, title, parent_id, context, summary, created_at, updated_at"
        " FROM sessions WHERE session_id=?",
        (session_id,),
    )
    if row is None:
        raise ValueError(f"找不到这个会话：{session_id}")
    row = dict(row)
    row["context"] = _json_obj(row.get("context")) or {}
    return row


def _tool_calls(raw: Any) -> list[dict[str, Any]]:
    """`messages.tool_calls` → [{call_id, name, args}]；格式两种（function 包装 / 扁平）都认。"""
    data = _json_obj(raw)
    items = data if isinstance(data, list) else ([data] if isinstance(data, Mapping) else [])
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        fn = item.get("function") if isinstance(item.get("function"), Mapping) else item
        args = fn.get("arguments", fn.get("args", item.get("args")))
        if isinstance(args, str):
            parsed = _json_obj(args)
            args = parsed if parsed is not None else {"_raw": args}
        elif args is None:
            args = {}
        out.append({
            "call_id": str(item.get("id") or item.get("tool_call_id") or ""),
            "name": str(fn.get("name") or item.get("name") or ""),
            "args": args if isinstance(args, (dict, list)) else {"_value": args},
        })
    return out


def _messages(db: Any, session_id: str) -> list[dict[str, Any]]:
    rows = db.all(
        "SELECT message_id, role, content, tool_calls, tool_call_id, name, meta, created_at"
        " FROM messages WHERE session_id=? ORDER BY created_at, message_id",
        (session_id,),
    )
    return [dict(r) for r in rows]


def fold_messages(records: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """归档行 → 端上要的会话正文（`role` / `text` / `at`；工具调用是 `role=tool` + `tool{name,state,args,result}`）。

    只有一份折叠规则，成员端（`iteration/rpc.sessions_read`）与访客只读端点（`entry/shared_http`）都走这里，
    两边看同一段会话不该有两种字段。

    两种写法都认（同一个值域，都是 `meta` / `msg` / `tool` / `end`）：
    - 本模块写的 `{"kind": …}`；
    - 老归档与夹具写的 `{"t": …}`（`eval/team/README` §4.5、`cases/*/expected/.familiar/sessions/*.jsonl`）。
    工具行也认两种形态：`target=call` 带 `args` + `target=result` 带 `text`（本模块的分行写法），
    以及单行写全的 `{"t":"tool", "name", "args", "result_digest"}`（夹具写法）。
    """
    out: list[dict[str, Any]] = []
    for item in records:
        if not isinstance(item, Mapping):
            continue
        kind = str(item.get("kind") or item.get("t") or "")
        if kind == "msg":
            out.append({"role": str(item.get("role") or "user"), "text": item.get("text") or "",
                        "at": item.get("at")})
        elif kind == "tool":
            target = str(item.get("target") or "")
            tool: dict[str, Any] = {"name": str(item.get("name") or ""),
                                    "state": "done" if target == "result" else "call"}
            if item.get("args") is not None:
                tool["args"] = item["args"]
            if target == "result":
                tool["result"] = item.get("text")
            elif item.get("text"):
                tool["result"] = item.get("text")  # 单行写全的老归档：结果就在同一行
            out.append({"role": "tool", "text": "", "at": item.get("at"), "tool": tool})
    return out


# ---------------------------------------------------------------- 组行

def _meta_line(
    session: Mapping[str, Any],
    *,
    it_id: str | None,
    visibility: str,
    project_id: str | None,
    archived_at: str,
    messages: int,
    tools: int,
    redacted: int,
    part: str,
) -> dict[str, Any]:
    ctx = session.get("context") if isinstance(session.get("context"), Mapping) else {}
    return {
        "kind": "meta",
        "schema": ARCHIVE_SCHEMA,
        "session_id": str(session.get("session_id") or ""),
        "it_id": it_id,
        # 会话类型照抄库里的 kind / origin_kind，前端靠它区分主会话与旁聊
        "session_kind": str(session.get("kind") or ""),
        "origin_kind": str(ctx.get("origin_kind") or ""),
        "project_id": project_id,
        "member_id": ctx.get("member_id"),
        "visibility": visibility,
        "title": str(session.get("title") or ""),
        "summary": _clip(session.get("summary")),
        "created_at": _iso(session.get("created_at")),
        "updated_at": _iso(session.get("updated_at")),
        "archived_at": archived_at,
        "messages": messages,
        "tools": tools,
        "redacted": redacted,
        "part": part,
    }


def _end_line(
    session_id: str, *, it_id: str | None, visibility: str, messages: int, tools: int, body_bytes: int, part: str
) -> dict[str, Any]:
    return {
        "kind": "end",
        "session_id": session_id,
        "it_id": it_id,
        "visibility": visibility,
        "messages": messages,
        "tools": tools,
        "body_bytes": body_bytes,
        "part": part,
    }


def build_entries(
    db: Any,
    session_id: str,
    *,
    gate: Any = None,
    it_id: str | None = None,  # default-ok: 归档参数：缺省=这次归档还没有迭代号/项目号，写进 meta 时留空，事后 backfill 补
    visibility: str | None = None,
    project_id: str | None = None,  # default-ok: 归档参数：缺省=这次归档还没有迭代号/项目号，写进 meta 时留空，事后 backfill 补
    project_root: str | os.PathLike[str] | None = None,  # default-ok: 项目根：不传=不知道项目在哪，路径原样落（老调用方/夹具）
    now: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """把会话读成「待落盘的行」：返回 {session, meta 参数, body[], counters}。归档与单测共用这一层。

    `project_root` 给了就把**项目内**的绝对路径换成相对（L4 P1）：真实模型写文件时给的是本机绝对路径
    （`/home/ai/proj/交付物/结论.md`），原文照抄进归档会让打包时的导出脱敏闸每次都命中项目自己的记录。
    只动文本里的项目根前缀与整体是本项目文件的字符串，别人的路径（真的外部引用）原样留着。
    """
    session = _load_session(db, session_id)
    ctx = session["context"]
    vis = str(visibility or ctx.get("visibility") or "team")
    pid = project_id if project_id is not None else (ctx.get("project_id") or None)
    rows = _messages(db, session_id)
    resolved_gate = gate if gate is not None else _shared_gate()

    body: list[dict[str, Any]] = []
    tools = 0
    redacted = 0
    for msg in rows:
        at = _iso(msg.get("created_at"), now=now)
        role = str(msg.get("role") or "")
        text = msg.get("content") or ""
        meta = _json_obj(msg.get("meta"))
        base = {
            "message_id": str(msg.get("message_id") or ""),
            "at": at,
            "role": role,
        }
        if role == "tool":
            body.append({**base, "kind": "tool", "target": "result",
                         "call_id": str(msg.get("tool_call_id") or ""), "name": str(msg.get("name") or ""),
                         "text": text, **({"meta": meta} if isinstance(meta, Mapping) and meta else {})})
            tools += 1
        calls = _tool_calls(msg.get("tool_calls"))
        if text or not calls:
            body.append({**base, "kind": "msg", "text": text,
                         **({"call_id": str(msg.get("tool_call_id"))} if msg.get("tool_call_id") else {}),
                         **({"name": str(msg.get("name"))} if msg.get("name") else {}),
                         **({"meta": meta} if isinstance(meta, Mapping) and meta else {})})
        for call in calls:
            safe = redact_tool_args(call["args"], resolved_gate)
            if safe != call["args"]:
                redacted += 1
            body.append({**base, "kind": "tool", "target": "call", "call_id": call["call_id"],
                         "name": call["name"], "args": safe})
            tools += 1

    if project_root is not None:
        body = _relativize_body(body, project_root)

    return {
        "session": session,
        "it_id": it_id,
        "project_id": pid,
        "visibility": vis,
        "body": body,
        "messages": len(rows),
        "tools": tools,
        "redacted": redacted,
        "archived_at": _iso(_now(now)),
    }


def _split(body: list[dict[str, Any]], bulk_bytes: int, overhead: int) -> list[list[dict[str, Any]]]:
    """按字节切分：每片 [meta + 若干行 + end] 不超过 bulk_bytes；空会话也给一片。"""
    bulk = max(1024, int(bulk_bytes))
    parts: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    size = 0
    for item in body:
        need = len(_encode(item))
        if cur and size + need + overhead > bulk:
            parts.append(cur)
            cur, size = [], 0
        cur.append(item)
        size += need
    parts.append(cur)
    return parts


# ---------------------------------------------------------------- 索引


def _index_sessions(sessions: Any) -> dict[str, Any]:
    """`index.json` 的 `sessions` 段归一成 `{会话号: 条目}`；两种写法都认（老归档照旧读得出来）。

    - 字典（本模块 `archive_session` 写的形状）：原样用；
    - 数组（`eval/team/cases/*/expected/.familiar/sessions/index.json` 这类夹具、以及更早的写入方）：
      按条目里的 `id` / `session_id` 建成字典，条目本身不动。
    - 字典的值还能是裸字符串（只写了可见性，见 `group_core/fixture_io.index_entry` 的同一口径）：
      包成 `{"id": 会话号, "visibility": 值}`，不丢可见性。
    """
    if isinstance(sessions, Mapping):
        out: dict[str, Any] = {}
        for key, value in sessions.items():
            sid = str(key)
            if isinstance(value, Mapping):
                out[sid] = dict(value)
            elif isinstance(value, str) and value:
                out[sid] = {"id": sid, "visibility": value}
            else:
                out[sid] = {}
        return out
    if isinstance(sessions, (list, tuple)):
        out = {}
        for item in sessions:
            if not isinstance(item, Mapping):
                continue
            sid = str(item.get("id") or item.get("session_id") or "")
            if sid:
                out[sid] = dict(item)
        return out
    return {}


def read_index(project_root: str | os.PathLike[str]) -> dict[str, Any]:
    """读 `.familiar/sessions/index.json`；缺文件/坏 JSON 都给一份空索引，不抛。

    `sessions` 段一律归一成 `{会话号: 条目}` 字典（数组写法见 `_index_sessions`）：读它的人只认这一种形状，
    索引本身是派生快照，归一化不改变任何一条的真实值。
    """
    path = index_path(project_root)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict):
        data = {}
    data.setdefault("schema", ARCHIVE_SCHEMA)
    data["sessions"] = _index_sessions(data.get("sessions"))
    return data


def _write_index(project_root: str | os.PathLike[str], data: Mapping[str, Any]) -> Path:
    payload = (json.dumps(dict(data), ensure_ascii=False, indent=2, sort_keys=True, default=str) + "\n").encode("utf-8")
    return _atomic_write(index_path(project_root), payload)


def _index_entry(
    session: Mapping[str, Any], *, it_id: str | None, visibility: str, parts: list[str], size: int, archived_at: str
) -> dict[str, Any]:
    """索引一条：id / it_id / visibility / summary / bytes 五件套（§3.1），再加分片与路径。"""
    return {
        "id": str(session.get("session_id") or ""),
        "it_id": it_id,
        "visibility": visibility,
        "summary": _clip(session.get("summary")),
        "bytes": int(size),
        "title": str(session.get("title") or ""),
        "parts": parts,
        "path": parts[0] if parts else "",
        "archived_at": archived_at,
    }


# ---------------------------------------------------------------- 对外


def archive_session(
    db: Any,
    session_id: str,
    project_root: str | os.PathLike[str],
    *,
    it_id: str | None = None,  # default-ok: 归档参数：缺省=这次归档还没有迭代号/项目号，写进 meta 时留空，事后 backfill 补
    visibility: str | None = None,
    project_id: str | None = None,  # default-ok: 归档参数：缺省=这次归档还没有迭代号/项目号，写进 meta 时留空，事后 backfill 补
    bulk_bytes: int | None = None,
    gate: Any = None,
    now: Callable[[], float] | None = None,
) -> Path:
    """把一个会话的原文落到 `.familiar/sessions/sess_<id>.jsonl`（超限则分片）并更新索引。

    返回第一片文件的绝对路径。幂等：同一会话再归档一次就是覆盖同一批文件（旧的多余分片会被清掉）。
    """
    built = build_entries(db, session_id, gate=gate, it_id=it_id, visibility=visibility, project_id=project_id,
                          project_root=project_root, now=now)
    session = built["session"]
    body: list[dict[str, Any]] = built["body"]
    sid = file_stem(session_id)
    target_dir = sessions_dir(project_root)
    target_dir.mkdir(parents=True, exist_ok=True)

    bulk = int(bulk_bytes if bulk_bytes is not None else BULK_BYTES)
    overhead = len(_encode(_meta_line(session, it_id=it_id, visibility=built["visibility"], project_id=built["project_id"],
                                      archived_at=built["archived_at"], messages=built["messages"], tools=built["tools"],
                                      redacted=built["redacted"], part="99/99"))) + 256
    groups = _split(body, bulk, overhead)

    written: list[Path] = []
    for index, group in enumerate(groups, start=1):
        part_tag = f"{index}/{len(groups)}"
        name = f"{sid}.jsonl" if len(groups) == 1 else f"{sid}.part{index}.jsonl"
        lines = [
            _encode(_meta_line(session, it_id=it_id, visibility=built["visibility"], project_id=built["project_id"],
                               archived_at=built["archived_at"], messages=built["messages"], tools=built["tools"],
                               redacted=built["redacted"], part=part_tag)),
            *(_encode(row) for row in group),
            _encode(_end_line(str(session.get("session_id") or ""), it_id=it_id, visibility=built["visibility"],
                              messages=built["messages"], tools=built["tools"],
                              body_bytes=sum(len(_encode(r)) for r in group), part=part_tag)),
        ]
        written.append(_atomic_write(target_dir / name, b"".join(lines)))

    # 上一次归档留下的多余分片（这次变短了）：删掉，别让索引和磁盘各说一套
    keep = {p.name for p in written}
    for stale in target_dir.glob(f"{sid}.part*.jsonl"):
        if stale.name not in keep:
            try:
                stale.unlink()
            except OSError:
                pass

    rel_parts = [str(p.relative_to(Path(project_root))) for p in written]
    idx = read_index(project_root)
    idx["sessions"][str(session.get("session_id") or session_id)] = _index_entry(
        session, it_id=it_id, visibility=built["visibility"], parts=rel_parts,
        size=sum(p.stat().st_size for p in written), archived_at=built["archived_at"],
    )
    _write_index(project_root, idx)
    return written[0]


def archive_stats(project_root: str | os.PathLike[str], session_id: str) -> dict[str, Any]:
    """索引里这一条的快照；没有就空 dict（给 pipeline 的回执用，不抛）。"""
    return dict(read_index(project_root)["sessions"].get(session_id) or {})


def set_session_visibility(
    project_root: str | os.PathLike[str], session_id: str, visibility: str
) -> bool:
    """把索引里这一条的 visibility 改成新值；返回 True = 索引里有这条并已一致。

    可见性的真相只有一份（`sessions` 表 `context.visibility`，唯一读取口径是
    chat.session_store.resolve_session_visibility）；`.familiar/sessions/index.json` 是它的派生快照，
    读它的地方有两处：访客只读端点（entry/shared_http 的 `/s/`、`/f/` 判「正文要不要给」）与
    时间线/夹具（group_core/fixture_io 的 `index_entry`）。

    WP-02（REV-03）之后生产路径**没有调用方**（单会话 Private 已下线，没有「翻可见性」这个动作了）；
    留着它是为了：① 老项目里快照与 context 漂了时，迁移脚本能把快照刷齐；② `redacted` 标记要能落到快照上。
    新代码不要用它来表达权限 —— 权责在 project/policy + project/fence。

    幂等：值没变就不写盘。会话还没归档（索引里没有这条）返回 False —— 没有快照要同步，
    等它真被归档时 `archive_session` 会按当时的 context 写正确值。
    """
    vis = str(visibility)
    sid = str(session_id)
    if not index_path(project_root).is_file():
        return False
    idx = read_index(project_root)
    entry = idx["sessions"].get(sid)
    if not isinstance(entry, Mapping) or not entry:
        return False
    if str(entry.get("visibility") or "") == vis:
        return True
    idx["sessions"][sid] = {**dict(entry), "visibility": vis}
    _write_index(project_root, idx)
    return True


__all__ = [
    "ARCHIVE_SCHEMA",
    "BULK_BYTES",
    "INDEX_NAME",
    "LINE_KINDS",
    "SESSIONS_DIR",
    "SUMMARY_MAX",
    "archive_path",
    "archive_session",
    "archive_stats",
    "build_entries",
    "familiar_dir",
    "file_stem",
    "fold_messages",
    "index_path",
    "read_index",
    "redact_tool_args",
    "set_session_visibility",
    "sessions_dir",
]
