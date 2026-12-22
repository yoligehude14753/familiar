# 子目标全部完成时提示父目标收尾（goals.parent_ready + goal.update 结果的 parent_ready）：只提示、不替用户关。
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import json

from pam.base.tool_api import ToolContext


async def test_last_sub_goal_done_hints_parent(app):
    p = app.goals.create("搬家")
    a = app.goals.create("找房", parent_id=p["goal_id"])
    b = app.goals.create("打包", parent_id=p["goal_id"])
    assert app.goals.parent_ready(p["goal_id"]) is None and app.goals.parent_ready(a["goal_id"]) is None
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    r1 = await app.tool_executor.exec_tool("c1", "goal", {"action": "update", "goal_id": a["goal_id"], "status": "completed"}, ctx, "m")
    assert "parent_ready" not in json.loads(r1["content"])
    r2 = await app.tool_executor.exec_tool("c2", "goal", {"action": "update", "goal_id": b["goal_id"], "status": "completed"}, ctx, "m")
    hint = json.loads(r2["content"])["parent_ready"]
    assert hint["goal_id"] == p["goal_id"] and "搬家" in hint["hint"]
    assert app.goals.get(p["goal_id"])["status"] == "active"  # 不自动关
    app.goals.update(p["goal_id"], status="completed")
    assert app.goals.parent_ready(b["goal_id"]) is None
