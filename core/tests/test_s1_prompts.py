# S1 提示词与 policy 工具名迁移：提示块、步骤、policy 里不再出现会下发的旧工具名（旧名只留在兼容列表和出处里）；
# shared/tools 讲 action 写法和懒加载，shared/subagents 讲派出后结束、send/close/resume、agent_type；policy 新键齐全。
# 跑：uv run pytest tests/test_s1_prompts.py
from __future__ import annotations

import re
from pathlib import Path

from pam.base import design
from pam import prompts
from pam import tools as pam_tools

ROOT = Path(prompts.__file__).parent
OLD = [
    "pam.read",
    "pam.write",
    "pam.edit",
    "pam.exec",
    "pam.nothing_to_do",
    "pam.context_fetch",
    "pam.run_explain",
    "artifact.create",
    "artifact.create_web_static",
    "artifact.list_actions",
    "artifact.invoke_action",
    "pam.create_options",
    "artifact.create_letter",
    "widget.create_list",
    "widget.create_image",
    "widget.create_link",
    "widget.create_map",
    "result.deliver",
    "workflow.status",
    "pam.memory_search",
    "pam.memory_get",
    "pam.memory_note",
    "pam.memory_explain",
    "pam.skill_search",
    "pam.connector_search",
    "chat.read_messages",
    "chat.list_sessions",
    "chat.create_session",
    "comm.list_sessions",
    "user_goal.create",
    "user_goal.get",
    "user_goal.list",
    "user_goal.update",
    "user_goal.add_update",
    "user_goal.dismiss_lead",
    "feed.prompt_get",
    "feed.prompt_update",
    "feed.unit_list",
    "proactive.settings",
    "proactive.card_accept",
    "proactive.card_decline",
    "proactive.card_wait",
    "browser.search", "browser.open", "muse.create_options",
]  # 已退役的旧工具名（原 tool_aliases.LEGACY 里和新名不同的），提示词里不许再出现
PAT = re.compile(r"(?<![\w.])(" + "|".join(re.escape(n) for n in sorted(OLD, key=len, reverse=True)) + r")(?![\w])")
# 有意保留旧名的地方：兼容列表（旧名保留一个版本）、出处说明
KEEP = {"policies/safety.toml", "policies/restraint.toml", "policies/soul.toml", "REGISTRY.toml", "THIRD_PARTY_NOTICES.md"}


def test_browser_section_heads_accept_plain_and_hyphenated_names():
    from pam.base.design import _SECTION

    assert _SECTION.findall("## browser\n## browser.act\n## slider-puzzle\n") == ["browser", "browser.act", "slider-puzzle"]


def test_no_legacy_names_in_prompts():
    bad = []
    for p in ROOT.rglob("*"):
        rel = p.relative_to(ROOT).as_posix()
        if p.suffix not in (".md", ".toml") or rel in KEEP or rel.startswith(("persona/", "browser/")):
            continue
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if rel == "browser/tool_descs.md" and line.startswith("## "):
                continue  # 标题是结构契约，归浏览器 session 改
            bad += [f"{rel}:{i} {m}" for m in PAT.findall(line)]
    assert bad == []


def test_registry_notes_use_new_names():
    notes = [u["notes"] for u in design.registry() if u.get("notes")]
    assert notes
    for note in notes:
        assert not PAT.search(note.replace("旧名 user_goal.*", "").replace("旧名 browser.search / browser.open", "")), note


def test_tools_and_subagents_blocks():
    t = prompts.load("blocks/shared/tools")
    # 0.3.9.5 提示词瘦身后的写法；subagent.send / close / resume 的用法只留在工具说明里
    assert "用 action 参数选动作" in t and "file.read" in t and 'tool_search{action: "load"' in t and "不要直接说做不到" in t
    s = prompts.load("blocks/shared/subagents")
    for w in ("subagent.spawn", "加载 subagent 组", "结束这条回复", "[后台更新]"):
        assert w in s
    how = pam_tools.howtos()["subagent"]  # task 怎么写、派出后不轮询：跟着 subagent 工具给（加载了才带）
    assert "agent_type 选最窄的" in how and "不要循环查 list" in how


def test_policy_keys():
    sub = design.policy("subagent")
    assert "web_search" in sub.get("types.researcher.allow") and "exec.run" in sub.get("types.explorer.allow")
    assert sub.get("types.general.allow") is None and sub.get("types.general.description")
    tools = design.policy("tools")
    assert tools.get("loading.enabled") is True and tools.get("loading.resident_extra") == ["groups", "cron", "artifact", "goal"] and tools.get("loading.deferred_extra") == []
    assert tools.get("loading.resident_tools") == ["phone.use"]  # 0.3.9.5：cron、artifact 组和 phone.use 常驻；goal 组常驻是因为「定时任务还是目标的 loop」要两样都在手边才分得对
    assert set(tools.get("loading.audiences")) == {"chat", "side", "subagent", "worker", "delivery"}
    ext = design.policy("safety").get("injection.external_tools")
    assert {"web_search", "web_fetch.open", "web_fetch.find", "web_fetch.cite", "browser.search", "browser.open"} <= set(ext)
    assert design.policy("restraint").get("promise.tools") is None  # 承诺词表护栏删了（F-01），算兑现的工具表跟着没了
    assert design.check() == []
