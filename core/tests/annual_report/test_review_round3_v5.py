# 第三轮复核保留的两项 P1 行为：聚合行必须继续标 unnamed；确定性兜底不许报 llm。
from __future__ import annotations

from pam.annual_report import rpc, themes

YEAR = 2026


def test_projects_brief_keeps_unnamed_on_the_rollup_row():
    census_doc = {"projects": {"count": 0, "top": [
        {"name": "Claude Code 里的日常", "sessions": 4, "tokens": 1000, "unnamed": True, "agents": ["claude"]},
        {"name": "Familiar", "sessions": 12, "tokens": 9000},
    ]}}
    brief = rpc._projects_brief(census_doc)
    rows = {row["name"]: row for row in brief["top"]}
    assert rows["Claude Code 里的日常"]["unnamed"] is True, "占位名聚合行的 unnamed 被丢了"
    assert "unnamed" not in rows["Familiar"]
    assert brief["count"] == 0
    empty = rpc._projects_brief({"projects": {"count": 0, "top": [{"name": "", "sessions": 1}]}})
    assert empty["top"][0]["unnamed"] is True


def test_quote_themes_fallback_is_labelled_offline():
    """没有具名项目、只有他的原话：主题由 `_quote_themes` 拼出来，engine 必须是 offline（没模型参与）。"""
    census_doc = {
        "year": YEAR, "empty": False,
        "sessions": {"total": 3, "human": 3, "spawned": 0},
        "tokens": {"total": 5000, "input": 100, "cached_input": 4000, "cache_write": 0, "output": 900},
        "projects": {"count": 0, "top": []},
        "prompt_pool": ["把这个报错翻译成人话，我想知道是哪一步挂了",
                        "先把发版流程跑通，再补文档"],
    }
    got, engine = themes._fallback(census_doc, {"projects": []})
    assert got, "原话够 2 条时应当出主题"
    assert engine == "offline", f"确定性兜底报了 {engine}（模型没参与）"
    named = dict(census_doc, projects={"count": 1, "top": [{"name": "Familiar", "sessions": 3, "tokens": 5000}]})
    _, engine2 = themes._fallback(named, {"projects": []})
    assert engine2 == "offline"
