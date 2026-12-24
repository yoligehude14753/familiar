# 年报独立后台专用链路：按 (data_dir, year) 全局唯一单飞，彻底脱离普通对话工具的 180s 超时与模型重试。
#
# 工作方式（「短等 + 自动无缝转后台」）：
#   1. generate 进来先检查或启动当前 (data_dir, year) 的唯一后台作业（bg.spawn + bg.thread，独立 30 分钟长预算）；
#   2. 工具先在原地短等 INLINE_WAIT_S（默认 20s）：
#      - 命中缓存 / 小盘面 20s 内跑完 → 原地同步交 5 屏年报卡片（零感知变化）；
#      - 超过 20s 仍在冷扫 → 工具不取消后台任务，立刻返回「已转入后台继续生成 + 当前进度」，解锁对话；
#   3. 后台任务跑完后，通过 Familiar 原生会话直推（post_agent_message + presentations.attach_ids）把 5 屏卡片
#      直接发回所有订阅会话并触发系统通知；真失败也推送清晰失败说明，不静默丢单。
from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ..base import clock
from ..base.rpc_base import RpcError
from ..chat.presentations import card_id
from ..jobs import bg as jobs_bg
from ..jobs import delegated
from ..store.events import TASKS_UPDATED
from . import rpc
from .census import _RequestToken, _drop_scan_flights_for_token, bypass_scan_cache

if TYPE_CHECKING:
    from ..app import App
    from ..base.tool_api import ToolContext

log = logging.getLogger("pam.annual_report.runner")

INLINE_WAIT_S = 20.0   # 短等窗口：命中缓存或小盘面直接当场出卡，超过则自动无缝转后台
FINAL_STAGE_WAIT_S = 5.0  # 到点时已进入最后 rendering 阶段的短宽限：等它把卡出完，别只差 0.15s 硬拆成两条消息
BG_TIMEOUT_S = 1800.0  # 独立后台长预算（30 分钟），脱离普通交互工具的 180s 限制
_MAX_HISTORY = 80
_MAX_RECENT = 16
_PROGRESS_NOTIFY_GAP_S = 2.0

_DELIVERY_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, sqlite3.Error)
_JOB_ERRORS = (*_DELIVERY_ERRORS, RpcError, TimeoutError)


@dataclass
class _ReportJob:
    job_id: str
    key: tuple[str, int]
    year: int
    lang: str
    started_at: float
    wall_started_at: float
    token: _RequestToken
    done_event: asyncio.Event = field(default_factory=asyncio.Event)
    stage: str = "queued"
    progress: str = ""
    history: list[str] = field(default_factory=list)
    detached: bool = False
    stopped_by: str = ""
    subscribers: set[str] = field(default_factory=set)
    delivered_sessions: set[str] = field(default_factory=set)
    origin_sid: str = ""
    origin_run_id: str = ""
    origin_turns: dict[str, str] = field(default_factory=dict)
    result: dict[str, Any] | None = None
    error: BaseException | None = None


_JOBS: dict[tuple[str, int], _ReportJob] = {}
_JOB_TASKS: dict[str, asyncio.Task[Any]] = {}
_RECENT_JOBS: dict[str, _ReportJob] = {}
_SEQ = 0


def _next_job_id(year: int) -> str:
    global _SEQ
    _SEQ += 1
    return f"arbg_{year}_{int(time.time())}_{_SEQ}"


def _stage_label(stage: str, lang: str) -> str:
    en = lang == "en"
    if stage == "scanning":
        return "Scanning local annual records" if en else "正在扫描本机年度记录"
    if stage == "analyzing":
        return "Analyzing themes and narrative" if en else "正在整理项目主题与叙事"
    if stage == "rendering":
        return "Rendering 5-screen report" if en else "正在生成 5 屏年度总结"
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
    elif not job.done_event.is_set():
        status = "running"
    elif job.error is not None or (isinstance(job.result, dict) and not job.result.get("ok")):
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
            if job.key[0] != data_key or not job.detached or job.done_event.is_set() or job.stopped_by:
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

    def mark_stopped(self, app: "App", key: str, by: str) -> None:
        job = _find_job(key)
        if job is not None:
            job.stopped_by = job.stopped_by or by

    async def stop(self, app: "App", key: str, why: str) -> dict[str, str]:
        job = _find_job(key)
        if job is None:
            raise KeyError(key)
        if job.done_event.is_set():
            return {"status": "cancelled" if job.stopped_by else "finished"}
        job.stopped_by = job.stopped_by or "user"
        _record_progress(job, "cancelled", "Stopped by user" if job.lang == "en" else "用户已停止后台生成")
        job.token.cancel()
        rpc._drop_flights_for_token(job.token)
        _drop_scan_flights_for_token(job.token)
        task = _JOB_TASKS.pop(job.job_id, None)
        if task is not None and not task.done():
            task.cancel()
        if _JOBS.get(job.key) is job:
            _JOBS.pop(job.key, None)
        _remember_recent(job)
        job.done_event.set()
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
    """为指定会话准备一张未占用的年报卡（优先 5 屏预览卡 html_widget，缺失时回退文件卡）。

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
    return result, (str(chosen_pid) if chosen_pid else None), (str(chosen_tok) if chosen_tok else None)


def _completion_copy(job: _ReportJob, result: dict[str, Any] | None, error: BaseException | None) -> tuple[str, str]:
    lang = str((result or {}).get("language") or job.lang or "zh")
    en = lang == "en"
    title = str((result or {}).get("title") or rpc.report_title(job.year, lang))
    if error is None and isinstance(result, dict) and result.get("ok"):
        if en:
            return title, f"Your {title} is ready. Open the card below to browse it."
        return title, f"{title} 已经在后台整理好了，点开下方卡片就能翻看。"
    detail = ""
    if isinstance(result, dict):
        detail = str(result.get("note") or result.get("error") or "").strip()
    elif error is not None:
        detail = str(error).strip()
    if en:
        return title, f"Background generation of your {title} did not complete: {detail or 'please try again later'}."
    return title, f"后台整理 {title} 没做成：{detail or '请稍后再试'}。"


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
    """发起回合是否仍在跑（TurnRegistry 的持有句柄还是那一轮；无 holder 时退回 busy）。"""
    turns = _turns_of(app)
    if turns is not None:
        holder_fn = getattr(turns, "holder", None)
        if callable(holder_fn):
            try:
                holder = holder_fn(sid)
            except _DELIVERY_ERRORS:
                return False
            if holder is None:
                return False
            return not turn_id or str(getattr(holder, "turn_id", "") or "") == turn_id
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


async def _wait_origin_turn(app: "App", sid: str, job: _ReportJob) -> None:
    """后台完成推卡前，等发起回合把「已转入后台」的回复落盘 / 收尾，保证卡片始终排在那句话之后。"""
    if sid not in job.origin_turns and job.origin_sid != sid:
        return
    turn_id = job.origin_turns.get(sid, job.origin_run_id if job.origin_sid == sid else "")
    while _origin_turn_active(app, sid, turn_id):
        await asyncio.sleep(0.02)


def _deliver_to_session(app: "App", sid: str, job: _ReportJob) -> None:
    store = getattr(app, "session_store", None)
    if store is None or not callable(getattr(store, "post_agent_message", None)):
        return
    archived_fn = getattr(store, "archived", None)
    if callable(archived_fn):
        try:
            if archived_fn(sid):
                return
        except _DELIVERY_ERRORS:
            return
    title, text = _completion_copy(job, job.result, job.error)
    chosen_pid: str | None = None
    if job.error is None and isinstance(job.result, dict) and job.result.get("ok"):
        _, chosen_pid, _ = prepare_delivery_card(app, sid, job.result)
    meta = {"source": "reply", "notify_title": title, "notify_text": text}
    mid = store.post_agent_message(sid, text, meta=meta)
    if chosen_pid:
        app.presentations.attach_ids([chosen_pid], sid, mid)


async def _run_job(app: "App", job: _ReportJob, *, force: bool, language: str | None,
                   exclude: dict[str, Any] | None) -> None:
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

    def fn() -> Any:
        # force=true 必须真正绕过 scan_cache 旧缓存读取，重新解析后写回最新缓存；普通扫描行为不变。
        with bypass_scan_cache(bool(force)):
            return rpc.generate(app, force=bool(force), **options)

    try:
        job.result = await jobs_bg.current().thread(
            rpc._run_with_token,
            job.token,
            fn,
            on_progress,
            on_stage,
            kind="annual_report",
            name="annual_report.generate",
            timeout_s=BG_TIMEOUT_S,
        )
        if not job.stopped_by:
            if isinstance(job.result, dict) and job.result.get("ok"):
                _record_progress(job, "done", _stage_label("done", job.lang))
            else:
                detail = str((job.result or {}).get("note") or (job.result or {}).get("error") or "")
                _record_progress(job, "error", detail or _stage_label("error", job.lang))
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
        if not job.stopped_by:
            _record_progress(job, "error", str(exc) or _stage_label("error", job.lang))
        log.warning("年报独立后台任务异常 job=%s year=%s: %r", job.job_id, job.year, exc)
    finally:
        _JOB_TASKS.pop(job.job_id, None)
        if _JOBS.get(job.key) is job:
            _JOBS.pop(job.key, None)
        _remember_recent(job)
        job.done_event.set()
        _notify_delegated(app, job)

    if job.stopped_by:
        return
    # 让正在短等窗口内的调用方先拿到结果并记进 delivered_sessions，避免同一会话收到两份卡片。
    await asyncio.sleep(0)
    pending = [sid for sid in list(job.subscribers) if sid and sid not in job.delivered_sessions]
    for sid in pending:
        await _wait_origin_turn(app, sid, job)
        try:
            _deliver_to_session(app, sid, job)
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
            "and the 5-screen report card will be posted into this chat automatically once finished. "
            "Let the user know they can keep chatting; do NOT report failure, retry, or call annual_report.generate again."
        )
    else:
        note = (
            f"{job.year} 年度总结已转入独立后台通道继续生成（当前：{progress}，已耗时 {elapsed} 秒），"
            "输入框上方的「交办的事」任务条可随时查看实时进度或取消，完成后会自动把 5 屏报告卡片发到当前对话。"
            "请如实告知用户正在后台生成、期间可以正常继续聊天，不要判为失败，也不要重试或重复调用 annual_report.generate。"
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
    key = (rpc._data_dir_key(app), year)

    existing = _JOBS.get(key)
    already_running = existing is not None and not existing.done_event.is_set() and not existing.stopped_by
    if already_running and existing is not None:
        job = existing
        if sid:
            job.subscribers.add(sid)
        if job.detached:
            _mark_origin_turn(app, job, sid, ctx)
            _notify_delegated(app, job)
            return False, _background_payload(job, already_running=True)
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
        task = jobs_bg.current().spawn(
            _run_job(app, job, force=force, language=language, exclude=exclude),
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
                job.detached = True
                _mark_origin_turn(app, job, sid, ctx)
                _notify_delegated(app, job)
                return False, _background_payload(job, already_running=already_running)
    elif not job.done_event.is_set():
        job.detached = True
        _mark_origin_turn(app, job, sid, ctx)
        _notify_delegated(app, job)
        return False, _background_payload(job, already_running=already_running)

    if sid:
        job.delivered_sessions.add(sid)
    if job.error is not None:
        if isinstance(job.error, RpcError):
            raise job.error
        return True, {"error": str(job.error)}
    return True, (job.result if isinstance(job.result, dict) else {"error": "年度总结未产出结果"})
