# memory.list（记忆页的结构化内容）：「关于你」正文、长期记忆条目。拆行的算法是解析 Core 自己写的 USER.md / MEMORY.md 固定格式，
# 用例是从原来 web 端的拆法（pages/Memory.tsx profileBody / entries）原样跑出来的（proto/fixtures/structured_lists/cases.json），Core 的结果必须逐条一致。
# 跑：REMOTE_HOST=daheng REMOTE_PYTEST_FILES="tests/test_memory_list.py" bash ops/release/tools/remote_test.sh core
import json
from pathlib import Path

import pytest

from pam.store.db import now
from pam.mem.memory_files import file_entries, profile_body
from pam.entry.rpc import Rpc

CASES = json.loads((Path(__file__).resolve().parents[2] / "proto" / "fixtures" / "structured_lists" / "cases.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("c", CASES["profile"], ids=lambda c: c["name"])
def test_profile_body_matches_cases(c):
    assert profile_body(c["text"]) == c["expected"]


def test_memory_files_interests_heading_only_strips_its_own_labels():
    text = ("# USER\n## 他在意的事\n他在意的事：周末爬山\n- 你在意的事: 看书\n"
            "他说他在意的事：睡眠\n## 朋友\n他在意的事：跑步")
    assert profile_body(text) == ("## 你在意的事\n周末爬山\n- 看书\n"
                                  "他说他在意的事：睡眠\n## 朋友\n他在意的事：跑步")
    assert profile_body("## 你在意的事\n1. 他在意的事：旅行") == "## 你在意的事\n1. 旅行"
    assert profile_body("## 他在意的事\n他在意的事：") == ""
    assert profile_body("## 他在意的事\n- 他在意的事：\n- 跑步") == "## 你在意的事\n- 跑步"
    assert profile_body("## 他在意的事\n爬山\n# 访谈\n他在意的事：孩子") == "## 你在意的事\n爬山\n# 访谈\n他在意的事：孩子"


@pytest.mark.parametrize("c", CASES["entries"], ids=lambda c: c["name"])
def test_entries_match_cases(c):
    assert file_entries(c["text"]) == c["expected"]


async def test_memory_list_route(app):
    """带注释 / 模板说明 / 空小标题的 USER.md → profile；MEMORY.md → 条目行号、小节标签；没被 claim 收录的标 orphan，文字是给他看的那句。"""
    app.ws.write("USER.md", "# 关于你\n\n<!-- 说明 -->\n## 基本信息\n- 名字：\n- 头像：http://x/a.png\n\n## 偏好\n- 喝美式\n\n## 空\n")
    app.ws.write("MEMORY.md", "# MEMORY\n\n## 喜好\n- 喝美式\n- 不吃香菜\n\n## 事实\n- 住在上海\n")
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,status,run_id,created_at) VALUES(?,?,?,?,?,?,?)", ("c1", "preference", "喝美式", "m", "kept", "r", now()))
    rpc = Rpc(app, background=lambda c: None)
    r = await rpc.call("memory.list", {}, None)
    # 「- 名字：」后面紧跟列表项（头像行），按旧规则当引子保留；头像行本身去掉、空的「## 空」去掉
    assert r["profile"] == {"text": "## 基本信息\n- 名字：\n\n## 偏好\n- 喝美式", "empty": False}
    assert [(e["line"], e["section"], e["text"], e["orphan"]) for e in r["entries"]] == [
        (4, "喜好", "喝美式", False), (5, "喜好", "不吃香菜", True), (8, "事实", "住在上海", True)]
    assert [e["raw"] for e in r["entries"]] == ["- 喝美式", "- 不吃香菜", "- 住在上海"]  # 删一行时端上把原文交回去
    assert r["hash"] == (await rpc.call("memory.files.get", {"name": "MEMORY"}, None))["hash"]


async def test_memory_list_empty_profile(app):
    app.ws.write("USER.md", "# USER\n\n## 空\n（模板说明）\n")
    r = await Rpc(app, background=lambda c: None).call("memory.list", {}, None)
    assert r["profile"] == {"text": "", "empty": True}
