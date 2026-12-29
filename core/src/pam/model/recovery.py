"""Core 原生模型恢复编排：inspect / start_and_use / verify_and_use / install_and_use。

同一 App 同一时刻只允许一个可能修改模型配置的恢复操作；操作记录存放在 engines._state(app)["recovery"]，
由本模块统一维护 operation_id / stage / expected_order_rev / 目标身份快照，最终配置一次原子写入。
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import secrets
import sqlite3
import time
from typing import TYPE_CHECKING

from ..base import locale
from ..base.rpc_base import RpcError
from ..conf.config import PLATFORM, SRC_PREFIX
from . import model_errors
from .model_sources import (SourceError, _UNSUPPORTED, _conflict, _merge_capability_checks, capability_checks_of)

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.recovery")

RECOVER_ACTIONS = ("inspect", "start_and_use", "verify_and_use", "install_and_use")
RECOVER_BUDGET_S = 300.0  # 对齐 DSH 300s 流空闲上限与本地冷加载（分钟级）；外层 models.recover 路由超时留到 360s
OP_WAIT_POLL_S = 0.15  # 等待已有恢复操作终态的轮询间隔：别 50Hz 空转 315 秒
_REQUEST_KEYS = ("engine_id", "source_id", "model", "plan_model", "port", "requested_model")

# 稳定 reason_code → 给用户看的一句话。reason_code 只给程序分支用，不能原样当 error 文案漏到端上。
_REASON_TEXT = {
    "busy": "已经有别的引擎在运行，等它停下来再试",
    "vram": "显存不够跑这个模型，换个小一点的",
    "no_chat_model": "引擎没有可聊天的模型",
    "model_not_found": "原来选择的模型已不在这个引擎中，请重新选择可用模型或修改来源",
    "ambiguous_target": "这个引擎里有多个模型，请先选择一个具体模型再接入。",
    "config_changed": "验证期间配置发生变化，原配置已保留",
    "verify_failed": "验证没有通过，原配置已保留",
    "verify_timeout": "验证超时，请稍后再试。",
    "start_failed": "引擎启动失败",
    "startup": "引擎启动失败",
    "not_startable": "这个引擎现在无法启动",
    "engine_not_found": "没有找到这个本机引擎实例，请重新查找",
    "operation_changed": "已有新的恢复操作，请重新检查模型状态。",
    "save_failed": "保存模型配置失败，请再试一次。",
    "sync_failed": "模型配置已保存，但运行时同步失败，请重启 Familiar 后再试",
    "install_start_failed": "没能开始安装",
    "install_target_missing": "找不到安装目标，请重新检查安装",
    "install_replaced": "已被新的安装任务替换",
    "install_failed": "安装没有成功",
    "external_in_progress": "已经有一个安装或启动任务在进行，等它结束再试",
    "already_running": "已有安装任务在进行",
    "marker_missing_or_invalid": "Familiar 安装记录不完整，请重新安装推理引擎",
    "marker_preset_mismatch": "Familiar 安装记录与当前预设不一致，请重新安装推理引擎",
    "marker_model_mismatch": "已安装的模型和安装计划不一致，请重新检查安装",
    "marker_port_mismatch": "已安装引擎的端口和安装计划不一致，请重新检查安装",
    "not_found": "目标不存在，请重新检查",
    "cancelled": "操作已取消，没有改动模型配置。",
}


def reason_message(code) -> str:
    """把内部 reason_code 转成可以直接展示给用户的原因；没有登记的不是文案，返回空串。"""
    return _REASON_TEXT.get(str(code or "").strip(), "")


class _OpBusy(Exception):
    def __init__(self, op: dict):
        super().__init__("busy")
        self.op = op


class _ConfigChanged(Exception):
    def __init__(self, rev: int, reason: str = "config_changed"):
        super().__init__(reason)
        self.rev = rev
        self.reason = reason


class _SaveFailed(Exception):
    """配置提交失败：已收口为操作终态后，由外层显式转换为失败结果返回。"""
    def __init__(self, result: dict):
        super().__init__("save_failed")
        self.result = result


def _new_op_id() -> str:
    return "op" + secrets.token_hex(6)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _revision(app: "App") -> int:
    return int(app.model_sources._load().get("order_rev") or 0)


def _check_rev(app: "App", rev) -> None:
    if rev is None:
        return
    if isinstance(rev, bool) or not isinstance(rev, int):
        raise SourceError("rev 要是整数")
    if rev != _revision(app):
        raise _conflict()


def _eng_state(app: "App") -> dict:
    from . import engines
    return engines._state(app)


def _current_op(app: "App") -> dict | None:
    op = _eng_state(app).get("recovery")
    return op if isinstance(op, dict) else None


def op_error_detail(op: dict) -> str:
    """失败恢复操作的原始错误详情（≤240 字）：优先 op 自身，其次 test 汇总 / 第一个失败检查项，保住原始分类与详情。"""
    if not isinstance(op, dict):
        return ""
    raw = op.get("error_detail")
    test = op.get("test")
    if not raw and isinstance(test, dict):
        raw = test.get("error_detail")
        if not raw and isinstance(test.get("checks"), list):
            for c in test["checks"]:
                if isinstance(c, dict) and not c.get("ok") and c.get("error_detail"):
                    raw = c["error_detail"]
                    break
    if not raw:
        raw = op.get("error")
    if not isinstance(raw, str):
        raw = str(raw or "")
    return raw.strip()[:240]


def _public_op(app: "App", op: dict) -> dict:
    state = op.get("state") or "idle"
    recommended = {"running": "wait", "failed": "retry", "cancelled": "retry",
                   "ready": "none", "awaiting_confirmation": "inspect", "blocked": "inspect_local"}.get(state, "inspect_local")
    out = {"version": 2, "single_commit": True, "precise_targets": True, "state": state,
           "recommended_action": recommended, "revision": op.get("revision", _revision(app))}
    for k in ("operation_id", "action", "stage", "engine_id", "source_id", "reason_code"):
        if op.get(k) is not None:
            out[k] = op[k]
    if op.get("error"): out["error"] = str(op["error"])
    if state == "failed":
        if not out.get("error"):
            msg = reason_message(op.get("reason_code"))
            if msg:
                out["error"] = msg
        detail = op_error_detail(op)
        if detail:
            out["error_detail"] = detail
    if op.get("choices"): out["choices"] = [dict(c) for c in op["choices"] if isinstance(c, dict)]
    return out


def _emit(app: "App", op: dict) -> bool:
    """只覆盖同操作 / 无竞争操作的全局记录；旧 watcher 的迟到发布不能覆盖新操作。"""
    st = _eng_state(app)
    cur = st.get("recovery")
    cur_id = cur.get("operation_id") if isinstance(cur, dict) else None
    op_id = op.get("operation_id")
    if cur_id and op_id and cur_id != op_id:
        if isinstance(cur, dict) and cur.get("state") == "running":
            return False
    if cur_id and not op_id and isinstance(cur, dict) and cur.get("state") == "running":
        return False
    st["recovery"] = dict(op)
    public = model_errors.public_model_result(_public_op(app, op), locale.effective(app))
    app.bus.emit("models.updated", {"recovery": public})
    return True


def _request_sig(action: str, fields: dict) -> dict:
    return {"action": action, **{k: fields.get(k) for k in _REQUEST_KEYS}}


def _same_request(op: dict, sig: dict) -> bool:
    return all(op.get(k) == v for k, v in sig.items())


def begin_operation(app: "App", action: str, *, stage: str = "planning", rev: int | None = None,
                    **fields) -> tuple[dict, bool]:
    """受理恢复操作：同步检查版本与当前活动操作；重复点击返回原 operation_id，竞争返回 _OpBusy。
    operation_id 统一由本函数生成，调用方不再传入或猜测。"""
    if "operation_id" in fields:
        raise SourceError("operation_id 由 Familiar 统一生成，不能在请求字段里指定")
    current_rev = _revision(app)
    if rev is not None:
        _check_rev(app, rev)
    sig = _request_sig(action, fields)
    active = _current_op(app)
    if isinstance(active, dict) and active.get("state") == "running":
        if _same_request(active, sig) and active.get("expected_order_rev") == current_rev:
            # 自动接入正在跑（preserve_order=True）时用户显式点「接入并使用」（keep_order=False）：
            # 复用同一操作，但把最终意图升级为用户明确的置顶，commit 读取升级后的 preserve_order。
            if fields.get("preserve_order") is False and active.get("preserve_order"):
                active = {**active, "preserve_order": False}
                _emit(app, active)
            return active, True
        raise _OpBusy(active)
    op = {"version": 1, "operation_id": _new_op_id(), "action": action,
          "state": "running", "stage": stage, "revision": current_rev,
          "expected_order_rev": current_rev, "updated_at": _now_ms(), **fields}
    _emit(app, op)
    return op, False


def advance_operation(app: "App", operation_id: str, stage: str, **fields) -> dict | None:
    op = _current_op(app)
    if not isinstance(op, dict) or op.get("operation_id") != operation_id or op.get("state") != "running":
        return None
    op = {**op, "stage": stage, "updated_at": _now_ms(), **fields}
    if _emit(app, op):
        return op
    return None


def finish_operation(app: "App", operation_id: str, state: str, reason_code: str | None = None, **fields) -> dict | None:
    """终止操作：必须匹配 operation_id 且原记录仍为 running；已终止操作不接受第二次结束。"""
    op = _current_op(app)
    if not isinstance(op, dict) or op.get("operation_id") != operation_id or op.get("state") != "running":
        return None
    out = {**op, "state": state, "updated_at": _now_ms(), **fields}
    if reason_code is not None:
        out["reason_code"] = reason_code
    out.setdefault("revision", _revision(app))
    if "revision" not in fields:
        out["revision"] = _revision(app)
    if _emit(app, out):
        return out
    return None


def _fail(app: "App", operation_id: str, stage: str, reason_code: str, **extra) -> dict:
    extra = dict(extra)
    if not extra.get("error"):
        msg = reason_message(reason_code)
        if msg:
            extra["error"] = msg
    op = finish_operation(app, operation_id, "failed", reason_code=reason_code, stage=stage, **extra)
    return _result_from_op(app, op, ok=False, reason_code=reason_code, **extra)


def _exception_message(app: "App", reason: str) -> str:
    log.exception("Model recovery failed: %s", reason)
    return model_errors.message(reason, locale.effective(app))


def _verify_exception(app: "App", op_id: str, exc: Exception) -> dict:
    reason = getattr(exc, "kind", None) or getattr(exc, "code", None)
    if not isinstance(reason, str) or reason not in model_errors.MESSAGES or reason == "paid_fallback_needs_ok":
        reason = "verify_failed"
    return _fail(app, op_id, "verifying", reason, error=_exception_message(app, reason))


def _result_from_op(app: "App", op: dict | None, **extra) -> dict:
    cur = _revision(app)
    base = {"ok": False, "state": (op or {}).get("state") or "failed",
            "stage": (op or {}).get("stage"), "operation_id": (op or {}).get("operation_id"),
            "engine_id": (op or {}).get("engine_id"), "source_id": (op or {}).get("source_id"),
            "revision": (op or {}).get("revision", cur), "order_rev": cur,
            "recovery": _public_op(app, op) if isinstance(op, dict) else None}
    if isinstance(op, dict) and op.get("choices"):
        base["choices"] = [dict(c) for c in op["choices"] if isinstance(c, dict)]
    base.update(extra)
    return base


def _busy_result(app: "App", active: dict, **extra) -> dict:
    return {"ok": False, "state": "failed", "stage": active.get("stage"), "reason_code": "busy",
            "operation_id": active.get("operation_id"), "engine_id": active.get("engine_id"),
            "source_id": active.get("source_id"), "recovery": _public_op(app, active),
            "order_rev": _revision(app), **extra}


def _running_result(app: "App", op: dict, **extra) -> dict:
    return {"ok": True, "state": "running", "stage": op.get("stage"), "operation_id": op.get("operation_id"),
            "engine_id": op.get("engine_id"), "source_id": op.get("source_id"),
            "revision": op.get("revision", _revision(app)), "order_rev": _revision(app),
            "recovery": _public_op(app, op), **extra}


def _endpoint_snapshots(app: "App", base_url: str) -> dict:
    from . import engines
    ms = app.model_sources
    key = engines._key(base_url)
    out: dict[str, dict] = {}
    for it in ms._load()["items"]:
        if not it.get("base_url") or it.get("type") == "share":
            continue
        if engines._key(it["base_url"]) == key:
            snap = ms.source_snapshot(it["id"])
            if snap is not None:
                out[it["id"]] = snap
    return out


def _match_keys(app: "App", base_url: str, wire: str | None) -> list[list]:
    from . import engines
    refs = engines._source_refs(app)
    matches = engines._refs_for(refs, base_url, wire, wire) if wire else engines._refs_for(refs, base_url, None, None)
    return sorted([[str(m.get("id") or ""), str(m.get("provider_name") or ""), str(m.get("alias") or ""),
                    str(m.get("wire_model") or "")] for m in matches])


def _endpoint_matches(app: "App", base_url: str, wire: str | None) -> list[dict]:
    from . import engines
    refs = engines._source_refs(app)
    return engines._refs_for(refs, base_url, wire, wire) if wire else engines._refs_for(refs, base_url, None, None)


def _mark_verified_health(app: "App", sid: str, *, provider_name: str | None, alias: str | None) -> None:
    """提交后只在当前映射下更新本次目标 Provider 的精确健康证据，不把平台组其他 Provider 一并标成功。
    PLATFORM 必须同时给出精确 provider_name 与 alias，缺任一项就不标记任何 Provider。"""
    llm = getattr(app, "llm", None)
    if llm is None or not hasattr(llm, "health"):
        return
    ms = app.model_sources
    keys: list[str] = []
    if sid == PLATFORM:
        pn = str(provider_name or "").strip()
        al = str(alias or "").strip()
        if not pn or not al:
            return
        keys = [pn, f"{pn}|{al}"]
    else:
        provs = ms._providers_for_sid(sid)
        for p in provs:
            keys += [p.name, f"{p.name}|{SRC_PREFIX + sid}"]
    if keys:
        llm._maybe_generation()
        llm.health.success(keys, generation=getattr(llm, "_generation", ""))


def _context_snapshot(app: "App", *, sid: str | None, base_url: str | None = None,
                      target_enabled: bool | None = None, matches: list | None = None) -> dict:
    ms = app.model_sources
    d = ms._load()
    disabled = set(d.get("disabled") or [])
    out: dict = {"expected_target_enabled": target_enabled,
                 "expected_matches": matches,
                 "accept_snapshots": _endpoint_snapshots(app, base_url) if base_url else {}}
    if sid:
        out["expected_source_identity"] = ms.source_snapshot(sid)
        out["expected_target_enabled"] = sid not in disabled
    return out


def _commit_verified_target_tx(app: "App", operation_id: str, prepared: dict) -> dict:
    """最终版本 / 身份核对 + 一次原子配置写入（db.write + kv_set_tx）；成功后同步 Provider 并发布 ready。"""
    from . import engines
    ms = app.model_sources
    op = _current_op(app)
    if not isinstance(op, dict) or op.get("operation_id") != operation_id or op.get("state") != "running":
        return {"ok": False, "state": "failed", "stage": "saving", "reason_code": "operation_changed",
                "order_rev": _revision(app), "recovery": _public_op(app, op) if isinstance(op, dict) else None}
    sid = str(prepared.get("sid") or "")
    kind = str(prepared.get("kind") or "")
    target = prepared.get("target") or op.get("target") or {}
    platform_target = prepared.get("platform_target") or op.get("platform_target")
    checks = prepared.get("checks")
    new_json = ""
    old_json = ""
    changed_order = False

    def _conflict(rev: int, reason: str = "config_changed"):
        raise _ConfigChanged(rev, reason)

    try:
        with app.db.write() as conn:
            d = ms._load()
            cur_rev = int(d.get("order_rev") or 0)
            if op.get("expected_order_rev") is not None and cur_rev != int(op["expected_order_rev"]):
                _conflict(cur_rev)
            # 引擎目标快照与操作记录一致
            op_target = op.get("target")
            if isinstance(op_target, dict) and isinstance(target, dict):
                for k in ("engine_id", "endpoint", "service_kind", "installation"):
                    if k in op_target and k in target and op_target.get(k) != target.get(k):
                        _conflict(cur_rev)
                # 安装计划 ID 与真实聊天模型是两套值：安装路径由 complete_install_use 核对实际模型，
                # 这里只对明确指定目标模型的启动/验证操作锁定 wire_model。
                if op.get("action") != "install_and_use" and op_target.get("wire_model") \
                        and target.get("wire_model") != op_target.get("wire_model"):
                    _conflict(cur_rev)
            disabled = set(d.get("disabled") or [])
            if sid and "expected_target_enabled" in op and op.get("expected_target_enabled") is not None:
                if (sid not in disabled) != bool(op["expected_target_enabled"]):
                    _conflict(cur_rev)
            old = copy.deepcopy(d)
            if kind in ("existing_user", "existing_share"):
                it = next((x for x in d["items"] if x.get("id") == sid), None)
                if it is None:
                    _conflict(cur_rev)
                snap = ms.source_snapshot(sid)
                exp = op.get("expected_source_identity")
                if exp is not None and snap != exp:
                    _conflict(cur_rev)
                if prepared.get("expected_rev") is not None and int(it.get("rev") or 0) != int(prepared["expected_rev"]):
                    _conflict(cur_rev)
                if checks is not None:
                    it["checks"] = list(checks)
                    it["last_checks"] = list(checks)
                    it["capability_checks"] = _merge_capability_checks(capability_checks_of(it), checks)
                    it["tested_at"] = _now_ms()
            elif kind == "existing_platform":
                valid = ms._valid_platform_target(platform_target)
                if valid is None:
                    _conflict(cur_rev)
                op_pt = op.get("platform_target")
                if isinstance(op_pt, dict) and valid != ms._valid_platform_target(op_pt):
                    _conflict(cur_rev)
                platform_target = valid
                prefs = dict(d.get("prefs") or {})
                plat_prefs = dict(prefs.get(PLATFORM) or {})
                plat_prefs["chat_target"] = valid
                prefs[PLATFORM] = plat_prefs
                d["prefs"] = prefs
            elif kind == "new_user":
                item = prepared.get("item")
                if not isinstance(item, dict) or not item.get("id"):
                    _conflict(cur_rev)
                if any(x.get("id") == item["id"] for x in d["items"]):
                    _conflict(cur_rev)
                if op.get("expected_matches") is not None:
                    wire = str((target or {}).get("wire_model") or item.get("model") or "")
                    current = _match_keys(app, str((target or {}).get("endpoint") or item.get("base_url") or ""), wire)
                    if current != sorted(op["expected_matches"]):
                        _conflict(cur_rev)
                d["items"].append(item)
                if op.get("preserve_order"):
                    from .model_sources import place_new
                    d["order"] = place_new(d.get("order") or [], d["items"], item)
            else:
                _conflict(cur_rev)
            # 启用并置首（和其他配置变更同一笔事务）
            if sid and not op.get("preserve_order"):
                d["disabled"] = [x for x in d.get("disabled") or [] if x != sid]
                order = [x for x in d.get("order") or [] if x != sid]
                if sid != PLATFORM or any(not getattr(p, "user", False) for p in ms.cfg.providers):
                    order = [sid, *order]
                d["order"] = order
            changed_order = ms._normalize_config(d, old, "models.recover")
            new_json = json.dumps(d, ensure_ascii=False, sort_keys=True)
            old_json = json.dumps(old, ensure_ascii=False, sort_keys=True)
            if new_json != old_json:
                app.db.kv_set_tx(conn, "models.sources", new_json)
    except _ConfigChanged as e:
        op = finish_operation(app, operation_id, "failed", reason_code=e.reason, stage="saving", revision=e.rev)
        return {"ok": False, "state": "failed", "stage": "saving", "reason_code": e.reason, "order_rev": e.rev,
                "operation_id": operation_id, "engine_id": (op or {}).get("engine_id"),
                "source_id": (op or {}).get("source_id"),
                "saved": False, "recovery": _public_op(app, op) if isinstance(op, dict) else None}
    except (sqlite3.DatabaseError, AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError) as e:
        error = _exception_message(app, "save_failed")
        op = finish_operation(app, operation_id, "failed", reason_code="save_failed", stage="saving", error=error)
        raise _SaveFailed({
            "ok": False, "state": "failed", "stage": "saving", "reason_code": "save_failed",
            "order_rev": _revision(app), "error": error, "saved": False,
            "operation_id": operation_id, "engine_id": (op or {}).get("engine_id"),
            "source_id": (op or {}).get("source_id"),
            "recovery": _public_op(app, op) if isinstance(op, dict) else None,
        }) from e

    # 数据库已经提交：运行时同步失败也不假装回滚
    try:
        if new_json != old_json:
            ms._raw = new_json
        ms.sync(force=True)
        ms.bus.emit("models.updated", {"order": ms._load().get("order") or []})
    except (sqlite3.DatabaseError, AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):
        ms._raw = None
        try:
            ms.sync(force=True)
            ms.bus.emit("models.updated", {"order": ms._load().get("order") or []})
        except (sqlite3.DatabaseError, AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):
            error = _exception_message(app, "sync_failed")
            op = finish_operation(app, operation_id, "failed", reason_code="sync_failed", stage="saving", error=error)
            return {"ok": False, "state": "failed", "stage": "saving", "reason_code": "sync_failed",
                    "saved": True, "order_rev": _revision(app), "error": error,
                    "operation_id": operation_id, "engine_id": (op or {}).get("engine_id"),
                    "source_id": (op or {}).get("source_id"),
                    "recovery": _public_op(app, op) if isinstance(op, dict) else None}
    # 写入当前版本的验证事实（健康证据按实际映射精确更新）
    try:
        if kind == "existing_platform" and isinstance(platform_target, dict):
            _mark_verified_health(app, sid, provider_name=platform_target.get("provider_name"), alias=platform_target.get("alias"))
        elif kind in ("existing_user", "existing_share", "new_user"):
            _mark_verified_health(app, sid, provider_name=None, alias=None)
    except (AttributeError, KeyError, RuntimeError, TypeError, ValueError):  # 健康通知失败不影响已保存的配置结果
        pass
    rev = _revision(app)
    op = finish_operation(app, operation_id, "ready", stage="done", source_id=sid, revision=rev,
                          target=target or None, platform_target=platform_target,
                          **({"test": prepared["test"]} if isinstance(prepared.get("test"), dict) else {}))
    if prepared.get("defer_capabilities") and sid:
        try:
            ms.schedule_capabilities(sid, target=platform_target if sid == PLATFORM else None)
        except (AttributeError, RuntimeError, OSError, ValueError, TypeError):
            pass
    return {"ok": True, "state": "ready", "stage": "done", "operation_id": operation_id,
            "engine_id": (op or {}).get("engine_id"), "source_id": sid, "order_rev": rev,
            "revision": rev, "saved": True, "recovery": _public_op(app, op) if isinstance(op, dict) else None,
            **({"test": prepared["test"]} if isinstance(prepared.get("test"), dict) else {}),
            **({"checks": (prepared["test"].get("checks") or [])} if isinstance(prepared.get("test"), dict) else {})}


def commit_verified_target(app: "App", operation_id: str, prepared: dict) -> dict:
    """原子提交配置；意外的持久化失败转换为明确 failed/save_failed/saved=False 结果。"""
    try:
        return _commit_verified_target_tx(app, operation_id, prepared)
    except _SaveFailed as exc:
        return exc.result


def _retest_target_for(sid: str, target: dict | None) -> dict | None:
    if not target:
        return None
    out = dict(target)
    if sid == PLATFORM:
        out.setdefault("model", out.get("wire_model") or out.get("alias") or "")
    return out


async def _run_verify(app: "App", op: dict, sid: str, *, target: dict | None = None) -> dict:
    ms = app.model_sources
    op_id = op["operation_id"]
    try:
        async with asyncio.timeout(RECOVER_BUDGET_S):
            res = await ms.retest(sid, level="basic", target=_retest_target_for(sid, target), persist=False,
                                  only_checks=("reply", "tools"))
    except asyncio.CancelledError:
        finish_operation(app, op_id, "cancelled", stage="verifying", reason_code="cancelled")
        raise
    except TimeoutError:
        return _fail(app, op_id, "verifying", "verify_timeout")
    except (sqlite3.DatabaseError, AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError) as e:
        return _verify_exception(app, op_id, e)
    if res.get("stale"):
        return _fail(app, op_id, "verifying", "config_changed")
    if not res.get("ok"):
        reason = str(res.get("error_kind") or res.get("error_code") or "verify_failed")
        return _fail(app, op_id, "verifying", reason, test=res, error=res.get("error"))
    advance_operation(app, op_id, "saving")
    checks = res.get("checks") or []
    if sid == PLATFORM:
        t = target or {}
        pt = {k: t.get(k) for k in ("provider_name", "endpoint", "alias", "wire_model")} if t else None
        if not pt or not all(pt.values()):
            # 没有显式目标时以刚锁定并验证的 provider 为准（从 op 里取不到则用 retest 前的目标）
            pt = op.get("platform_target")
        prepared = {"kind": "existing_platform", "sid": PLATFORM, "target": op.get("target"),
                    "platform_target": pt, "checks": checks, "defer_capabilities": True, "test": res}
    else:
        prepared = {"kind": "existing_share" if op.get("source_kind") == "share" else "existing_user",
                    "sid": sid, "target": op.get("target"), "checks": checks,
                    "expected_rev": (op.get("expected_source_identity") or {}).get("rev"),
                    "defer_capabilities": True, "test": res}
    try:
        result = commit_verified_target(app, op_id, prepared)
    except asyncio.CancelledError:
        finish_operation(app, op_id, "cancelled", reason_code="cancelled", stage="saving")
        raise
    except (sqlite3.DatabaseError, AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):
        return _fail(app, op_id, "saving", "save_failed", error=_exception_message(app, "save_failed"))
    result["test"] = res
    return result


async def _verify_and_use(app: "App", sid: str, *, target: dict | None = None, rev: int | None = None,
                          engine_id: str | None, wait: bool = False) -> dict:
    ms = app.model_sources
    row = next((r for r in ms.view(refresh=False)["sources"] if r["id"] == sid), None)
    if row is None:
        raise SourceError("没有这个模型来源")
    platform_target = None
    target_for_retest = dict(target) if target else None
    if sid == PLATFORM:
        if target and target.get("provider_name") and target.get("alias") and target.get("wire_model"):
            platform_target = ms._valid_platform_target(target)
            if platform_target is None:
                raise SourceError("目标平台 Provider 或模型映射已变化")
        else:
            prov, alias = ms._platform_target(target)
            if prov is None:
                if getattr(ms, "_platform_target_error", None) == "ambiguous_target":
                    raise SourceError("ambiguous_target：平台里有多个目标都匹配这个引擎，请重新选择具体目标")
                raise SourceError("平台模型没有可测试的 Provider（config.toml 未配置对应平台目标）")
            platform_target = {"provider_name": prov.name, "endpoint": engines_endpoint(prov.base_url),
                               "alias": alias, "wire_model": prov.upstream_model(alias)}
        target_for_retest = {**platform_target, "base_url": platform_target["endpoint"], "model": platform_target["wire_model"]}
    elif target:
        ep = engines_endpoint(str(target.get("base_url") or target.get("endpoint") or ""))
        item = next((x for x in ms._load()["items"] if x["id"] == sid), None) or {}
        if ep != engines_endpoint(str(item.get("base_url") or "")) or str(target.get("wire_model") or target.get("model") or "") != str(item.get("model") or ""):
            raise SourceError("目标来源与引擎的实际地址或模型不一致")
    fields = {"engine_id": engine_id, "source_id": sid, "model": target_for_retest.get("model") if target_for_retest else None,
              "platform_target": platform_target, "target": target_for_retest,
              "source_kind": (row.get("kind") if row.get("kind") == "share" else None)}
    fields.update(_context_snapshot(app, sid=sid, base_url=(target or {}).get("endpoint") or (row.get("base_url") if row.get("kind") != "platform" else None)))
    if platform_target:
        # 平台目标配置代次也记入预期：映射由 commit 再次校验
        fields["platform_target"] = platform_target
    try:
        op, existing = begin_operation(app, "verify_and_use", stage="verifying", rev=rev, **fields)
    except _OpBusy as e:
        return _busy_result(app, e.op)
    if existing:
        return await _wait_for_op_result(app, op["operation_id"]) if wait else _running_result(app, op)
    if wait:
        return await _run_verify(app, op, sid, target=target_for_retest)
    _spawn_recovery(app, _background_verify(app, op["operation_id"], sid, target_for_retest))
    return _running_result(app, op)


def _spawn_recovery(app: "App", coro) -> None:
    from ..jobs import bg
    bg.spawn(coro, name="engines.recovery")


async def _background_verify(app: "App", op_id: str, sid: str, target: dict | None) -> None:
    try:
        await _run_verify(app, {"operation_id": op_id}, sid, target=target)
    except asyncio.CancelledError:
        finish_operation(app, op_id, "cancelled", stage="verifying", reason_code="cancelled")
        raise
    except (sqlite3.DatabaseError, AttributeError, KeyError, OSError, RpcError, RuntimeError, TypeError, ValueError) as exc:
        _verify_exception(app, op_id, exc)


async def _wait_for_op_result(app: "App", op_id: str) -> dict:
    """models.adopt / autosetup 入口等待同一个 recovery 操作到达终态，共用一次验证和一个最终结果。"""
    deadline = time.monotonic() + RECOVER_BUDGET_S + 15.0
    while time.monotonic() < deadline:
        op = _current_op(app)
        if not isinstance(op, dict) or op.get("operation_id") != op_id:
            return {"ok": False, "state": "failed", "stage": "verifying", "reason_code": "operation_changed",
                    "operation_id": op_id, "saved": False, "order_rev": _revision(app)}
        if op.get("state") != "running":
            ready = op.get("state") == "ready"
            extra = {"ok": ready, "saved": ready}
            if not ready and op.get("reason_code"):
                extra["reason_code"] = op["reason_code"]
            if op.get("error"):
                extra["error"] = op["error"]
            elif not ready and reason_message(op.get("reason_code")):
                extra["error"] = reason_message(op.get("reason_code"))
            if op.get("choices"):
                extra["choices"] = op["choices"]
            if isinstance(op.get("test"), dict):
                extra["test"] = op["test"]
                if isinstance(op["test"].get("checks"), list):
                    extra["checks"] = op["test"]["checks"]
            sid = op.get("source_id")
            if sid:
                extra["id"] = sid
                extra["source_id"] = sid
            return _result_from_op(app, op, **extra)
        await asyncio.sleep(OP_WAIT_POLL_S)
    return {"ok": False, "state": "failed", "stage": "verifying", "reason_code": "verify_timeout",
            "operation_id": op_id, "saved": False, "order_rev": _revision(app)}


def engines_endpoint(base_url: str) -> str:
    from . import engines
    return engines.normalize_endpoint(base_url)


def _engine_target_fields(app: "App", e: dict, model: str | None) -> dict:
    from . import engines
    eid = str(e.get("engine_id") or "").strip()
    port = e.get("port") if isinstance(e.get("port"), int) and not isinstance(e.get("port"), bool) else None
    if port is None:
        port = engines._default_port_for_kind(str(e.get("kind") or ""), str(e.get("start_cmd") or ""))
    endpoint = engines.normalize_endpoint(e.get("base_url") or "")
    if not endpoint and port is not None:
        host = str(e.get("host") or "127.0.0.1").lower()
        if not host or engines._is_loopback_host(host):
            host = "127.0.0.1"
        endpoint = engines.normalize_endpoint(f"http://{host}:{port}/v1")
    return {"engine_id": eid, "port": port,
            "target": {"engine_id": eid, "endpoint": endpoint,
                       "service_kind": e.get("kind"), "installation": e.get("_installation") or "external",
                       "alias": model, "wire_model": model}}


def _result_from_current_op(app: "App", op_id: str, *, ok: bool) -> dict:
    op = _current_op(app)
    if not isinstance(op, dict) or op.get("operation_id") != op_id:
        return {"ok": False, "state": "failed", "stage": "verifying", "reason_code": "operation_changed",
                "operation_id": op_id, "saved": False, "order_rev": _revision(app)}
    ready = op.get("state") == "ready"
    extra: dict = {"ok": bool(ok and ready), "saved": bool(ok and ready)}
    if not ready and op.get("reason_code"):
        extra["reason_code"] = op["reason_code"]
    if op.get("error"):
        extra["error"] = op["error"]
    elif op.get("reason_code") and reason_message(op.get("reason_code")):
        extra["error"] = reason_message(op.get("reason_code"))
    if op.get("state") == "failed":
        detail = op_error_detail(op)
        if detail:
            extra["error_detail"] = detail
    if op.get("choices"):
        extra["choices"] = op["choices"]
    if isinstance(op.get("test"), dict):
        extra["test"] = op["test"]
        if isinstance(op["test"].get("checks"), list):
            extra["checks"] = op["test"]["checks"]
    sid = op.get("source_id")
    if sid:
        extra["id"] = sid
        extra["source_id"] = sid
    return _result_from_op(app, op, **extra)


def _engine_connect_fields(app: "App", e: dict, model: str | None, *, keep_order: bool) -> dict:
    from . import engines
    ms = app.model_sources
    wire = str(model).strip() if model is not None and str(model).strip() else None
    fields = {**_engine_target_fields(app, e, wire), "model": wire, "expected_target_enabled": None,
              "expected_matches": None, "accept_snapshots": _endpoint_snapshots(app, e.get("base_url") or ""),
              "defer_capabilities": True, "preserve_order": bool(keep_order)}
    matches = _endpoint_matches(app, e.get("base_url") or "", wire) if wire else []
    uniq: list[dict] = []
    for ref in matches:
        k = (ref.get("id"), ref.get("provider_name"), ref.get("alias"), ref.get("wire_model"))
        if all((x.get("id"), x.get("provider_name"), x.get("alias"), x.get("wire_model")) != k for x in uniq):
            uniq.append(ref)
    matches = uniq
    if len(matches) == 1:
        ref = matches[0]
        if ref["id"] == PLATFORM:
            ep = engines.normalize_endpoint(e.get("base_url") or "")
            pt = {"provider_name": ref.get("provider_name"), "endpoint": ep,
                  "alias": ref.get("alias"), "wire_model": ref.get("wire_model")}
            fields.update(_context_snapshot(app, sid=PLATFORM, base_url=e.get("base_url")))
            fields["platform_target"] = pt
            fields["target"] = {**fields.get("target", {}), "endpoint": ep, "provider_name": pt["provider_name"],
                                "alias": pt["alias"], "wire_model": pt["wire_model"]}
            fields["expected_matches"] = _match_keys(app, e.get("base_url") or "", wire)
        else:
            sid0 = ref["id"]
            fields.update(_context_snapshot(app, sid=sid0, base_url=e.get("base_url")))
            fields["expected_matches"] = _match_keys(app, e.get("base_url") or "", wire)
    elif wire:
        fields["expected_matches"] = _match_keys(app, e.get("base_url") or "", wire)
    return fields


async def connect_engine(app: "App", e: dict, model: str | None, *, rev: int | None = None,
                         wait: bool = False, allow_disabled: bool = False, keep_order: bool = False) -> dict:
    """运行中本机引擎的统一接入入口：归到 verify_and_use 操作，同一目标并发请求复用同一操作。
    wait=False（models.recover）：受理后立即返回 running + operation_id；wait=True（models.adopt / autosetup 入口）：等同一操作终态。"""
    from . import engines
    ms = app.model_sources
    eid = str(e.get("engine_id") or "").strip()
    if not eid:
        return {"ok": False, "state": "failed", "stage": "verifying", "reason_code": "engine_not_found",
                "saved": False, "error": "缺少引擎实例，无法绑定", "order_rev": _revision(app)}
    wire = str(model).strip() if model is not None and str(model).strip() else None
    if keep_order:
        matches = _endpoint_matches(app, e.get("base_url") or "", wire) if wire else []
        uniq: list[dict] = []
        for ref in matches:
            k = (ref.get("id"), ref.get("provider_name"), ref.get("alias"), ref.get("wire_model"))
            if all((x.get("id"), x.get("provider_name"), x.get("alias"), x.get("wire_model")) != k for x in uniq):
                uniq.append(ref)
        matches = uniq
        if len(matches) == 1 and not allow_disabled:
            ref = matches[0]
            disabled = set(ms._load().get("disabled") or [])
            if ref["id"] == PLATFORM and PLATFORM in disabled:
                return {"ok": False, "saved": False, "state": "failed", "stage": "verifying",
                        "reason_code": "disabled", "disabled": True, "id": PLATFORM, "source_id": PLATFORM,
                        "engine_id": eid, "error": "平台模型来源已停用，需用户明确启用后再验证",
                        "order_rev": _revision(app)}
            if ref["id"] != PLATFORM and ref["id"] in disabled:
                item = next((x for x in ms._load()["items"] if x.get("id") == ref["id"]), {})
                return {"ok": False, "saved": False, "state": "failed", "stage": "verifying",
                        "reason_code": "disabled", "disabled": True, "id": ref["id"], "source_id": ref["id"],
                        "engine_id": eid,
                        "error": f"来源「{item.get('name') or ref['id']}」已停用，需用户明确启用后再验证",
                        "order_rev": _revision(app)}
    fields = _engine_connect_fields(app, e, wire, keep_order=keep_order)
    try:
        op, existing = begin_operation(app, "verify_and_use", stage="verifying", rev=rev, **fields)
    except _OpBusy as exc:
        return _busy_result(app, exc.op, saved=False)
    op_id = op["operation_id"]
    if existing:
        return await _wait_for_op_result(app, op_id) if wait else _running_result(app, op)
    if wait:
        try:
            ok = await complete_engine_use(app, engine_id=eid, port=e.get("port"), operation_id=op_id,
                                           model=wire, engine=e)
        except asyncio.CancelledError:
            finish_operation(app, op_id, "cancelled", reason_code="cancelled", stage="verifying")
            raise
        except (sqlite3.DatabaseError, AttributeError, KeyError, OSError, RpcError, RuntimeError, TypeError, ValueError) as exc:
            _verify_exception(app, op_id, exc)
            ok = False
        return _result_from_current_op(app, op_id, ok=ok)
    _spawn_recovery(app, _background_complete_engine(app, eid, e.get("port"), op_id, wire, e))
    return _running_result(app, op)


async def _background_complete_engine(app: "App", eid: str, port: int | None, op_id: str,
                                      model: str | None, engine: dict) -> None:
    try:
        await complete_engine_use(app, engine_id=eid, port=port, operation_id=op_id, model=model, engine=engine)
    except asyncio.CancelledError:
        finish_operation(app, op_id, "cancelled", reason_code="cancelled", stage="verifying")
        raise
    except (sqlite3.DatabaseError, AttributeError, KeyError, OSError, RpcError, RuntimeError, TypeError, ValueError) as exc:
        _verify_exception(app, op_id, exc)


def _match_started_engine(found: dict, *, expected_target: dict, port: int | None,
                          model: str | None) -> dict | None:
    """停着的实例 ID（systemd / 桌面引擎）启动后运行态 ID 会变成 e:<kind>:<host>:<port>：
    在 kind / host / port / 端点唯一匹配时把操作关联到刚启动的运行实例，不再拿旧 ID 硬找而报 engine_not_found。"""
    from . import engines
    running = [e for e in (found.get("engines") or []) if e.get("where") == "local" and e.get("state") == "running"]
    kind = str(expected_target.get("service_kind") or "").strip()
    endpoint = str(expected_target.get("endpoint") or "").strip()
    try:
        e_host, e_port = engines._host_port(endpoint) if endpoint else ("", None)
    except ValueError:
        e_host, e_port = "", None
    want_port = port if port is not None else e_port
    want_host = e_host or "127.0.0.1"
    cands = [x for x in running if not kind or str(x.get("kind") or "") == kind]
    if endpoint:
        by_ep = [x for x in cands if engines.normalize_endpoint(x.get("base_url") or "") == endpoint]
        if len(by_ep) == 1:
            return by_ep[0]
        if by_ep:
            cands = by_ep
    if want_port is not None:
        by_port = [x for x in cands if x.get("port") == int(want_port)]
        if len(by_port) == 1:
            return by_port[0]
        if by_port:
            cands = by_port
    if len(cands) > 1:
        by_host = [x for x in cands
                   if str(x.get("host") or "127.0.0.1").lower() == want_host.lower()
                   or (engines._is_loopback_host(str(x.get("host") or "")) and engines._is_loopback_host(want_host))]
        if by_host:
            cands = by_host
    if len(cands) > 1 and model:
        by_model = [x for x in cands if str(model) in (engines.candidates(x) or [])]
        if len(by_model) == 1:
            cands = by_model
    return cands[0] if len(cands) == 1 else None


async def complete_engine_use(app: "App", *, engine_id: str, port: int | None, operation_id: str,
                              model: str | None, engine: dict | None = None) -> bool:
    """目标引擎就绪后：核对操作归属与目标身份 → 定向验证/复用来源 → 原子启用置顶。失败落在正式终态。
    engine_id / operation_id 必须非空且与操作记录的精确目标一致；不再按操作记录或端口猜实例。"""
    from . import engines
    ms = app.model_sources
    op = _current_op(app)
    op_id = str(operation_id or "").strip()
    if not op_id or not isinstance(op, dict) or op.get("state") != "running" or op.get("operation_id") != op_id:
        return False
    eid = str(engine_id or "").strip()
    if not eid:
        _fail(app, op_id, "verifying", "engine_not_found")
        return False
    expected_target = op.get("target") if isinstance(op.get("target"), dict) else {}
    expected_eid = str(expected_target.get("engine_id") or "").strip()
    op_eid = str(op.get("engine_id") or "").strip()
    if (expected_eid and expected_eid != eid) or (op_eid and op_eid != eid):
        _fail(app, op_id, "verifying", "config_changed")
        return False
    remapped = False
    if isinstance(engine, dict) and engine.get("where", "local") == "local" and engine.get("state") == "running" \
            and str(engine.get("engine_id") or "") == eid:
        e = dict(engine)
    else:
        found = await engines.discover(app)
        cand = [e for e in found.get("engines") or [] if e.get("where") == "local" and e.get("state") == "running"]
        e = next((x for x in cand if x.get("engine_id") == eid), None)
        if e is None and op.get("action") == "start_and_use":
            e = _match_started_engine(found, expected_target=expected_target, port=port, model=model)
            remapped = e is not None
    if e is None:
        _fail(app, op_id, "verifying", "engine_not_found")
        return False
    # 完成前最后一次核对同一个 engine_id / 端口 / 规范化端点 / 实际服务身份
    if not remapped and port is not None and e.get("port") is not None and int(e.get("port")) != int(port):
        _fail(app, op_id, "verifying", "config_changed")
        return False
    actual_endpoint = engines.normalize_endpoint(e.get("base_url") or "")
    if expected_target:
        if not remapped and expected_target.get("endpoint") and expected_target["endpoint"] != actual_endpoint:
            _fail(app, op_id, "verifying", "config_changed")
            return False
        if expected_target.get("service_kind") and expected_target["service_kind"] != e.get("kind"):
            _fail(app, op_id, "verifying", "config_changed")
            return False
        if expected_target.get("installation") and expected_target["installation"] != (e.get("_installation") or "external"):
            _fail(app, op_id, "verifying", "config_changed")
            return False
    if eid != str(e.get("engine_id") or eid):
        # 停着实例（如 systemd / 桌面引擎没有运行时地址）启动后 IDs 规则不同：关联成功后把操作目标切到运行实例，
        # 后续提交快照与结果都指向真正在跑的实例。
        new_target = {**expected_target, "engine_id": e.get("engine_id"), "endpoint": actual_endpoint,
                      "service_kind": e.get("kind"), "installation": e.get("_installation") or "external"}
        advance_operation(app, op_id, "verifying", engine_id=e.get("engine_id"), target=new_target)
        eid = str(e.get("engine_id") or eid)
        expected_target = new_target
        op = _current_op(app) or op
    advance_operation(app, op_id, "verifying")
    chat_models = engines.candidates(e)
    if not chat_models:
        _fail(app, op_id, "verifying", "no_chat_model")
        return False
    want = str(model).strip() if model and str(model).strip() else ""
    if not want and op.get("action") == "start_and_use":
        want = str(op.get("model") or "").strip()
    if want:
        if want not in chat_models:
            _fail(app, op_id, "verifying", "model_not_found")
            return False
        mdl = want
    elif len(chat_models) == 1:
        mdl = chat_models[0]
    else:
        # e["model"] 只是探测得到的首候选，不代表用户明确选择；多候选必须让用户选。
        _fail(app, op_id, "verifying", "ambiguous_target",
              choices=[{"action": "verify_and_use", "model": m, "engine_id": e.get("engine_id")} for m in chat_models])
        return False
    matches = _endpoint_matches(app, e["base_url"], mdl)
    # 去重精确目标
    uniq: list[dict] = []
    for ref in matches:
        k = (ref.get("id"), ref.get("provider_name"), ref.get("alias"), ref.get("wire_model"))
        if all((x.get("id"), x.get("provider_name"), x.get("alias"), x.get("wire_model")) != k for x in uniq):
            uniq.append(ref)
    matches = uniq
    if len(matches) > 1:
        _fail(app, op_id, "verifying", "ambiguous_target",
              choices=[{"action": "verify_and_use", "source_id": r.get("id")} for r in matches])
        return False
    target_snap = {**expected_target, "engine_id": e.get("engine_id"), "endpoint": actual_endpoint,
                   "service_kind": e.get("kind"), "installation": e.get("_installation") or "external",
                   "alias": mdl, "wire_model": mdl}
    if matches:
        ref = matches[0]
        if ref["id"] == PLATFORM:
            target = {"base_url": e["base_url"], "endpoint": actual_endpoint,
                      "provider_name": ref.get("provider_name"), "alias": ref.get("alias"),
                      "wire_model": ref.get("wire_model"), "model": ref.get("wire_model") or mdl}
            target_snap["provider_name"] = target["provider_name"]
            target_snap["alias"] = target["alias"]
            if ms._valid_platform_target(target) is None:
                _fail(app, op_id, "verifying", "config_changed")
                return False
            try:
                async with asyncio.timeout(RECOVER_BUDGET_S):
                    res = await ms.retest(PLATFORM, level="basic", target=target, persist=False, only_checks=("reply", "tools"))
            except asyncio.CancelledError:
                finish_operation(app, op_id, "cancelled", stage="verifying", reason_code="cancelled")
                raise
            except TimeoutError:
                _fail(app, op_id, "verifying", "verify_timeout")
                return False
            except (sqlite3.DatabaseError, AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
                _verify_exception(app, op_id, exc)
                return False
            if res.get("stale"):
                _fail(app, op_id, "verifying", "config_changed")
                return False
            if not res.get("ok"):
                _fail(app, op_id, "verifying", str(res.get("error_kind") or "verify_failed"),
                      test=res, error=res.get("error"))
                return False
            advance_operation(app, op_id, "saving")
            prepared = {"kind": "existing_platform", "sid": PLATFORM, "target": target_snap,
                        "platform_target": ms._valid_platform_target(target), "checks": res.get("checks") or [],
                        "defer_capabilities": True, "test": res}
            out = commit_verified_target(app, op_id, prepared)
            return bool(out.get("ok"))
        sid = ref["id"]
        item = next((x for x in ms._load()["items"] if x.get("id") == sid), None)
        if item is None:
            _fail(app, op_id, "verifying", "config_changed")
            return False
        # 验证期间来源被停用 / 修改模型地址 / 替换会话 / 新加同地址来源：由操作快照与提交前核对拦下
        snap = ms.source_snapshot(sid)
        if op.get("expected_source_identity") is not None and snap != op.get("expected_source_identity"):
            _fail(app, op_id, "verifying", "config_changed")
            return False
        accept_snaps = op.get("accept_snapshots")
        if isinstance(accept_snaps, dict):
            if sid not in accept_snaps or accept_snaps.get(sid) != snap:
                _fail(app, op_id, "verifying", "config_changed")
                return False
        if op.get("expected_target_enabled") is not None:
            cur_on = sid not in set(ms._load().get("disabled") or [])
            if cur_on != bool(op.get("expected_target_enabled")):
                _fail(app, op_id, "verifying", "config_changed")
                return False
        try:
            async with asyncio.timeout(RECOVER_BUDGET_S):
                res = await ms.retest(sid, level="basic",
                                      target={"model": mdl, "wire_model": mdl, "endpoint": actual_endpoint,
                                              "base_url": e["base_url"], "alias": ref.get("alias")},
                                      persist=False, only_checks=("reply", "tools"))
        except asyncio.CancelledError:
            finish_operation(app, op_id, "cancelled", stage="verifying", reason_code="cancelled")
            raise
        except TimeoutError:
            _fail(app, op_id, "verifying", "verify_timeout")
            return False
        except (sqlite3.DatabaseError, AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
            _verify_exception(app, op_id, exc)
            return False
        if res.get("stale"):
            _fail(app, op_id, "verifying", "config_changed")
            return False
        if not res.get("ok"):
            _fail(app, op_id, "verifying", str(res.get("error_kind") or "verify_failed"),
                  test=res, error=res.get("error"))
            return False
        advance_operation(app, op_id, "saving")
        prepared = {"kind": "existing_share" if item.get("type") == "share" else "existing_user",
                    "sid": sid, "target": target_snap, "checks": res.get("checks") or [],
                    "expected_rev": (snap or {}).get("rev") if isinstance(snap, dict) else None,
                    "defer_capabilities": True, "test": res}
        out = commit_verified_target(app, op_id, prepared)
        return bool(out.get("ok"))
    # 未登记：按普通保存前验证逻辑准备，成功后按本次操作意图原子提交一条新来源
    if op.get("expected_matches") is not None:
        cur_matches = _match_keys(app, e["base_url"], mdl)
        if cur_matches != sorted(op["expected_matches"]):
            _fail(app, op_id, "verifying", "config_changed")
            return False
    accept_snaps = op.get("accept_snapshots")
    if isinstance(accept_snaps, dict):
        cur_snaps = _endpoint_snapshots(app, e["base_url"])
        if set(cur_snaps) != set(accept_snaps) or any(cur_snaps.get(k) != v for k, v in accept_snaps.items()):
            _fail(app, op_id, "verifying", "config_changed")
            return False
    advance_operation(app, op_id, "verifying")
    try:
        async with asyncio.timeout(RECOVER_BUDGET_S):
            prep = await ms.prepare_source({"name": engines.label(e), "base_url": e["base_url"], "model": mdl},
                                           only_checks=("reply", "tools"))
    except asyncio.CancelledError:
        finish_operation(app, op_id, "cancelled", stage="verifying", reason_code="cancelled")
        raise
    except TimeoutError:
        _fail(app, op_id, "verifying", "verify_timeout")
        return False
    except (sqlite3.DatabaseError, AttributeError, KeyError, OSError, RpcError, RuntimeError, TypeError, ValueError) as exc:
        _verify_exception(app, op_id, exc)
        return False
    if not prep.get("saved"):
        _fail(app, op_id, "verifying", str(prep.get("error_kind") or "verify_failed"),
              test=prep, error=prep.get("error"))
        return False
    advance_operation(app, op_id, "saving")
    prepared = {"kind": "new_user", "sid": prep["id"], "item": prep["item"], "checks": prep["item"].get("checks") or [],
                "target": {**target_snap, "alias": SRC_PREFIX + prep["id"], "wire_model": mdl},
                "defer_capabilities": True, "test": prep.get("res") or prep}
    out = commit_verified_target(app, op_id, prepared)
    return bool(out.get("ok"))


def _marker_matches_install(app: "App", *, port: int, plan: dict | None = None) -> tuple[bool, str]:
    from . import engines
    recs = [r for r in engines._managed_markers() if r.get("valid") and isinstance((r.get("marker") or {}).get("port"), int)
            and int(r["marker"]["port"]) == port]
    if not recs:
        return False, "marker_missing_or_invalid"
    m = recs[0]["marker"]
    if m.get("preset") != "familiar-engine":
        return False, "marker_preset_mismatch"
    if plan and plan.get("strata_model") and str(m.get("model") or "") != str(plan.get("strata_model")):
        return False, "marker_model_mismatch"
    if plan and plan.get("port") is not None and int(plan.get("port")) != int(m.get("port") or 0):
        return False, "marker_port_mismatch"
    return True, ""


def _actual_install_model(e: dict, marker: dict) -> tuple[str | None, list[str]]:
    """安装完成后从真实服务公布的可聊天模型里选目标：不能把计划 ID / 量化名直接当聊天模型。"""
    from . import engines
    models = engines.candidates(e)
    if not models:
        return None, []
    if len(models) == 1:
        return models[0], models
    loaded = [m for m in (e.get("loaded") or []) if engines.is_chat_model(m) and m in models]
    if len(loaded) == 1:
        return loaded[0], models
    return None, models


async def complete_install_use(app: "App", *, operation_id: str, port: int | None = None) -> bool:
    from . import engines
    op = _current_op(app)
    op_id = str(operation_id or "").strip()
    if not isinstance(op, dict) or op.get("state") != "running" or not op_id or op.get("operation_id") != op_id:
        return False
    operation_id = op_id
    plan = op.get("plan") if isinstance(op.get("plan"), dict) else None
    target_port = port if port is not None else (op.get("port") or (plan or {}).get("port"))
    if target_port is None:
        _fail(app, operation_id, "verifying", "install_target_missing")
        return False
    target_port = int(target_port)
    ok_marker, err_marker = _marker_matches_install(app, port=target_port, plan=plan)
    if not ok_marker:
        _fail(app, operation_id, "verifying", err_marker)
        return False
    advance_operation(app, operation_id, "verifying")
    found = await engines.discover(app)
    cand = [e for e in found.get("engines") or [] if e.get("where") == "local" and e.get("state") == "running"
            and e.get("_installation") == "managed" and int(e.get("port") or 0) == target_port]
    if op.get("engine_id"):
        cand = [e for e in cand if e.get("engine_id") == op["engine_id"]]
    if len(cand) != 1:
        _fail(app, operation_id, "verifying", "engine_not_found")
        return False
    e = cand[0]
    marker = next((r["marker"] for r in engines._managed_markers() if r.get("valid") and (r.get("marker") or {}).get("port") == target_port), {})
    actual, choices = _actual_install_model(e, marker)
    if actual is None:
        reason = "ambiguous_target" if choices else "no_chat_model"
        _fail(app, operation_id, "verifying", reason,
              choices=[{"action": "verify_and_use", "model": m, "engine_id": e.get("engine_id")} for m in choices])
        return False
    return await complete_engine_use(app, engine_id=str(e.get("engine_id") or ""), port=target_port,
                                     operation_id=operation_id, model=actual, engine=e)


async def _complete_existing_running_install(app: "App", row: dict, *, rev) -> dict:
    """已有跑着的 Familiar 受管 Strata：直接核对标记、验证并接入，不再跑安装计划 / 安装器。"""
    from . import engines
    port = int(row.get("port") or 0)
    if not port:
        return {"ok": False, "saved": False, "state": "failed", "stage": "verifying",
                "reason_code": "engine_not_found", "error": reason_message("engine_not_found"),
                "order_rev": _revision(app)}
    marker = next((r["marker"] for r in engines._managed_markers()
                   if r.get("valid") and int((r.get("marker") or {}).get("port") or 0) == port), {})
    model = str(marker.get("model") or row.get("model") or "").strip() or None
    eid = str(row.get("engine_id") or "").strip() or None
    endpoint = engines.normalize_endpoint(row.get("base_url") or f"http://127.0.0.1:{port}/v1")
    fields = {"mode": "use", "model": model, "plan_model": model,
              "strata_model": str(marker.get("model") or ""), "family": "", "port": port, "plan": None,
              "engine_id": eid,
              "target": {"engine_id": eid, "endpoint": endpoint, "service_kind": "strata",
                         "installation": "managed", "wire_model": model}}
    try:
        op, existing = begin_operation(app, "install_and_use", stage="verifying", rev=rev, **fields)
    except _OpBusy as exc:
        return _busy_result(app, exc.op)
    if existing:
        return _running_result(app, op)
    op_id = op["operation_id"]
    try:
        ok = await complete_install_use(app, operation_id=op_id, port=port)
    except asyncio.CancelledError:
        finish_operation(app, op_id, "cancelled", reason_code="cancelled", stage="verifying")
        raise
    except (sqlite3.DatabaseError, AttributeError, KeyError, OSError, RpcError, RuntimeError, TypeError, ValueError) as exc:
        _verify_exception(app, op_id, exc)
        ok = False
    cur = _current_op(app)
    if isinstance(cur, dict) and cur.get("operation_id") == op_id and cur.get("state") == "running":
        _fail(app, op_id, "verifying", "verify_failed")
        cur = _current_op(app)
    ready = bool(ok and isinstance(cur, dict) and cur.get("state") == "ready")
    extra: dict = {"ok": ready, "saved": ready}
    if isinstance(cur, dict):
        if cur.get("source_id"):
            extra["source_id"] = cur["source_id"]
            extra["id"] = cur["source_id"]
        if not ready and cur.get("reason_code"):
            extra["reason_code"] = cur["reason_code"]
        if not ready and cur.get("choices"):
            extra["choices"] = cur["choices"]
    return _result_from_op(app, cur, **extra)


async def _inspect(app: "App") -> dict:
    from . import engines
    ms = app.model_sources
    st = _eng_state(app)
    op = st.get("recovery") if isinstance(st.get("recovery"), dict) else None
    rev_now = _revision(app)
    if isinstance(op, dict) and op.get("state") == "running":
        v = ms.view(refresh=False)
        return {"ok": True, "state": "running", "stage": op.get("stage"), "operation_id": op.get("operation_id"),
                "engine_id": op.get("engine_id"), "source_id": op.get("source_id"),
                "recovery": _public_op(app, op), "order_rev": rev_now, "engines": [], "choices": [],
                "chat_state": v.get("chat_state"), "chat_reason": v.get("chat_reason")}
    v = ms.view(refresh=False)
    # 已知离线/待确认的分享：inspect 只刷新额度与会话在线事实，不自动发送普通回复消耗朋友额度。
    refreshed = False
    for r in v.get("sources") or []:
        if r.get("kind") == "share" and r.get("enabled") and r.get("can_test") and r.get("availability") in ("offline", "limited", "unverified"):
            try:
                await ms.share_quota(r["id"])
                refreshed = True
            except (sqlite3.DatabaseError, AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):  # 刷新失败保留原状态，inspect 继续
                pass
    if refreshed:
        v = ms.view(refresh=False)
    found = await engines.discover(app, lan=False)
    rows = v["sources"]
    rev = int(v.get("order_rev") if v.get("order_rev") is not None else _revision(app))
    choices: list[dict] = []
    plan = None
    chat_state = v.get("chat_state")

    def _add_choice(ch: dict) -> None:
        key = (ch.get("action"), ch.get("source_id"), ch.get("engine_id"), ch.get("model"))
        if not any((c.get("action"), c.get("source_id"), c.get("engine_id"), c.get("model")) == key for c in choices):
            choices.append(ch)

    # 运行中的本机引擎始终给出精确目标（engine_id + 每个发现认可的 chat model；已登记且唯一时附 source_id）
    for e in found["engines"]:
        if e.get("state") != "running" or not e.get("chat_capable"):
            continue
        eid = str(e.get("engine_id") or "").strip()
        chat_models = engines.candidates(e)
        if not eid or not chat_models:
            continue
        for mdl in chat_models:
            base = {"action": "verify_and_use", "engine_id": eid, "model": mdl, "revision": rev}
            matches = _endpoint_matches(app, e.get("base_url") or "", mdl)
            uniq: list[dict] = []
            for ref in matches:
                k = (ref.get("id"), ref.get("provider_name"), ref.get("alias"), ref.get("wire_model"))
                if all((x.get("id"), x.get("provider_name"), x.get("alias"), x.get("wire_model")) != k for x in uniq):
                    uniq.append(ref)
            sids = list(dict.fromkeys(str(r.get("id")) for r in uniq if r.get("id")))
            if len(uniq) == 1 and sids:
                # 已登记且唯一：同一个精确目标附上 source_id，不自动改其中一条
                _add_choice({**base, "source_id": sids[0]})
            else:
                _add_choice(base)
    engine_sids = {c.get("source_id") for c in choices if c.get("source_id")}

    def _source_choice(sid: str) -> None:
        if sid in engine_sids:
            return
        _add_choice({"action": "verify_and_use", "source_id": sid, "revision": rev})

    if chat_state == "ready":
        sid = v.get("active_id") or v.get("preferred_id")
        if sid:
            _source_choice(str(sid))
        state = "ready"
    elif chat_state == "unknown":
        for r in rows:
            if r.get("enabled") and r.get("can_test") and r.get("availability") == "unverified":
                _source_choice(str(r["id"]))
        state = "awaiting_confirmation" if choices else "blocked"
    else:
        for r in rows:
            if r.get("can_test") and (not r.get("enabled") or r.get("availability") in ("offline", "limited", "credential_error", _UNSUPPORTED)):
                _source_choice(str(r["id"]))
        for e in found["engines"]:
            if e.get("state") == "stopped" and e.get("_start_ok") and (
                    "start_and_use" in (e.get("actions") or []) or e.get("_managed") or engines.start_argv(e)[0] is not None):
                _add_choice({"action": "start_and_use", "engine_id": e.get("engine_id"), "revision": rev})
        if not choices or not any(c["action"] in ("start_and_use", "verify_and_use") for c in choices):
            try:
                plan = await engines.install_plan(None)
            except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError) as e:
                plan = {"ok": False, "reason": f"读取安装计划失败：{type(e).__name__}"}
            if plan.get("ok"):
                _add_choice({"action": "install_and_use", "model": plan.get("model") or "", "revision": rev})
        state = "awaiting_confirmation" if choices else "blocked"
    processed = [engines._public(e) for e in found["engines"]]
    recovery = ms._recovery_payload(chat_state, v.get("chat_reason"), rev)
    if state == "awaiting_confirmation" and not (isinstance(recovery, dict) and recovery.get("state") in ("failed", "cancelled", "ready", "blocked")):
        recovery = {**recovery, "state": "awaiting_confirmation", "recommended_action": "inspect", "revision": rev}
    out = {"ok": True, "state": state, "stage": "inspecting", "recovery": recovery,
           "engines": processed, "choices": choices, "order_rev": rev,
           "chat_state": chat_state, "chat_reason": v.get("chat_reason")}
    if plan is not None:
        out["plan"] = plan
    return out


async def recover(app: "App", params: dict) -> dict:
    from . import engines
    ms = app.model_sources
    action = str(params.get("action") or "").strip()
    if action not in RECOVER_ACTIONS:
        raise SourceError(f"action 只能是 {' / '.join(RECOVER_ACTIONS)}")
    rev = params.get("rev")
    _check_rev(app, rev)
    if action == "inspect":
        return await _inspect(app)
    if action == "verify_and_use":
        raw_sid = params.get("source_id")
        raw_sid_text = str(raw_sid).strip() if raw_sid is not None else ""
        raw_eid = str(params.get("engine_id") or "").strip()
        model = str(params.get("model") or "").strip() or None
        explicit_platform = raw_sid_text in (PLATFORM, SRC_PREFIX + PLATFORM)
        if raw_eid and (not raw_sid_text or explicit_platform):
            found = await engines.discover(app, lan=False)
            e = next((x for x in found.get("engines") or [] if x.get("engine_id") == raw_eid and x.get("where") == "local"), None)
            if e is None:
                raise SourceError("没有找到这个本机引擎实例，请重新发现")
            models = engines.candidates(e)
            if not models:
                return {"ok": False, "state": "failed", "stage": "verifying", "reason_code": "no_chat_model",
                        "engine_id": raw_eid, "recovery": _public_op(app, {"state": "failed", "stage": "verifying",
                        "engine_id": raw_eid, "reason_code": "no_chat_model", "revision": _revision(app)}),
                        "order_rev": _revision(app)}
            if model:
                if model not in models:
                    raise SourceError("指定的模型不是这个引擎的聊天模型候选")
                target_model = model
            elif len(models) == 1:
                target_model = models[0]
            else:
                amb_choices = [{"action": "verify_and_use", "engine_id": raw_eid, "model": m,
                                "revision": _revision(app)} for m in models]
                return {"ok": False, "state": "failed", "stage": "verifying", "reason_code": "ambiguous_target",
                        "engine_id": raw_eid, "choices": amb_choices,
                        "recovery": _public_op(app, {"state": "failed", "stage": "verifying",
                        "engine_id": raw_eid, "reason_code": "ambiguous_target", "choices": amb_choices,
                        "revision": _revision(app)}),
                        "order_rev": _revision(app)}
            if explicit_platform:
                # 用户显式指定 platform：必须唯一匹配到该引擎端点的平台目标；绝不能悄悄丢掉 platform
                # 退回 connect_engine 后新建一条重复的用户来源。
                matches = _endpoint_matches(app, e.get("base_url") or "", target_model)
                uniq: list[dict] = []
                for ref in matches:
                    k = (ref.get("id"), ref.get("provider_name"), ref.get("alias"), ref.get("wire_model"))
                    if all((x.get("id"), x.get("provider_name"), x.get("alias"), x.get("wire_model")) != k for x in uniq):
                        uniq.append(ref)
                plat = [r for r in uniq if r.get("id") == PLATFORM]
                if len(plat) != 1:
                    reason = "ambiguous_target" if len(plat) > 1 else "not_found"
                    msg = ("平台配置里有多个目标都匹配这个引擎，无法唯一判定；请重新选择具体目标" if len(plat) > 1
                           else "这个引擎没有匹配的平台目标；不会改建成用户来源")
                    cur = {"state": "failed", "stage": "verifying", "engine_id": raw_eid, "source_id": PLATFORM,
                           "reason_code": reason, "revision": _revision(app)}
                    return {"ok": False, "state": "failed", "stage": "verifying", "reason_code": reason,
                            "engine_id": raw_eid, "source_id": PLATFORM, "error": msg,
                            "recovery": _public_op(app, cur), "order_rev": _revision(app)}
                return await connect_engine(app, e, target_model, rev=rev, wait=False, keep_order=False)
            return await connect_engine(app, e, target_model, rev=rev, wait=False, keep_order=False)
        if raw_sid is None or not str(raw_sid).strip():
            raise SourceError("缺少参数：source_id")
        sid = ms.resolve_source_id(str(raw_sid))
        target = None
        if raw_eid:
            found = await engines.discover(app, lan=False)
            e = next((x for x in found.get("engines") or [] if x.get("engine_id") == raw_eid and x.get("where") == "local"), None)
            if e is None:
                raise SourceError("没有找到这个本机引擎实例，请重新发现")
            models = engines.candidates(e)
            if not models:
                return {"ok": False, "state": "failed", "stage": "verifying", "reason_code": "no_chat_model",
                        "engine_id": raw_eid, "source_id": sid,
                        "recovery": _public_op(app, {"state": "failed", "stage": "verifying", "engine_id": raw_eid,
                                                     "source_id": sid, "reason_code": "no_chat_model",
                                                     "revision": _revision(app)}),
                        "order_rev": _revision(app)}
            target_model = model
            if not target_model:
                # 已登记来源自身保存的模型是既有明确目标；不能用探测默认首候选冒充用户选择。
                item = next((x for x in ms._load()["items"] if x.get("id") == sid), None) or {}
                saved_model = str(item.get("model") or "").strip()
                if saved_model:
                    if saved_model not in models:
                        # 既有来源目标已失效：返回明确失败，不给出仍绑定该来源却无法执行的新模型选择。
                        return {"ok": False, "state": "failed", "stage": "verifying", "reason_code": "model_not_found",
                                "engine_id": raw_eid, "source_id": sid,
                                "recovery": _public_op(app, {"state": "failed", "stage": "verifying", "engine_id": raw_eid,
                                                             "source_id": sid, "reason_code": "model_not_found",
                                                             "revision": _revision(app)}),
                                "order_rev": _revision(app)}
                    target_model = saved_model
                elif len(models) == 1:
                    target_model = models[0]
                else:
                    amb_choices = [{"action": "verify_and_use", "engine_id": raw_eid, "source_id": sid, "model": m,
                                    "revision": _revision(app)} for m in models]
                    return {"ok": False, "state": "failed", "stage": "verifying", "reason_code": "ambiguous_target",
                            "engine_id": raw_eid, "source_id": sid,
                            "choices": amb_choices,
                            "recovery": _public_op(app, {"state": "failed", "stage": "verifying", "engine_id": raw_eid,
                                                         "source_id": sid, "reason_code": "ambiguous_target",
                                                         "choices": amb_choices,
                                                         "revision": _revision(app)}),
                            "order_rev": _revision(app)}
            if target_model not in models:
                raise SourceError("指定的模型不是这个引擎的聊天模型候选")
            target = {"base_url": e["base_url"], "endpoint": engines.normalize_endpoint(e["base_url"]),
                      "model": target_model, "wire_model": target_model}
            if sid != PLATFORM:
                item = next((x for x in ms._load()["items"] if x.get("id") == sid), None)
                if target and item is not None:
                    same_target = (engines_endpoint(str(target.get("endpoint") or target.get("base_url") or ""))
                                   == engines_endpoint(str(item.get("base_url") or ""))
                                   and str(target.get("wire_model") or target.get("model") or "") == str(item.get("model") or ""))
                    if not same_target:
                        raise SourceError("目标来源与引擎的实际地址或模型不一致")
                if isinstance(e, dict) and e.get("where") == "local" and e.get("state") == "running" and item is not None:
                    # 已有本机来源的「验证并使用」和 autosetup 走同一个 connect_engine 操作，避免重复探测
                    return await connect_engine(app, e, str(target_model), rev=rev, wait=False, keep_order=False)
        return await _verify_and_use(app, sid, target=target, rev=rev, engine_id=raw_eid or None, wait=False)
    if action == "start_and_use":
        engine_id = str(params.get("engine_id") or "").strip()
        if not engine_id:
            raise SourceError("缺少参数：engine_id")
        found = await engines.discover(app, lan=False)
        e = next((x for x in found.get("engines") or [] if x.get("engine_id") == engine_id and x.get("where") == "local"), None)
        if e is None:
            raise SourceError("没有找到这个本机引擎实例，请重新发现")
        requested_model = str(params.get("model") or "").strip() or None
        base_fields = {**_engine_target_fields(app, e, requested_model), "model": requested_model, "mode": "use"}
        if e.get("state") == "running":
            if not e.get("chat_capable"):
                try:
                    op0, _ = begin_operation(app, "start_and_use", stage="verifying", rev=rev, **base_fields)
                except _OpBusy as exc:
                    return _busy_result(app, exc.op)
                return _fail(app, op0["operation_id"], "verifying", "no_chat_model")
            chat_models = engines.candidates(e)
            target_model = requested_model or (chat_models[0] if len(chat_models) == 1 else None)
            matches = _endpoint_matches(app, e.get("base_url") or "", target_model)
            snap_fields = {}
            if len(matches) == 1:
                ref = matches[0]
                if ref["id"] == PLATFORM:
                    pt = {"provider_name": ref.get("provider_name"), "endpoint": engines.normalize_endpoint(e.get("base_url") or ""),
                          "alias": ref.get("alias"), "wire_model": ref.get("wire_model"),
                          "base_url": e.get("base_url"), "model": ref.get("wire_model") or target_model}
                    snap_fields.update(_context_snapshot(app, sid=PLATFORM, base_url=e.get("base_url")))
                    snap_fields["platform_target"] = {k: pt.get(k) for k in ("provider_name", "endpoint", "alias", "wire_model")}
                    snap_fields["target"] = {**base_fields.get("target", {}), "endpoint": engines.normalize_endpoint(e.get("base_url") or ""),
                                             "provider_name": pt["provider_name"], "alias": pt["alias"], "wire_model": pt["wire_model"]}
                    snap_fields["expected_matches"] = _match_keys(app, e.get("base_url") or "", target_model)
                else:
                    sid0 = ref["id"]
                    snap_fields.update(_context_snapshot(app, sid=sid0, base_url=e.get("base_url")))
                    snap_fields["expected_matches"] = _match_keys(app, e.get("base_url") or "", target_model)
            else:
                snap_fields["expected_matches"] = _match_keys(app, e.get("base_url") or "", target_model)
                snap_fields.update(_context_snapshot(app, sid=None, base_url=e.get("base_url")))
            try:
                merge_fields = {**base_fields, **snap_fields}
                op, existing = begin_operation(app, "start_and_use", stage="verifying", rev=rev, **merge_fields)
            except _OpBusy as exc:
                return _busy_result(app, exc.op)
            if existing:
                return _running_result(app, op)
            try:
                ok = await complete_engine_use(app, engine_id=engine_id, port=e.get("port"),
                                               operation_id=op["operation_id"], model=requested_model)
            except asyncio.CancelledError:
                finish_operation(app, op["operation_id"], "cancelled", reason_code="cancelled", stage="verifying")
                raise
            except (sqlite3.DatabaseError, AttributeError, KeyError, OSError, RpcError, RuntimeError, TypeError, ValueError) as e:
                return _verify_exception(app, op["operation_id"], e)
            cur_op = _current_op(app)
            res = _result_from_op(app, cur_op, ok=bool(ok),
                                  state="ready" if ok else "failed",
                                  stage="done" if ok else (cur_op or {}).get("stage") or "verifying",
                                  **({"reason_code": (cur_op or {}).get("reason_code")} if not ok and (cur_op or {}).get("reason_code") else {}))
            if ok:
                res["ok"] = True
            return res
        if e.get("state") in ("starting", "installing"):
            active = _current_op(app)
            if isinstance(active, dict) and active.get("state") == "running":
                same_target = bool(
                    active.get("action") == "start_and_use"
                    and active.get("engine_id") == engine_id
                    and (active.get("model") or None) == (requested_model or None)
                    and active.get("expected_order_rev") == _revision(app)
                    and (rev is None or active.get("expected_order_rev") == int(rev))
                )
                if same_target:
                    return _running_result(app, active)
                return _busy_result(app, active)
            cur = {"version": 1, "state": "awaiting_confirmation", "stage": e.get("state"),
                   "recommended_action": "inspect", "revision": _revision(app), "reason_code": "external_in_progress",
                   "engine_id": engine_id}
            return {"ok": False, "state": "awaiting_confirmation", "stage": e.get("state"), "engine_id": engine_id,
                    "reason_code": "external_in_progress", "recovery": _public_op(app, cur),
                    "order_rev": _revision(app)}
        if e.get("state") != "stopped":
            try:
                op0, _ = begin_operation(app, "start_and_use", stage="starting", rev=rev, **base_fields)
            except _OpBusy as exc:
                return _busy_result(app, exc.op)
            return _fail(app, op0["operation_id"], "starting", "not_startable")
        snap_fields = _context_snapshot(app, sid=None, base_url=e.get("base_url") or "")
        snap_fields["expected_matches"] = _match_keys(app, e.get("base_url") or "", requested_model) if requested_model else None
        try:
            merge_fields = {**base_fields, **snap_fields}
            op, existing = begin_operation(app, "start_and_use", stage="starting", rev=rev, **merge_fields)
        except _OpBusy as exc:
            return _busy_result(app, exc.op)
        if existing:
            return _running_result(app, op)
        op_id = op["operation_id"]
        try:
            _check_rev(app, rev)
            res = await engines.start(app, str(e.get("kind") or ""), engine_id=engine_id, rev=rev, recovery_op=op)
        except asyncio.CancelledError:
            finish_operation(app, op_id, "cancelled", reason_code="cancelled", stage="starting")
            raise
        except (sqlite3.DatabaseError, AttributeError, KeyError, OSError, RpcError, RuntimeError, TypeError, ValueError):
            err = _exception_message(app, "start_failed")
            cur = finish_operation(app, op_id, "failed", reason_code="start_failed", stage="starting", error=err)
            return {"ok": False, "state": "failed", "stage": "starting", "reason_code": "start_failed",
                    "operation_id": op_id, "engine_id": engine_id, "error": err,
                    "order_rev": _revision(app), "recovery": _public_op(app, cur) if isinstance(cur, dict) else None}
        if res.get("started"):
            return _running_result(app, _current_op(app) or op, started=True, starting=True, **{k: res.get(k) for k in ("auto_start_reason", "cmd") if res.get(k) is not None})
        why = str(res.get("reason") or res.get("fail_code") or "start_failed")
        failed = _fail(app, op_id, "starting", why,
                       **({"error": res["auto_start_reason"]} if res.get("auto_start_reason") else {}),
                       reason=res.get("reason"), auto_start_reason=res.get("auto_start_reason"),
                       started=False, starting=False)
        return failed
    # install_and_use
    st = _eng_state(app)
    active_install = st.get("install_op") if isinstance(st.get("install_op"), dict) else None
    active_op = _current_op(app)
    if active_op and active_op.get("state") == "running":
        if active_op.get("action") == "install_and_use" and (rev is None or active_op.get("expected_order_rev") == _revision(app)):
            want = str(params.get("model") or "").strip()
            if not want or want == active_op.get("plan_model") or want == active_op.get("model"):
                return _running_result(app, active_op)
        return _busy_result(app, active_op)
    from . import engines as _engines
    prog = _engines.install_progress(app)
    if active_install and active_install.get("operation_id"):
        # 有安装所有权但恢复记录已不在 running：不凭空恢复 running，等用户重新检查 / 接入
        cur = {"version": 1, "state": "awaiting_confirmation", "stage": "installing", "recommended_action": "inspect",
               "revision": _revision(app), "reason_code": "external_in_progress"}
        return {"ok": False, "state": "awaiting_confirmation", "stage": "installing",
                "reason_code": "external_in_progress", "recovery": _public_op(app, cur), "order_rev": _revision(app)}
    if prog.get("state") == "running":
        cur = {"version": 1, "state": "awaiting_confirmation", "stage": "installing", "recommended_action": "inspect",
               "revision": _revision(app), "reason_code": "external_in_progress"}
        return {"ok": False, "state": "awaiting_confirmation", "stage": "installing",
                "reason_code": "external_in_progress", "recovery": _public_op(app, cur), "order_rev": _revision(app)}
    want_model = str(params.get("model") or "").strip()
    allow_untested = bool(params.get("allow_untested"))
    plan = await (_engines.install_plan(want_model or None, allow_untested=True) if allow_untested
                  else _engines.install_plan(want_model or None))
    if not plan.get("ok"):
        # 端口有响应不能证明跑的是指定安装目标。只有自动选择才可复用现有受管实例。
        if not want_model and plan.get("already_running"):
            found = await _engines.discover(app, lan=False)
            rows = [x for x in found.get("engines") or []
                    if x.get("where") == "local" and x.get("state") == "running"
                    and x.get("kind") == "strata" and x.get("_installation") == "managed" and x.get("port")]
            if len(rows) == 1:
                return await _complete_existing_running_install(app, rows[0], rev=rev)
        try:
            op, _ = begin_operation(app, "install_and_use", stage="planning", rev=rev, model=want_model or None)
        except _OpBusy as exc:
            return _busy_result(app, exc.op)
        _fail(app, op["operation_id"], "planning", str(plan.get("fail_code") or "plan_failed"))
        cur = _current_op(app)
        return {"ok": False, "state": "blocked", "stage": "planning", "plan": plan,
                "recovery": _public_op(app, cur) if isinstance(cur, dict) else None, "order_rev": _revision(app)}
    plan_model = str(plan.get("model") or "")
    port = plan.get("port")
    fields = {"mode": "use", "model": plan_model, "plan_model": plan_model, "strata_model": str(plan.get("strata_model") or ""),
              "family": str(plan.get("family") or ""), "port": port, "plan": dict(plan),
              "engine_id": None, "target": {"endpoint": _engines.normalize_endpoint(f"http://127.0.0.1:{port}/v1") if port else "",
                                            "service_kind": "strata", "installation": "managed", "wire_model": plan_model}}
    try:
        op, existing = begin_operation(app, "install_and_use", stage="installing", rev=rev, **fields)
    except _OpBusy as exc:
        return _busy_result(app, exc.op)
    if existing:
        return _running_result(app, op)
    op_id = op["operation_id"]
    try:
        _check_rev(app, rev)
        res = await _engines.install_start(app, plan_model, allow_untested=allow_untested, recovery_op=op)
    except asyncio.CancelledError:
        finish_operation(app, op_id, "cancelled", reason_code="cancelled", stage="installing")
        raise
    except (sqlite3.DatabaseError, AttributeError, KeyError, OSError, RpcError, RuntimeError, TypeError, ValueError):
        err = _exception_message(app, "install_start_failed")
        cur = finish_operation(app, op_id, "failed", reason_code="install_start_failed", stage="installing", error=err)
        return {"ok": False, "state": "failed", "stage": "installing", "reason_code": "install_start_failed",
                "operation_id": op_id, "error": err,
                "order_rev": _revision(app), "recovery": _public_op(app, cur) if isinstance(cur, dict) else None}
    if res.get("started"):
        return _running_result(app, _current_op(app) or op, started=True, starting=True, running=True)
    if res.get("running"):
        # 实际安装进程已由另一个入口启动：本操作不伪造 running
        finish_operation(app, op_id, "failed", reason_code="already_running", stage="installing")
        cur = {"version": 1, "state": "awaiting_confirmation", "stage": "installing", "recommended_action": "inspect",
               "revision": _revision(app), "reason_code": "external_in_progress"}
        return {"ok": False, "state": "awaiting_confirmation", "stage": "installing",
                "reason_code": "external_in_progress",
                "recovery": _public_op(app, cur), "order_rev": _revision(app)}
    why = str(res.get("error") or res.get("reason") or "install_start_failed")
    _fail(app, op_id, "installing", why)
    return {**res, "ok": False, "state": "failed", "stage": "installing", "operation_id": op_id,
            "recovery": _public_op(app, _current_op(app) or {"state": "failed", "stage": "installing", "reason_code": why,
                                                             "revision": _revision(app)}),
            "order_rev": _revision(app)}
