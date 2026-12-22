# 动态可以删除（feed.unit.delete，docs/design/feed.md「删除」）：用户删的那条所有设备消失（feed.updated unit_deleted），
# 之后不放回、同题不再写回来；做好的结果同步来的那条只删动态里这条，产物和原消息都还在，同一份产物再交也不再出。
import pytest

from pam.base.rpc_base import RpcError
from pam.chat.sessions import delete_message
from test_feed_dedupe import DUP, _responder
from test_feed_output import file_card, outputs, rpc, task_result


def listed(r):
    return [u for e in r["editions"] for u in e["units"]]


async def test_delete_hides_everywhere_and_is_idempotent(app):
    u = app.feed.add_unit("一条手工动态", "正文。")
    r = rpc(app)
    before = listed(await r.call("feed.list", {}))
    assert [x["deletable"] for x in before if x["unit_id"] == u["unit_id"]] == [True]  # 新 Core 才带，端上靠它决定出不出删除
    seq = app.bus.last_seq()
    assert await r.call("feed.unit.delete", {"unit_id": u["unit_id"]}) == {"unit_id": u["unit_id"]}
    assert u["unit_id"] not in [x["unit_id"] for x in listed(await r.call("feed.list", {}))]
    evs = [e["payload"] for e in app.bus.since(seq) if e["event"] == "feed.updated"]
    assert evs == [{"prompt_id": u["prompt_id"], "unit_id": u["unit_id"], "change": "unit_deleted"}]
    assert await r.call("feed.unit.delete", {"unit_id": u["unit_id"]}) == {"unit_id": u["unit_id"]}
    with pytest.raises(RpcError) as e:
        await r.call("feed.unit.delete", {"unit_id": "unit_nope"})
    assert e.value.code == "not_found"


async def test_output_unit_delete_keeps_artifact_and_message_and_never_returns(app):
    app.db.kv_set("output.feed_sync", "1")
    app.session_store.main_session_id()
    a = file_card(app, "竞品周报")
    mid = task_result(app, a)
    [u] = outputs(app)
    await rpc(app).call("feed.unit.delete", {"unit_id": u["unit_id"]})
    assert outputs(app) == []
    assert app.db.one("SELECT deleted FROM artifacts WHERE artifact_id=?", (a["artifact_id"],))["deleted"] == 0
    assert app.db.one("SELECT message_id FROM messages WHERE message_id=?", (mid,))
    card2 = app.presentations.create("file", app.artifacts.card(app.db.one("SELECT * FROM artifacts WHERE artifact_id=?", (a["artifact_id"],))), "main")
    task_result(app, card2, "第二版：补了价格。")  # 同一份产物再交：不再出
    app.artifacts.trash(a["artifact_id"])
    app.artifacts.restore(a["artifact_id"])  # 产物恢复只放回系统收掉的，不放回用户删的
    assert outputs(app) == []
    b = file_card(app, "另一份")
    task_result(app, b, "另一份也好了。")
    assert [x["title"] for x in outputs(app)] == ["另一份"]


async def test_system_drop_still_restores(app):
    app.db.kv_set("output.feed_sync", "1")
    app.session_store.main_session_id()
    a = file_card(app, "甲")
    mid = task_result(app, a)
    with app.db.write() as c:
        c.execute("UPDATE messages SET created_at=created_at-100")
    delete_message(app, mid)
    assert outputs(app) == [] and len(outputs(app, deleted=1)) == 1  # 删消息仍是系统收掉（1），不是用户删（2）


@pytest.mark.cfg(modules={"feed": True})
async def test_deleted_title_not_written_back(app, fake_llm):
    app.feed.set_prompt("AI 测试")
    fake_llm.responder = _responder([DUP])
    await app.feed.generate(kind="morning")
    uid = app.db.one("SELECT unit_id FROM units WHERE title=?", (DUP,))["unit_id"]
    await rpc(app).call("feed.unit.delete", {"unit_id": uid})
    fake_llm.responder = _responder([DUP + "。", "轻量模型发布"])
    await app.feed.generate(kind="evening")
    assert [u["title"] for u in app.db.all("SELECT title FROM units WHERE deleted=0")] == ["轻量模型发布"]
