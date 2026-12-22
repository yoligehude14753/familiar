# 「不再记的话题」一次说的是一条（0.3.9.71）：他说一次「忘掉 / 别记」存一条——label 是一句话题（给他看，也交给写记忆的那几步判断），
# 下面的说法只用来按字面挡材料、不显示；早先只存了说法的老数据归成条（遗忘记录里查得到是哪一次的按那一次，查不到的合成一条），可以重复跑；
# 备份恢复 / 两份数据合并不再把话题名丢掉。样例全是编的。
# 跑：PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_forget_topics_grouped.py
from __future__ import annotations

import json

import pytest

from conftest import tool_call
from pam.datalife import data_controls
from pam import prompts
from pam.store.db import dumps
from pam.mem.forget import BLOCK_KV
from pam.mem.memory_infer import writer_rules
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError

OLD = ["求职", "找工作", "面试", "简历", "招聘", "投递简历", "职位申请", "应聘", "内推"]


def raw(app) -> dict:
    """存下来的样子：老 kv 读一次就搬进禁用表 forget_block，之后以表为准。"""
    from pam.mem import forget_block

    return forget_block.view(app.db)


async def listed(rpc) -> list[dict]:
    return (await rpc.call("memory.topics.blocked", {}, None))["topics"]


async def test_old_terms_without_a_topic_become_one_row(app):
    """老数据：只有一串说法、没有话题名，也查不到是哪一次说的——合成一条，不再一个说法一行"""
    rpc = Rpc(app, background=lambda c: None)
    app.db.kv_set(BLOCK_KV, dumps({"terms": OLD, "exclude": ["腾讯招聘"]}))
    topics = await listed(rpc)
    assert [(t["label"], t["at"], t["terms"]) for t in topics] == [("和求职、找工作等有关的事", None, OLD)]
    saved = app.db.kv_get(BLOCK_KV)
    assert raw(app)["topics"] == topics and raw(app)["terms"] == OLD and raw(app)["exclude"] == ["腾讯招聘"]  # 存下来也是一条，说法和例外原样
    assert await listed(rpc) == topics and app.db.kv_get(BLOCK_KV) == saved  # 再跑不变
    # 入库不按话题拦（不再记由写记忆的模型按 {{no_record}} 遵守），老说法照样进那一句
    app.ingest.register_source("android.sms", platform="android", origin_kind="message")
    assert app.ingest.put_observations("android.sms", [{"kind": "sms", "text": "有个内推名额"}, {"kind": "sms", "text": "包裹到了"}]) == 2
    assert "和求职、找工作等有关的事" in app.forget.no_record()
    # 一个「解除」解掉整条，撤销放回的也是一条
    r = await rpc.call("memory.topics.unblock", {"label": topics[0]["label"]}, None)
    assert r["topics"] == [] and app.forget.blocked()["terms"] == []
    r = await rpc.call("memory.topics.undo", {"label": topics[0]["label"]}, None)
    assert [(t["label"], t["at"], t["terms"]) for t in r["topics"]] == [("和求职、找工作等有关的事", None, OLD)]

async def test_each_forget_is_one_row_with_his_words(app, fake_llm):
    """新说的：模型照他的原话写一句话题，卡上和「不再记的话题」里显示它；说法不显示、照旧拦；没给话题名的入口用头两个说法拼一句"""
    rpc = Rpc(app, background=lambda c: None)
    app.ws.write("MEMORY.md", "# MEMORY\n\n## 近况\n- 他在准备换工作\n- 养了一只橘猫\n")
    app.session_store.add_message("main", "user", "帮我想想换工作的事")
    app.memory.reindex()
    fake_llm.push(tool_call("forget__plan", queries=["换工作", "跳槽"], topic="换工作和跳槽的事"), "你看看卡上这些。")
    await app.agent.run_turn("把换工作、跳槽的事都忘掉吧", session_id="main")
    row = app.db.one("SELECT * FROM presentations WHERE kind='forget' ORDER BY created_at DESC LIMIT 1")
    assert json.loads(row["data"])["topic"] == "换工作和跳槽的事"
    await rpc.call("forget.card.decide", {"presentation_id": row["presentation_id"], "decision": "forget"}, None)
    topics = await listed(rpc)
    assert [(t["label"], t["terms"], bool(t["at"])) for t in topics] == [("换工作和跳槽的事", ["换工作", "跳槽"], True)]
    # 不经卡的入口：一次调用一条
    app.forget.topic(["体检", "体检报告", "化验单"])
    app.forget.topic(["前任"], label="和前任有关的事")
    assert [t["label"] for t in await listed(rpc)] == ["换工作和跳槽的事", "和体检、体检报告等有关的事", "和前任有关的事"]
    with pytest.raises(RpcError):
        await rpc.call("memory.topics.unblock", {"label": "体检"}, None)  # 说法不是一行


async def test_writers_get_the_topics_as_one_sentence(app):
    """写记忆的那几步拿到的是话题清单（一条一句），属不属于由它判断；没有话题时那一句不出"""
    for std in (writer_rules(app)["standard"], writer_rules()["standard"]):
        assert "不要记的话题" not in std and "{{" not in std and "那几句确认。\n" in std + "\n"
    app.forget.block(["换工作", "跳槽"], label="换工作和跳槽的事")
    app.db.kv_set(BLOCK_KV, dumps({**raw(app), "terms": raw(app)["terms"] + OLD}))
    std = writer_rules(app)["standard"]
    assert "他说过不要记的话题：换工作和跳槽的事；和求职、找工作等有关的事。" in std and "内推" not in std  # 说法不进提示词
    for name in ("memory_extract", "memory_extract_import", "memory_flush", "ingest_summarize", "ingest_summarize_digest", "ingest_image"):
        assert prompts.render(f"steps/{name}", **writer_rules(app)).count("他说过不要记的话题：换工作和跳槽的事；") == 1, name


async def test_english_instance_names_the_old_row_in_english(app):
    app.cfg.language = "en"
    app.db.kv_set(BLOCK_KV, dumps({"terms": ["job hunting", "interview", "resume"], "exclude": []}))
    assert [t["label"] for t in app.forget.blocked()["topics"]] == ["Things about job hunting, interview and more"]
    app.forget.block(["old flat"])
    assert app.forget.blocked()["topics"][-1]["label"] == "Things about old flat" and app.forget.no_record() == "他说过不要记的话题：Things about job hunting, interview and more；Things about old flat。"


def test_restore_and_merge_keep_the_topic_rows():
    """备份恢复、两份数据合并：话题那几条一起并，同名的并成一条（原来只并说法，回来就成了一个说法一行）"""
    a = dumps({"terms": ["换工作", "跳槽"], "exclude": ["猎头"], "topics": [{"label": "换工作的事", "terms": ["换工作", "跳槽"], "at": 5}]})
    b = dumps({"terms": ["跳槽", "体检"], "exclude": [], "topics": [{"label": "换工作的事", "terms": ["跳槽"], "at": None}, {"label": "体检的事", "terms": ["体检"], "at": 9}]})
    want = [{"label": "换工作的事", "terms": ["换工作", "跳槽"], "at": 5}, {"label": "体检的事", "terms": ["体检"], "at": 9}]
    for merged in (data_controls._union_blocked(a, b),):
        d = json.loads(merged)
        assert d["terms"] == ["换工作", "跳槽", "体检"] and d["exclude"] == ["猎头"] and d["topics"] == want
    assert data_controls._union_blocked(None, None) is None and data_controls._union_blocked(None, "{}") is None
