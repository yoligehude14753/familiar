# M20：goals.list 默认分页、候选上级查询（goals.parent_candidates）。
# 跑：uv run pytest tests/test_goals_paging.py
from __future__ import annotations

import json

import pytest

from pam.entry.rpc import Rpc


def _tree(app) -> dict[str, str]:
    """根 a > 子 b > 孙 c / 孙 d（已完成）> 孙的孙 e；旁支 other > side。子目标层数有上限，深的层直接改库里的 parent_id 造。"""
    ids = {k: app.goals.create(t)["goal_id"] for k, t in dict(a="根", b="子", c="孙", d="已完成孙", e="孙的孙", other="旁支", side="旁支子").items()}
    with app.db.write() as c:
        for kid, up in (("b", "a"), ("c", "b"), ("d", "b"), ("e", "d"), ("side", "other")):
            c.execute("UPDATE goals SET parent_id=? WHERE goal_id=?", (ids[up], ids[kid]))
    app.goals.update(ids["d"], status="completed")
    return ids


def _old_client_algo(rows: list[dict], gid: str, parent) -> set[str]:
    kids: dict = {}
    for x in rows:
        if x["parent_id"]:
            kids.setdefault(x["parent_id"], []).append(x["goal_id"])
    bad, todo = {gid}, [gid]
    while todo:
        for k in kids.get(todo.pop(), []):
            if k not in bad:
                bad.add(k)
                todo.append(k)
    return {x["goal_id"] for x in rows if x["goal_id"] not in bad and x["goal_id"] != parent and (x["status"] or "active") == "active"}


async def test_parent_candidates_matches_old_client_algo(app):
    rpc = Rpc(app, background=lambda c: None)
    t = _tree(app)
    allrows = (await rpc.call("goals.list", {"status": "all", "limit": 500}))["goals"]
    for key in ("a", "b", "d", "side"):
        gid = t[key]
        parent = next(x for x in allrows if x["goal_id"] == gid)["parent_id"]
        r = await rpc.call("goals.parent_candidates", {"goal_id": gid})
        ids = {x["goal_id"] for x in r["goals"]}
        assert ids == _old_client_algo(allrows, gid, parent), key
        assert gid not in ids and all(set(x) == {"goal_id", "title", "status", "parent_id"} for x in r["goals"])
    r = {x["goal_id"] for x in (await rpc.call("goals.parent_candidates", {"goal_id": t["b"]}))["goals"]}
    assert not ({t["c"], t["d"], t["e"], t["a"]} & r) and {t["other"], t["side"]} <= r  # 子孙（含已完成子目标下的）与现在的上级都没有
    with pytest.raises(Exception):
        await rpc.call("goals.parent_candidates", {"goal_id": "nope"})


async def test_goals_list_default_is_one_page(app):
    rpc = Rpc(app, background=lambda c: None)
    for i in range(60):
        app.goals.create(f"目标{i}")
    r = await rpc.call("goals.list", {"view": "lite"})
    assert len(r["goals"]) == 50 and r["next_cursor"] == "50" and r["total"] == 60
    r2 = await rpc.call("goals.list", {"view": "lite", "cursor": r["next_cursor"]})
    assert len(r2["goals"]) == 10 and r2["next_cursor"] is None
    assert len(json.dumps(r)) < 200_000


async def test_system_goals_filter_before_paging(app, monkeypatch):
    from pam.entry.goals_rpc import routes

    hidden = app.goals.create_preset("未安装", "", "projects", {})
    visible = app.goals.create_preset("已安装", "", "portrait", {})
    monkeypatch.setattr(app.loops, "segments", {
        "portrait": {"test": {"sources": [], "applies": None}},
    })
    handler = next(r.fn for r in routes(app, None) if r.name == "goals.list")
    first = await handler({"source": "system", "limit": 1}, None)
    assert [g["goal_id"] for g in first["goals"]] == [visible]
    assert first["total"] == 1 and first["next_cursor"] is None
    assert hidden not in {g["goal_id"] for g in first["goals"]}
