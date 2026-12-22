# 语言版本：一个 Core 实例只服务一种语言（[locale] language = zh | en，auto 被拒）；提示词里的输出语言要求（假 LLM 捕获）、斜杠命令英文、没有 locale RPC
from datetime import datetime, timedelta

from conftest import step_of, prompt_of
from test_pipelines import feed_responder

from pam.base import locale as i18n
from pam.conf.config import load_config
import pytest

from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError

EN_REQ = "Respond in English."


def test_config_default_and_toml(tmp_path):
    assert load_config(tmp_path / "a").language == "zh"
    d = tmp_path / "b"
    d.mkdir()
    (d / "config.toml").write_text('[locale]\nlanguage = "en"\n')
    assert load_config(d).language == "en"


@pytest.mark.parametrize("bad", ["auto", "fr", ""])
def test_config_rejects_auto_and_unknown(tmp_path, bad):
    d = tmp_path / "c"
    d.mkdir()
    (d / "config.toml").write_text(f'[locale]\nlanguage = "{bad}"\n')
    with pytest.raises(ValueError, match="zh 或 en"):
        load_config(d)


async def test_chat_reply_uses_configured_language(app, fake_llm):
    app.cfg.language = "en"
    await app.agent.run_turn("你能帮我做什么？")  # 直接对话：默认英文、用户用别的语言时跟着他（RS-15），不加固定的 Respond in English
    sysmsg = prompt_of(fake_llm.calls[-1]["messages"])
    assert "write what the user reads in English by default" in sysmsg and EN_REQ not in sysmsg
    app.cfg.language = "zh"
    await app.agent.run_turn("What can you help me with?")
    sysmsg = prompt_of(fake_llm.calls[-1]["messages"])
    assert "简体中文" in sysmsg and EN_REQ not in sysmsg


async def test_feed_pipeline_prompts_have_english_requirement(app, fake_llm):
    app.cfg.language = "en"
    soon = (datetime.now(app.tasks.tz) + timedelta(days=1)).strftime("%Y-%m-%d")
    fake_llm.responder = feed_responder(soon)
    app.feed.set_prompt("AI agent 与个人助理领域的新进展")
    await app.feed.generate(kind="morning")
    steps = [c for c in fake_llm.calls if step_of(c["messages"])]
    assert steps and all(EN_REQ in prompt_of(c["messages"]) for c in steps)
    # 提示词本体不翻译：中文任务说明仍在
    assert all("后台管线里的一个内部步骤" in prompt_of(c["messages"]) for c in steps)


async def test_pipeline_zh_setting_has_chinese_requirement(app, fake_llm):
    app.cfg.language = "zh"
    soon = (datetime.now(app.tasks.tz) + timedelta(days=1)).strftime("%Y-%m-%d")
    fake_llm.responder = feed_responder(soon)
    app.feed.set_prompt("AI agent 与个人助理领域的新进展")
    await app.feed.generate(kind="morning")
    steps = [c for c in fake_llm.calls if step_of(c["messages"])]
    assert steps and all("都用简体中文" in prompt_of(c["messages"]) and EN_REQ not in prompt_of(c["messages"]) for c in steps)


async def test_background_turn_uses_setting(app, fake_llm):
    app.cfg.language = "en"
    sid = app.session_store.new_session("task", title="t")
    await app.agent.run_turn("[定时任务] 汇总今天的目标进展", session_id=sid, origin="schedule", role="tasks")
    assert EN_REQ in prompt_of(fake_llm.calls[-1]["messages"])


async def test_slash_commands_english(app, fake_llm):
    sid = app.session_store.main_session_id()
    app.cfg.language = "en"
    r = await app.agent.run_turn("/status", session_id=sid)
    assert r["text"].startswith("This chat has ") and "messages in context" in r["text"] and sid not in r["text"]
    r = await app.agent.slash(sid, "/nope")
    assert r["text"] == "No such command"
    assert (await app.agent.run_turn("/clear", session_id=sid))["text"].startswith("Starting fresh")
    app.cfg.language = "zh"
    assert (await app.agent.run_turn("/clear", session_id=sid))["text"].startswith("从下一条消息开始")


async def test_no_locale_rpc(app):
    rpc = Rpc(app, background=lambda c: None)
    assert not rpc.has("locale.get") and not rpc.has("locale.set")
    with pytest.raises(RpcError) as e:
        await rpc.call("locale.set", {"language": "en"})
    assert e.value.code == "unknown_method"
