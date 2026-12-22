# 自动派生回合的链长只有一个来源（04 根因 C）：用户最后一句之后系统自己起了几轮，从消息数据里数（TurnRecovery.auto_depth），
# 不再一轮轮传 todo_chain；中间夹交回也接着数。hook 自己发出的结果消息不再触发 hook。
# 运行：cd core && uv run pytest tests/test_auto_chain.py -q
from __future__ import annotations

import asyncio
import json

from conftest import agent_tasks


def _set_todo(app, sid="main"):
    with app.db.write() as c:
        c.execute("INSERT OR REPLACE INTO todos(session_id, items, updated_at) VALUES(?, ?, 0)",
                  (sid, json.dumps([{"text": "查价格", "status": "in_progress"}], ensure_ascii=False)))


def test_todo_chain_survives_handoff(app):
    """SH-F3：清单续跑 → 交回 → 清单续跑交替时，链长不因交回清零；回合中途塞进来的交回结果不算一轮；用户开口才重新计数。"""
    store, rec = app.session_store, app.agent.recovery
    store.add_message("main", "user", "帮我比价")
    store.add_message("main", "user", "续跑", meta={"hidden": True, "auto": "todo"})
    store.add_message("main", "user", "子任务结果", meta={"hidden": True, "handoff": "sub1"})  # 回合中途的交回结果：不开轮
    store.add_message("main", "user", "交回", meta={"hidden": True, "auto": "handoff", "handoff": "sub2"})
    assert rec.auto_depth("main") == 2
    store.add_message("main", "user", "续跑", meta={"hidden": True, "auto": "todo"})
    assert rec.auto_depth("main") == 3
    _set_todo(app)
    app.db.kv_set("todo_nudged:main", None)
    before = set(agent_tasks())
    rec.maybe_continue_todo("main")  # 默认 continue_max_chain = 3：到上限不再续跑
    assert set(agent_tasks()) == before
    store.add_message("main", "user", "好的继续")
    assert rec.auto_depth("main") == 0


async def test_todo_continue_turn_marks_itself_auto(app, fake_llm):
    """真起一轮续跑：它的隐藏输入带 auto=todo，下一轮从数据里能数到。"""
    _set_todo(app)
    fake_llm.push("")
    await app.agent.recovery.run_todo_continue("main")
    metas = [json.loads(r["meta"] or "{}") for r in app.db.all("SELECT meta FROM messages WHERE session_id='main' AND role='user'")]
    assert any(m.get("auto") == "todo" and m.get("hidden") for m in metas)
    assert app.agent.recovery.auto_depth("main") == 1


async def _drain(app):
    for _ in range(50):
        if not app.hooks._bg:
            return
        await asyncio.gather(*list(app.hooks._bg), return_exceptions=True)


async def test_hook_not_triggered_by_own_message(app, fake_llm):
    """G06-F5：hook 监听 bot_message，hook 结果消息（source=hook）发出的事件不再触发；别的来源的照常触发。"""
    app.modules.set("hooks", True)
    h = app.hooks.add("回复提醒", "bot_message", "总结一下", cooldown_s=app.hooks.cooldown_floor())
    app.bus.emit("bot_message", {"session_id": "main", "message_id": "m1", "source": "hook"})
    await _drain(app)
    assert app.hooks.runs(h["hook_id"]) == []
    fake_llm.push("总结好了。")
    app.bus.emit("bot_message", {"session_id": "main", "message_id": "m2", "source": "task"})
    await _drain(app)
    assert len(app.hooks.runs(h["hook_id"])) == 1
