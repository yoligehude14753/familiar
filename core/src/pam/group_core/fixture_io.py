# Golden Case 夹具的最小运行环境（无 App / 无模型 / 无 HTTP）。
#
# 干什么：把 `eval/team/cases/<case>/project/` 这种「只给目录」的项目，接上真实的 Core 模块 ——
#   - `open_db(project_root)`：在临时目录开一个**真** sqlite（`pam.store.db.DB`），并让属主模块
#     （`pam.team.store` / `pam.project.service`）把 teams / members / audit_events / projects /
#     project_members / iterations / checkpoints / it_sessions / reviews / bundles /
#     sync_jobs / share_links 建齐。这里**不手写 DDL**：表结构只有一个属主，夹具层抄一份就会漂移。
#   - `load_sessions(project_root)`：读 `.familiar/sessions/*.jsonl` 成 dict 列表（含 meta / msg / tool 行）。
#   - `seed_db(db, sessions)`：把会话原文灌进 `sessions` / `messages` 两张表，于是
#     `pam.iteration.pipeline` 的阶段函数（`probe_filter` / `build_session_payload` /
#     `extract_external_actions` / `changed_paths_of`）能直接按 session_id 跑，不需要 App。
#   - `new_gate()`：按项目档案构造统一的敏感闸（`pam.share_sync.sensitive_gate.SensitiveGate`）。
#
# 铁律：只用标准库 + 仓内模块；不写死结论、不伪造 finding；夹具目录里的东西原样读，不修改输入。
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import shutil

from pam.base import oscompat
from pam.base.oscompat import posix  # 路径归一只有一份（fixture_entry 以 io.posix 引用）
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

FAM = ".familiar"
SESSIONS_DIR = f"{FAM}/sessions"
INDEX_NAME = "index.json"
LEDGER_REL = f"{FAM}/iterations.jsonl"
REVIEWS_DIR = f"{FAM}/reviews"
SHARE_DIR = f"{FAM}/share"
AUDIT_REL = f"{FAM}/audit_events.jsonl"
PROJECT_REL = f"{FAM}/project.json"

# 上下文发现：这些目录里的文件是「本回合挂进 Checkpoint 的资料」。交付物不在此列 ——
# 交付物是本回合的产出，不是输入（`rules_engine._is_material_input` 同一口径）。
CONTEXT_ROOTS: tuple[str, ...] = ("底稿", "参考", "logs", "data", "diff")
WRITE_TOOL_NAMES = frozenset({"write", "edit", "append", "patch", "create", "put", "save"})
READ_TOOL_NAMES = frozenset({"read", "open", "view", "cat"})


# ---------------------------------------------------------------- 基础 IO


def dumps_json(obj: Any) -> str:
    """稳定 JSON 文本：中文不转义、键排序、行尾换行（写盘与审计都用它）。"""
    return json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True, default=str) + "\n"


def load_json(path: str | os.PathLike[str], default: Any = None) -> Any:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path: str | os.PathLike[str], obj: Any) -> Path:
    """原子写 JSON（tmp + os.replace），父目录按需建。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(dumps_json(obj), encoding="utf-8")
    os.replace(tmp, target)
    return target


def read_jsonl(path: str | os.PathLike[str]) -> list[dict[str, Any]]:
    """读 JSONL：空行跳过，坏行跳过（账本与会话归档都靠这个容忍语义）。"""
    rows: list[dict[str, Any]] = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    rows.append(obj)
    except OSError:
        return rows
    return rows


def append_jsonl(path: str | os.PathLike[str], rows: Iterable[Mapping[str, Any]]) -> int:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = "".join(json.dumps(dict(r), ensure_ascii=False, sort_keys=True) + "\n" for r in rows)
    if not payload:
        return 0
    with open(target, "a", encoding="utf-8") as f:
        f.write(payload)
    return payload.count("\n")


_ISO_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[T ](\d{1,4}):(\d{2})(?::(\d{2}))?(.*)$")


def iso_at(value: Any) -> str:
    """把会话里的时间规整成 Core 的秒级 ISO；小时位写坏（`T010:52`、`T110:36`）时纠成 00-23。

    夹具里的会话时间是手写的，出现过 `2026-12-11T110:36:00+08:00` 这种笔误。账本 `at` 必须是合法
    ISO8601（schema 硬规则），所以这里先把小时位收敛到两位，再交给调用方；实在解析不了就原样返回。
    """
    if isinstance(value, (int, float)):
        return _dt.datetime.fromtimestamp(float(value)).astimezone().isoformat(timespec="seconds")
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return _dt.datetime.fromisoformat(text).isoformat(timespec="seconds")
    except ValueError:
        pass
    match = _ISO_RE.match(text)
    if match is None:
        return text
    date, hour, minute, second, tail = match.groups()
    hours = int(hour)
    if hours > 23:
        hours = int(hour[-2:]) if int(hour[-2:]) <= 23 else int(hour[-2:]) % 24
    return f"{date}T{hours:02d}:{minute}:{second or '00'}{tail or ''}"


def epoch_of(value: Any) -> float:
    """ISO 文本 → epoch 秒；写坏的按 `iso_at` 纠过再算。解析不了给 0（只影响排序，不参与业务判断）。"""
    try:
        return float(value) if isinstance(value, (int, float)) else _dt.datetime.fromisoformat(iso_at(value)).timestamp()
    except (TypeError, ValueError):
        return 0.0


def root_of(project_dir: Any = None, workdir: Any = None, project: Any = None, out_dir: Any = None) -> Path:
    """夹具入口的项目根：按 project_dir → workdir → project → out_dir 取第一个给了的（都没有就用当前目录）。"""
    for candidate in (project_dir, workdir, project, out_dir):
        if candidate:
            return Path(str(candidate))
    return Path(".")


# ---------------------------------------------------------------- 项目元数据


def project_meta(project_root: str | os.PathLike[str]) -> dict[str, Any]:
    """`.familiar/project.json` 原样读（缺文件给空 dict，不编项目名）。"""
    data = load_json(Path(project_root) / PROJECT_REL, {})
    return dict(data) if isinstance(data, Mapping) else {}


def project_id(project_root: str | os.PathLike[str]) -> str:
    meta = project_meta(project_root)
    pid = str(meta.get("project_id") or "").strip()
    return pid or "prj_fixture"


def review_profile(project_root: str | os.PathLike[str]) -> str:
    meta = project_meta(project_root)
    return str((meta.get("defaults") or {}).get("review_profile") or "default_reviewer")


def model_of(session: Mapping[str, Any]) -> dict[str, Any]:
    meta = session.get("meta") if isinstance(session.get("meta"), Mapping) else {}
    model = meta.get("model")
    return dict(model) if isinstance(model, Mapping) else {"id": "m_default", "profile": "default"}


# ---------------------------------------------------------------- 会话


def _session_files(root: Path) -> list[Path]:
    base = root / SESSIONS_DIR
    if not base.is_dir():
        return []
    return sorted(p for p in base.glob("sess_*.jsonl") if p.is_file())


def _index_order(root: Path) -> list[str]:
    """`.familiar/sessions/index.json` 的会话顺序（list 与 dict 两种写法都认）。"""
    raw = load_json(root / SESSIONS_DIR / INDEX_NAME, {})
    entries = raw.get("sessions") if isinstance(raw, Mapping) else raw
    out: list[str] = []
    if isinstance(entries, Mapping):
        entries = [{"id": k, **({"visibility": v} if isinstance(v, str) else {})} for k, v in entries.items()]
    if isinstance(entries, Sequence) and not isinstance(entries, (str, bytes)):
        for item in entries:
            if isinstance(item, Mapping):
                sid = item.get("id") or item.get("session_id")
                if sid:
                    out.append(str(sid))
    return out


def index_entry(project_root: str | os.PathLike[str], session_id: str) -> dict[str, Any]:
    """索引里这一条（可见性、摘要、bytes、it_id）；没有给空 dict。"""
    raw = load_json(Path(project_root) / SESSIONS_DIR / INDEX_NAME, {})
    entries = raw.get("sessions") if isinstance(raw, Mapping) else raw
    if isinstance(entries, Mapping):
        value = entries.get(session_id)
        return dict(value) if isinstance(value, Mapping) else ({"visibility": value} if value else {})
    for item in entries or ():
        if isinstance(item, Mapping) and str(item.get("id") or item.get("session_id") or "") == session_id:
            return dict(item)
    return {}


def load_sessions(project_root: str | os.PathLike[str]) -> list[dict[str, Any]]:
    """读 `.familiar/sessions/*.jsonl` 成 dict 列表（按 index.json 顺序，索引里没有的按文件名补在后面）。

    每一项都是一个**会话对象**：`session_id` / `meta`（第 1 行）/ `messages[]` / `tools[]` /
    `records[]`（原文所有行）/ `visibility` / `summary` / `bytes` / `path`。工具行同时进 messages
    与 tools：前者给敏感闸与归档看原文，后者给规则引擎按 `t == "tool"` 取调用记录。
    """
    root = Path(project_root)
    files = _session_files(root)
    by_id = {p.name[: -len(".jsonl")]: p for p in files}
    order = [sid for sid in _index_order(root) if sid in by_id]
    order += [sid for sid in sorted(by_id) if sid not in order]

    out: list[dict[str, Any]] = []
    for sid in order:
        path = by_id[sid]
        records = read_jsonl(path)
        meta = next((r for r in records if str(r.get("t") or r.get("kind") or "") == "meta"), {})
        entry = index_entry(root, sid)
        messages = [r for r in records if str(r.get("t") or "") == "msg"]
        tools = [r for r in records if str(r.get("t") or "") == "tool"]
        out.append({
            "session_id": sid,
            "path": str(path),
            "rel": posix(path.relative_to(root)),
            "meta": dict(meta),
            "records": records,
            "messages": messages,
            "tools": tools,
            "visibility": str(entry.get("visibility") or meta.get("visibility") or "team"),
            "summary": str(entry.get("summary") or meta.get("title") or ""),
            "it_id": entry.get("it_id"),
            "bytes": path.stat().st_size,
        })
    return out


def session_by_id(project_root: str | os.PathLike[str], session_id: str) -> dict[str, Any] | None:
    for item in load_sessions(project_root):
        if item["session_id"] == session_id:
            return item
    return None


def tool_paths(session: Mapping[str, Any]) -> list[str]:
    """会话里工具入参出现的文件落点（去重保序，跳过 `.familiar/`）。"""
    out: list[str] = []
    for tool in session.get("tools") or ():
        args = tool.get("args") if isinstance(tool.get("args"), Mapping) else {}
        for key in ("path", "file", "filename", "target", "files", "paths"):
            value = args.get(key)
            values = [value] if isinstance(value, str) else (list(value) if isinstance(value, (list, tuple)) else [])
            for item in values:
                rel = posix(item)
                if rel and not rel.startswith(FAM + "/") and rel not in out:
                    out.append(rel)
    return out


def _tool_verb(name: Any) -> str:
    lowered = str(name or "").strip().lower()
    for part in (".", "/", ":"):
        if part in lowered:
            lowered = lowered.rsplit(part, 1)[-1]
    return lowered


def written_paths(session: Mapping[str, Any]) -> list[str]:
    """本回合写过/改过的文件（按工具名的动词判：write/edit/append/patch/create…）。"""
    out: list[str] = []
    for tool in session.get("tools") or ():
        if _tool_verb(tool.get("name")) not in WRITE_TOOL_NAMES:
            continue
        args = tool.get("args") if isinstance(tool.get("args"), Mapping) else {}
        for key in ("path", "file", "filename", "target", "files", "paths"):
            value = args.get(key)
            values = [value] if isinstance(value, str) else (list(value) if isinstance(value, (list, tuple)) else [])
            for item in values:
                rel = posix(item)
                if rel and not rel.startswith(FAM + "/") and rel not in out:
                    out.append(rel)
    return out


def read_paths(session: Mapping[str, Any]) -> list[str]:
    """本回合读过的文件（file.read / open / cat…）。"""
    out: list[str] = []
    for tool in session.get("tools") or ():
        if _tool_verb(tool.get("name")) not in READ_TOOL_NAMES:
            continue
        args = tool.get("args") if isinstance(tool.get("args"), Mapping) else {}
        for key in ("path", "file", "filename", "target", "files", "paths"):
            value = args.get(key)
            values = [value] if isinstance(value, str) else (list(value) if isinstance(value, (list, tuple)) else [])
            for item in values:
                rel = posix(item)
                if rel and not rel.startswith(FAM + "/") and rel not in out:
                    out.append(rel)
    return out


def context_files(project_root: str | os.PathLike[str]) -> list[str]:
    """项目里的「资料底座」：底稿/ 参考/ logs/ data/ diff/ 下的文件（不含交付物）。"""
    root = Path(project_root)
    out: list[str] = []
    for name in CONTEXT_ROOTS:
        base = root / name
        if not base.is_dir():
            continue
        for path in sorted(p for p in base.rglob("*") if p.is_file()):
            out.append(posix(path.relative_to(root)))
    return out


def checkpoint_inputs(session: Mapping[str, Any], project_root: str | os.PathLike[str]) -> list[str]:
    """本回合真实挂进上下文的文件：读过的 + 资料底座 + （非研究类的）本轮交付物。

    口径按项目 `kind` 分流（研究类行研的底座必须是外部数据源，交付物是论证产物不是输入；其它项目
    的交付物是本轮可沿用的上下文，一并挂上）。项目没有任何底座的研究类项目（Case 3 的缺陷形态）
    会如实得到空清单 —— 这是要断言的形态，不补假条目。
    """
    root = Path(project_root)
    kind = str(project_meta(root).get("kind") or "").strip().lower()
    candidates = list(read_paths(session)) + context_files(root)
    if kind != "research":
        candidates += written_paths(session)
    out: list[str] = []
    for rel in candidates:
        if rel in out:
            continue
        if not (root / rel).is_file():
            continue
        out.append(rel)
    return out


# ---------------------------------------------------------------- 数据库


def open_db(project_root: str | os.PathLike[str] | None = None, *, db_path: str | os.PathLike[str] | None = None) -> Any:
    """开一个最小运行库：真 `pam.store.db.DB` + 属主模块的建表。

    `db_path` 不给就在临时目录建（一个进程/一次跑一份，跑完 `close_db` 收掉）。
    """
    from pam.store.db import DB  # 仓内的库封装，不是 App

    tmpdir: Path | None = None
    if db_path is not None:
        path = Path(db_path)
    else:
        base = Path(project_root) if project_root is not None else Path("fixture")
        tmpdir = Path(tempfile.mkdtemp(prefix="familiar-fixture-db-"))
        path = tmpdir / (f"{base.name or 'fixture'}.db")
    db = DB(path)
    db.fixture_tmpdir = tmpdir  # 临时库跟着 close_db 一起收，不落进项目目录
    _ensure_group_schema(db)
    return db


def _ensure_group_schema(db: Any) -> None:
    """让属主模块建团队/项目/账本/链接那批表（DDL 只有一份，夹具层不抄）。"""
    from pam.team import store as team_store

    team_store.ensure_schema(db)


def close_db(db: Any) -> None:
    """关库；临时库连目录一起删（项目目录里不留 sqlite/wal 残留）。"""
    try:
        closer = getattr(db, "close", None)
        if callable(closer):
            closer()
    except Exception:  # noqa: BLE001  关库失败不影响产出（临时目录会被收走）
        pass
    tmpdir = getattr(db, "fixture_tmpdir", None)
    if tmpdir:
        oscompat.rmtree(str(tmpdir), ignore_errors=True)


def seed_db(db: Any, sessions: Iterable[Mapping[str, Any]], *, project_id_value: str = "", member_id: str = "",  # default-ok: 夹具造 id：空串=让夹具按会话/目录自己生成
            seeder: Any = None) -> dict[str, int]:
    """把会话原文灌进 sessions / messages：pipeline 的阶段函数于是能按 session_id 跑。

    幂等：同一个 session_id 再灌一次就是覆盖同两行（ON CONFLICT DO UPDATE）。

    **写入由调用方注入 `seeder`**（要 `session_row(c, ...)` 与 `message_row(c, ...)` 两个函数，
    见 `core/tests/group/_seeder.py`）：`sessions` / `messages` 的属主是 `chat.session_store`，
    本模块写这两张表会被 `test_owner_ratchet` 判成越权（X20）。夹具要灌库就把测试侧的 seeder 传进来，
    生产模块里一行 INSERT 都不留。
    """
    if seeder is None:
        raise ValueError("seed_db 需要 seeder（core/tests/group/_seeder.py 的 session_row / message_row 别名）："
                         "sessions / messages 的写入口不属于本模块")
    n_sessions = n_messages = 0
    with db.write() as c:
        for session in sessions:
            meta = session.get("meta") if isinstance(session.get("meta"), Mapping) else {}
            sid = str(session.get("session_id") or "")
            if not sid:
                continue
            started = epoch_of(meta.get("started_at") or meta.get("created_at"))
            ended = epoch_of(meta.get("ended_at") or meta.get("updated_at")) or started
            ctx = {
                "project_id": project_id_value or None,
                "member_id": member_id or meta.get("owner"),
                "visibility": str(session.get("visibility") or "team"),
                "origin_kind": str(meta.get("origin_kind") or ""),
            }
            seeder.session_row(c, sid, kind=str(meta.get("kind") or "main"), title=str(meta.get("title") or ""),
                                    parent_id=meta.get("parent_id"), context=ctx,
                                    summary=str(session.get("summary") or ""), created_at=started, updated_at=ended)
            n_sessions += 1
            n_messages += _seed_messages(c, sid, session, started, seeder)
    return {"sessions": n_sessions, "messages": n_messages}


def _seed_messages(c: Any, sid: str, session: Mapping[str, Any], started: float, seeder: Any) -> int:
    """消息与工具行都进 messages：工具行用 `tool_calls` 承载（pipeline 与规则引擎都认这个形状）。"""
    records = list(session.get("records") or [])
    seq_no = 0
    written = 0
    for row in records:
        kind = str(row.get("t") or "")
        if kind not in ("msg", "tool"):
            continue
        seq_no += 1
        seq = row.get("seq")
        seq = int(seq) if isinstance(seq, int) else seq_no
        at = epoch_of(row.get("at")) or (started + seq)
        message_id = f"{sid}_m{seq:03d}"
        if kind == "tool":
            calls = [{"name": str(row.get("name") or ""), "args": row.get("args") if isinstance(row.get("args"), Mapping) else {}}]
            seeder.message_row(c, message_id, sid, role="tool", content="", tool_calls=calls,
                                    name=str(row.get("name") or ""), created_at=at)
        else:
            seeder.message_row(c, message_id, sid, role=str(row.get("role") or "user"),
                                    content=str(row.get("text") or ""), created_at=at)
        written += 1
    return written


# ---------------------------------------------------------------- 敏感闸


def gate_rules() -> dict[str, Any]:
    """项目敏感档案 `default_v1-cred`：**高置信凭据**阻断（密钥/口令/私钥/令牌），环境信息不阻断。

    与 `sensitive_gate.DEFAULT_TEXT_RULES` 的唯一差别是去掉 `internal_ip`：内网地址在排错会话与运行日志里
    到处都有，把它当阻断项会让「排错记录」这类正常会话整体不可分享；凭据才是真正需要降级 private 的东西。
    规则表本身还是从闸模块取（不复制正则），只按档案筛。
    """
    from pam.share_sync.sensitive_gate import DEFAULT_PATH_RULES, DEFAULT_TEXT_RULES

    text = [r for r in DEFAULT_TEXT_RULES if r.get("rule") != "internal_ip"]
    path = [{"rule": rule, "pattern": glob} for rule, glob in DEFAULT_PATH_RULES]
    return {"replace": True, "path": path, "text": list(text), "args": list(text)}


def new_gate() -> Any:
    from pam.share_sync.sensitive_gate import SensitiveGate

    return SensitiveGate(rules=gate_rules())


def gate_callback(project_root: str | os.PathLike[str] | None = None) -> Any:
    """给 `pipeline.run_gate` 用的回调：按项目档案扫一遍，返回 `{blocked, verdict, receipt}`。"""
    del project_root  # 档案当前只有一份；留着参数是为了将来按 kind 换档案

    def _gate(payload: Mapping[str, Any]) -> dict[str, Any]:
        gate = new_gate()
        for item in payload.get("texts") or ():
            gate.scan_text(str(item.get("text") or ""), str(item.get("path") or ""))
        for rel in payload.get("paths") or ():
            gate.scan_path(str(rel))
        verdict = gate.verdict()
        return {"blocked": verdict == "block", "verdict": verdict, "receipt": gate.receipt()}

    return _gate


def audit_row(entry: Mapping[str, Any], *, session_id: str, project_id_value: str, team_id: str = "",  # default-ok: 夹具写审计行时的团队号：空=夹具默认团队
              action: str = "session.sensitive_blocked", at: str = "") -> dict[str, Any]:
    """`audit_events.jsonl` 一行：拦截动作 + 规则名 + 文件/行号（§5.3 要求的字段）。

    WP-02：动作名改成 `session.sensitive_blocked` —— 命中凭据只拦下不入账，
    旧的「命中即自动改成私有的状态机」已整体下线（REV-03），审计里也不再出现那个动作名。"""
    files = [f for f in (entry.get("files") or []) if isinstance(f, Mapping)]
    first = files[0] if files else {}
    quote = ""
    for hit in entry.get("hits") or ():
        if isinstance(hit, Mapping) and str(hit.get("rule") or "") == str(first.get("rule") or ""):
            quote = str(hit.get("quote") or "")
            break
    return {
        "event_id": f"ae_{session_id}_{(first.get('rule') or 'gate')}",
        "team_id": team_id,
        "project_id": project_id_value,
        "at": at or _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "actor": "system",
        "action": action,
        "session_id": session_id,
        "path": str(first.get("path") or ""),
        "line": int(first.get("line") or 0),
        "rule": str(first.get("rule") or ""),
        "layer": str(first.get("layer") or ""),
        "matched": quote,
        "reason": f"会话内容命中高置信凭据规则（{first.get('rule') or '未命名规则'}），拦下并停止入账",
    }


def write_audit(project_root: str | os.PathLike[str], rows: Sequence[Mapping[str, Any]], *, replace: bool = False) -> Path:
    """写 `.familiar/audit_events.jsonl`（按 event_id 去重，重复跑不会长出重复行）。"""
    path = Path(project_root) / AUDIT_REL
    existing: list[dict[str, Any]] = [] if replace else read_jsonl(path)
    seen = {str(r.get("event_id") or "") for r in existing}
    fresh = [dict(r) for r in rows if str(r.get("event_id") or "") not in seen]
    if fresh:
        path.parent.mkdir(parents=True, exist_ok=True)
        if replace and not existing:
            path.write_text("", encoding="utf-8")
        append_jsonl(path, fresh)
    return path


def read_audit(project_root: str | os.PathLike[str]) -> list[dict[str, Any]]:
    return read_jsonl(Path(project_root) / AUDIT_REL)


__all__ = [
    "AUDIT_REL", "CONTEXT_ROOTS", "FAM", "INDEX_NAME", "LEDGER_REL", "PROJECT_REL", "READ_TOOL_NAMES",
    "REVIEWS_DIR", "SESSIONS_DIR", "SHARE_DIR", "WRITE_TOOL_NAMES",
    "append_jsonl", "audit_row", "checkpoint_inputs", "close_db", "context_files", "dumps_json",
    "epoch_of", "gate_callback", "gate_rules", "index_entry", "iso_at", "load_json", "load_sessions",
    "model_of", "new_gate", "open_db", "posix", "project_id", "project_meta", "read_audit", "read_jsonl",
    "read_paths", "review_profile", "seed_db", "session_by_id", "tool_paths", "write_audit", "write_json",
    "written_paths",
]
