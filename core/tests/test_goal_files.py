# 目标工作文件（B:goals-tasks-prompts P2-2）：slug 建时定、改名不变、重名加后缀；用户目标建 GOAL.md、追踪项不建；
# 注入与工具带路径；policy 关掉不建；旧目标补 slug 与文件；夜间学习目录用 slug；提示词指向工作文件。
# 跑：~/Documents/pam-muse-ref/tools/slot.sh pytest 3 env PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_goal_files.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN

from pam.base import design
from pam import prompts
from pam.tools.goal import goal_create as _goal_create, goal_get as _goal_get
from pam.base.tool_api import ToolContext


def override(app, text: str):
    p = app.cfg.data_dir / "design" / "policies" / "goals.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def test_slug_stable_and_goal_file(app):
    assert design.policy("goals").get("goals.goal_file") is True
    g = app.goals.create("Run a half marathon", "")
    row = app.db.one("SELECT slug FROM goals WHERE goal_id=?", (g["goal_id"],))
    assert row["slug"] == "run-a-half-marathon"
    text = app.ws.read("goals/run-a-half-marathon/GOAL.md")
    assert text.startswith("# Run a half marathon") and "## 约束和偏好" in text and "## 计划现状" in text
    app.goals.update(g["goal_id"], title="跑完半马")
    assert app.db.one("SELECT slug FROM goals WHERE goal_id=?", (g["goal_id"],))["slug"] == "run-a-half-marathon"
    assert app.studying.goal_dir(app.goals.get(g["goal_id"])) == "goals/run-a-half-marathon"
    twin = app.goals.create("Run a half marathon", "")
    assert app.db.one("SELECT slug FROM goals WHERE goal_id=?", (twin["goal_id"],))["slug"] == "run-a-half-marathon-2"
    assert "工作文件：goals/run-a-half-marathon/GOAL.md" in app.goals.scope_item(app.goals.get(g["goal_id"]))
    t = app.goals.create("快递 SF1", "", source="assistant_tracking")
    assert not app.ws.path(app.goals.goal_file(app.goals.get(t["goal_id"]))).exists()
    assert "工作文件" not in app.goals.scope_item(app.goals.get(t["goal_id"]))


async def test_tools_return_path_and_policy_off(app):
    ctx = ToolContext(session_id="main", origin="user", audience="chat", turn_id=NO_TURN, allow=ALLOW_ALL)
    out = await _goal_create(app, ctx, {"title": "学西班牙语"})
    assert out["goal_file"].endswith("/GOAL.md") and app.ws.path(out["goal_file"]).exists()
    assert (await _goal_get(app, ctx, {"goal_id": out["goal_id"]}))["goal_file"] == out["goal_file"]
    override(app, "[goals]\ngoal_file = false\n")
    off = await _goal_create(app, ctx, {"title": "存钱"})
    assert "goal_file" not in off and not app.ws.path(app.goals.goal_file(app.goals.get(off["goal_id"]))).exists()


def test_prompts_point_to_goal_file():
    chat = prompts.assemble("user_chat", {})
    # 0.3.9.5 提示词瘦身后只留「做事前先读工作文件」一句；工作文件分节、约束写进「约束和偏好」的细则不在系统提示里了
    assert "做和某个目标有关的事之前，先读它的工作文件" in chat and chat.index("# 目标") < chat.index("先读它的工作文件")


def test_recreated_goal_gets_fresh_dir_and_fallback_slug(app):
    g = app.goals.create("准备半马", "")
    app.ws.write("goals/准备半马/GOAL.md", "# 准备半马\n\n## 约束和偏好\n别提体重\n")
    assert app.ws.path("goals/准备半马/files").is_dir() and app.ws.path("goals/准备半马/hidden_files").is_dir()
    app.goals.delete(g["goal_id"])
    again = app.goals.create("准备半马", "")
    assert app.goals.goal_dir(app.goals.get(again["goal_id"])) == "goals/准备半马-2"
    assert "别提体重" not in app.ws.read(app.goals.goal_file(app.goals.get(again["goal_id"])))
    e = app.goals.create("🎉🎉", "")
    assert app.goals.goal_dir(app.goals.get(e["goal_id"])) == "goals/goal"
