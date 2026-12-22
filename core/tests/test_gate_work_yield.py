# 主动产出的核实和动手回合也在步与步之间让路（gate 包第 3 块 T-227）：他开口时停在这一步之前，说完从断点接着做、不从头来；
# 停着的时间不算进这一轮的时间上限；档位仍是后台。只用假模型（fake_llm），不连任何真实模型服务。
# 跑：uv run pytest tests/test_gate_work_yield.py
from __future__ import annotations

import asyncio
import time

from conftest import tool_call

from pam.model import model_gate as mg


async def test_worker_turn_yields_between_steps_and_resumes(app, fake_llm, monkeypatch):
    busy = {"on": False}
    monkeypatch.setattr(app.background, "user_busy", lambda: busy["on"])
    seen: list[float] = []
    tiers: list[int | None] = []

    async def hook(messages):  # 第一步调模型时他开口了：第二步要等他说完，第一步拿到的工具结果还在
        seen.append(time.monotonic())
        tiers.append(mg.priority())
        if len(seen) == 1:
            busy["on"] = True
            asyncio.get_running_loop().call_later(0.8, lambda: busy.update(on=False))

    fake_llm.hook = hook
    fake_llm.push(tool_call("file.read", path="USER.md"), "查完了：没有要补的。")
    sid = app.session_store.new_session("task", title="主动产出：核实")
    out = await app.proactive_work._worker_turn(sid, "核实一下", limit=0.6)  # 让路 0.8 秒 > 上限 0.6 秒：停着的时间不算
    assert out.get("status") != "timeout" and "查完了" in (out.get("text") or "")
    assert len(seen) == 2 and seen[1] - seen[0] >= 0.7  # 没从头来：两步各调一次，第二步等他说完才开始
    assert any(m["role"] == "tool" for m in fake_llm.calls[1]["messages"])  # 第二步接着第一步的工具结果往下做
    assert tiers == [mg.IDLE, mg.IDLE]  # 不是他这边的事引出的单：闲时档（消息引出的见 test_event_tier.py）


async def test_worker_turn_still_times_out_when_it_really_runs_long(app, fake_llm):
    async def hook(messages):
        await asyncio.sleep(1)

    fake_llm.hook = hook
    fake_llm.push("慢")
    sid = app.session_store.new_session("task", title="主动产出：慢")
    out = await app.proactive_work._worker_turn(sid, "做个慢活", limit=0.2)
    assert out["status"] == "timeout"
