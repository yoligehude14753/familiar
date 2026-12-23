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
from functools import partial
from typing import TYPE_CHECKING, Any

from ..base import clock
from ..base.rpc_base import RpcError
from ..chat.presentations import card_id
from ..jobs import bg as jobs_bg
from . import rpc
from .census import _RequestToken, _drop_scan_flights_for_token

if TYPE_CHECKING:
    from ..app import App
    from ..base.tool_api import ToolContext

log = logging.getLogger("pam.annual_report.runner")

INLINE_WAIT_S = 20.0   # 短等窗口：命中缓存或小盘面直接当场出卡，超过则自动无缝转后台
BG_TIMEOUT_S = 1800.0  # 独立后台长预算（30 分钟），脱离普通交互工具的 180s 限制

_DELIVERY_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, sqlite3.Error)
_JOB_ERRORS = (*_DELIVERY_ERRORS, RpcError, TimeoutError)


@dataclass
class _ReportJob:
    job_id: str
    key: tuple[str, int]
    year: int
    lang: str
    started_at: float
    token: _RequestToken
    done_event: asyncio.Event = field(default_factory=asyncio.Event)
    stage: str = "queued"
    progress: str = ""
    detached: bool = False
    subscribers: set[str] = field(default_factory=set)
    delivered_sessions: set[str] = field(default_factory=set)
    result: dict[str, Any] | None = None
    error: BaseException | None = None


_JOBS: dict[tuple[str, int], _ReportJob] = {}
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
    return "Preparing annual report" if en else "正在准备生成年度总结"


def can_background(app: "App", ctx: "ToolContext") -> bool:
    """只有真实聊天会话（有 session_id 且宿主具备会话直推能力）才启用独立后台推卡链路。"""
    sid = str(getattr(ctx, "session_id", "") or "")
    if not sid:
        return False
    store = getattr(app, "session_store", None)
    presentations = getattr(app, "presentations", None)
    return (store is not None and callable(getattr(store, "post_agent_message", None))
            and presentations is not None and callable(getattr(presentations, "attach_ids", None)))


def active_job(app: "App", year: int | None = None) -> _ReportJob | None:
    y = int(year) if year is not None else int(clock.now_local().year)
    return _JOBS.get((rpc._data_dir_key(app), y))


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
    def on_progress(text: str) -> None:
        if text:
            job.stage = "scanning"
            job.progress = str(text)

    def on_stage(stage: str, detail: str) -> None:
        job.stage = stage
        if detail:
            job.progress = detail

    options: dict[str, Any] = {"language": language} if language in ("zh", "en") else {}
    if exclude:
        options["exclude"] = exclude
    fn = partial(rpc.generate, app, force=bool(force), **options)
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
    except asyncio.CancelledError:
        job.token.cancel()
        rpc._drop_flights_for_token(job.token)
        _drop_scan_flights_for_token(job.token)
        job.error = RuntimeError("年度总结后台生成已取消")
        raise
    except _JOB_ERRORS as exc:
        if isinstance(exc, TimeoutError):
            job.token.cancel()
            rpc._drop_flights_for_token(job.token)
            _drop_scan_flights_for_token(job.token)
        job.error = exc
        log.warning("年报独立后台任务异常 job=%s year=%s: %r", job.job_id, job.year, exc)
    finally:
        if _JOBS.get(job.key) is job:
            _JOBS.pop(job.key, None)
        job.done_event.set()

    # 让正在短等窗口内的调用方先拿到结果并记进 delivered_sessions，避免同一会话收到两份卡片。
    await asyncio.sleep(0)
    pending = [sid for sid in list(job.subscribers) if sid and sid not in job.delivered_sessions]
    for sid in pending:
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
            f"({progress}, elapsed {elapsed}s). The 5-screen report card will be posted into this chat "
            "automatically once finished. Let the user know they can keep chatting; "
            "do NOT report failure, retry, or call annual_report.generate again."
        )
    else:
        note = (
            f"{job.year} 年度总结已转入独立后台通道继续生成（当前：{progress}，已耗时 {elapsed} 秒），"
            "完成后会自动把 5 屏报告卡片发到当前对话。请如实告知用户正在后台生成、期间可以正常继续聊天，"
            "不要判为失败，也不要重试或重复调用 annual_report.generate。"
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
    already_running = existing is not None and not existing.done_event.is_set()
    if already_running and existing is not None:
        job = existing
        if sid:
            job.subscribers.add(sid)
        if job.detached:
            return False, _background_payload(job, already_running=True)
    else:
        job = _ReportJob(
            job_id=_next_job_id(year),
            key=key,
            year=year,
            lang=lang,
            started_at=time.monotonic(),
            token=_RequestToken(),
            stage="scanning",
            progress=_stage_label("scanning", lang),
        )
        if sid:
            job.subscribers.add(sid)
        _JOBS[key] = job
        jobs_bg.current().spawn(
            _run_job(app, job, force=force, language=language, exclude=exclude),
            name=f"annual_report.bg:{year}",
        )

    wait_budget = max(0.0, float(INLINE_WAIT_S))
    if wait_budget > 0:
        try:
            await asyncio.wait_for(job.done_event.wait(), timeout=wait_budget)
        except asyncio.TimeoutError:
            job.detached = True
            return False, _background_payload(job, already_running=already_running)
    elif not job.done_event.is_set():
        job.detached = True
        return False, _background_payload(job, already_running=already_running)

    if sid:
        job.delivered_sessions.add(sid)
    if job.error is not None:
        if isinstance(job.error, RpcError):
            raise job.error
        return True, {"error": str(job.error)}
    return True, (job.result if isinstance(job.result, dict) else {"error": "年度总结未产出结果"})
