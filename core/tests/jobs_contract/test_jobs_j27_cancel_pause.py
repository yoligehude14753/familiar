# LLM 任务管理器 · 步 9 契约 J27：对排队的事「取消」和「总暂停」（docs/design/task-system.md，开关 jobs.ui.reorder，默认关）。
#   · 取消排队中的事（runs.stop）：闸门里排着的票 / 没有票的排队卡片（触发、工单）/ 排着的交办根，都由各自 owner 收尾，登记表里终态 cancelled，
#     之后不会因为同步或重启又排上；在做的事不归这条路（照原来的停止走）；终态再取消是空操作；
#   · 父取消级联到名下还排着的子项；
#   · 总暂停：owner=familiar 排着的显示「已暂停」、开不了新的；owner=user 的照常进；恢复后原样排回；
#   · 开关关着：runs.stop 不走登记表的取消，行为不变。
from __future__ import annotations

from pam.jobs.registry import MIRRORED, NO_DELEGATION, NO_PARENT, NO_SESSION, SYSTEM_ORIGIN
from card_click import click, retry_click  # noqa: F401

import pytest
from jobs_contract_helpers import Clock, set_flags, resync
from test_jobs_j15_card_one_job import mk_trigger, mk_work
from test_proactive_card_run import card, progress  # noqa: F401
from test_proactive_exits import daytime  # noqa: F401

from pam.model import concurrency
from pam.jobs import admission, control
from pam.jobs import registry as R
from pam.entry.rpc import Rpc
from pam.store.db import now


@pytest.fixture
def env(app, monkeypatch):
    set_flags(monkeypatch, observe=True, gate_on_registry=True, card__one_job=True, ui__reorder=True, delegated__root=True)
    monkeypatch.setattr(concurrency, "n_of", lambda a: 4)
    app.compute_share.shared_cap = 2
    clock = Clock()
    g = app.job_manager.gate
    g.clock, g._boot = clock, clock()
    g.tickets.clear()
    g.test_clock, g._swept = clock, float("inf")
    return app


def rpc(app):
    return Rpc(app, background=lambda c: None)


def full_then_queue(app, n=2):
    g, clock = app.job_manager.gate, app.job_manager.gate.test_clock
    for i in range(8):
        assert g.request("loop", f"run{i}", f"run{i}", rank="routine") is True
    for k in "abc"[:n]:
        clock.t += 1
        assert g.request("loop", k, k, rank="routine") is False


def live(app, job_id):
    resync(app)
    j = app.job_manager.registry.jobs.get(job_id)
    return j if j is not None and j.live else None


# ---------- 取消 ----------
async def test_j27_cancel_a_queued_gate_ticket_and_it_stays_cancelled(env):
    app = env
    full_then_queue(app)
    jid = admission.job_id_of("loop", "a", app)
    assert live(app, jid).state == R.QUEUED
    assert await rpc(app).call("runs.stop", {"kind": "loop", "key": "a"}, None) == {"status": "cancelled", "queued": True}
    assert not app.job_manager.gate.queued("loop", "a") and live(app, jid) is None
    assert [t.key for t in app.job_manager.gate.waiting()] == ["b"]                # b 顶上来
    resync(app)
    assert live(app, jid) is None                                            # 同步多少遍也不会又排上
    assert control.cancel_queued(app, "loop", "a") is None                    # 终态再取消：空操作


async def test_j27_a_running_thing_is_not_a_queue_cancel(env):
    app = env
    full_then_queue(app)
    assert control.cancel_queued(app, "loop", "run1") is None                # 在做的：这条路不管，由各自的停止管
    assert app.job_manager.gate.tickets["run1"] is not None


async def test_j27_cancel_a_queued_card_without_a_ticket(env):
    app = env
    tid = mk_trigger(app, "k1", ago=50)
    job_id = f"card_gen:trg:{tid}"
    assert live(app, job_id).state == R.QUEUED
    assert (await rpc(app).call("runs.stop", {"kind": "card_gen", "key": f"trg:{tid}"}, None))["status"] == "cancelled"
    row = app.db.one("SELECT status FROM proactive_triggers WHERE trigger_id=?", (tid,))
    assert row["status"] == "cancelled" and live(app, job_id) is None            # 这条触发记「不出声」，不会再被判断


async def test_j27_cancel_a_queued_work_order_cancels_its_trigger_too(env):
    app = env
    tid = mk_trigger(app, "k2", ago=40)
    wid = mk_work(app, tid)
    job_id = f"card_gen:trg:{tid}"
    assert live(app, job_id).state == R.QUEUED
    assert control.cancel_queued(app, "card_gen", f"trg:{tid}")["status"] == "cancelled"
    assert app.db.one("SELECT status FROM proactive_triggers WHERE trigger_id=?", (tid,))["status"] == "cancelled"
    assert app.proactive.get_work(wid)["status"] == "cancelled" and live(app, job_id) is None


async def test_j27_cancel_cascades_to_queued_children(env):
    app = env
    full_then_queue(app, n=2)
    ja, jb = admission.job_id_of("loop", "a", app), admission.job_id_of("loop", "b", app)
    live(app, jb).parent = ja                                                 # b 记在 a 名下
    control.cancel_queued(app, "loop", "a")
    assert live(app, ja) is None and live(app, jb) is None and not app.job_manager.gate.queued("loop", "b")


async def test_j27_cancelling_a_queued_goal_round_keeps_it_from_queueing_again(env):
    """A20-001：取消排队中的目标圈要真停——闸门叫主人收尾（hooks["loop"]）：唤醒标记清掉、下次按它自己的周期重算，
    下一拍 due() 不再用同一个 key 把它排回来。"""
    app = env
    gid = app.goals.create("盯快递到签收", "猫抓板那单")["goal_id"]
    app.loops.start(gid, done_when="物流显示已签收", every="interval@2h")
    app.loops._set(gid, loop_wake_at=now(), loop_wake_why="new_data:agent.claude_code")
    full_then_queue(app, n=1)                                                 # 位子满了：目标这一圈只能排队
    assert app.job_manager.gate.request("loop", gid, "盯快递到签收", rank="routine") is False
    assert gid in [g["goal_id"] for g in app.loops.due(now())]
    assert await rpc(app).call("runs.stop", {"kind": "loop", "key": gid}, None) == {"status": "cancelled", "queued": True}
    g = app.db.one("SELECT loop_wake_at, loop_wake_why, loop_next_at FROM goals WHERE goal_id=?", (gid,))
    assert g["loop_wake_at"] is None and g["loop_wake_why"] is None            # 唤醒标记清掉
    assert g["loop_next_at"] > now() + 3600                                    # 按 every（每 2 小时）重算下次
    assert gid not in [x["goal_id"] for x in app.loops.due(now() + 5)]         # 下一拍不会再排回来


async def test_j27_a_requeued_ticket_can_be_cancelled_again(env):
    """A20-001：同一目标下一圈重新排上（同一 job_id、另一张票）再点取消要真停，不能命中上一次「已取消」的重放。"""
    app = env
    gate = app.job_manager.gate
    full_then_queue(app, n=1)
    stop = {"kind": "loop", "key": "a"}
    r = rpc(app)                                                             # 同一个网关：重放表在它身上
    assert await r.call("runs.stop", stop, None) == {"status": "cancelled", "queued": True}
    assert not gate.queued("loop", "a")
    gate.test_clock.t += 1
    assert gate.request("loop", "a", "a", rank="routine") is False             # 下一圈又是同一 key 的一张新票
    assert await r.call("runs.stop", stop, None) == {"status": "cancelled", "queued": True}
    assert not gate.queued("loop", "a")


async def test_j27_cancel_a_queued_delegated_root_removes_the_waiting_message(env, monkeypatch):
    app = env
    it = card(app)
    monkeypatch.setattr(app.agent, "busy", lambda sid: True)               # 主聊天正忙：「好，去办」排在后面
    await click(app.proactive_exits, it["item_id"], "confirm")
    jid = f"delegated:cf:{it['item_id']}"
    assert live(app, jid).state == R.QUEUED
    assert app.db.one("SELECT 1 AS x FROM hybrid_inputs WHERE status='queued'")
    await rpc(app).call("runs.stop", {"kind": "delegated", "key": f"cf:{it['item_id']}"}, None)
    assert live(app, jid) is None
    assert not app.db.one("SELECT 1 AS x FROM hybrid_inputs WHERE status='queued'")        # 排着的那句话撤了
    assert progress(app, it["item_id"])["state"] == "failed"                 # 卡上写「被停下了」


# ---------- 总暂停 ----------
def test_j27_total_pause_shows_familiar_queued_as_paused_and_user_things_keep_going(env):
    app = env
    tid = mk_trigger(app, "k4", ago=10)
    j = live(app, f"card_gen:trg:{tid}")
    assert j.owner == "familiar" and control.display_state(app, j) == R.QUEUED
    app.background.set_paused(True)
    assert control.display_state(app, j) == R.PAUSED                          # 排着的后台活：已暂停
    assert app.proactive_work.blocked()                                       # 工单不开新的
    mine = R.Job(kind="scheduled_run", key="mine", owner="user", origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    assert control.display_state(app, mine) == R.QUEUED                       # owner=你：不受总暂停管
    assert app.job_manager.gate.request("scheduled", "sched:r1", "提醒我喝水", rank="delegated") is True   # 你的事照常进
    app.background.set_paused(False)
    assert control.display_state(app, j) == R.QUEUED                          # 恢复：原样排回
    assert live(app, j.job_id) is not None                                    # 暂停期间没有被取消、没有丢


# ---------- X06：任务模块的两处回调由高层登记 ----------
def test_x06_importing_pam_app_registers_both_hooks():
    import pam.app  # noqa: F401
    from pam.initiative import proactive_settings
    from pam.chat import sessions
    from pam.jobs import card as jcard

    assert jcard._paused_probe is not None
    assert control._cancel_root_hook is sessions.delete_message
    assert proactive_settings._paused is jcard._paused_probe


def test_x06_master_switch_off_means_paused_now(app, monkeypatch):
    from pam.initiative import proactive_settings
    from pam.jobs import card as jcard

    monkeypatch.setattr(proactive_settings, "enabled", lambda: True)
    monkeypatch.setattr(proactive_settings, "snoozed_until", lambda a: None)
    assert jcard.paused_now(app) is False
    monkeypatch.setattr(proactive_settings, "enabled", lambda: False)
    assert jcard.paused_now(app) is True
    monkeypatch.setattr(proactive_settings, "enabled", lambda: True)
    monkeypatch.setattr(proactive_settings, "snoozed_until", lambda a: object())
    assert jcard.paused_now(app) is True


def test_x06_no_registration_is_not_paused_and_does_not_raise(app, monkeypatch):
    from pam.jobs import card as jcard

    monkeypatch.setattr(jcard, "_paused_probe", None)
    assert jcard.paused_now(app) is False
    jcard.set_paused_probe(lambda a: True)          # 重复登记覆盖
    try:
        assert jcard.paused_now(app) is True
    finally:
        jcard.set_paused_probe(None)


async def test_x06_cancel_root_without_hook_skips_delete_and_warns(env, monkeypatch, caplog):
    app = env
    it = card(app)
    monkeypatch.setattr(app.agent, "busy", lambda sid: True)
    await click(app.proactive_exits, it["item_id"], "confirm")
    monkeypatch.setattr(control, "_cancel_root_hook", None)
    with caplog.at_level("WARNING"):
        await rpc(app).call("runs.stop", {"kind": "delegated", "key": f"cf:{it['item_id']}"}, None)
    assert "没有登记删消息的函数" in caplog.text
    assert progress(app, it["item_id"])["state"] == "failed"
