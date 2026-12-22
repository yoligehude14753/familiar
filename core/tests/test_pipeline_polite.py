# 干什么：后台管线 polite（pipeline.Workflow polite=True）给用户前台让路——用户回合在跑时模型步骤先等（经 pam.background.wait_clear，和别的后台活同一个闸）；
#         步骤跑到一半他开口不在管线里撤：撤不撤只由模型门按名额定（T-232）。不 polite 的管线行为不变。
#         首屏后台写第一期动态时首字被拖到 31.9 s（不写时 4.8 s）就是靠开工前让路修的。
# 怎么跑：cd core && uv run pytest tests/test_pipeline_polite.py
import asyncio

from pam.base import design
import pam.jobs.pipeline as pl
from pam.jobs.pipeline import Workflow, obj

SC = obj({"n": {"type": "integer"}})


def _busy(app, monkeypatch, state: dict):
    monkeypatch.setattr(app.background, "user_busy", lambda: state["busy"])  # 假的前台回合开关（后台闸只认这一个）


def _cap(monkeypatch, s: float):
    orig = design.Policy.get
    monkeypatch.setattr(design.Policy, "get", lambda p, key, default=None: s if p.domain == "goals" and key == "background.polite_max_wait_s"
                        else orig(p, key, default))


async def test_polite_waits_for_user_turn(app, fake_llm, monkeypatch):
    monkeypatch.setattr(pl, "YIELD_POLL_S", 0.01)
    state = {"busy": True}
    _busy(app, monkeypatch, state)
    fake_llm.push('{"n": 1}')
    wf = Workflow(app, "t", polite=True)
    job = asyncio.ensure_future(wf.model("s", role="chat", task="t", schema=SC))
    await asyncio.sleep(0.05)
    assert not fake_llm.calls  # 用户回合在跑：还没去问模型
    state["busy"] = False
    assert await job == {"n": 1} and len(fake_llm.calls) == 1


async def test_polite_does_not_cancel_inflight_step(app, fake_llm, monkeypatch):
    monkeypatch.setattr(pl, "YIELD_POLL_S", 0.01)
    state = {"busy": False}
    _busy(app, monkeypatch, state)
    gate = asyncio.Event()
    cancelled = []

    async def hook(messages):
        if len(fake_llm.calls) == 1:  # 第一次问模型时卡住，期间用户发消息
            try:
                await gate.wait()
            except asyncio.CancelledError:
                cancelled.append(True)
                raise

    fake_llm.hook = hook
    fake_llm.push('{"n": 2}')
    wf = Workflow(app, "t", polite=True)
    job = asyncio.ensure_future(wf.model("s", role="chat", task="t", schema=SC))
    await asyncio.sleep(0.03)
    state["busy"] = True
    await asyncio.sleep(0.05)
    assert not cancelled and not job.done()  # 他开口了，但名额没满：在途的这一步不撤，接着算完
    gate.set()
    assert await job == {"n": 2} and len(fake_llm.calls) == 1  # 没有白算一次
    assert app.db.one("SELECT status FROM workflow_steps WHERE run_id=? AND step='s'", (wf.run_id,))["status"] == "succeeded"


async def test_not_polite_ignores_user_turn(app, fake_llm, monkeypatch):
    _busy(app, monkeypatch, {"busy": True})
    fake_llm.push('{"n": 3}')
    assert await Workflow(app, "t").model("s", role="chat", task="t", schema=SC) == {"n": 3}


async def test_polite_gives_up_waiting_after_cap(app, fake_llm, monkeypatch):
    monkeypatch.setattr(pl, "YIELD_POLL_S", 0.01)
    _cap(monkeypatch, 0.05)
    _busy(app, monkeypatch, {"busy": True})
    fake_llm.push('{"n": 4}')
    assert await asyncio.wait_for(Workflow(app, "t", polite=True).model("s", role="chat", task="t", schema=SC), 2) == {"n": 4}


async def test_user_turn_active_counts_only_visible_turns(app):
    from conftest import hold_turn

    loop = asyncio.get_running_loop()
    quiet = hold_turn(app.agent, "side1", loop.create_future(), visible=False)
    assert not app.agent.user_turn_active() and not app.background.user_busy()
    app.agent.turns.finish(quiet, "done")
    shown = hold_turn(app.agent, "side1", loop.create_future(), visible=True)
    assert app.agent.user_turn_active() and app.background.user_busy()
    app.agent.turns.finish(shown, "done")
    assert not app.agent.user_turn_active() and not app.background.user_busy()
