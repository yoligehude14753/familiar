# M20：memory.page 按节取 / 每节分页。
# 跑：uv run pytest tests/test_memory_paging.py
from __future__ import annotations

import pytest

from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError


def _seed_claims(app, n: int = 7) -> None:
    kinds = [("state_change", "recent"), ("preference", "preference"), ("fact", "fact"), ("commitment", "ongoing")]
    with app.db.write() as c:
        for i in range(n):
            for kind, _ in kinds:
                c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
                          (f"{kind}_{i}", kind, f"{kind}第{i}条", "m", "", "kept", "r", 100 + i))


async def test_memory_page_default_is_portrait_plus_first_section(app):
    _seed_claims(app)
    rpc = Rpc(app, background=lambda c: None)
    r = await rpc.call("memory.page", {}, None)
    assert [s["key"] for s in r["sections"]] == ["recent"] and "portrait" in r
    assert not {"retracted", "changes", "unclaimed"} & set(r)
    assert r["count"] == 28 and r["totals"] == {"recent": 7, "preference": 7, "fact": 7, "ongoing": 7, "boundary": 0} and r["sections"][0]["total"] == 7 and r["sections"][0]["next_cursor"] is None


async def test_memory_page_sections_and_limit_and_cursor(app):
    _seed_claims(app)
    rpc = Rpc(app, background=lambda c: None)
    r = await rpc.call("memory.page", {"sections": ["fact", "preference"], "limit": 3}, None)
    assert [s["key"] for s in r["sections"]] == ["preference", "fact"] and "portrait" not in r  # 点名什么回什么，节顺序固定
    assert all(len(s["items"]) <= 3 and s["total"] == 7 and s["next_cursor"] == "3" for s in r["sections"])
    assert r["count"] == 28  # count 不随分页变
    both = await rpc.call("memory.page", {"sections": ["retracted", "changes", "portrait"]}, None)
    assert {"retracted", "changes", "portrait"} <= set(both) and both["sections"] == []

    full = (await rpc.call("memory.page", {"sections": ["fact"], "limit": 500}, None))["sections"][0]["items"]
    got, cur = [], None
    while True:
        s = (await rpc.call("memory.page", {"sections": ["fact"], "limit": 3, **({"cursor": cur} if cur else {})}, None))["sections"][0]
        got += s["items"]
        cur = s["next_cursor"]
        if not cur:
            break
    assert [i["claim_id"] for i in got] == [i["claim_id"] for i in full] and len(got) == 7  # 不重不漏、与不分页一致


async def test_memory_page_bad_params(app):
    rpc = Rpc(app, background=lambda c: None)
    for bad in ({"sections": ["x"]}, {"sections": "fact"}, {"limit": 0}, {"limit": 501}, {"cursor": "a", "sections": ["fact"]},
                {"cursor": "1", "sections": ["fact", "recent"]}, {"cursor": "1", "sections": ["portrait"]}):
        with pytest.raises(RpcError) as e:
            await rpc.call("memory.page", bad, None)
        assert e.value.code == "bad_request", bad


async def test_memory_page_groups_are_per_page(app):
    with app.db.write() as c:
        cols = {r["name"] for r in c.execute("PRAGMA table_info(memory_claims)").fetchall()}
        assert "origin" in cols
        for i in range(6):
            c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at,origin) VALUES(?,?,?,?,?,?,?,?,?)",
                      (f"g{i}", "fact", f"屏幕记录{i}", "m", "", "kept", "r", 100 + i, "obs_day1"))
    rpc = Rpc(app, background=lambda c: None)
    s = (await rpc.call("memory.page", {"sections": ["fact"], "limit": 4}, None))["sections"][0]
    assert s["items"] and s["groups"]
    claims = [cid for group in s["groups"] for cid in group["claims"]]
    assert set(claims) == {i["claim_id"] for i in s["items"]}
    assert len(claims) == len(set(claims))
    assert all(group["count"] == len(group["claims"]) for group in s["groups"])
    assert sum(group["count"] for group in s["groups"]) == len(s["items"]) < s["total"]
