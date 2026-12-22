# 手机任务每步的耗时分解（docs/design/phone-speed.md「每步耗时进任务记录」）：手机每做完一步把 trace 那一行（同 <filesDir>/traces/<run>/trace.jsonl，
# 带 t 分段）随下一次 phone.task.progress 的 timings 带上来，没带完的随结果带；这里追加到数据目录 phone-runs/<run_id>/steps.jsonl（cascade.phone_run_dir，和最后一屏、trace.json 同一处），结束时汇总进 trace.json 的 timing。
# 以后查慢在哪不用再拉手机：模型（Core 侧）、模型往返（手机看到的，含上传截图）、采集（截图 + 读树）、等待（动作后等画面落定 / wait）、动作、审批。
from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

from ..datalife import cascade

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.phone_timing")

MAX_ROWS = 60        # 一次最多收这么多行
MAX_FILE_ROWS = 400  # 一件任务最多记这么多步
_KEYS = ("step", "ts_ms", "engine", "action", "risk", "result", "ms")
# 汇总的分段：手机侧 t 的键 → 汇总里的名字（core_* 是 Core 回给手机的计时）
SEGMENTS = {"read": "read_ms", "model": "roundtrip_ms", "core_model_ms": "model_ms", "approve": "approve_ms", "act": "act_ms", "settle": "wait_ms"}


def _row(r: Any) -> dict | None:
    if not isinstance(r, dict):
        return None
    out: dict[str, Any] = {}
    for k in _KEYS:
        v = r.get(k)
        if isinstance(v, bool) or v is None:
            continue
        if isinstance(v, (int, float)):
            out[k] = int(v)
        elif isinstance(v, str):
            out[k] = v[:120]
    t = r.get("t")
    if isinstance(t, dict):
        out["t"] = {str(k)[:40]: int(v) for k, v in list(t.items())[:40] if isinstance(v, (int, float)) and not isinstance(v, bool)}
        if t.get("settle_by") in ("tree", "pixel", "cap", "none"):
            out["t"]["settle_by"] = t["settle_by"]
    return out if "step" in out else None


def add(app: "App", run_id: str, rows: Any) -> int:
    """收下手机带上来的几行，追加到 phone-runs/<run_id>/steps.jsonl；返回记了几行。"""
    if not isinstance(rows, list) or not rows:
        return 0
    got = [r for r in (_row(x) for x in rows[:MAX_ROWS]) if r is not None]
    if not got:
        return 0
    try:
        base = cascade.phone_run_dir(app, run_id)
        base.mkdir(parents=True, exist_ok=True)
        f = base / "steps.jsonl"
        have = sum(1 for _ in f.open(encoding="utf-8")) if f.exists() else 0
        got = got[:max(0, MAX_FILE_ROWS - have)]
        with f.open("a", encoding="utf-8") as fh:
            fh.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in got)
    except (OSError, AttributeError, ValueError) as e:  # 测试替身没有数据目录
        log.debug("phone %s 耗时没记下：%s", run_id, e)
        return 0
    return len(got)


def rows(app: "App", run_id: str) -> list[dict]:
    try:
        f = cascade.phone_run_dir(app, run_id) / "steps.jsonl"
        return [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, ValueError, AttributeError):
        return []


def summary(items: list[dict]) -> dict:
    """几步加起来：每段合计毫秒、步数、等加载的步数（wait 动作或动作后等了 1 s 以上）、就地重问次数。上传 + 线路 ≈ 模型往返 − 模型。"""
    out = {"steps": 0, "ms": 0, **{v: 0 for v in SEGMENTS.values()}, "waits": 0, "reasks": 0}
    for r in items:
        t = r.get("t") or {}
        if not t:
            continue
        out["steps"] += 1
        out["ms"] += int(r.get("ms") or 0)
        for k, name in SEGMENTS.items():
            out[name] += int(t.get(k) or 0)
        out["waits"] += 1 if str(r.get("action") or "").startswith("等") or int(t.get("wait") or 0) >= 1000 else 0
        out["reasks"] += int(t.get("reask") or 0)
    out["link_ms"] = max(0, out["roundtrip_ms"] - out["model_ms"])
    return out


def line(s: dict) -> str:
    """一行人话（Core 日志）：「12 步 84.0 s：模型 30.1 s、上传和线路 9.8 s、采集 6.2 s、等待 20.3 s、动作 3.1 s、审批 0.0 s；…」。"""
    sec = lambda ms: f"{ms / 1000:.1f} s"  # noqa: E731
    return (f"{s['steps']} 步 {sec(s['ms'])}：模型 {sec(s['model_ms'])}、上传和线路 {sec(s['link_ms'])}、采集 {sec(s['read_ms'])}、"
            f"等待 {sec(s['wait_ms'])}、动作 {sec(s['act_ms'])}、审批 {sec(s['approve_ms'])}；等加载 {s['waits']} 步、重问 {s['reasks']} 次")
