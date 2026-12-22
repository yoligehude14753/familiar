# 排队中的手机任务不能被「能力表还没刷新」误杀（FIX-QUEUED，真机 redroid x86_64）：
#   手机 node.register 之后，Core 走 _restore_queued → _drain 派在途 / 排队的任务；这时节点的命令表里可能还没有 phone.task
#   （手机控制模块 PhoneModules.CONTROL 要 PHONE_SHELL + A11Y 都在才注册，比 register 晚一步）。原来的派发把行当场写成
#   failed /「节点 … 没有命令 phone.task（先 device.list）」且不重试。
#   现在分两种：暂时（还在 CAP_GRACE_S 宽限内 / 只是还没 device.list）→ 一行都不消费，保持排队，能力刷新后重试；
#   永久（过了上界仍然没有：模块关、平台不支持）→ 照旧 failed，但文案是给用户看的那一句。
# 跑：uv run pytest tests/test_phone_queue_capability.py
# ruff: noqa: F811  on / drain / until 是从 test_phone_center 借来的 fixture 与工具，用例参数同名是 pytest 的用法
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import time

from test_phone_center import NEW, Phone, done, drain, on, rpc, until, use  # noqa: F401  on 是 fixture

from pam.base.tool_api import ToolContext
from pam.phone import phone_center, phone_tasks, phone_use

NO_TASK = tuple(c for c in NEW if c != "phone.task")


def phone_with(on, monkeypatch, cmds, cls=Phone):
    """这台假手机的命令表 = cmds（没有 phone.task 就是「手机控制模块 / 无障碍还没就绪」那个窗口）。"""
    ph = cls(rpc(on), {"美团": lambda ph, p: _done()})
    ph.nodes[0]["commands"] = [{"name": c} for c in cmds]
    monkeypatch.setattr(on, "nodes", ph)
    return ph


async def _done():
    return done("水买好了")


def queued_row(app, rid, goal="美团买水"):
    """Core 重启前落在账上的那一行：排队状态 + 派发参数（recover 靠它把任务重新排进队列）。"""
    phone_tasks.record(app, rid, "phone-1", "main", "chat", goal, "美团", status="queued",
                       params={"goal": goal, "app_hint": "美团", "run_id": rid,
                               "_runtime": {"message_id": None, "card": None, "named_app": True, "pinned": False, "continued": 0,
                                            "one_shot": False},
                               "_tier": None})
    return phone_tasks.lookup(app, rid)


class LateCapPhone(Phone):
    """命令表在「派之前」和「派的那一刻」之间变了的手机：模拟能力判定与真正 invoke 之间那一瞬（_hold_back 的那条路）。
    lose_once = True 时，第一次收 phone.task 先把 phone.task 从命令表里拿掉、再像真节点那样抛 KeyError。"""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.lose_once = False

    async def invoke(self, node_id, command, params, **kw):
        if command == "phone.task" and self.lose_once:
            self.lose_once = False
            self.nodes[0]["commands"] = [{"name": c} for c in NO_TASK]
            self.calls.append((command, dict(params)))
            raise KeyError(f"节点 {node_id} 没有命令 {command}（先 device.list）")
        return await super().invoke(node_id, command, params, **kw)


async def test_missing_phone_task_keeps_the_row_queued(on, monkeypatch):
    """能力表暂时缺 phone.task：这一行留在队里，不写 failed，也不派出去。"""
    ph = phone_with(on, monkeypatch, NO_TASK)
    queued_row(on, "prun_cap1")
    await phone_use.recover(on, "phone-1", set(NEW))
    await drain()
    row = phone_tasks.lookup(on, "prun_cap1")
    assert row["status"] == "queued" and not row["ended_at"] and row["outcome"] is None
    assert ph.sent("phone.task") == []  # 一次都没派
    run = phone_use._by_id("prun_cap1")
    assert run is not None and run.phase == phone_center.QUEUED and not run.terminal
    assert "main" not in on.told  # 没有把「没做成」告诉发起的对话


async def test_capability_refreshed_dispatches_the_queued_row(on, monkeypatch):
    """能力刷新（node.register / device.list 带回 phone.task）：排着的那一行被派出去，正常做成。"""
    ph = phone_with(on, monkeypatch, NO_TASK)
    queued_row(on, "prun_cap2")
    await phone_use.recover(on, "phone-1", set(NEW))
    await drain()
    assert phone_tasks.lookup(on, "prun_cap2")["status"] == "queued"
    ph.nodes[0]["commands"] = [{"name": c} for c in NEW]  # 无障碍 / 手机控制模块就绪，命令表补报上来了
    phone_use.on_node_registered(on, "phone-1", list(NEW))
    await drain()
    assert [p.get("run_id") for p in ph.sent("phone.task")] == ["prun_cap2"]
    assert await until(lambda: phone_tasks.lookup(on, "prun_cap2")["status"] == "succeeded")
    assert phone_tasks.lookup(on, "prun_cap2")["outcome"] == "done"


async def test_beyond_the_grace_it_fails_with_a_plain_message(on, monkeypatch):
    """过了 CAP_GRACE_S 命令表里还是没有：按永久失败收，文案是给用户看的一句（不带「先 device.list」），并真的交回对话。"""
    monkeypatch.setattr(phone_use, "CAP_GRACE_S", 0.0)  # 上界到点
    ph = phone_with(on, monkeypatch, NO_TASK)
    queued_row(on, "prun_cap3")
    await phone_use.recover(on, "phone-1", set(NEW))
    await drain()
    row = phone_tasks.lookup(on, "prun_cap3")
    assert row["status"] == "failed" and row["outcome"] == "failed" and row["ended_at"]
    assert "无障碍" in row["message"] and "phone.task" not in row["message"] and "device.list" not in row["message"]
    assert ph.sent("phone.task") == []
    assert await until(lambda: "main" in on.told)  # told 对得上：这句真的交回了发起的对话
    assert phone_use._by_id("prun_cap3") is None or phone_use._by_id("prun_cap3").terminal


async def test_dispatch_time_keyerror_puts_the_row_back_in_the_queue(on, monkeypatch):
    """能力表在「判过了」和「真 invoke」之间丢了 phone.task（真节点抛 KeyError）：这一行退回排队，不记失败；能力回来后照样派成。"""
    ph = phone_with(on, monkeypatch, NEW, cls=LateCapPhone)
    ph.lose_once = True
    out = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL),
                        {"action": "run", "goal": "美团买水"})
    await drain()
    rid = out["run_id"]
    row = phone_tasks.lookup(on, rid)
    assert row["status"] == "queued" and not row["ended_at"]  # 没有把这一行消费掉
    assert row["message"] is None and "没有命令" not in str(row["message"] or "")
    run = phone_use._by_id(rid)
    assert run is not None and run.phase == phone_center.QUEUED and not run.terminal
    ph.nodes[0]["commands"] = [{"name": c} for c in NEW]  # 能力回来
    phone_use.on_node_registered(on, "phone-1", list(NEW))
    await drain()
    assert await until(lambda: phone_tasks.lookup(on, rid)["status"] == "succeeded")
    assert phone_tasks.lookup(on, rid)["outcome"] == "done"


async def test_grace_clock_starts_when_the_capability_was_first_missed(on, monkeypatch):
    """宽限从上界常量算起（不是无限的）：还没到点时排队不动，时间过了就按永久失败收——同一台手机第二次判不会再等一遍。"""
    ph = phone_with(on, monkeypatch, NO_TASK)
    queued_row(on, "prun_cap4")
    await phone_use.recover(on, "phone-1", set(NEW))
    await drain()
    assert phone_tasks.lookup(on, "prun_cap4")["status"] == "queued"
    assert "phone-1" in phone_use.CAP_WAIT and phone_use.CAP_WAIT["phone-1"] <= time.time()
    phone_use.CAP_WAIT["phone-1"] = time.time() - phone_use.CAP_GRACE_S - 1  # 宽限用完了
    phone_use._drain(on, "phone-1")
    await drain()
    assert phone_tasks.lookup(on, "prun_cap4")["status"] == "failed"
    assert ph.sent("phone.task") == []
