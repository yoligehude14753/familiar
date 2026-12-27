# 带短信 / 通知正文的内部事件（新到通知 event.in、手机上报原文 device.data、工作单做完、其他 AI 工具会话结束）只在 Core 进程内传：
# 不写 events 表、不推给端（原则 28）；进程内观察者照收，hook 照样触发；回填批不触发 hook。
# 运行：cd core && uv run pytest tests/test_internal_events.py -q
from __future__ import annotations

from pam.store.events import (AGENTS_SESSION_ENDED, DEVICE_REMOVED, INTERNAL, PROACTIVE_OFFER_ACTED, PROACTIVE_OFFER_READY,
                              PROACTIVE_WORK_DONE, is_real)
from pam.ingest.device_data import DEVICE_DATA
from pam.entry.rpc import Rpc


class Conn:
    node_ids = {"phone-1"}


def _types(app) -> set[str]:
    return {r["type"] for r in app.db.all("SELECT type FROM events")}


async def test_phone_upload_and_new_notification_stay_inside_core(app):
    app.modules.set("phone", True)
    seen: list[dict] = []
    app.bus.observe(lambda ev: ev["event"] in INTERNAL and seen.append(ev))
    item = {"key": "0|com.tencent.mm|1", "package": "com.tencent.mm", "app_name": "微信", "title": "李四", "text": "今晚七点老地方见",
            "category": "msg", "ongoing": False, "posted_at": "2026-11-11T20:30:00+08:00"}
    r = await Rpc(app, background=lambda c: None).call("device.data.publish", {"device_id": "phone-1", "source": "notifications", "items": [item]}, Conn())
    assert r == {"accepted": 1}
    names = [ev["event"] for ev in seen]
    assert "device.data" in names and "event.in" in names  # 进程内照收：落库、主动触发都靠它
    assert all(ev["seq"] is None and ev.get("internal") and not ev.get("ephemeral") for ev in seen)  # 不入表；网关只转 ephemeral，不推给端
    assert not _types(app) & INTERNAL
    assert not any("老地方" in (r["payload"] or "") for r in app.db.all("SELECT payload FROM events"))
    assert all(is_real(ev) for ev in seen)


def test_work_done_not_written_and_backfill_is_not_real(app):
    seen: list[dict] = []
    app.bus.observe(seen.append)
    app.bus.emit(PROACTIVE_WORK_DONE, {"work_id": "w1", "summary": "查好了快递"})
    app.bus.emit("agents.session_ended", {"agent": "codex", "session_id": "s1"})
    assert not _types(app) & INTERNAL and len(seen) == 2
    back = app.bus.emit_ephemeral("device.data", {"device_id": "phone-1", "source": "sms", "items": [], "mode": "backfill"})
    assert not back.get("ephemeral") and not is_real(back)  # 回填批：不推给端，也不触发用户自建 hook
    assert is_real(app.bus.emit("goal.updated", {"goal_id": "g1"}))  # 其他事件照旧入表
    assert "goal.updated" in _types(app)


# ─────────── INTERNAL 里每个事件都得有人接（agents.session_ended 发了整轮没人订阅，就是这样漏掉的）───────────
# 三张表都按「事件名 -> 证据」登记：
#   OBSERVERS  = Core 进程内有观察者分支，给 (相对 core/src/pam 的文件, 必须还在的代码片段)；
#   HOOK_ONLY  = 只给用户自建 hook / 跨进程 CLI 读表用，Core 里没有分支；写着给谁用；
#   NO_CONSUMER= 现在确实没人收，登记在这里是让下一版决定「删掉这条 emit」还是「接上消费者」，不是允许再新增。
# 新加一个 INTERNAL 事件必须先在这三张表里挑一张登记，否则这个测试红（避免又出现「发了没人收」）。
OBSERVERS = {
    PROACTIVE_WORK_DONE: [("initiative/proactive_exits.py", "if name == PROACTIVE_WORK_DONE:")],
    PROACTIVE_OFFER_READY: [("initiative/proactive_exits.py", "elif name == PROACTIVE_OFFER_READY:")],
    PROACTIVE_OFFER_ACTED: [("mem/last_step.py", "if ev.get(\"event\") != PROACTIVE_OFFER_ACTED:")],
    AGENTS_SESSION_ENDED: [("initiative/proactive_triggers.py", "elif name == AGENTS_SESSION_ENDED:")],
    DEVICE_REMOVED: [("mem/history_loop.py", 'ev.get("event") == events.DEVICE_REMOVED')],
}
HOOK_ONLY = {
    "event.in": "观察入库的广播：端上不推（gateway 跳过），用户 hook 和 pam events --follow 读表用",
    DEVICE_DATA: "手机原始上报落库后的广播：只给用户 hook 用（hooks 工具说明里就把它列为常用事件）",
    "data.freeze": "冻结状态变了：Core 里没有分支，只给用户 hook 用",
    "context.assembled": "上下文装配观测事件（只带脱敏 manifest）：Core 里没有分支，用户 hook 可按事件名订阅",
}
NO_CONSUMER: dict[str, str] = {}  # 现在空了：hooks.fired 那一条已按上一轮的结论删掉 emit（结果只落 hook_runs，见 hooks/__init__.py 文件头）


def test_every_internal_event_has_a_consumer_or_is_registered():
    from pathlib import Path

    from pam.tools.hooks import ignored
    from pam.store.events import INTERNAL

    pam = Path(__file__).resolve().parents[1] / "src/pam"
    registered = set(OBSERVERS) | set(HOOK_ONLY) | set(NO_CONSUMER)
    assert set(INTERNAL) <= registered, f"这些内部事件没有登记消费者（三张表里挑一张写清谁接）：{sorted(set(INTERNAL) - registered)}"
    assert registered <= set(INTERNAL), f"登记了、INTERNAL 里却没有（删掉这一行）：{sorted(registered - set(INTERNAL))}"
    for ev, evidence in OBSERVERS.items():
        assert evidence, f"{ev}: 说有人接就得写出在哪"
        for rel, needle in evidence:
            path = pam / rel
            assert path.is_file(), f"{ev}: 证据文件 {rel} 不在了（观察者搬走了？改这一行）"
            assert needle in path.read_text(encoding="utf-8"), f"{ev}: {rel} 里找不到这段观察者分支（改了就把这一行一起改）"
    for ev in HOOK_ONLY:
        assert not ignored(ev), f"{ev}: 登记成 hook-only，但 hooks 的忽略名单把它挡了，实际谁也接不到"
