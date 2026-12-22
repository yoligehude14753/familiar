# K20 冒烟：目标页分组标题显示本机路径「/Users/yoligehude › Familiar」、来源行显示目录 slug「Users-yoligehude-Documents-pam-muse-ref」。
# 界面上只露项目名：shown_path 两个纯函数 + work_graph 接口 / 起名、last_step.source 都走它。
# 跑：uv run pytest tests/test_shown_path.py
from __future__ import annotations

import pytest
from test_work_graph import names, pulled

from pam.mem import last_step, work_graph as wg
from pam.entry.rpc import Rpc
from pam.base.shown_path import node_label, project_label


@pytest.mark.parametrize("raw,want", [
    ("Users-yoligehude-Documents-pam-muse-ref", "pam-muse-ref"),   # Cursor 的目录 slug
    ("home-bob-code-my-app", "my-app"),
    ("c-Users-Bob-Desktop-ledger", "ledger"),
    ("/Users/yoligehude/Documents/Familiar", "Familiar"),
    ("C:\\Users\\Bob\\work\\ledger", "ledger"),
    ("/p/bookkeeping/", "bookkeeping"),
    ("ledger", "ledger"),
    ("a5c4c19e", ""),                                               # 机器起的名字不当项目名
    ("", ""),
])
def test_project_label(raw, want):
    assert project_label(raw) == want


@pytest.mark.parametrize("raw,want", [
    ("/Users/yoligehude", "yoligehude"),      # 只剩主目录：留名字那一段，不露「/Users」
    ("/Users/yoligehude/Familiar", "Familiar"),
    ("~/Documents/Familiar", "Familiar"),
    ("记账应用", "记账应用"),
    ("", ""),
])
def test_node_label(raw, want):
    assert node_label(raw) == want
    assert "/" not in node_label(raw) and "\\" not in node_label(raw)


def test_handoff_source_shows_project_name_not_slug_or_path(app):
    g = {"goal_id": "g_x", "created_at": 1.0}
    cfg = {"origin": "history_loop", "tool": "Cursor", "project": "Users-yoligehude-Documents-pam-muse-ref"}
    got = last_step.source(app, g, cfg)
    assert got["tool"] == "Cursor" and got["project"] == "pam-muse-ref"
    got = last_step.source(app, g, {**cfg, "project": "/Users/yoligehude/Documents/Familiar"})
    assert got["project"] == "Familiar"


async def test_group_titles_and_goal_chain_carry_no_local_path(app):
    rpc = Rpc(app, background=lambda c: None)
    home = wg.add_node(app, "/Users/yoligehude", "")
    familiar = wg.add_node(app, "Familiar", "")
    wg.link(app, "node", familiar, [home])
    wg.link(app, "dir", "/p/familiar", [familiar])
    gid = pulled(app, "修手机任务", "/p/familiar")
    out = await rpc.call("goals.list", {}, None)
    g = next(x for x in out["goals"] if x["goal_id"] == gid)
    assert names(g["under"]) == ["yoligehude", "Familiar"]
    assert all("/" not in n["name"] for n in g["under"])
    assert all("/" not in x for gr in out["groups"] for x in gr["path"] + [gr["name"]])


def test_new_node_named_with_a_path_keeps_only_the_project_name(app):
    nid = wg.add_node(app, "/Users/yoligehude/Documents/Familiar", "")
    assert wg.snap(app).nodes[nid]["name"] == "Familiar"
    assert wg.add_node(app, "Familiar", "") == nid  # 同名并到现有的
