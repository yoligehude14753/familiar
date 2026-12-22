# 检视任务流（Group §2.2 契约 B / WP-03）：`.familiar/reviews/jobs.jsonl` + `.familiar/reviews/<review_id>/review.json`。
#
# 为什么单开一股流：交付账本 `iterations.jsonl` 只记**真实版本演进**（seq 严格递增、单写者锁、fsync），
# 而检视的排队 / 在跑 / 失败 / 取消 / 超时都只是**过程状态**——它们既不产生新版本，也不该消耗账本 seq，
# 更不该在账本里留空壳行。所以本模块的每一次状态迁移只往 `jobs.jsonl` 追加一行，结论正文落到
# `<review_id>/review.json`（+ 同源 `report.md`），`iterations.jsonl` 一个字节都不动。
# 本模块**不 import** `pam.iteration.ledger`，也不写任何 `iterations.jsonl`：物理上没有回写账本的路径。
#
# 事件式追加：同一条检视的每次迁移各占一行（queued → running → done/failed/cancelled/timeout），
# 读的时候按 `job_seq` 折叠出最新状态。好处是「谁在什么时候取消的」天然留痕，且不需要原地改文件。
#
# jobs.jsonl 一行的字段（冻结）：
#   review_id    检视号（`rv_<it>_<UTC 时间戳>_<6 位随机>`，同一迭代跑两次就是两个号）
#   project_id   项目号
#   it_id        被检视的迭代号（渲染期按它对账本左连）
#   profile      检视档名（default_reviewer / 团队自定义）
#   status       queued | running | done | failed | cancelled | timeout
#   at           ISO 时间（本条迁移发生的时刻）
#   job_seq      本文件内的单调序号（**不是账本 seq**，只用于折叠顺序与排障）
#   by           发起人 member_id（可空）
#   model        检视用的模型指纹（可空）
#   verdict      done 时的结论：pass | suspect | fail
#   score        done 时的分数（0..1）
#   blockers     done 时的阻断项条数（findings[].severity == "blocker"）
#   files        done 时的落盘位置 `{review, report}`（仓库相对路径）
#   error        failed / timeout 时的 `{code, detail}`（detail 截断，不写堆栈原文）
#   reason       cancelled 时的原因词
#
# `review.json` 正文不是这里拼的：`pam.review.report.build_review()` 是唯一出口，本模块只负责
# 把它落到 `<review_id>/` 并同步报告 Markdown（同一份结论，不重算）。
#
# 用法：
#   job = enqueue(root, project_id="prj_1", it_id="it_0001", profile="default_reviewer")
#   mark_running(root, job["review_id"])
#   mark_done(root, job["review_id"], review, model_timeout="")   # 落 <review_id>/{review.json,report.md}
#   latest_done_by_it(root)                            # {it_id: 最新一条 done}：渲染期 Join 用
#   review_for_it(root, "it_0001")                     # (review_id, review.json 原文)
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import secrets
import threading
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from .report import write_review_files

REVIEWS_DIR = ".familiar/reviews"
JOBS_NAME = "jobs.jsonl"
REVIEW_NAME = "review.json"
REPORT_NAME = "report.md"
STATUSES: tuple[str, ...] = ("queued", "running", "done", "failed", "cancelled", "timeout")
PENDING: frozenset[str] = frozenset({"queued", "running"})
"""还活着、可以被取消的两个状态（其余都是终态，取消回 already_finished）。"""
BAD_RAW_KEEP = 200
DETAIL_MAX = 300
"""error.detail 的硬上限：故障原因给人看，堆栈原文留在日志里，不写进任务流。"""
_ID_SAFE = re.compile(r"[^A-Za-z0-9_.:-]")
_GUARD = threading.Lock()
_GUARDS: dict[str, threading.RLock] = {}


# ---------------------------------------------------------------- 路径与小工具


def reviews_dir(root: str | os.PathLike[str]) -> Path:
    """`<project>/.familiar/reviews`：检视流的总目录（jobs.jsonl 与各 review_id 子目录并列）。"""
    return Path(root) / REVIEWS_DIR


def jobs_path(root: str | os.PathLike[str]) -> Path:
    """`<project>/.familiar/reviews/jobs.jsonl`：状态迁移的唯一追加点。"""
    return reviews_dir(root) / JOBS_NAME


def job_dir(root: str | os.PathLike[str], review_id: str) -> Path:
    """`<project>/.familiar/reviews/<review_id>/`：这一条检视的 review.json + report.md 所在。"""
    return reviews_dir(root) / _safe_id(review_id)


def _safe_id(value: str) -> str:
    """目录名只留安全字符（review_id 是自家生成的，防的是外部传进来的怪字符串）。"""
    cleaned = _ID_SAFE.sub("_", str(value or ""))
    return cleaned or "rv_unknown"


def _now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _clip(text: Any, limit: int = DETAIL_MAX) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def new_review_id(it_id: str, *, at: str | None = None) -> str:
    """生成检视号：`rv_<it>_<UTC 时间戳>_<6 位 hex>`。同一迭代跑两次必然不同号。"""
    stamp = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%S")
    if isinstance(at, str) and at:
        try:
            stamp = _dt.datetime.fromisoformat(at).astimezone(_dt.timezone.utc).strftime("%Y%m%dT%H%M%S")
        except ValueError:
            pass
    return f"rv_{_safe_id(it_id)}_{stamp}_{secrets.token_hex(3)}"


def _guard(path: Path) -> threading.RLock:
    """同一进程内同一份 jobs.jsonl 的可重入串行锁（跨进程靠 O_APPEND 的整行单次写）。"""
    key = str(path.resolve())
    with _GUARD:
        lock = _GUARDS.get(key)
        if lock is None:
            lock = threading.RLock()
            _GUARDS[key] = lock
        return lock


# ---------------------------------------------------------------- 追加（唯一写入口）


def _normalize(row: Mapping[str, Any]) -> dict[str, Any]:
    """一条 jobs.jsonl 行的规范化：review_id / project_id / it_id / status 是硬字段。"""
    if not isinstance(row, Mapping):
        raise ValueError(f"job 行必须是 dict，收到 {type(row).__name__}")
    out = dict(row)
    for key in ("review_id", "project_id", "it_id", "status"):
        value = out.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"job 行缺 {key}")
    status = str(out["status"]).strip()
    if status not in STATUSES:
        raise ValueError(f"job 行的 status 必须是 {list(STATUSES)} 之一，收到 {status!r}")
    out["status"] = status
    out["at"] = str(out.get("at") or _now_iso())
    if out.get("error") is not None:
        err = out["error"]
        if not isinstance(err, Mapping):
            raise ValueError("job 行的 error 必须是 {code, detail}")
        out["error"] = {"code": str(err.get("code") or "review_failed"), "detail": _clip(err.get("detail"))}
    return out


def _last_newline(fd: int) -> bool:
    """文件尾是不是换行：上一轮崩在半行里时先补一个换行，别让两次写入粘成一行。"""
    size = os.lseek(fd, 0, os.SEEK_END)
    if size <= 0:
        return True
    return os.pread(fd, 1, size - 1) == b"\n"


def _next_seq(path: Path) -> int:
    """本文件内的下一个 job_seq（与账本 seq 无关，只用于折叠顺序）。"""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return 1
    top = 0
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        value = obj.get("job_seq")
        if isinstance(value, int) and not isinstance(value, bool) and value > top:
            top = value
    return top + 1


def append_job(root: str | os.PathLike[str], row: Mapping[str, Any]) -> dict[str, Any]:
    """追加一条状态迁移，返回写进盘里的这一行（含 job_seq）。整行一次写入 + fsync。"""
    rec = _normalize(row)
    path = jobs_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _guard(path):
        rec["job_seq"] = _next_seq(path)
        line = json.dumps(rec, ensure_ascii=False, separators=(",", ":"), default=str) + "\n"
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o644)
        try:
            prefix = "" if _last_newline(fd) else "\n"
            data = (prefix + line).encode("utf-8")
            written = 0
            while written < len(data):
                written += os.write(fd, data[written:])
            os.fsync(fd)
        finally:
            os.close(fd)
    return rec


# ---------------------------------------------------------------- 读回与折叠


def read_jobs(root: str | os.PathLike[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """读回任务流：返回 (合法行, 坏行)。坏行（截断 / 非 JSON / 非对象 / status 不认识）跳过不抛。"""
    path = jobs_path(root)
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return [], []
    except OSError as exc:
        return [], [{"line": 0, "raw": "", "error": f"read_failed: {exc}"}]
    rows: list[dict[str, Any]] = []
    bad: list[dict[str, Any]] = []
    for lineno, line in enumerate(raw.split("\n"), start=1):
        text = line.strip()
        if not text:
            continue
        try:
            obj = json.loads(text)
        except (ValueError, RecursionError) as exc:
            bad.append({"line": lineno, "raw": text[:BAD_RAW_KEEP], "error": f"json: {exc}"})
            continue
        if not isinstance(obj, dict):
            bad.append({"line": lineno, "raw": text[:BAD_RAW_KEEP], "error": f"not_object: {type(obj).__name__}"})
            continue
        if str(obj.get("status") or "") not in STATUSES:
            bad.append({"line": lineno, "raw": text[:BAD_RAW_KEEP], "error": f"bad_status: {obj.get('status')!r}"})
            continue
        if not obj.get("review_id"):
            bad.append({"line": lineno, "raw": text[:BAD_RAW_KEEP], "error": "missing: review_id"})
            continue
        rows.append(obj)
    return rows, bad


def _seq_of(row: Mapping[str, Any]) -> int:
    value = row.get("job_seq")
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def fold_jobs(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """按 review_id 折叠出最新状态（按 job_seq 升序取最后一条），保持首次出现的顺序。

    纯函数、无 IO：渲染期 Join、取消判定、端上状态词都从这里拿同一份结果。
    """
    latest: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        rid = str(row.get("review_id") or "")
        if not rid:
            continue
        if rid not in latest:
            order.append(rid)
            latest[rid] = dict(row)
            continue
        if _seq_of(row) >= _seq_of(latest[rid]):
            if row.get("status") == "timeout" and row.get("axis") == "model":
                # 模型轴超时仍有规则报告可交付。该行只记录诊断，整份任务的状态由后续落盘决定。
                latest[rid]["error"] = row.get("error")
                continue
            merged = {**latest[rid], **dict(row)}  # 迁移行只带变更的字段：身份字段从上一行继承
            latest[rid] = merged
    return [latest[rid] for rid in order]


def get_job(root: str | os.PathLike[str], review_id: str) -> dict[str, Any] | None:
    """某条检视的当前状态（折叠后的最新一行）；没有这条检视就是 None。"""
    rows, _bad = read_jobs(root)
    for row in fold_jobs(rows):
        if str(row.get("review_id")) == str(review_id):
            return row
    return None


def _latest_from(root: str | os.PathLike[str], *, status: str | None = None,
                 it_id: str | None = None) -> dict[str, Any] | None:
    """按发起顺序选最后一次。旧任务可能更晚结束，不能因此盖过新一轮的状态。"""
    rows, _bad = read_jobs(root)
    for row in reversed(fold_jobs(rows)):
        if status is not None and str(row.get("status")) != status:
            continue
        if it_id is not None and str(row.get("it_id")) != str(it_id):
            continue
        return row
    return None


def latest_done_by_it(root: str | os.PathLike[str]) -> dict[str, dict[str, Any]]:
    """`{it_id: 最新一条 status == "done" 的 job}`：`ITERATION.md` 渲染期 Join 的入参。

    只认 done：排队 / 在跑 / 失败 / 取消 / 超时都不该在账本视图里冒充结论。
    """
    rows, _bad = read_jobs(root)
    out: dict[str, dict[str, Any]] = {}
    for row in fold_jobs(rows):
        if str(row.get("status")) != "done":
            continue
        it_id = str(row.get("it_id") or "")
        if not it_id:
            continue
        out[it_id] = row  # fold_jobs 保留每个任务首次入队的顺序
    return out


def state_for_it(root: str | os.PathLike[str], it_id: str) -> tuple[str, dict[str, Any] | None]:
    """某条迭代的检视状态词 + 对应 job：`(status, job)`；一次都没跑过就是 `("", None)`。"""
    job = _latest_from(root, it_id=str(it_id))
    if job is None:
        return "", None
    return str(job.get("status") or ""), job


# ---------------------------------------------------------------- 生命周期迁移


def enqueue(root: str | os.PathLike[str], *, project_id: str, it_id: str, profile: str = "default_reviewer",
            by: str | None = None,
            model: Any = None,  # default-ok: 只记模型指纹给端上显示；不传=不记（不参与权限与判定）
            review_id: str | None = None,  # default-ok: 不传=现生成一个检视号（测试/重放时才指定）
            at: str | None = None) -> dict[str, Any]:
    """建一条检视任务（status=queued）。返回这一行（含 review_id / job_seq）。"""
    rid = str(review_id or new_review_id(it_id, at=at))
    return append_job(root, {
        "review_id": rid, "project_id": str(project_id), "it_id": str(it_id),
        "profile": str(profile), "status": "queued", "at": at or _now_iso(),
        "by": by, "model": model,
    })


def _current(root: str | os.PathLike[str], review_id: str) -> dict[str, Any]:
    """只有已入队的任务才能迁移。调用者持有本项目的写锁。"""
    prev = get_job(root, review_id)
    if prev is None:
        raise KeyError(f"没有这条检视任务：{review_id}")
    return prev


def _transition(root: str | os.PathLike[str], review_id: str, status: str, **fields: Any) -> dict[str, Any]:
    """终态只写一次。后到的回调读到赢家的状态，不再追加一条相反的结果。"""
    with _guard(jobs_path(root)):
        prev = _current(root, review_id)
        if prev["status"] not in PENDING or prev["status"] == status:
            return prev
        row = {key: prev.get(key) for key in ("review_id", "project_id", "it_id", "profile", "by", "model")}
        row.update({k: v for k, v in fields.items() if v is not None})
        row["status"] = status
        row["at"] = str(fields.get("at") or _now_iso())
        return append_job(root, row)


def mark_running(root: str | os.PathLike[str], review_id: str, **extra: Any) -> dict[str, Any]:
    """queued → running（规则轴 / 模型轴开始跑）。"""
    return _transition(root, review_id, "running", **extra)


def _blockers_of(review: Mapping[str, Any]) -> int:
    findings = review.get("findings")
    if not isinstance(findings, (list, tuple)):
        return 0
    return sum(1 for f in findings if isinstance(f, Mapping) and str(f.get("severity")) == "blocker")


def mark_done(root: str | os.PathLike[str], review_id: str, review: Mapping[str, Any], *,
              model_timeout: str, **extra: Any) -> dict[str, Any]:
    """→ done：把结论正文落到 `<review_id>/{review.json,report.md}`，任务流只记摘要字段。

    ``model_timeout`` 是模型轴超时时的那句诊断（空串 = 没超时），**必填**：调用方必须显式说清
    这次是不是「模型轴超了、但规则结论照发」，缺省值会让这条区分悄悄消失。
    """
    if not isinstance(review, Mapping):
        raise ValueError("mark_done 需要 build_review() 的结果")
    if not str(review_id).strip():
        raise ValueError("mark_done 需要 review_id")
    # 与取消共用一个临界区，连文件也不能在已取消、已超时的任务下面生成或改写。
    with _guard(jobs_path(root)):
        prev = _current(root, review_id)
        if prev["status"] not in PENDING:
            return prev
        json_path, md_path = write_review_files(dict(review), job_dir(root, review_id))
        if model_timeout:
            _transition(root, review_id, "timeout", axis="model",
                        error={"code": "review_timeout", "detail": model_timeout})
        score = review.get("score")
        return _transition(
            root, review_id, "done",
            verdict=str(review.get("verdict") or ""),
            score=float(score) if isinstance(score, (int, float)) and not isinstance(score, bool) else None,
            blockers=_blockers_of(review),
            files={"review": _relative(root, json_path), "report": _relative(root, md_path)},
            **extra,
        )


def mark_failed(root: str | os.PathLike[str], review_id: str, code: str = "review_failed",
                detail: Any = "", **extra: Any) -> dict[str, Any]:
    """→ failed：规则引擎 / 落盘出错（detail 截断，堆栈留在日志）。"""
    return _transition(root, review_id, "failed", error={"code": str(code), "detail": _clip(detail)}, **extra)


def mark_timeout(root: str | os.PathLike[str], review_id: str, detail: Any = "", **extra: Any) -> dict[str, Any]:
    """→ timeout：超过检视档的 timeout 预算（与 failed 分开记，端上提示不一样）。"""
    return _transition(root, review_id, "timeout", error={"code": "review_timeout", "detail": _clip(detail)},
                       **extra)


def mark_cancelled(root: str | os.PathLike[str], review_id: str, reason: str = "cancelled_by_request",
                   **extra: Any) -> dict[str, Any]:
    """→ cancelled：成员主动取消（只有 queued / running 能取消）。"""
    return _transition(root, review_id, "cancelled", reason=str(reason), **extra)


def cancel_if_pending(root: str | os.PathLike[str], review_id: str) -> dict[str, Any]:
    """取消一条还没结束的检视：返回 `{review_id, cancelled, reason, state, job}`。

    终态（done / failed / cancelled / timeout）不动它，回 `cancelled=False` + 真实状态词，
    免得把一条已经出结论的检视改写成「已取消」。

    ``job`` 是折叠后的最新一行（调用方按它发终态事件 / 停后台任务；取消没成功时那一行是别人写的终态，
    ``cancelled`` 为假，调用方据此不重复广播）。
    """
    with _guard(jobs_path(root)):
        job = get_job(root, review_id)
        if job is None:
            return {"review_id": str(review_id), "cancelled": False, "reason": "not_found", "state": "",
                    "job": None}
        status = str(job.get("status") or "")
        if status not in PENDING:
            return {"review_id": str(review_id), "cancelled": False, "reason": "already_finished",
                    "state": status, "job": job}
        row = mark_cancelled(root, review_id, reason="cancelled_by_request")
        return {"review_id": str(review_id), "cancelled": True, "reason": "cancelled",
                "state": str(row["status"]), "job": row}


# ---------------------------------------------------------------- 结论正文


def _relative(root: str | os.PathLike[str], path: str | os.PathLike[str]) -> str:
    """落盘位置写成仓库相对路径（跨机器搬家后仍然指向同一处）。"""
    try:
        return str(Path(path).resolve().relative_to(Path(root).resolve()))
    except (ValueError, OSError):
        return str(path)


def read_review(root: str | os.PathLike[str], review_id: str) -> dict[str, Any] | None:
    """读 `<review_id>/review.json` 原文；读不到 / 坏 JSON 就是 None。"""
    try:
        raw = (job_dir(root, review_id) / REVIEW_NAME).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def read_report(root: str | os.PathLike[str], review_id: str) -> str:
    """读 `<review_id>/report.md` 原文；没有就空串（调用方按 review.json 现渲）。"""
    try:
        return (job_dir(root, review_id) / REPORT_NAME).read_text(encoding="utf-8")
    except OSError:
        return ""


def review_for_it(root: str | os.PathLike[str], it_id: str) -> tuple[str | None, dict[str, Any] | None]:
    """某条迭代的最新结论：`(review_id, review)`，没检视过就是 `(None, None)`。

    先看任务流里最新的 done；没有再看按 it_id 落的那份 `<it_id>/review.json`（拆分前的检视直接落在这个目录，
    老项目不做数据搬迁，读到就照原样返回）。
    """
    job = _latest_from(root, status="done", it_id=str(it_id))
    if job is not None:
        rid = str(job.get("review_id") or "")
        review = read_review(root, rid)
        if review is not None:
            return rid, review
    stored = reviews_dir(root) / _safe_id(it_id) / REVIEW_NAME
    try:
        data = json.loads(stored.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, None
    return (str(it_id), data) if isinstance(data, dict) else (None, None)


__all__ = [
    "BAD_RAW_KEEP", "DETAIL_MAX", "JOBS_NAME", "PENDING", "REPORT_NAME", "REVIEWS_DIR", "REVIEW_NAME",
    "STATUSES",
    "append_job", "cancel_if_pending", "enqueue", "fold_jobs", "get_job", "job_dir", "jobs_path",
    "latest_done_by_it", "mark_cancelled", "mark_done", "mark_failed", "mark_running", "mark_timeout",
    "new_review_id", "read_jobs", "read_report", "read_review", "review_for_it", "reviews_dir", "state_for_it",
]
