# 不可变检查点（Group §2.2 抽象 5 / §4.2 T-123）：把「这一版当时看到了什么」冻成一份 JSON。
#
# 干什么：一次迭代的可复现性只靠这份快照——首轮指令、输入文件清单（path / sha256 / bytes / present）、
# 模型指纹、工具白名单、外部动作及其授权位。字段形状对齐 §3.2 `iterations.jsonl` 的 `checkpoint`，
# 所以同一份 dict 既能进账本又被 `group_core.schemas.validate_iteration` 接受。
#
# 两条硬规则：
#   1) 文件不在就记 `present: false`，**不抛**：当时挂着的底稿后来被删掉是常态，检查点要如实说「当时不在」，
#      而不是让整次入账失败。
#   2) 落了盘就不再原地改：`save_checkpoint()` 发现 `<it_id>.json` 已存在就原样返回，一个字都不写
#      （重跑要新证据就开新的 it_id / fork 线，历史不许被悄悄改写）。
#
# 用法：
#   from pam.iteration.checkpoint import build_checkpoint, save_checkpoint, load_checkpoint, checkpoint_sha
#   ck = build_checkpoint(session, inputs=["底稿/2025财务明细.xlsx"], model={"id": "m_default"},
#                         tools_allowed=["file.read"], external_actions=[{"kind": "web_search", "count": 2}],
#                         root=project_root)
#   save_checkpoint(project_root, "it_0007", ck)     # 已有则直接返回原文件，不覆盖
#   checkpoint_sha(ck)                               # 与磁盘上的 sha256 一致（doctor / 重跑预填用它比对）
#
# 依赖：pam.iteration.ledger 常量（摘要长度口径）、标准库。不读数据库、不发事件。
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from pam.base.oscompat import posix  # 路径归一只有一份
from pam.base.oscompat import safe_id  # 归档文件名安全字符只有一份
from pam.iteration.project_paths import rel_to_root  # 「记录里怎么存项目内路径」只有一份

CHECKPOINT_DIR = "checkpoints"
CHECKPOINT_SCHEMA = 1
PRESENT_FALSE = False

CHECKPOINT_FIELDS: tuple[str, ...] = ("id", "prompt", "inputs", "model", "tools_allowed", "external_actions")
"""§3.2 冻结的 6 个必填字段（顺序即落盘顺序，便于人工比对）。"""

EXTERNAL_KINDS: tuple[str, ...] = ("web_search", "web_fetch", "connector")
"""会离开这台机器的动作类别（渲染器按这三类写「外部检索 / 外部读取 / 外部接口」）。"""

PROMPT_MAX = 4000
"""首轮指令落盘上限（字）：再长就截断并标 `prompt_clipped`，别让检查点变成会话副本。"""


# ---------------------------------------------------------------- 小工具


def _now_iso(now: Callable[[], float] | None = None) -> str:
    ts = (now or time.time)()
    return _dt.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _get(source: Any, key: str, default: Any = None) -> Any:
    """会话既可能是 dict 也可能是带属性的对象（sessions 行 / SimpleNamespace），两种都认。"""
    if isinstance(source, Mapping):
        return source.get(key, default)
    return getattr(source, key, default)


# ---------------------------------------------------------------- 首轮指令


def first_prompt(session: Any) -> str:
    """取首轮指令：优先会话上已有的 prompt 字段，其次第一条 role=user 的消息正文。"""
    for key in ("prompt", "first_prompt", "instruction"):
        value = _get(session, key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    messages = _get(session, "messages") or []
    if isinstance(messages, Iterable) and not isinstance(messages, (str, bytes, Mapping)):
        for msg in messages:
            role = str(_get(msg, "role") or "")
            if role != "user":
                continue
            text = _get(msg, "content")
            if isinstance(text, str) and text.strip():
                return text.strip()
    title = _get(session, "title")
    return str(title).strip() if isinstance(title, str) else ""


# ---------------------------------------------------------------- inputs


def _resolve_root(root: str | os.PathLike[str] | None, session: Any) -> Path | None:
    """输入文件相对哪个目录：显式 root > 会话上的 root/project_root > None（只认绝对路径）。"""
    if root is not None:
        return Path(root)
    for key in ("root", "project_root"):
        value = _get(session, key)
        if value:
            return Path(str(value))
    context = _mapping(_get(session, "context"))
    for key in ("project_root", "root"):
        value = context.get(key)
        if value:
            return Path(str(value))
    return None


def input_entry(path: str, root: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """一个输入文件的事实：path / sha256 / bytes / present。文件不在就给 present=false，绝不抛。

    `sha` 与 `sha256` 是同一个值：§3.2 的字段名是 `sha`（`validate_iteration` 认它），
    任务书写的是 `sha256`；两个键都写，读的人用哪个都对得上。

    `path` 一律记**相对项目根**（L4 P1）：真实模型给的是本机绝对路径，照抄进检查点会让打包时的
    导出脱敏闸每次都命中自己的记录（见 `iteration/project_paths.py` 的文件头）。项目外的绝对路径
    原样保留——那才是真的外部依赖，该由导出闸拦。
    """
    rel = rel_to_root(path, root) if root is not None else posix(path)
    target = Path(posix(path))
    if root is not None and not target.is_absolute():
        target = Path(root) / posix(path)
    entry: dict[str, Any] = {"path": rel, "sha": "", "sha256": "", "bytes": None, "present": PRESENT_FALSE}
    try:
        if not target.is_file():
            return entry
        data = target.read_bytes()
    except OSError:
        return entry  # 权限 / 坏盘：当作「当时取不到」，照实记 present=false
    digest = _digest(data)
    return {"path": rel, "sha": digest, "sha256": digest, "bytes": len(data), "present": True}


def build_inputs(inputs: Iterable[Any] | None, root: str | os.PathLike[str] | None = None) -> list[dict[str, Any]]:
    """inputs 接受字符串或 `{path, ...}` 两种写法；重复路径只留第一条（顺序即用户挂载顺序）。"""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in inputs or ():
        if isinstance(item, Mapping):
            raw = item.get("path")
            if not isinstance(raw, str) or not raw.strip():
                raise ValueError(f"inputs 里每项都要有 path：{item!r}")
            path = raw
            explicit = item
        else:
            path = str(item or "")
            explicit = None
        if not path.strip():
            continue
        entry = input_entry(path, root)
        if isinstance(explicit, Mapping):
            # 调用方给了额外线索（例如它自己算过的 sha）就保留，但事实字段以磁盘为准
            for key, value in explicit.items():
                if key in entry and key not in ("path",):
                    continue
                entry.setdefault(key, value)
        if entry["path"] in seen:
            continue
        seen.add(entry["path"])
        out.append(entry)
    return out


# ---------------------------------------------------------------- model / tools / external_actions


def build_model(model: Any) -> dict[str, Any] | None:
    """模型指纹：{id, profile}。给 None 就是「不可知」（回填时常见），不编模型名。"""
    if model is None:
        return None
    if isinstance(model, str):
        return {"id": model.strip(), "profile": ""}
    src = _mapping(model)
    return {"id": str(src.get("id") or src.get("name") or "").strip(),
            "profile": str(src.get("profile") or "").strip()}


def build_tools(tools_allowed: Iterable[Any] | None) -> list[str]:
    """工具白名单：去空、去重、保序（白名单顺序不影响语义，但保序方便人工 diff）。"""
    out: list[str] = []
    for item in tools_allowed or ():
        name = str(item or "").strip()
        if name and name not in out:
            out.append(name)
    return out


def build_external_actions(actions: Iterable[Any] | None) -> list[dict[str, Any]]:
    """外部动作：kind 必填，count 非负整数，queries 字符串数组，authorized 缺省 False（未授权是默认假设）。"""
    out: list[dict[str, Any]] = []
    for item in actions or ():
        src = _mapping(item)
        kind = str(src.get("kind") or "").strip()
        if not kind:
            raise ValueError(f"external_actions 每项都要有 kind：{item!r}")
        try:
            count = int(src.get("count") or 0)
        except (TypeError, ValueError):
            count = 0
        queries = [str(q) for q in (src.get("queries") or []) if str(q).strip()]
        authorized = src.get("authorized")
        # 采集侧在写检查点之前就把 URL 查询串里的 token/key/secret 抹掉了，抹了几处记在这里给审计看
        # （0 处不写这个键：老检查点的形状保持一字不变）。
        try:
            redacted = max(0, int(src.get("redacted") or 0))
        except (TypeError, ValueError):
            redacted = 0
        out.append({
            "kind": kind,
            "count": max(0, count),
            "queries": queries,
            "authorized": bool(authorized) if authorized is not None else False,
            **({"redacted": redacted} if redacted else {}),
        })
    return out


# ---------------------------------------------------------------- 组装


def checkpoint_id(session: Any, inputs: Iterable[Mapping[str, Any]] | None = None) -> str:
    """检查点 id：由「会话 + 首轮指令 + 输入路径」决定，同一轮重算得到同一个 id（幂等的基础）。"""
    sid = str(_get(session, "session_id") or _get(session, "id") or "")
    paths = "\x1f".join(sorted(str(i.get("path") or "") for i in (inputs or ())))
    seed = f"{sid}\x1e{first_prompt(session)}\x1e{paths}"
    return "ck_" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]


def build_checkpoint(
    session: Any,
    *,
    inputs: Iterable[Any] | None = None,
    model: Any = None,  # default-ok: 模型信息只写进检查点给端上显示；不传=不记
    tools_allowed: Iterable[Any] | None = None,
    external_actions: Iterable[Any] | None = None,
    root: str | os.PathLike[str] | None = None,
    now: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """组装一份检查点 dict（字段顺序对齐 §3.2；不落盘，落盘交给 `save_checkpoint`）。

    `inputs` 空 → `inputs: []`（首个回合没有任何底稿是合法状态，Case 3 就是要看这个），不补假条目。
    """
    entries = build_inputs(inputs, _resolve_root(root, session))
    prompt = first_prompt(session)
    clipped = len(prompt) > PROMPT_MAX
    return {
        "id": checkpoint_id(session, entries),
        "prompt": prompt[:PROMPT_MAX],
        "inputs": entries,
        "model": build_model(model),
        "tools_allowed": build_tools(tools_allowed),
        "external_actions": build_external_actions(external_actions),
        # 下面两个是回执字段（不是 §3.2 必填项）：schema 校验会原样保留，重跑预填拿它比时间
        "session_id": str(_get(session, "session_id") or _get(session, "id") or ""),
        "built_at": _now_iso(now),
        **({"prompt_clipped": True} if clipped else {}),
    }


def canonical(checkpoint: Mapping[str, Any]) -> str:
    """规范化 JSON（键排序、无空格）：算指纹用，同一份内容永远得到同一串字节。"""
    return json.dumps(dict(checkpoint), ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def checkpoint_sha(checkpoint: Mapping[str, Any]) -> str:
    """检查点内容指纹（sha256 hex）。"""
    return _digest(canonical(checkpoint).encode("utf-8"))


# ---------------------------------------------------------------- 落盘（不可变）


def checkpoint_path(root: str | os.PathLike[str], it_id: str) -> Path:
    return Path(root) / ".familiar" / CHECKPOINT_DIR / f"{safe_id(it_id)}.json"


def load_checkpoint(root: str | os.PathLike[str], it_id: str) -> dict[str, Any] | None:
    """读回已落盘的检查点；没有或坏了返回 None（doctor 负责报 corrupt，这里不抛）。"""
    path = checkpoint_path(root, it_id)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def save_checkpoint(
    root: str | os.PathLike[str],
    it_id: str,
    checkpoint: Mapping[str, Any],
    *,
    now: Callable[[], float] | None = None,
) -> Path:
    """落盘 `<it_id>.json`。**已存在就原样返回**：检查点是历史证据，禁止原地改（重跑要新证据就开新 it_id）。"""
    path = checkpoint_path(root, it_id)
    if path.exists():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(dict(checkpoint), ensure_ascii=False, indent=2, sort_keys=True, default=str) + "\n"
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    try:
        data = payload.encode("utf-8")
        written = 0
        while written < len(data):
            written += os.write(fd, data[written:])
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)
    return path


def ensure_checkpoint(
    root: str | os.PathLike[str],
    it_id: str,
    build: Callable[[], Mapping[str, Any]],
) -> tuple[dict[str, Any], Path, bool]:
    """幂等入口：已存在就返回原内容 + 路径 + False（表示「没新写」）；否则调用 build 现算再落盘。

    返回 `(checkpoint, path, created)`。pipeline 用它保证同一 it_id 重跑不会改写历史。
    """
    existing = load_checkpoint(root, it_id)
    if existing is not None:
        return existing, checkpoint_path(root, it_id), False
    fresh = dict(build())
    return fresh, save_checkpoint(root, it_id, fresh), True


__all__ = [
    "CHECKPOINT_DIR",
    "CHECKPOINT_FIELDS",
    "CHECKPOINT_SCHEMA",
    "EXTERNAL_KINDS",
    "PROMPT_MAX",
    "build_checkpoint",
    "build_external_actions",
    "build_inputs",
    "build_model",
    "build_tools",
    "canonical",
    "checkpoint_id",
    "checkpoint_path",
    "checkpoint_sha",
    "ensure_checkpoint",
    "first_prompt",
    "input_entry",
    "load_checkpoint",
    "save_checkpoint",
]
