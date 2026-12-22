# 只办一次的事不记成长期的、记着的事能关掉（N-2）：
# 抽取和聊天两处提示词说清「只这一次」和「之后还要接着办」的区别、分不清按一次；memory.claims.close（记忆页）和 memory 工具的 close（聊天里）
# 把一条关掉：正文留着能恢复、文件里那行删掉、不把它取代过的旧条翻回来、不留「不再记」的标记；边界不在这里关。
# 跑：uv run pytest tests/test_memory_close.py
from __future__ import annotations

import pytest

from pam import prompts
from pam.tools.memory import memory_close as _memory_close
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError

MEM = "# MEMORY\n\n## 偏好\n- 不吃香菜\n\n## 进行中\n- 周五前交周报\n- 请助理查一下明天的天气\n\n## 边界\n- 别主动提老东家\n"


def seed(app):
    app.ws.write("MEMORY.md", MEM)
    rows = [("c1", "preference", "不吃香菜", "kept", None), ("c2", "commitment", "周五前交周报", "kept", None),
            ("c3", "event", "请助理查一下明天的天气", "kept", "c0"), ("c0", "event", "请助理查一下后天的天气", "superseded", None),
            ("c4", "boundary", "别主动提老东家", "kept", None)]
    with app.db.write() as c:
        for i, (cid, kind, text, status, sup) in enumerate(rows):
            c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at,supersedes_claim_id) VALUES(?,?,?,?,?,?,?,?,?)",
                      (cid, kind, text, "m", "", status, "r", 10 + i, sup))
    return Rpc(app, background=lambda c: None)


def status(app, cid):
    return app.db.one("SELECT status, retract_reason FROM memory_claims WHERE claim_id=?", (cid,))


def test_prompts_tell_once_from_ongoing():
    ex = prompts.render("steps/memory_extract", recent_claims="", memory_outline="", user="", today="", transcript="", standard="")
    assert "只办这一次的不记" in ex and "分不清按只这一次" in ex and "不新记一条" in ex
    chat = prompts.render("blocks/user_chat/memory")
    assert "只让你办这一次的事不记" in chat and "分不清按这一次" in chat and "memory.close" in chat


async def test_page_close_keeps_text_and_does_not_revive(app):
    rpc = seed(app)
    assert await rpc.call("memory.claims.close", {"claim_id": "c3"}, None) == {"closed": 1}
    assert status(app, "c3") == {"status": "retracted", "retract_reason": "closed"}
    assert status(app, "c0")["status"] == "superseded"  # 事情是了结了，不是记错了：它取代过的旧条不翻回来
    md = app.ws.read("MEMORY.md")
    assert "查一下明天的天气" not in md and "- 周五前交周报" in md
    page = await rpc.call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None)
    assert "c3" not in [i["claim_id"] for s in page["sections"] for i in s["items"]]
    assert [(x["claim_id"], x["reason"]) for x in page["retracted"]] == [("c3", "closed")]  # 30 天内能恢复
    assert app.db.one("SELECT text FROM memory_claims WHERE claim_id='c3'")["text"] == "请助理查一下明天的天气"
    await rpc.call("memory.restore", {"claim_id": "c3"}, None)
    assert status(app, "c3")["status"] != "retracted"

    with pytest.raises(RpcError) as e:  # 边界是他不让提的事，不在这里关
        await rpc.call("memory.claims.close", {"claim_id": "c4"}, None)
    assert e.value.code == "bad_request" and status(app, "c4")["status"] == "kept"
    with pytest.raises(RpcError) as e:
        await rpc.call("memory.claims.close", {"claim_id": "nope"}, None)
    assert e.value.code == "not_found"


async def test_chat_close_reports_what_was_not_closed(app):
    seed(app)
    out = await _memory_close(app, None, {"claim_ids": ["[c2]", "c3", "c4", "nope", "c0"]})
    assert out["ok"] and out["closed"] == 2 and out["skipped"] == ["c4", "nope", "c0"] and out["note"]
    assert status(app, "c2")["retract_reason"] == "closed" and status(app, "c4")["status"] == "kept"
    assert "周五前交周报" not in app.ws.read("MEMORY.md")
    again = await _memory_close(app, None, {"claim_ids": ["c2"]})  # 已经关了的：照实报没关成
    assert again["ok"] is False and again["closed"] == 0 and again["skipped"] == ["c2"]
    assert (await _memory_close(app, None, {"claim_ids": []})) == {"ok": False, "closed": 0}
