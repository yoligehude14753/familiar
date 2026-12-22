# 读取类工具共用连续整行分页；memory.get 给准确 next_ref，file.write 冲突只给重读提示。
# 结果最终字节上限在执行器检查。
# 用法：cd core && uv run pytest tests/test_tool_result_clip.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

from pam.base import design
from pam.base.textclip import tool_result_limits
from pam.base.tool_api import ToolContext

LIMITS = {"max_lines": 2000, "max_bytes": 51200}


def test_policy_limits_follow_pi():
    assert design.policy("tools").get("result_max_lines") == 2000
    assert design.policy("tools").get("result_max_bytes") == 51200
    assert tool_result_limits() == LIMITS


async def test_memory_get_clips_and_points_to_line_ref(app):
    app.ws.path("memory").mkdir(exist_ok=True)
    app.ws.path("memory/2026-11-01.md").write_text("\n".join(f"第 {i} 行" for i in range(1, 2501)) + "\n")
    args = {"ref": "memory/2026-11-01.md"}
    tool = app.tools.get("memory.get", args)
    r = await tool.handler(app, ToolContext("main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), args)
    assert r["truncated"] is True
    body = r["text"].split("\n\n", 1)[0]
    assert body.splitlines()[-1] == "第 2000 行"
    assert r["next_ref"] == "memory/2026-11-01.md#L2001-L2500"
    assert r["next_ref"] in r["note"]


async def test_memory_get_short_text_unchanged(app):
    app.ws.path("memory").mkdir(exist_ok=True)
    app.ws.path("memory/2026-11-02.md").write_text("只有一行\n")
    args = {"ref": "memory/2026-11-02.md"}
    tool = app.tools.get("memory.get", args)
    r = await tool.handler(app, ToolContext("main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), args)
    assert r["text"] == "只有一行" and r["next_ref"] is None and r["total_lines"] == 1


async def test_write_conflict_requires_reread_without_returning_content(app):
    ctx = ToolContext("main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    app.ws.path("notes.md").write_text("旧\n")
    read_args = {"path": "notes.md"}
    await app.tools.get("file.read", read_args).handler(app, ctx, read_args)
    app.ws.path("notes.md").write_text("\n".join(f"行{i}" for i in range(1, 3001)) + "\n")  # 读过之后被别处改了
    write_args = {"path": "notes.md", "content": "新内容"}
    r = await app.tools.get("file.write", write_args).handler(app, ctx, write_args)
    assert "别处改过" in r["error"] and r["conflict"] is True and r["total_lines"] == 3000
    assert "content" not in r and "file.read" in r["error"]
    again = await app.tools.get("file.write", write_args).handler(app, ctx, write_args)
    assert again["conflict"] is True  # 冲突回执不能冒充重新读过
