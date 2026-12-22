# 11-12 12306 那次（status/batch-release/verify-12306-1505.md）归 phone 的几处：
#   - 派错手机：几台在线时派前先问一次（phone.task.status 的 a11y.running），没在运行就换下一台、卡上说一句；旧版手机一步没做就报无障碍没开，也直接换一台，不交回主聊天；
#   - （旁聊「停掉 A 再做 B」不再有 Core 分拣，主模型自己调 phone.use stop / run，见 test_task_steer.py）；
#   - 到了步数上限还没做完：同一件任务里接着做，不交回主聊天，前一段读到的合进最后的 answer；
#   - 多个目标的先后、来回打转的上限随 phone.task 发给手机（policy phone.page_bounce_max）；
#   - 后台屏截图全黑的 App：手机报 background_blocked，Core 改按主屏独占重排、卡上说一句。
# 跑：uv run pytest tests/test_phone_fix.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio

import pytest

from pam.phone import llm_proxy, phone_card, phone_use
from pam.base.tool_api import ToolContext

DONE = {"ok": True, "result": {"ok": True, "outcome": "done", "answer": "读好了", "engine": "mika", "steps": 3}}
A11Y_FAIL = {"ok": True, "result": {"ok": False, "outcome": "failed", "engine": "mika", "steps": 0, "message": "无障碍服务没开：到「设置 → 无障碍 → Familiar」打开"}}


def phone(node_id: str, seen: float, a11y: str = "granted", name: str | None = None) -> dict:
    return {"node_id": node_id, "display_name": name or node_id, "platform": "android", "online": True, "last_seen_at": seen,
            "permissions": {"accessibility": a11y},
            "commands": [{"name": c} for c in ("phone.task", "phone.task.status", "phone.task.cancel")]}


class Nodes:
    """按 (节点, 命令) 回结果；phone.task 可以给一串，依次用。"""

    def __init__(self, nodes, answers):
        self.nodes, self.answers, self.calls = nodes, answers, []

    def list(self):
        return self.nodes

    def online(self, node_id):
        return any(n["node_id"] == node_id and n.get("online") for n in self.nodes)

    async def invoke(self, node_id, command, params, **kw):
        self.calls.append((node_id, command, params))
        got = self.answers.get((node_id, command))
        if isinstance(got, list):
            return got.pop(0) if len(got) > 1 else got[0]
        if got is not None:
            return got
        if command == "phone.task.cancel":
            return {"ok": True, "result": {"cancelled": True}}
        if command == "phone.task.status":
            return {"ok": True, "result": {"running": False, "runs": []}}
        return DONE


@pytest.fixture(autouse=True)
def _waits(monkeypatch):
    monkeypatch.setattr(phone_use, "detached", lambda app, sid: False)


@pytest.fixture
def on(app):
    app.modules.set("phone", True)
    llm_proxy.GRANTS.clear()
    phone_use.RUNS.clear()
    phone_use.CAPS.clear()
    phone_use.A11Y_DOWN.clear()
    phone_card._STEERED.clear()
    return app


async def run(app, args: dict) -> dict:
    return await app.tools.get("phone.use").handler(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", **args})


def tasks(fake: Nodes) -> list[str]:
    return [n for n, c, _ in fake.calls if c == "phone.task"]


# ---------- 派错手机 ----------
async def test_probe_skips_phone_whose_accessibility_is_not_running(on, monkeypatch):
    """K20 报 granted、实际服务没连上：派前一问就知道，直接派到 Redmi，卡上写为什么换；不白等一轮。"""
    k20, redmi = phone("k20", 200, name="K20"), phone("redmi", 100, name="Redmi Note 13 Pro")
    fake = Nodes([k20, redmi], {("k20", "phone.task.status"): {"ok": True, "result": {"running": False, "a11y": {"enabled": True, "running": False}}}})
    monkeypatch.setattr(on, "nodes", fake)
    out = await run(on, {"goal": "打开 12306 查明天的车"})
    assert out["outcome"] == "done"
    assert tasks(fake) == ["redmi"]
    assert "k20" in phone_use.A11Y_DOWN
    r = phone_use._by_id(out["run_id"])
    assert r.node_id == "redmi" and "K20 上 Familiar 的无障碍在系统里开着，但服务没在运行，换到 Redmi Note 13 Pro 做" in r.progress[0]["line"]
    # 再派一件：刚问过没在运行的那台排到后面，先问 Redmi
    fake.calls.clear()
    await run(on, {"goal": "再查一次"})
    assert [n for n, c, _ in fake.calls if c == "phone.task.status"][0] == "redmi"


async def test_probe_all_down_says_how_to_turn_on(on, monkeypatch):
    down = {"ok": True, "result": {"a11y": {"enabled": False, "running": False}}}
    fake = Nodes([phone("a", 2), phone("b", 1)], {("a", "phone.task.status"): down, ("b", "phone.task.status"): down})
    monkeypatch.setattr(on, "nodes", fake)
    out = await run(on, {"goal": "看看快递"})
    assert out["code"] == "accessibility_off" and tasks(fake) == []


async def test_reported_not_running_counts_as_off(on, monkeypatch):
    """新版手机按服务实际连没连上报：系统里开着、服务没在运行报 not_running，Core 当没开，不派。"""
    fake = Nodes([phone("k20", 1, a11y="not_running")], {})
    monkeypatch.setattr(on, "nodes", fake)
    out = await run(on, {"goal": "看看快递"})
    assert out["code"] == "accessibility_off" and tasks(fake) == []
    assert phone_use.phone_state(on)[0] == "a11y_off"


async def test_old_phone_failing_with_a11y_off_moves_to_another_phone(on, monkeypatch):
    """旧版手机不报 a11y（探测问不出来），派过去一步没做就报无障碍没开：Core 直接换一台接着派，同一件任务、同一张卡。"""
    fake = Nodes([phone("k20", 200, name="K20"), phone("redmi", 100, name="Redmi")], {("k20", "phone.task"): A11Y_FAIL})
    monkeypatch.setattr(on, "nodes", fake)
    out = await run(on, {"goal": "打开 12306 查明天的车"})
    assert out["outcome"] == "done" and out["run_id"]
    assert tasks(fake) == ["k20", "redmi"]
    ids = {p["run_id"] for n, c, p in fake.calls if c == "phone.task"}
    assert len(ids) == 1  # 同一件任务
    r = phone_use._by_id(out["run_id"])
    assert r.node_id == "redmi" and any("换到 Redmi 做" in p.get("line", "") for p in r.progress)
    row = on.db.one("SELECT node_id FROM phone_runs WHERE run_id=?", (out["run_id"],))
    assert row["node_id"] == "redmi"


async def test_pinned_device_is_not_switched(on, monkeypatch):
    fake = Nodes([phone("k20", 200), phone("redmi", 100)], {("k20", "phone.task"): A11Y_FAIL})
    monkeypatch.setattr(on, "nodes", fake)
    out = await run(on, {"goal": "看看快递", "device_id": "k20"})
    assert out["outcome"] == "failed" and tasks(fake) == ["k20"]


# ---------- 步数上限：同一件里接着做 ----------
async def test_step_limit_continues_in_the_same_task_without_main_chat(on, monkeypatch):
    first = {"ok": True, "result": {"ok": True, "outcome": "done", "engine": "s1", "steps": 28,
                                    "answer": "D17 二等 ¥403，停在确认订单页\n还没做：第二组 G886 的确认订单页"}}
    second = {"ok": True, "result": {"ok": True, "outcome": "done", "engine": "s1", "steps": 9, "answer": "G886 二等 ¥608，停在确认订单页"}}
    fake = Nodes([phone("redmi", 1)], {("redmi", "phone.task"): [first, second]})
    monkeypatch.setattr(on, "nodes", fake)
    out = await run(on, {"goal": "12306 两组车次各走到确认订单页"})
    calls = [p for n, c, p in fake.calls if c == "phone.task"]
    assert len(calls) == 2 and calls[0]["run_id"] == calls[1]["run_id"] and calls[0]["run_token"] == calls[1]["run_token"]
    assert "还没做的：第二组 G886" in calls[1]["goal"] and "D17 二等 ¥403" in calls[1]["goal"]
    assert out["outcome"] == "done" and "D17 二等 ¥403" in out["answer"] and "G886 二等 ¥608" in out["answer"]
    assert "还没做" not in out["answer"]


async def test_step_limit_continues_only_policy_times(on, monkeypatch):
    lim = {"ok": True, "result": {"ok": False, "outcome": "failed", "engine": "mika", "steps": 40, "message": "到了步数上限 40 还没做完"}}
    fake = Nodes([phone("redmi", 1)], {("redmi", "phone.task"): lim})
    monkeypatch.setattr(on, "nodes", fake)
    out = await run(on, {"goal": "把购物车里的三样都看一遍"})
    assert len(tasks(fake)) == 2 and out["outcome"] == "failed"


async def test_done_without_marker_is_not_continued(on, monkeypatch):
    fake = Nodes([phone("redmi", 1)], {("redmi", "phone.task"): DONE})
    monkeypatch.setattr(on, "nodes", fake)
    await run(on, {"goal": "看看快递"})
    assert len(tasks(fake)) == 1


# ---------- 多个目标 / 来回打转 ----------
async def test_bounce_limit_from_policy_goes_to_phone(on, monkeypatch):
    from pam.base import design

    fake = Nodes([phone("redmi", 1)], {})
    monkeypatch.setattr(on, "nodes", fake)
    await run(on, {"goal": "看看快递"})
    assert [p for n, c, p in fake.calls if c == "phone.task"][0]["bounce_max"] == design.policy("runs").get("phone.page_bounce_max")
    desc = on.tools.get("phone.use").parameters["properties"]["goal"]["description"]
    assert "停在某一页" in desc and "只能放最后" in desc


# ---------- 后台屏截图全黑 ----------
async def test_background_blocked_app_requeues_on_main_screen(on, monkeypatch):
    blocked = {"ok": True, "result": {"ok": False, "outcome": "failed", "engine": "s1", "steps": 1, "channel": "display",
                                      "message": "「QQ」不让在后台屏上看", "background_blocked": {"package": "com.tencent.mobileqq", "app": "QQ"}}}
    fake = Nodes([phone("redmi", 1)], {("redmi", "phone.task"): [blocked, DONE]})
    monkeypatch.setattr(on, "nodes", fake)
    monkeypatch.setattr(phone_use, "REQUEUE_GAP_S", 0.0)
    h = on.tools.get("phone.use").handler
    out = await h(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "打开 QQ 只读看会话列表", "app_hint": "QQ"})
    r = phone_use._by_id(out["run_id"])
    for _ in range(200):
        if r.result is not None and r.phase == "ended":
            break
        await asyncio.sleep(0.01)
    assert r.main_only and len(tasks(fake)) == 2
    assert any("不让在后台屏上看" in p.get("line", "") for p in r.progress)
