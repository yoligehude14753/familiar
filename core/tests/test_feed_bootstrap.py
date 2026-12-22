# FEED-02：feed 指令为空时自动建立默认指令（auto_bootstrap_instructions）
# 触发时机：feed.status 模型工具发现无指令时调用；建立的指令可编辑/删除，与普通指令完全相同。
# D-10：只建默认那一条，不再按目标数、记忆条数另建 goals / interests；目标和记忆作为事实每期交给选题。
import pytest

from pam.feeds.feed import DEFAULT_BRIEF
from pam.tools.feed import _status
from conftest import step_of
from test_pipelines import feed_responder


# ---------- auto_bootstrap_instructions 单元测试 ----------

async def test_bootstrap_creates_default_when_empty(app, fake_llm):
    """无指令时调用 auto_bootstrap_instructions，至少建 1 条 default 指令。"""
    assert app.feed.prompts() == []
    result = app.feed.auto_bootstrap_instructions()
    assert result["bootstrapped"] is True
    assert "default" in result["created"]
    p = app.feed.get_prompt("default")
    assert p is not None
    assert p["prompt"].startswith(DEFAULT_BRIEF)


async def test_bootstrap_idempotent_when_prompts_exist(app, fake_llm):
    """已有指令时 bootstrapped=False，不修改现有指令。"""
    app.feed.set_prompt("我自己写的指令", name="default")
    result = app.feed.auto_bootstrap_instructions()
    assert result["bootstrapped"] is False
    assert app.feed.get_prompt("default")["prompt"] == "我自己写的指令"


async def test_bootstrap_builds_only_default_however_many_goals_and_memories(app, fake_llm):
    """D-10：不再按「2 个以上目标」「3 条以上记忆」另建 goals、interests 两条指令；目标和记忆多少都只建默认那一条。"""
    for i in range(5):
        app.goals.create(f"目标 {i}")
    for t in ["关注 AI Agent 最新进展", "研究 HyperFrames 动画原理", "学习 Rust 内存模型", "兴趣是 3D 打印机调试"]:
        app.memory.append(t, source="agent")
    app.ws.write("USER.md", "# USER\n在做开源机器鸭和 ESP32 语音硬件\n关注 AI 应用层进展\n喜欢看技术类 newsletter\n对量化交易有兴趣\n")
    result = app.feed.auto_bootstrap_instructions()
    assert result["bootstrapped"] is True and result["created"] == ["default"]
    assert [p["name"] for p in result["prompts"]] == ["default"]
    assert app.feed.get_prompt("goals") is None and app.feed.get_prompt("interests") is None


async def test_goals_and_memories_reach_the_plan_step_as_facts(app, fake_llm):
    """D-10：这期写不写目标进展、写不写兴趣由选题定——它每期都看得到他有哪些目标、记着什么、USER.md 里写了什么。"""
    app.goals.create("做完 Familiar 动态信息流")
    app.goals.create("学习 Rust 异步运行时")
    app.memory.append("在研究 HyperFrames 动画原理", source="agent")
    app.ws.write("USER.md", "# USER\n在做开源机器鸭和 ESP32 语音硬件\n")
    app.feed.auto_bootstrap_instructions()
    seen = {}
    inner = feed_responder("2099-01-01")

    def r(messages, role, tools):
        if step_of(messages) == "feed/plan":
            seen["plan"] = messages[0]["content"]
        return inner(messages, role, tools)

    fake_llm.responder = r
    await app.feed.generate(kind="morning")
    for fact in ("做完 Familiar 动态信息流", "学习 Rust 异步运行时", "开源机器鸭"):
        assert fact in seen["plan"], fact


async def test_bootstrap_prompts_are_editable(app, fake_llm):
    """自动建立的指令可以被 set_prompt 覆盖（与普通指令行为一致）。"""
    app.feed.auto_bootstrap_instructions()
    app.feed.set_prompt("用户改成了这段话", name="default")
    assert app.feed.get_prompt("default")["prompt"] == "用户改成了这段话"


async def test_bootstrap_prompts_are_deletable(app, fake_llm):
    """自动建立的指令可以被 delete_prompt 删除。"""
    app.feed.auto_bootstrap_instructions()
    assert app.feed.get_prompt("default") is not None
    app.feed.delete_prompt("default")
    assert app.feed.get_prompt("default") is None


async def test_old_goals_and_interests_instructions_are_left_alone(app, fake_llm):
    """升级前程序替他建过的 goals / interests 指令是他看得到、能改的东西：不删、不改。"""
    app.feed.set_prompt("专注追踪我的目标进展：目标 A、目标 B。", name="goals")
    result = app.feed.auto_bootstrap_instructions()
    assert result["bootstrapped"] is False and app.feed.get_prompt("goals")["prompt"].startswith("专注追踪我的目标进展")


# ---------- feed.status 模型工具集成测试 ----------

async def test_status_triggers_bootstrap_when_no_prompts(app, fake_llm):
    """LLM 调用 feed.status（_status）时，无指令则自动建立并在 prompts 字段返回。"""
    assert app.feed.prompts() == []
    result = await _status(app, {}, {})
    assert "prompts" in result
    assert len(result["prompts"]) >= 1
    assert result["prompts"][0]["name"] == "default"
    # 建立的指令落库，后续调用能看到
    assert app.feed.get_prompt("default") is not None


async def test_status_does_not_bootstrap_when_prompts_exist(app, fake_llm):
    """已有指令时 feed.status 不触发 bootstrap，不修改现有指令。"""
    app.feed.set_prompt("我自己的指令", name="default")
    result = await _status(app, {}, {})
    assert result["prompts"][0]["prompt"] == "我自己的指令"
    # 没有新建 goals / interests
    assert app.feed.get_prompt("goals") is None


async def test_status_returns_prompts_field(app, fake_llm):
    """feed.status() 方法（非模型工具）也在结果里带 prompts 字段。"""
    app.feed.set_prompt("指令 A", name="default")
    s = app.feed.status()
    assert "prompts" in s
    assert s["prompts"][0]["name"] == "default"
    assert s["prompts"][0]["prompt"] == "指令 A"
