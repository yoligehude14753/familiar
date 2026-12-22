# B5 skill 的发现、安装、调用（G1）：常驻 skill 列表后面列出灵感库里没装的，skill_search 带出候选（installed=false），skill_install 装上（幂等、不执行脚本、记 Agent 装的），
# 装完 skill_search 当已装命中、file.read 能读 SKILL.md；inspiration 模块关着时 skill_install 不下发、搜索不带候选；模块默认开、配置写 false 照旧关。
# 用法：cd core && uv run pytest tests/test_skill_find.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import json

import pytest

from conftest import schema_names, tool_call
from pam.base.tool_api import ToolContext
from test_inspiration import inspiration  # noqa: F401  临时灵感包 fixture


async def _call(app, name, ctx=None, **a):
    t = app.tools.get(name, a)
    assert t is not None, name
    return await t.handler(app, ctx or ToolContext("main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), a)


async def test_search_finds_catalog_install_then_search_hits_installed(app, inspiration):  # noqa: F811
    service, doc, package = inspiration
    ref = doc["entry"]["skill_ref"]
    found = await _call(app, "skill_search", query="从材料生成报告")
    assert ref not in [s["name"] for s in found["skills"]]
    cand = [c for c in found["catalog"] if c["catalog_id"] == "sample"]
    assert cand and cand[0]["installed"] is False and cand[0]["name"] == "示例报告" and "skill_install" in found["note"]
    assert all(s["installed"] for s in found["skills"])

    ctx = ToolContext("main", audience="chat", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL)
    got = await _call(app, "skill_install", ctx, catalog_id="sample")
    assert got["installed"] and got["path"] == f"skills/{ref}/SKILL.md" and got["added_by"] == "agent"
    installed = app.skills.root / ref
    assert (installed / "SKILL.md").is_file() and (installed / "scripts/do_not_run.py").is_file()  # 只拷不跑
    adoption = service.adoption("sample")
    assert adoption["enabled"] and adoption["added_by"] == "agent" and adoption["added_session_id"] == "main"
    assert [e["adoption"]["added_by"] for e in service.list(added_only=True)["entries"]] == ["agent"]

    again = await _call(app, "skill_search", query="从材料生成报告")
    hit = [s for s in again["skills"] if s["name"] == ref]
    assert hit and hit[0]["installed"] is True and hit[0]["path"] == got["path"]
    assert "sample" not in [c["catalog_id"] for c in again["catalog"]]
    text = await _call(app, "file.read", path=got["path"])
    assert "示例技能" in json.dumps(text, ensure_ascii=False)

    assert await _call(app, "skill_install", ctx, catalog_id="sample") == got  # 幂等，不占本轮名额
    assert ctx.turn["skill_installs"] == ["sample"]


async def test_user_added_stays_user_and_disabled_is_not_reenabled(app, inspiration):  # noqa: F811
    service, doc, package = inspiration
    assert service.add("sample")["added_by"] == "user"
    service.set_enabled("sample", False)
    got = await _call(app, "skill_install", catalog_id="sample")
    assert got["enabled"] is False and "停用" in got["error"]
    assert service.adoption("sample")["enabled"] is False
    assert "sample" not in [c["catalog_id"] for c in (await _call(app, "skill_search", query="报告"))["catalog"]]


async def test_install_cap_per_turn_and_unknown_id(app, inspiration):  # noqa: F811
    ctx = ToolContext("main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    ctx.turn["skill_installs"] = ["a", "b"]
    assert "不要一次装一堆" in (await _call(app, "skill_install", ctx, catalog_id="sample"))["error"]
    assert "没有" in (await _call(app, "skill_install", catalog_id="no-such"))["error"]


async def test_worker_and_researcher_can_install(app, inspiration):  # noqa: F811
    assert "skill_install" in schema_names(app.tools.openai_schemas(audience="worker"))
    assert "skill_install" not in schema_names(app.tools.openai_schemas(audience="delivery"))
    from pam.tools.subagent.subagents import allow_of

    assert "skill_install" in allow_of("researcher")
    got = await _call(app, "skill_install", ToolContext("wf:x", audience="worker", origin="workflow", turn_id=NO_TURN, allow=ALLOW_ALL), catalog_id="sample")
    assert got["installed"] and inspiration[0].adoption("sample")["added_session_id"] == "wf:x"


async def test_inspiration_off_drops_install_and_catalog(app, inspiration):  # noqa: F811
    app.modules.set("inspiration", False)
    assert app.tools.get("skill_install") is None
    assert "skill_install" not in {t.name for t in app.tools.for_audience("chat")}
    assert "skill_install" not in schema_names(app.tools.openai_schemas(audience="chat"))
    found = await _call(app, "skill_search", query="从材料生成报告")
    assert "catalog" not in found and "skill_install" not in found["note"]


async def test_prompt_lists_uninstalled_catalog_until_installed(app, inspiration):  # noqa: F811
    service, doc, package = inspiration
    service._fill_directory(str(service.catalog.root))
    # 默认不常驻这份名单（policies/skills.toml prompt_list.catalog_chars = 0）：没装的做法由 skill_search 的 catalog 带出来；给了预算才列
    assert app.skills.catalog_line() == ""
    p = app.cfg.data_dir / "design" / "policies" / "skills.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("[prompt_list]\ncatalog_chars = 1200\n")
    line = app.skills.catalog_line()
    assert "灵感库里还没装的" in line and "示例报告（sample）" in line and "skill_install" in line
    await _call(app, "skill_install", catalog_id="sample")
    assert "sample" not in app.skills.catalog_line()
    app.modules.set("inspiration", False)
    assert app.skills.catalog_line() == ""


def test_inspiration_on_by_default(app):
    assert app.modules.enabled("inspiration")
    assert app.tools.get("skill_install") is not None


@pytest.mark.cfg(modules={"inspiration": False})
def test_config_false_keeps_inspiration_off(app):
    assert not app.modules.enabled("inspiration")
    assert app.tools.get("skill_install") is None


async def test_agent_turn_searches_installs_and_reads(app, fake_llm, inspiration):  # noqa: F811
    service, doc, package = inspiration
    path = f"skills/{doc['entry']['skill_ref']}/SKILL.md"
    fake_llm.push(tool_call("skill_search", query="根据材料生成报告"), tool_call("skill_install", catalog_id="sample"),
                  tool_call("file.read", path=path), "照示例技能的步骤开始做。")
    r = await app.agent.run_turn("帮我把这份材料做成报告", session_id="main")
    names = [c["name"] for c in r["tool_calls"]]
    assert names == ["skill_search", "skill_install", "file.read"]
    search, install, read = (json.loads(c["content"]) for c in r["tool_calls"])
    assert any(c["catalog_id"] == "sample" for c in search["catalog"])
    assert install["path"] == path and install["added_by"] == "agent"
    assert "示例技能" in json.dumps(read, ensure_ascii=False)
    assert service.adoption("sample")["added_by"] == "agent"
