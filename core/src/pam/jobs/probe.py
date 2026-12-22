# 步 7 · 算力探针（docs/design/task-system.md）。
# 现状：模型暂时用不了时，每一拍（几分钟一次）所有「等算力」的触发各自重判一遍、各自再失败一遍——n 条就是 n 次白试。
# 算力不可用时只让排在最前面的那一条当探针（它就是正常的判断，不额外调模型、不用小模型），探针失败按 probe_min_s → 翻倍 → probe_max_s 退避，
# 退避窗口里其余「等算力」的触发这一拍不判（留在 new、仍是 waiting_compute）；探针判成了（或任何一条判成了），窗口清掉，剩下的立刻接着判。
# 状态在 kv jobs.card.probe（跨重启）：{"interval": 当前退避秒数, "next_at": 下次允许探路的时刻}。
from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from ..app import App

KV = "jobs.card.probe"
clock = time.time


def _pol(key: str, default: Any) -> Any:
    from ..base import design

    return design.policy("runs").get(f"jobs.card.{key}", default)


def state(app: "App") -> dict:
    try:
        return json.loads(app.db.kv_get(KV) or "{}") or {}
    except ValueError:
        return {}


def closed(app: "App", now: float | None = None) -> bool:
    """探针窗口还关着（上一次探路失败、还没到下一次）：现在不要再让「等算力」的触发去试。"""
    return float(state(app).get("next_at") or 0) > (clock() if now is None else now)


def next_at(app: "App") -> float:
    return float(state(app).get("next_at") or 0)


def failed(app: "App", now: float | None = None) -> float:
    """一次判断因为算力不可用失败了：开新的退避窗口（窗口还关着时别的触发的失败不再翻倍）。返回下次探路的时刻。"""
    t = clock() if now is None else now
    st = state(app)
    if float(st.get("next_at") or 0) > t:
        return float(st["next_at"])
    lo, hi = max(1.0, float(_pol("probe_min_s", 60))), max(1.0, float(_pol("probe_max_s", 1800)))
    iv = min(hi, float(st.get("interval") or 0) * 2) if st.get("interval") else lo
    app.db.kv_set(KV, json.dumps({"interval": iv, "next_at": t + iv}))
    return t + iv


def ok(app: "App") -> None:
    """有一条判成了：算力回来了，清掉退避。"""
    if state(app):
        app.db.kv_set(KV, "{}")
