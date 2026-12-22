# 自动降档：变慢只降到 adapt_slow_floor（用户 2026-11-19），报错照降到 1，用户手设的数不动。只用假后端。
# 跑：uv run pytest tests/test_gate_slow_floor.py
from __future__ import annotations

from test_model_gate import prov

from pam.model import model_gate as mg


def own(n=4):
    return prov(name="own", concurrency=n)


def test_slow_step_down_stops_at_floor_but_error_goes_to_one(monkeypatch):
    monkeypatch.setattr(mg, "kind_of", lambda p: "own")
    g, p = mg.ModelGate(), own(4)
    g.step_down(p, "slow")
    assert g.lane_view(p)["now"] == 2
    g.lane(p).halved_at = float("-inf")
    g.step_down(p, "slow")
    assert g.lane_view(p)["now"] == 2  # 变慢降到 2 为止（别的进程占着 GPU 不算我并发太多）
    g.lane(p).halved_at = float("-inf")
    g.step_down(p, "error")
    assert g.lane_view(p)["now"] == 1  # 报错 / 连不上照降到 1


def test_slow_floor_never_overrides_user_set_concurrency(monkeypatch):
    monkeypatch.setattr(mg, "kind_of", lambda p: "own")
    g, p = mg.ModelGate(), own(1)  # 用户手动设成 1：不动他的数
    g.step_down(p, "slow")
    assert g.lane_view(p)["now"] == 1 and g.lane_view(p)["set"] == 1
