# LLM 任务管理器 · 步 6 契约：共享队列 + 固定 worker（docs/design/task-system.md，开关 jobs.card.workers，默认关）。
# J16：N 张工单、K 个 card_make worker —— 同时在做 ≤ K；判断（card_judge）同一时刻 1 个；强信号先于弱信号、同档先到先做；
# 他在前台时弱信号让路；halt / stop_for_module 照旧能停；排队的工单不建 task；开关关着时一字不变（不起任何 worker）。
from __future__ import annotations

import asyncio

import pytest
from conftest import finish, step_of
from jobs_contract_helpers import set_flags

from pam.initiative import proactive_work as pw

DOCX = {"title": "资料包", "format": "docx", "summary": "整理了资料。", "content": "# 资料包\n\n正文。"}
STRONG = {"kind": "event", "ref": "m:1", "summary": "他收到一条消息"}
WEAK = {"kind": "ingest.updated", "ref": "file:a.pdf", "summary": "下载了一份文件"}


def responder(messages, role, tools):
    return finish(**DOCX) if step_of(messages) == "proactive_work/make" else "一句话结论：整理了资料。出处：https://example.com/a"


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(pw.ProactiveWork, "foreground", lambda self: False)


def cap(monkeypatch, k):
    monkeypatch.setattr("pam.jobs.run_center.limit", lambda key, d: k if key == "runs.background" else d)


def enqueue(app, i, trigger=WEAK):
    return app.proactive_work.enqueue(trigger, [], {"ask": f"整理第 {i} 份", "reason": "他在关注", "title": f"活{i}", "fp": f"f{i}"})["work_id"]


def status(app, wid):
    return app.proactive_work.get(wid)["status"]


def hold_llm(app, fake_llm):
    """在 research 那一步（非 make）把调用扣住：同时在做的张数 = 这一刻 running 的工单数。"""
    gate, peak = asyncio.Event(), {"n": 0}

    async def hook(messages):
        if step_of(messages) != "proactive_work/make" and messages[0]["role"] == "system":
            peak["n"] = max(peak["n"], app.proactive_work.active())
            await gate.wait()

    fake_llm.hook, fake_llm.responder = hook, responder
    return gate, peak


def spy_take(monkeypatch) -> list[str]:
    taken: list[str] = []
    real = pw.ProactiveWork._take

    def spy(self):
        got = real(self)
        if got:
            taken.append(got[0])
        return got

    monkeypatch.setattr(pw.ProactiveWork, "_take", spy)
    return taken


async def settle(app, ids, secs=4.0):
    for _ in range(int(secs / 0.02)):
        await asyncio.sleep(0.02)
        if all(status(app, i) == "succeeded" for i in ids):
            break
    await app.proactive_work.wait_idle()


async def test_concurrent_making_never_exceeds_k_and_queue_is_rows(app, fake_llm, monkeypatch):
    set_flags(monkeypatch, card__workers=True)
    cap(monkeypatch, 2)
    gate, peak = hold_llm(app, fake_llm)
    ids = [enqueue(app, i) for i in range(5)]
    await asyncio.sleep(0.1)
    st = [status(app, i) for i in ids]
    assert st.count("running") == 2 and st.count("queued") == 3, st
    ws = app.proactive_work.workers_status()
    assert ws["k"] == 2 and len(ws["workers"]) == 2 and all(n.startswith("card_make#") for n in ws["workers"]), ws
    assert len(ws["active"]) == 2  # 排队的三张只是库里的行：没有任何 task
    gate.set()
    await settle(app, ids)
    assert [status(app, i) for i in ids] == ["succeeded"] * 5
    assert peak["n"] <= 2
    assert app.proactive_work.workers_status()["workers"] == []  # 队空了 worker 自己退


async def test_same_tier_first_come_first_served(app, fake_llm, monkeypatch):
    set_flags(monkeypatch, card__workers=True)
    cap(monkeypatch, 1)
    gate, _ = hold_llm(app, fake_llm)
    taken = spy_take(monkeypatch)
    ids = [enqueue(app, i) for i in range(4)]
    await asyncio.sleep(0.05)
    gate.set()
    await settle(app, ids)
    assert taken == ids, (taken, ids)


async def test_strong_signal_taken_before_weak(app, fake_llm, monkeypatch):
    set_flags(monkeypatch, card__workers=True)
    cap(monkeypatch, 1)
    gate, _ = hold_llm(app, fake_llm)
    taken = spy_take(monkeypatch)
    first = enqueue(app, 0)
    await asyncio.sleep(0.05)
    weak = enqueue(app, 1, WEAK)
    strong = enqueue(app, 2, STRONG)
    gate.set()
    await settle(app, [first, weak, strong])
    assert taken == [first, strong, weak], taken  # 先到的弱信号排在后到的强信号后面


async def test_weak_yields_to_foreground_strong_does_not(app, fake_llm, monkeypatch):
    set_flags(monkeypatch, card__workers=True)
    cap(monkeypatch, 2)
    fake_llm.responder = responder
    monkeypatch.setattr(pw.ProactiveWork, "foreground", lambda self: True)
    monkeypatch.setattr(pw, "pol", lambda k, d: {"yield_poll_seconds": 0.01}.get(k, d))
    weak, strong = enqueue(app, 0, WEAK), enqueue(app, 1, STRONG)
    await settle(app, [strong])
    assert status(app, strong) == "succeeded" and status(app, weak) == "queued"
    monkeypatch.setattr(pw.ProactiveWork, "foreground", lambda self: False)
    await settle(app, [weak])
    assert status(app, weak) == "succeeded"


async def test_halt_stops_running_and_requeues_then_resume_continues(app, fake_llm, monkeypatch):
    set_flags(monkeypatch, card__workers=True)
    cap(monkeypatch, 2)
    gate, _ = hold_llm(app, fake_llm)
    ids = [enqueue(app, i) for i in range(3)]
    await asyncio.sleep(0.05)
    assert [status(app, i) for i in ids].count("running") == 2
    paused = {"on": True}
    monkeypatch.setattr(app.background, "paused", lambda: paused["on"])
    out = app.proactive_work.halt()
    assert len(out) == 2
    await asyncio.sleep(0.1)
    assert all(status(app, i) == "queued" for i in ids) and app.proactive_work.active() == 0  # 暂停期间 worker 不再取单
    assert app.proactive_work.workers_status()["workers"] == []
    paused["on"] = False
    gate.set()
    app.proactive_work.pump()
    await settle(app, ids)
    assert [status(app, i) for i in ids] == ["succeeded"] * 3


@pytest.mark.parametrize("on", [False, True])
async def test_stop_for_module_stops_everything(app, fake_llm, monkeypatch, on):
    """开关开着 / 关着：在做的立刻停、排着的记 skipped 不再开，结果一样（在做的那几张落什么状态由 run_one 的取消分支定，不随开关变）。"""
    set_flags(monkeypatch, card__workers=on)
    cap(monkeypatch, 2)
    gate, _ = hold_llm(app, fake_llm)
    ids = [enqueue(app, i) for i in range(4)]
    await asyncio.sleep(0.05)
    running = [i for i in ids if status(app, i) == "running"]
    assert len(running) == 2 and app.proactive_work.stop_for_module("关了") == 4
    await asyncio.sleep(0.1)
    gate.set()
    await app.proactive_work.wait_idle()
    assert [status(app, i) for i in ids if i not in running] == ["cancelled"] * 2
    assert all(status(app, i) in ("cancelled", "failed") for i in running)
    assert app.proactive_work.active() == 0 and app.proactive_work.workers_status()["workers"] == []


async def test_wait_idle_covers_gap_between_works(app, fake_llm, monkeypatch):
    """一个 worker 做完一张到取下一张之间 running 会空一拍：wait_idle 不能在这时就返回。"""
    set_flags(monkeypatch, card__workers=True)
    cap(monkeypatch, 1)
    fake_llm.responder = responder
    ids = [enqueue(app, i) for i in range(3)]
    await app.proactive_work.wait_idle()
    assert [status(app, i) for i in ids] == ["succeeded"] * 3


async def test_judge_is_single(app, monkeypatch):
    set_flags(monkeypatch, card__workers=True)
    tr = app.proactive
    inside, peak = {"n": 0}, {"n": 0}

    async def slow(self, limit=None):
        inside["n"] += 1
        peak["n"] = max(peak["n"], inside["n"])
        await asyncio.sleep(0.05)
        inside["n"] -= 1
        return {"results": [], "pending": 0}

    monkeypatch.setattr(type(tr), "_process", slow)
    a, b, c = await asyncio.gather(tr.process(), tr.process(), tr.process())
    assert peak["n"] == 1
    assert [bool(x.get("busy")) for x in (a, b, c)] == [False, True, True]
    assert (await tr.process()).get("busy") is None  # 判完了就能再判
