# 干什么：Note13 真机测登录与加入链路（0.3.9.76）后的修复——
#   L-1 一份分享能选的并发上限：config.toml 明确写了合计上限时按它，不会只剩「1」；
#   L-6 目标页分组标题不露本机用户名（「yoligehude › Familiar」只留「Familiar」），只有一层时保留。
# 怎么跑：cd core && uv run pytest tests/test_login_fix_r1.py
import pytest

from pam.mem import work_graph as wg
from pam.entry.rpc import Rpc


@pytest.fixture
def on(app, monkeypatch):
    app.modules.set("compute_share", True)
    monkeypatch.setattr(app.compute_share, "model_ready", lambda: True)
    return app


async def test_share_concurrency_cap_follows_explicit_shared_cap(on, monkeypatch):
    svc = on.compute_share
    monkeypatch.setattr(svc, "machine_slots", lambda: 3)
    svc.shared_cap = None
    assert svc.unlimited_cap() == 1  # 没明确写：机器名额的一半（3 // 2），老规则不变
    svc.shared_cap = 3  # config.toml 写了「合计最多分 3 个」：一份分享也能选到 3
    assert svc.unlimited_cap() == 3
    host = (await Rpc(on, background=lambda c: None).call("share.list", {}))["host"]
    assert host["max_concurrency"] == 3 and host["unlimited_max_concurrency"] == 3
    svc.shared_cap = 0  # 0 = 不限：不抬高单份上限
    assert svc.unlimited_cap() == 1
    monkeypatch.setattr(svc, "machine_slots", lambda: 8)
    svc.shared_cap = 2  # 写得比一半还小：单份不比合计多（多了也轮不上），和合计同一个数（2026-11-16 起；以前按一半 = 4，两处各取各的）
    assert svc.unlimited_cap() == 2


def _node(i, name):
    return {"node_id": i, "name": name, "what": "", "aliases": [], "made_by": "model", "created_at": 1.0, "status": "active"}


def _link(kind, cid, parent):
    return {"child_kind": kind, "child_id": cid, "parent_id": parent, "basis": "model", "main": 1, "created_at": 1.0}


def test_home_user_name_is_dropped_from_shown_chain():
    nodes = {"a": _node("a", "yoligehude"), "b": _node("b", "Familiar"), "c": _node("c", "gugugaga")}
    links = [_link("node", "b", "a"), _link("node", "c", "a"),
             _link("dir", "node:mac:/Users/yoligehude/Documents/Familiar", "b"), _link("dir", "/Users/yoligehude", "a")]
    sn = wg.Snap(nodes, links)
    assert [n["name"] for n in wg._pub(sn.path("b"))] == ["Familiar"]
    assert [n["name"] for n in wg._pub(sn.path("c"))] == ["gugugaga"]
    assert [n["name"] for n in wg._pub(sn.path("a"))] == ["yoligehude"]  # 只有这一层：保留，不能空
    assert [n["name"] for n in wg._pub(sn.path("b"))] != ["yoligehude", "Familiar"]


def test_other_names_are_kept():
    nodes = {"a": _node("a", "做播客"), "b": _node("b", "Familiar")}
    links = [_link("node", "b", "a"), _link("dir", "/Users/yoligehude/Documents/Familiar", "b")]
    sn = wg.Snap(nodes, links)
    assert [n["name"] for n in wg._pub(sn.path("b"))] == ["做播客", "Familiar"]


def test_home_users_parses_paths():
    assert wg.home_users(["/Users/Yoli/x", "node:d:/home/ai/code", "C:\\Users\\Bob\\p", "/opt/x", "~"]) == {"yoli", "ai", "bob"}
