# 模型自改指令改为「提议 + 用户确认」（用户决定 Q13）：AGENTS.md 后台只出提议卡、点采纳才写；后台回合不能直接改它；SOUL / IDENTITY 保留自动写但能一键撤销（见 test_persona_undo）。假模型。
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import pytest

from pam.base.tool_api import ToolContext
from pam.mem import agents_proposals as ap
from pam.mem.quiet_moment import lesson_lines
from pam.tools.file import local


LINES = ["- 2026-11-22 换料前先关 AMS（msg:m1）", "- 2026-11-22 回复先给结论（msg:m2）"]


def card(app, prop):
    return app.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (prop["item_id"],))


def test_propose_leaves_agents_md_untouched_and_posts_a_card(app):
    before = app.ws.read("AGENTS.md")
    prop = app.agents_proposals.propose(LINES, "zh", "run_1")
    assert app.ws.read("AGENTS.md") == before  # 提议不写文件
    assert prop and app.agents_proposals.pending() == [prop] and prop["lines"] == LINES
    c = card(app, prop)
    assert c["kind"] == ap.KIND and c["status"] == "new" and c["button_action"] == "confirm" and "换料前先关 AMS" in c["did"]
    assert app.agents_proposals.propose(LINES, "zh") is None  # 已经在等他确认的不重复提


async def test_adopting_the_card_writes_only_then(app):
    prop = app.agents_proposals.propose(LINES, "zh")
    out = await app.proactive_exits.act(prop["item_id"], "confirm")
    assert "session_id" not in out  # 采纳不是「去办」：不起一轮对话
    assert [ln for ln in lesson_lines(app.ws.read("AGENTS.md")) if ln in LINES] == LINES
    assert app.agents_proposals.pending() == [] and app.agents_proposals.get(prop["id"])["status"] == "accepted"
    assert app.agents_proposals.accept(prop["id"]) == []  # 重复点不重复写


async def test_declining_the_card_drops_the_proposal(app):
    before = app.ws.read("AGENTS.md")
    prop = app.agents_proposals.propose(LINES, "zh")
    await app.proactive_exits.act(prop["item_id"], "no")
    assert app.ws.read("AGENTS.md") == before and app.agents_proposals.pending() == [] and app.agents_proposals.get(prop["id"])["status"] == "dismissed"
    assert app.agents_proposals.propose(LINES, "zh")  # 他说不用的，以后还可以再提（不是静音）


def test_lines_already_in_agents_md_are_not_proposed(app):
    app.ws.write("AGENTS.md", "# AGENTS\n\n## 教训\n" + LINES[0] + "\n")
    prop = app.agents_proposals.propose(LINES, "zh")
    assert prop["lines"] == [LINES[1]]


@pytest.mark.parametrize("audience", ["worker", "subagent", "delivery"])
def test_background_turns_cannot_write_agents_md_directly(app, audience):
    ctx = ToolContext(session_id="main", audience=audience, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    with pytest.raises(PermissionError):
        local._guard_write(app, ctx, "AGENTS.md", "append")


def test_user_chat_turn_may_still_edit_agents_md(app):
    ctx = ToolContext(session_id="main", audience="chat", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL)
    assert local._guard_write(app, ctx, "AGENTS.md", "append") == "AGENTS.md"


@pytest.mark.parametrize("origin", ["schedule", "proactive", "workflow"])
def test_unattended_chat_audience_turns_cannot_write_agents_md(app, origin):
    with pytest.raises(PermissionError):
        local._guard_write(app, ToolContext(session_id="main", audience="chat", origin=origin, turn_id=NO_TURN, allow=ALLOW_ALL), "AGENTS.md", "append")
