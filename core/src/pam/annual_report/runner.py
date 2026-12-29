# 年报后台生成：等价请求共享工作，活动线程退出前保留执行权。
#
# 工作方式（「短等 + 自动无缝转后台」）：
#   1. 复用或启动同一请求的后台作业，确认进度后重计空闲时间；
#   2. 工具先在原地短等 INLINE_WAIT_S（默认 20s）：
#      - 命中缓存 / 小盘面 20s 内跑完 → 原地同步交 6 屏年报卡片（零感知变化）；
#      - 超过 20s 仍在冷扫 → 工具不取消后台任务，立刻返回「已转入后台继续生成 + 当前进度」，解锁对话；
#   3. 后台任务跑完后，通过 Familiar 原生会话直推（post_agent_message + presentations.attach_ids）把 6 屏卡片
#      直接发回所有订阅会话并触发系统通知；真失败也推送清晰失败说明，不静默丢单。
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import sqlite3
import threading
import time
from concurrent.futures import CancelledError as _FutureCancelledError
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ..base import clock, jsonx
from ..base.rpc_base import RpcError
from ..chat.presentations import card_id
from ..jobs import bg as jobs_bg
from ..jobs import delegated
from ..store.db import new_id, write_off_loop
from ..store.events import TASKS_UPDATED
from . import rpc
from .census import _RequestToken, _drop_scan_flights_for_token, bypass_scan_cache

if TYPE_CHECKING:
    from ..app import App
    from ..base.tool_api import ToolContext

log = logging.getLogger("pam.annual_report.runner")

INLINE_WAIT_S = 20.0   # 短等窗口：命中缓存或小盘面直接当场出卡，超过则自动无缝转后台
FINAL_STAGE_WAIT_S = 5.0  # 到点时已进入最后 rendering 阶段的短宽限：等它把卡出完，别只差 0.15s 硬拆成两条消息
BG_TIMEOUT_S = 1800.0  # 连续 30 分钟没有新批次或生成步骤完成才超时。
_MAX_HISTORY = 80
_MAX_RECENT = 16
_PROGRESS_NOTIFY_GAP_S = 2.0

_DELIVERY_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, sqlite3.Error)
_JOB_ERRORS = (*_DELIVERY_ERRORS, RpcError, TimeoutError, _FutureCancelledError)


@dataclass
class _ReportJob:
    job_id: str
    key: tuple[Any, ...]
    year: int
    lang: str
    started_at: float
    wall_started_at: float
    token: _RequestToken
    done_event: asyncio.Event = field(default_factory=asyncio.Event)
    worker_active: threading.Event = field(default_factory=threading.Event)
    stage: str = "queued"
    progress: str = ""
    history: list[str] = field(default_factory=list)
    detached: bool = False
    delivering: bool = False  # 生成已结束，仍在等原回合交还会话或提交消息/卡片
    stopped_by: str = ""
    subscribers: set[str] = field(default_factory=set)
    delivered_sessions: set[str] = field(default_factory=set)
    origin_sid: str = ""  # default-ok: 空串 = 还没记下发起后台任务的会话（首次标记时写入）
    origin_run_id: str = ""  # default-ok: 空串 = 还没记下发起回合 id（首次标记时写入）
    origin_turns: dict[str, str] = field(default_factory=dict)  # default-ok: 空字典 = 还没有会话发起过（首次标记时写入）
    result: dict[str, Any] | None = None
    error: BaseException | None = None


_JOBS: dict[tuple[str, int, str, bool, tuple[str, str], str], _ReportJob] = {}
_JOB_TASKS: dict[str, asyncio.Task[Any]] = {}
_RECENT_JOBS: dict[str, _ReportJob] = {}


def _next_job_id(year: int) -> str:
    return new_id(f"arbg_{year}")


ACCEPTED_PREFIX = "annual_report.accepted:"
PENDING_PREFIX = "annual_report.pending:"
RECEIPT_PREFIX = "annual_report.delivered:"


def _receipt_key(job_id: str, sid: str) -> str:
    return f"{RECEIPT_PREFIX}{job_id}:{sid}"


def _pending_key(job_id: str, sid: str) -> str:
    return f"{PENDING_PREFIX}{job_id}:{sid}"


def _persist_acceptance(db, job: _ReportJob, subscribers: set[str]) -> None:
    with db.write() as c:
        if job.stopped_by or job.done_event.is_set():
            return
        for sid in subscribers:
            suffix = f"{job.job_id}:{sid}"
            if db.kv_get(ACCEPTED_PREFIX + suffix) or db.kv_get(PENDING_PREFIX + suffix) or db.kv_get(RECEIPT_PREFIX + suffix):
                continue
            data = dict(job_id=job.job_id, sid=sid, year=job.year, lang=job.lang, started_at=job.wall_started_at)
            db.kv_set_tx(c, ACCEPTED_PREFIX + suffix, json.dumps(data))


async def _accept_background(app: "App", job: _ReportJob, already_running: bool) -> tuple[bool, dict]:
    """先为订阅者落受理记录再回后台状态。未确认的模型调用不会在重启时重放。"""
    job.detached = True
    db = getattr(app, "db", None)
    if db is not None:
        await write_off_loop(_persist_acceptance, db, job, job.subscribers.copy())
    if job.stopped_by:
        return False, {"ok": False, "status": "cancelled", "job_id": job.job_id}
    _notify_delegated(app, job)
    return False, _background_payload(job, already_running=already_running)


def _record_pending(app: "App", job: _ReportJob, result: dict) -> bool:
    """成品及其引用共用发布事务。合并到其他 RPC 的等待者在拿回成品后补登记。"""
    db = getattr(app, "db", None)
    if db is None or not job.detached:
        return True
    aid = result.get("artifact_id")
    pid = result.get("presentation_id") or card_id(result.get("embed_token"))
    preview = result.get("preview") or {}
    preview_id = preview.get("presentation_id") or card_id(preview.get("embed_token"))
    with db.write() as c:
        row = db.one("SELECT sha256 FROM artifacts WHERE artifact_id=? AND deleted=0", (aid,))
        card = db.one(f"SELECT {jsonx.sql_meta('data', '$.artifact_id')} AS aid FROM presentations "
                      "WHERE presentation_id=? AND kind='file'", (pid,))
        if not row or not re.fullmatch(r"[0-9a-f]{64}", row["sha256"] or "") or not card or card["aid"] != aid:
            return False
        for sid in job.subscribers - job.delivered_sessions:
            suffix = f"{job.job_id}:{sid}"
            if not app.session_store.archived(sid) and not db.kv_get(RECEIPT_PREFIX + suffix):
                payload = dict(job_id=job.job_id, sid=sid, year=job.year, lang=job.lang, started_at=job.wall_started_at,
                               artifact_id=aid, sha256=row["sha256"], presentation_id=pid, preview_presentation_id=preview_id)
                if not db.kv_get(PENDING_PREFIX + suffix):
                    db.kv_set_tx(c, PENDING_PREFIX + suffix, json.dumps(payload))
            db.kv_del(ACCEPTED_PREFIX + suffix)
    return True


def _recover_accepted(app: "App", key: str, raw: str) -> None:
    from ..chat.chat_clear import cut

    db = app.db
    item = jsonx.loads_obj(raw, {})
    jid, sid = item["job_id"], item["sid"]
    if key != f"{ACCEPTED_PREFIX}{jid}:{sid}" or _find_job(jid) is not None:
        return
    state = rpc.load_state(app)
    if isinstance(state, dict):
        cached = state.get("census")
        if state.get("needs_regeneration") is True or (
                isinstance(cached, dict) and not rpc._census_is_current(cached)):
            # 旧口径待重新生成：保留受理记录与状态，不删、不提醒成失败、不自动调模型。
            return
    with db.write():
        if not db.kv_del_if(key, raw):
            return
        if (db.kv_get(f"{PENDING_PREFIX}{jid}:{sid}") or db.kv_get(f"{RECEIPT_PREFIX}{jid}:{sid}")
                or app.session_store.archived(sid) or cut(db, sid) >= item["started_at"]):
            return
        if _accepted_predates_state(state, item.get("started_at")):
            # 旧受理已被之后成功落盘的报告取代：只清理记录，不再补发中断失败提示。
            return
        text = (f"Your {item['year']} report was interrupted. I couldn't confirm completion and haven't retried it."
                if item["lang"] == "en" else f"{item['year']} 年度总结生成中断，无法确认是否已完成。为避免重复调用模型，已停止自动重试。")
        app.session_store.post_agent_message(sid, text, meta={"source": "reply", "annual_report_job_id": jid})


def _accepted_predates_state(state: Any, started_at: Any) -> bool:
    """受理开始时间早于当前已落盘报告的生成时间：这份受理已被成功报告取代。"""
    if not isinstance(state, dict) or not isinstance(started_at, (int, float)) or isinstance(started_at, bool):
        return False
    if not isinstance(state.get("artifact"), dict) or not state["artifact"].get("artifact_id"):
        return False
    stamp = state.get("generated_at")
    if not isinstance(stamp, str) or not stamp.strip():
        return False
    try:
        generated = datetime.fromisoformat(stamp.strip()).timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return False
    return float(started_at) <= generated


def _pending_replay_allowed(app: "App", item: dict) -> tuple[bool, str]:
    """恢复前核对本次生成物与当前可读范围。返回 (allowed, reason)。

    reason 区分 census_version / policy_changed / artifact_changed；旧口径的待交付记录要保留
    并打 needs_regeneration 标记，不能因为口径升级被当成 revoked/cleared 一样删掉。"""
    from ..works.artifacts import file_sha256

    state = rpc.load_state(app)
    if not state:
        raise OSError("暂时无法读取年报状态")
    cached = state.get("census")
    if state.get("needs_regeneration") is True or (
            isinstance(cached, dict) and not rpc._census_is_current(cached)):
        # 旧口径优先于年份 / 产物变化判断：保留并标记待重新生成，不能当成 artifact_changed 丢掉。
        return False, str(state.get("needs_regeneration_reason") or "census_version")
    art = state.get("artifact") or {}
    if (not rpc._matches_year(state, item["year"]) or state.get("language") != item["lang"]
            or art.get("artifact_id") != item["artifact_id"] or art.get("presentation_id") != item["presentation_id"]
            or (art.get("preview") or {}).get("presentation_id") != item["preview_presentation_id"]):
        return False, "artifact_changed"
    ctx = rpc._familiar_ctx(app)
    if (rpc._policy_incomplete(ctx) or not rpc._census_policy_matches(cached, ctx)
            or not rpc._privacy_scope_matches(cached, ctx) or rpc._registry_changed(cached, ctx)):
        return False, "policy_changed"
    row = app.db.one("SELECT path,sha256 FROM artifacts WHERE artifact_id=? AND deleted=0", (item["artifact_id"],))
    if not row or not row["sha256"] or row["sha256"] != item["sha256"]:
        return False, "artifact_changed"
    actual = file_sha256(app.ws.path(row["path"]))
    if actual is None:
        raise OSError("暂时无法读取年报产物")
    if actual != row["sha256"]:
        return False, "artifact_changed"
    return True, ""


def _recover_pending_item(app: "App", key: str, raw: str) -> None:
    from ..chat.chat_clear import cut

    db = app.db
    item = jsonx.loads_obj(raw, {})
    if not isinstance(item, dict) or not item.get("sid") or not item.get("job_id") or key != _pending_key(item["job_id"], item["sid"]):
        db.kv_del_if(key, raw)
        return
    sid, jid = item["sid"], item["job_id"]
    suffix = f"{jid}:{sid}"
    if app.session_store.archived(sid) or cut(db, sid) >= item["started_at"]:
        db.kv_del_if(key, raw)
        return
    receipt_seen = db.kv_get(RECEIPT_PREFIX + suffix) is not None
    reason = ""
    if receipt_seen:
        allowed = False
    elif item.get("needs_regeneration") is True:
        allowed, reason = False, "census_version"
    else:
        verdict = _pending_replay_allowed(app, item)
        if isinstance(verdict, tuple) and len(verdict) == 2:
            allowed, reason = bool(verdict[0]), str(verdict[1] or "")
        else:  # 兼容旧测试替身返回 bool
            allowed, reason = bool(verdict), ""
    if not receipt_seen and not allowed and reason in {"census_version", "census_outdated"}:
        marker = {**item, "needs_regeneration": True, "reason": "census_version"}
        marked_raw = json.dumps(marker, ensure_ascii=False)
        with db.write() as c:
            row = c.execute("SELECT value FROM kv WHERE key=?", (PENDING_PREFIX + suffix,)).fetchone()
            current = row[0] if row is not None else None
            if current == raw:
                db.kv_set_tx(c, PENDING_PREFIX + suffix, marked_raw)
        return
    result = dict(ok=True, year=item["year"], language=item["lang"], artifact_id=item["artifact_id"],
                  presentation_id=item["presentation_id"])
    if item["preview_presentation_id"]:
        result["preview"] = {"presentation_id": item["preview_presentation_id"]}
    job = _ReportJob(job_id=jid, key=(rpc._data_dir_key(app), item["year"], item["lang"], False, ("", ""), ""),
                     year=item["year"], lang=item["lang"], started_at=time.monotonic(), wall_started_at=item["started_at"],
                     token=_RequestToken(), result=result)
    with db.write():
        if db.kv_get(PENDING_PREFIX + suffix) != raw:
            return
        if app.session_store.archived(sid) or cut(db, sid) >= job.wall_started_at:
            db.kv_del_if(key, raw)
            return
        if db.kv_get(RECEIPT_PREFIX + suffix) is None:
            if receipt_seen:
                raise RuntimeError("年报回执在恢复期间被删除，暂不补发")
            if not allowed or not db.one("SELECT 1 FROM artifacts WHERE artifact_id=? AND sha256=? AND deleted=0",
                                        (item["artifact_id"], item["sha256"])):
                db.kv_del_if(key, raw)
                return
        # 此时仍在同一写事务内。已有回执只核查消息与卡的归属，损坏时保留原记录。
        if not _deliver_to_session(app, sid, job):
            raise RuntimeError("年报交付尚未确认")
        db.kv_del_if(key, raw)


def recover_pending(app: "App") -> None:
    for key, raw in app.db.kv_scan(PENDING_PREFIX):
        try:
            _recover_pending_item(app, key, raw)
        except (*_DELIVERY_ERRORS, rpc.PrivacyPolicyUnavailable) as exc:
            log.warning("年报待交付暂留至下次启动 %s: %r", key, exc)
    for key, raw in app.db.kv_scan(ACCEPTED_PREFIX):
        try:
            _recover_accepted(app, key, raw)
        except _DELIVERY_ERRORS as exc:
            log.warning("年报受理记录暂留至下次启动 %s: %r", key, exc)


def schedule_pending_recovery(app: "App") -> None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        recover_pending(app)
        return
    bg = jobs_bg.current()
    bg.spawn(bg.thread(recover_pending, app, kind="annual_report", name="annual_report.recover"),
             name="annual_report.pending_recovery", owner="annual_report")


def _stage_label(stage: str, lang: str) -> str:
    en = lang == "en"
    if stage == "scanning":
        return "Scanning annual records" if en else "正在扫描年度记录"
    if stage == "analyzing":
        return "Analyzing themes and narrative" if en else "正在整理项目主题与叙事"
    if stage == "rendering":
        return "Rendering 6-screen report" if en else "正在生成 6 屏年度总结"
    if stage == "done":
        return "Completed" if en else "已生成完成"
    if stage == "cancelled":
        return "Stopped" if en else "已停止"
    if stage == "error":
        return "Did not finish" if en else "未能完成"
    return "Preparing annual report" if en else "正在准备生成年度总结"


def _record_progress(job: _ReportJob, stage: str, detail: str) -> bool:
    """记录阶段与进度文本；仅在内容确实变化时追加一条带时间戳的进度日志。"""
    clean = str(detail or "").strip()
    stage_changed = bool(stage and stage != job.stage)
    if stage:
        job.stage = stage
    if clean:
        job.progress = clean
    line_text = clean or _stage_label(job.stage, job.lang)
    if line_text:
        last_body = job.history[-1].split("] ", 1)[1] if job.history and "] " in job.history[-1] else ""
        if line_text != last_body:
            ts = time.strftime("%H:%M:%S")
            job.history.append(f"[{ts}] {line_text}")
            if len(job.history) > _MAX_HISTORY:
                del job.history[:-_MAX_HISTORY]
    return stage_changed


def _remember_recent(job: _ReportJob) -> None:
    _RECENT_JOBS[job.job_id] = job
    while len(_RECENT_JOBS) > _MAX_RECENT:
        oldest = next(iter(_RECENT_JOBS))
        _RECENT_JOBS.pop(oldest, None)


def _release_if_settled(job: _ReportJob) -> None:
    if job.done_event.is_set() and not job.delivering and not job.worker_active.is_set() and _JOBS.get(job.key) is job:
        _JOBS.pop(job.key, None)


def _find_job(key: str) -> _ReportJob | None:
    for job in list(_JOBS.values()):
        if job.job_id == key:
            return job
    return _RECENT_JOBS.get(key)


def _notify_delegated(app: "App", job: _ReportJob) -> None:
    """通知输入框上方的「交办的事」任务条与顶部后台件数立刻刷新。"""
    agent = getattr(app, "agent", None)
    emit_status = getattr(agent, "emit_status", None) if agent is not None else None
    if callable(emit_status):
        for sid in list(job.subscribers):
            if not sid:
                continue
            try:
                emit_status(sid)
            except _DELIVERY_ERRORS:
                pass
    bus = getattr(app, "bus", None)
    emit = getattr(bus, "emit", None) if bus is not None else None
    if callable(emit):
        try:
            emit(TASKS_UPDATED, {"kind": "annual_report", "job_id": job.job_id, "stage": job.stage})
        except _DELIVERY_ERRORS:
            pass


def _delegated_title(job: _ReportJob) -> str:
    progress = job.progress or _stage_label(job.stage, job.lang)
    return f"{job.year} · {progress}"[:80]


def delegated_view(key: str) -> dict[str, Any] | None:
    """供 chat.delegated.view 只读查看年报后台任务的当前阶段、已耗时与进度日志。"""
    job = _find_job(key)
    if job is None:
        return None
    if job.stopped_by:
        status = "cancelled"
    elif not job.done_event.is_set() or job.delivering:
        status = "running"
    elif job.error is not None or not isinstance(job.result, dict) or not job.result.get("ok"):
        status = "error"
    else:
        status = "done"
    elapsed = max(1, int(time.monotonic() - job.started_at))
    stage_text = _stage_label(status if status != "running" else job.stage, job.lang)
    if job.lang == "en":
        header = f"{job.year} Year in Review · {stage_text} (elapsed {elapsed}s)"
    else:
        header = f"{job.year} 年度总结 · 当前状态：{stage_text}（已耗时 {elapsed} 秒）"
    lines = [header]
    if job.history:
        lines.append("")
        lines.extend(job.history[-40:])
    return {"kind": "annual_report", "status": status, "output": "\n".join(lines)}


class _DelegatedSource:
    """把年报独立后台任务接入 Familiar 原生「交办的事」任务条（不连带停止当前对话，支持单停和只读看进度）。"""

    def items(self, app: "App", sid: str) -> list[dict[str, Any]]:
        data_key = rpc._data_dir_key(app)
        out: list[dict[str, Any]] = []
        for job in list(_JOBS.values()):
            if job.key[0] != data_key or not job.detached or job.stopped_by:
                continue
            if job.done_event.is_set() and not job.delivering:
                continue
            if sid and sid not in job.subscribers:
                continue
            out.append(delegated.row(
                "annual_report",
                job.job_id,
                _delegated_title(job),
                job.wall_started_at,
                "running",
                job_id=job.job_id,
            ))
        return out

    def started_by_user(self, app: "App", key: str) -> bool:
        return False  # 年报走独立通道：点聊天停止键不连带杀掉，只有任务条单停或删对话时才停

    def view(self, app: "App", key: str) -> dict[str, Any] | None:
        """通用 delegated.view 分发入口：只读返回年报后台任务当前阶段 / 进度日志。"""
        return delegated_view(key)

    def mark_stopped(self, app: "App", key: str, by: str) -> None:
        job = _find_job(key)
        if job is not None:
            job.stopped_by = job.stopped_by or by

    async def stop(self, app: "App", key: str, why: str) -> dict[str, str]:
        job = _find_job(key)
        if job is None:
            raise KeyError(key)
        if job.done_event.is_set() and not job.delivering:
            return {"status": "cancelled" if job.stopped_by else "finished"}
        job.stopped_by = job.stopped_by or "user"
        _record_progress(job, "cancelled", "Stopped by user" if job.lang == "en" else "用户已停止后台生成")
        job.token.cancel()
        if job.detached and getattr(app, "db", None) is not None:
            with app.db.write():
                app.db.kv_del_prefix(f"{ACCEPTED_PREFIX}{job.job_id}:")
                app.db.kv_del_prefix(f"{PENDING_PREFIX}{job.job_id}:")
        rpc._drop_flights_for_token(job.token)
        _drop_scan_flights_for_token(job.token)
        task = _JOB_TASKS.pop(job.job_id, None)
        if task is not None and not task.done():
            task.cancel()
        job.error = RuntimeError("年度总结后台生成已取消")
        _remember_recent(job)
        job.done_event.set()
        _release_if_settled(job)
        _notify_delegated(app, job)
        return {"status": "cancelled"}


def register_callbacks() -> None:
    """在 App 装配时把年报后台任务登记进「交办的事」（同名重复登记覆盖）。"""
    delegated.register_source("annual_report", _DelegatedSource())


def can_background(app: "App", ctx: "ToolContext") -> bool:
    """只有真实聊天会话（有 session_id 且宿主具备会话直推能力）才启用独立后台推卡链路。"""
    sid = str(getattr(ctx, "session_id", "") or "")
    if not sid:
        return False
    store = getattr(app, "session_store", None)
    presentations = getattr(app, "presentations", None)
    return (store is not None and callable(getattr(store, "post_agent_message", None))
            and presentations is not None and callable(getattr(presentations, "attach_ids", None)))


def prepare_delivery_card(app: "App", session_id: str, result: dict[str, Any]) -> tuple[dict[str, Any], str | None, str | None]:
    """为指定会话准备一张未占用的年报卡（优先 6 屏预览卡 html_widget，缺失时回退文件卡）。

    返回 `(调整后的 result, 选中的 presentation_id, embed_token)`；若产物/卡片异常则 pid 为 None。
    """
    if not result.get("ok"):
        return result, None, None
    pid = result.get("presentation_id") or card_id(result.get("embed_token"))
    if not pid:
        return {"error": "年度总结缺少卡片引用"}, None, None
    try:
        card = app.presentations.get(pid)
    except KeyError:
        return {"error": "年度总结的文件卡不存在"}, None, None
    if card["kind"] != "file" or not result.get("artifact_id") or card["data"].get("artifact_id") != result["artifact_id"]:
        return {"error": "年度总结的文件卡与产物不匹配"}, None, None

    preview = result.get("preview")
    preview_pid = (preview.get("presentation_id") or card_id(preview.get("embed_token"))) if isinstance(preview, dict) else None
    if preview_pid:
        try:
            preview_card = app.presentations.get(preview_pid)
        except KeyError:
            preview_card = None
        if (preview_card is None or preview_card["kind"] != "html_widget"
                or preview_card["data"].get("artifact_id") != result["artifact_id"]
                or not preview_card["data"].get("html")):
            preview = None
            result = {**result, "preview": None}
        elif preview_card["message_id"] or preview_card["session_id"] not in (None, session_id):
            from ..tools.widget import clone_html_card

            fresh_preview = clone_html_card(app, preview_card["data"], None)
            preview = {**preview, "presentation_id": fresh_preview["presentation_id"],
                       "embed_token": fresh_preview["embed_token"]}
            result = {**result, "preview": preview}
    if not preview and (card["message_id"] or card["session_id"] not in (None, session_id)):
        from ..tools.artifact import create_file_card

        fresh = create_file_card(app, result["artifact_id"], None)
        result = {**result, "presentation_id": fresh["presentation_id"], "embed_token": fresh["embed_token"]}

    chosen = result.get("preview") if isinstance(result.get("preview"), dict) and (
        result["preview"].get("presentation_id") or card_id(result["preview"].get("embed_token"))) else result
    chosen_tok = chosen.get("embed_token")
    chosen_pid = chosen.get("presentation_id") or card_id(chosen_tok)
    return rpc.chat_card_result(result), (str(chosen_pid) if chosen_pid else None), (str(chosen_tok) if chosen_tok else None)


def _completion_copy(job: _ReportJob, result: dict[str, Any] | None, error: BaseException | None) -> tuple[str, str]:
    lang = str((result or {}).get("language") or job.lang or "zh")
    en = lang == "en"
    title = str((result or {}).get("title") or rpc.report_title(job.year, lang))
    if error is None and isinstance(result, dict) and result.get("ok"):
        if en:
            return title, f"Your {title} is ready. Open the card below to browse it."
        return title, f"{title} 已经在后台整理好了，点开下方卡片就能翻看。"
    return title, rpc.failure_message(result, lang)


def _turns_of(app: "App") -> Any:
    agent = getattr(app, "agent", None)
    if agent is None:
        return None
    return getattr(agent, "turns", None)


def _current_turn_id(app: "App", sid: str) -> str:
    turns = _turns_of(app)
    holder_fn = getattr(turns, "holder", None) if turns is not None else None
    if not callable(holder_fn):
        return ""
    try:
        holder = holder_fn(sid)
    except _DELIVERY_ERRORS:
        return ""
    return str(getattr(holder, "turn_id", "") or "") if holder is not None else ""


def _mark_origin_turn(app: "App", job: _ReportJob, sid: str, ctx: Any) -> None:
    """记下这个会话里发起后台任务的回合：推卡前必须等它把「已转入后台」那句回复落盘。"""
    if not sid:
        return
    turn_id = str(getattr(ctx, "turn_id", "") or "") or _current_turn_id(app, sid)
    job.origin_turns[sid] = turn_id
    if not job.origin_sid:
        job.origin_sid = sid
    if turn_id and not job.origin_run_id:
        job.origin_run_id = turn_id


def _origin_turn_active(app: "App", sid: str, turn_id: str) -> bool:
    """只等发起年报的那一轮；同一聊天后来进入的回合既不能遮住它，也不该拖住交付。"""
    turns = _turns_of(app)
    if turns is not None:
        handles = getattr(turns, "active_handles", None)
        if callable(handles):
            return bool(turn_id) and any(h.turn_id == turn_id for h in handles(sid))
        holder_fn = getattr(turns, "holder", None)
        if callable(holder_fn):
            try:
                holder = holder_fn(sid)
            except _DELIVERY_ERRORS:
                return False
            if holder is None:
                return False
            # 记不下来源回合 id（旧调用方 / 无 holder）时不能把它当成「永远匹配任意前台回合」，
            # 否则后面任何一个被阻塞的回合都会让后台交付无限等待。
            if not turn_id:
                return False
            return str(getattr(holder, "turn_id", "") or "") == turn_id
        busy_fn = getattr(turns, "busy", None)
        if callable(busy_fn):
            try:
                return bool(busy_fn(sid))
            except _DELIVERY_ERRORS:
                return False
    store = getattr(app, "session_store", None)
    busy_fn = getattr(store, "is_busy", None) if store is not None else None
    if callable(busy_fn):
        try:
            return bool(busy_fn(sid))
        except _DELIVERY_ERRORS:
            return False
    return False


def _origin_turn_blocked(app: "App", sid: str, turn_id: str) -> bool:
    """发起回合是否正卡在等用户确认：被阻塞的回合不再拖住后台交付。"""
    turns = _turns_of(app)
    holder_fn = getattr(turns, "holder", None) if turns is not None else None
    if callable(holder_fn):
        try:
            holder = holder_fn(sid)
        except _DELIVERY_ERRORS:
            holder = None
        if (holder is not None and getattr(holder, "turn_id", "") == turn_id
                and (getattr(holder, "blocked", False) or getattr(holder, "waiting", False))):
            return True
    # 真实 App：只认「这一轮自己」正在等的审批卡（旧 detached / parked 卡不算阻塞，不能因此抢先插卡）。
    db = getattr(app, "db", None)
    one = getattr(db, "one", None) if db is not None else None
    if callable(one) and turn_id:
        try:
            row = one("SELECT 1 AS x FROM approvals WHERE session_id=? AND turn_id=? AND status='pending' LIMIT 1",
                      (sid, turn_id))
        except _DELIVERY_ERRORS:
            pass
        else:
            return row is not None
    sentinel = getattr(app, "sentinel", None)
    waiting = getattr(sentinel, "waiting", None) if sentinel is not None else None
    if callable(waiting):
        try:
            return bool(waiting(sid, turn_id))
        except _DELIVERY_ERRORS:
            return False
    return False


async def _wait_origin_turn(app: "App", sid: str, job: _ReportJob) -> None:
    """后台完成推卡前，等发起回合把「已转入后台」的回复落盘 / 收尾，保证卡片始终排在那句话之后；
    发起回合若被审批卡阻塞，不再无限等待，直接交付卡片。"""
    if sid not in job.origin_turns and job.origin_sid != sid:
        return
    turn_id = job.origin_turns.get(sid, job.origin_run_id if job.origin_sid == sid else "")
    while _origin_turn_active(app, sid, turn_id):
        if _origin_turn_blocked(app, sid, turn_id):
            return
        await asyncio.sleep(0.02)


def _deliver_to_session(app: "App", sid: str, job: _ReportJob) -> bool:
    """成功消息、卡、事件和回执同事务提交。回执异常时停下核查，不能再发一份。"""
    store = getattr(app, "session_store", None)
    if job.stopped_by or not callable(getattr(store, "post_agent_message", None)):
        return False
    db = getattr(app, "db", None)
    has_db = callable(getattr(db, "write", None))
    with (db.write() if has_db else contextlib.nullcontext()) as c:
        archived_fn = getattr(store, "archived", None)
        if callable(archived_fn) and archived_fn(sid):
            return False
        if has_db:
            from ..chat.chat_clear import cut
            if cut(db, sid) >= job.wall_started_at:
                return False
        title, text = _completion_copy(job, job.result, job.error)
        meta = {"source": "reply", "notify_title": title, "notify_text": text}
        if job.error is not None or not isinstance(job.result, dict) or not job.result.get("ok"):
            return bool(store.post_agent_message(sid, text, meta=meta))

        aid = job.result.get("artifact_id")
        receipt = db.kv_get(f"{RECEIPT_PREFIX}{job.job_id}:{sid}") if has_db else None
        if receipt is None:
            if has_db and not db.one("SELECT 1 FROM artifacts WHERE artifact_id=? AND deleted=0", (aid,)):
                raise RuntimeError("年度总结产物不存在或已删除")
            _, pid, _ = prepare_delivery_card(app, sid, job.result)
            if not pid:
                raise RuntimeError("年度总结缺少可交付的卡片")
            meta.update(annual_report_job_id=job.job_id, annual_report_presentation_id=pid)
            mid = store.post_agent_message(sid, text, meta=meta)
            app.presentations.attach_ids([pid], sid, mid)
        else:
            # 只按两个主键读，避免在长会话里遍历历史消息或所有卡片。
            mid = receipt
            row = db.one("SELECT meta FROM messages WHERE message_id=? AND session_id=? AND role='assistant'", (mid, sid))
            stored = jsonx.loads_obj(row["meta"], {}) if row else {}
            pid = stored.get("annual_report_presentation_id")
            if stored.get("annual_report_job_id") != job.job_id or not isinstance(pid, str) or not pid:
                raise RuntimeError("年度总结回执与消息不匹配")
        try:
            card = app.presentations.get(pid)
        except KeyError as exc:
            raise RuntimeError("年度总结卡片不存在") from exc
        if (not mid or card["message_id"] != mid or card["session_id"] != sid
                or card["kind"] not in ("file", "html_widget") or not aid or card["data"].get("artifact_id") != aid):
            raise RuntimeError("年度总结卡片绑定校验失败")
        if has_db and receipt is None:
            db.kv_set_tx(c, _receipt_key(job.job_id, sid), mid)
        return True


async def _run_job(app: "App", job: _ReportJob, *, force: bool, language: str | None,
                   exclude: dict[str, Any] | None) -> None:
    try:
        if not await _generate_job(app, job, force=force, language=language, exclude=exclude):
            return
        if job.detached and not job.stopped_by:
            # done_event 只唤醒短等者。直推会发出新的 message_start，后台件数必须等
            # 消息和卡片提交后再减，届时由 Agent 按真实在途回合发出最终状态。
            job.delivering = True
            job.done_event.set()
            await _deliver_subscribers(app, job)
    finally:
        job.delivering = False
        job.token.on_publish = None
        _JOB_TASKS.pop(job.job_id, None)
        _remember_recent(job)
        job.done_event.set()
        _release_if_settled(job)
        if job.detached:
            _notify_delegated(app, job)


async def _generate_job(app: "App", job: _ReportJob, *, force: bool, language: str | None,
                        exclude: dict[str, Any] | None) -> bool:
    """返回是否继续通知订阅者。产物或文件卡已失效时，终止这次交付。"""
    loop = asyncio.get_running_loop()
    last_notify = 0.0

    def push_notify(force_push: bool = False) -> None:
        nonlocal last_notify
        now_m = time.monotonic()
        if not force_push and (now_m - last_notify) < _PROGRESS_NOTIFY_GAP_S:
            return
        last_notify = now_m
        if job.detached and not job.done_event.is_set() and not job.stopped_by:
            try:
                loop.call_soon_threadsafe(_notify_delegated, app, job)
            except RuntimeError:
                pass

    def on_progress(text: str) -> None:
        if text:
            changed = _record_progress(job, "scanning", str(text))
            push_notify(force_push=changed)

    def on_stage(stage: str, detail: str) -> None:
        changed = _record_progress(job, stage, detail)
        push_notify(force_push=changed or bool(detail))

    options: dict[str, Any] = {"language": language} if language in ("zh", "en") else {}
    if exclude:
        options["exclude"] = exclude

    def generate() -> dict:
        job.worker_active.set()
        try:
            if job.token.cancelled:
                raise TimeoutError("年度总结后台生成已停止")
            # force=true 必须真正绕过 scan_cache 旧缓存读取，重新解析后写回最新缓存；普通扫描行为不变。
            with bypass_scan_cache(bool(force)):
                return rpc.generate(app, force=bool(force), **options)
        finally:
            # Bg 取消等待不代表线程已退出。晚到结果一律作废，退出时只释放自己的占位。
            job.worker_active.clear()
            if not loop.is_closed():
                loop.call_soon_threadsafe(_release_if_settled, job)

    def publish(art: dict) -> None:
        if not _record_pending(app, job, art):
            raise RuntimeError("年度总结产物或文件卡不可用")

    job.token.on_publish = publish
    try:
        job.result = await rpc._generation_thread(job.token, generate, idle_s=BG_TIMEOUT_S,
                                                  progress_cb=on_progress, stage_cb=on_stage)
        if not job.stopped_by:
            if isinstance(job.result, dict) and job.result.get("ok"):
                if not _record_pending(app, job, job.result):
                    job.error = RuntimeError("年度总结产物或文件卡不可用")
                    job.result = None
                    _record_progress(job, "error", _stage_label("error", job.lang))
                    return False
                _record_progress(job, "done", _stage_label("done", job.lang))
            else:
                _record_progress(job, "error", rpc.failure_message(job.result, job.lang))
    except asyncio.CancelledError:
        job.token.cancel()
        rpc._drop_flights_for_token(job.token)
        _drop_scan_flights_for_token(job.token)
        if not job.stopped_by:
            job.stopped_by = "cancel"
            _record_progress(job, "cancelled", _stage_label("cancelled", job.lang))
        job.error = RuntimeError("年度总结后台生成已取消")
        raise
    except _JOB_ERRORS as exc:
        if isinstance(exc, TimeoutError):
            job.token.cancel()
            rpc._drop_flights_for_token(job.token)
            _drop_scan_flights_for_token(job.token)
        job.error = exc
        job.result = None
        if not job.stopped_by:
            _record_progress(job, "error", rpc.failure_message(None, job.lang))
        log.warning("年报独立后台任务异常 job=%s year=%s: %r", job.job_id, job.year, exc)
    return True


async def _deliver_subscribers(app: "App", job: _ReportJob) -> None:
    pending = [sid for sid in list(job.subscribers) if sid and sid not in job.delivered_sessions]
    for sid in pending:
        await _wait_origin_turn(app, sid, job)
        try:
            db = getattr(app, "db", None)
            with (db.write() if db is not None else contextlib.nullcontext()):
                # 产物发布已提交后，版本归档等收尾异常不能再给同一会话发送失败通知。
                if job.error is not None and db is not None and db.kv_get(f"{PENDING_PREFIX}{job.job_id}:{sid}"):
                    continue
                delivered = _deliver_to_session(app, sid, job)
                if job.detached and db is not None:
                    db.kv_del(f"{ACCEPTED_PREFIX}{job.job_id}:{sid}")
                    if delivered and job.error is None:
                        db.kv_del(f"{PENDING_PREFIX}{job.job_id}:{sid}")
            if delivered:
                job.delivered_sessions.add(sid)
        except _DELIVERY_ERRORS as exc:
            log.warning("年报后台完成推卡失败 job=%s sid=%s: %r", job.job_id, sid, exc)


def _background_payload(job: _ReportJob, *, already_running: bool) -> dict[str, Any]:
    elapsed = max(1, int(time.monotonic() - job.started_at))
    progress = job.progress or _stage_label(job.stage, job.lang)
    if job.lang == "en":
        note = (
            f"Your {job.year} Year in Review is generating in a dedicated background pipeline "
            f"({progress}, elapsed {elapsed}s). Live progress is shown in the background tasks bar above the input box, "
            "and the 6-screen report card will be posted into this chat automatically once finished. "
            "Let the user know they can keep chatting; do NOT report failure, retry, or call annual_report.generate again."
        )
    else:
        note = (
            f"{job.year} 年度总结已转入独立后台通道继续生成（当前：{progress}，已耗时 {elapsed} 秒），"
            "输入框上方的「交办的事」任务条可随时查看实时进度或取消，完成后会自动把 6 屏报告卡片发到当前对话。"
            "请如实告知用户正在后台生成、期间可以正常继续聊天，不要判为失败，也不要重试或重复发起生成。"
        )
    return {
        "ok": True,
        "background": True,
        "already_running": already_running,
        "status": "running",
        "job_id": job.job_id,
        "year": job.year,
        "stage": job.stage,
        "progress": progress,
        "elapsed_s": elapsed,
        "note": note,
    }


async def run_generate(app: "App", ctx: "ToolContext", *, force: bool, language: str | None,
                       exclude: dict[str, Any] | None) -> tuple[bool, dict[str, Any]]:
    """进入年报独立专用链路：短等 INLINE_WAIT_S，跑完直接交卡，未跑完自动转后台并在完成后推卡。"""
    sid = str(getattr(ctx, "session_id", "") or "")
    year = int(clock.now_local().year)
    lang = language if language in ("zh", "en") else rpc._language(app)
    remote_wm = await jobs_bg.current().thread(
        rpc._remote_data_watermark, app, year, kind="annual_report", name="annual_report.watermark"
    )
    key = (rpc._data_dir_key(app), year, lang, bool(force), rpc._exclude_key(exclude), rpc._env_key(),
           remote_wm)

    existing = _JOBS.get(key)
    if existing is not None and (existing.stopped_by or existing.token.cancelled):
        return False, {"ok": False, "status": "stopping", "job_id": existing.job_id,
                       "error": "Previous report is stopping" if lang == "en" else "上次生成正在停止，请稍后重试"}
    already_running = existing is not None and not existing.done_event.is_set() and not existing.stopped_by
    if already_running and existing is not None:
        job = existing
        if sid:
            job.subscribers.add(sid)
        if job.detached:
            _mark_origin_turn(app, job, sid, ctx)
            return await _accept_background(app, job, True)
    else:
        init_progress = _stage_label("scanning", lang)
        job = _ReportJob(
            job_id=_next_job_id(year),
            key=key,
            year=year,
            lang=lang,
            started_at=time.monotonic(),
            wall_started_at=time.time(),
            token=_RequestToken(),
            stage="scanning",
            progress=init_progress,
        )
        _record_progress(job, "scanning", init_progress)
        if sid:
            job.subscribers.add(sid)
        _JOBS[key] = job
        frozen_exclude = rpc._clone_value(exclude)
        task = jobs_bg.current().spawn(
            _run_job(app, job, force=bool(force), language=lang, exclude=frozen_exclude),
            name=f"annual_report.bg:{year}",
        )
        if isinstance(task, asyncio.Task):
            _JOB_TASKS[job.job_id] = task

    wait_budget = max(0.0, float(INLINE_WAIT_S))
    if wait_budget > 0:
        try:
            await asyncio.wait_for(job.done_event.wait(), timeout=wait_budget)
        except asyncio.TimeoutError:
            # 已经进入最后渲染阶段：给一个很短的宽限等它出完卡，避免只差零点几秒被硬拆成「转入后台」+ 卡片两条消息。
            if not job.done_event.is_set() and job.stage == "rendering":
                try:
                    await asyncio.wait_for(job.done_event.wait(), timeout=FINAL_STAGE_WAIT_S)
                except asyncio.TimeoutError:
                    pass
            if not job.done_event.is_set():
                _mark_origin_turn(app, job, sid, ctx)
                return await _accept_background(app, job, already_running)
    elif not job.done_event.is_set():
        _mark_origin_turn(app, job, sid, ctx)
        return await _accept_background(app, job, already_running)

    # 只要有一个等待者已收到后台承诺，所有订阅者就统一由持久交付路径处理。
    if job.detached:
        return False, _background_payload(job, already_running=already_running)
    if sid:
        job.delivered_sessions.add(sid)
    if job.error is not None:
        if isinstance(job.error, RpcError):
            raise job.error
        return True, {"error": rpc.failure_message(None, job.lang)}
    return True, (job.result if isinstance(job.result, dict) else {"error": "年度总结未产出结果"})
