# 圈子成员的结构化行（people.get 的 member_rows）：拆行算法是解析 Core 自己写的圈子页固定格式，
# 用例是从原来 web 端的拆法（pages/People.tsx members）原样跑出来的（proto/fixtures/structured_lists/cases.json）。
# 没有另起 people.list：people.page 的名单本来就是 Core 给的结构化行，缺的只有圈子详情页的成员行，补在 people.get 上（接口越少越好）。
# 跑：REMOTE_HOST=daheng REMOTE_PYTEST_FILES="tests/test_people_list.py" bash ops/release/tools/remote_test.sh core
import json
from pathlib import Path

import pytest

from pam.mem.relationships import member_rows
from pam.entry.rpc import Rpc

CASES = json.loads((Path(__file__).resolve().parents[2] / "proto" / "fixtures" / "structured_lists" / "cases.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("c", CASES["members"], ids=lambda c: c["name"])
def test_member_rows_match_cases(c):
    assert member_rows(c["text"]) == c["expected"]


async def test_people_get_group_has_member_rows(app):
    app.modules.set("relationships", True)
    app.ws.write("memory/groups/club.md", "---\ndisplay_name: 球友\nsummary: 球友\nrank: 1\nupdated: 2026-01-01\n---\n# 球友\n\n## Members\n"
                 "- [张三](../people/zhang-san.md) — 同事\n- （不记录）\n- 王五\n")
    r = await Rpc(app, background=lambda c: None).call("people.get", {"kind": "group", "slug": "club"}, None)
    assert r["page"]["member_rows"] == [{"name": "张三", "slug": "zhang-san", "sub": "同事"}, {"name": "王五", "sub": ""}]


async def test_people_get_person_has_no_member_rows(app):
    app.modules.set("relationships", True)
    app.ws.write("memory/people/ann.md", "---\ndisplay_name: Ann\nsummary: Ann\nrank: 1\nupdated: 2026-01-01\n---\n# Ann\n\n## Facts\nx\n")
    r = await Rpc(app, background=lambda c: None).call("people.get", {"kind": "person", "slug": "ann"}, None)
    assert "member_rows" not in r["page"]
