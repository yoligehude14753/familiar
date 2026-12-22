# 动态反馈：卡片任意表情 + 模型解读（feed.reaction_read）与回执；主聊天里说的偏好提取（feed.mention_read）、可查可删；
# 画像只拿解读 / 提取结果（neutral 表情不算、原话不进写作 prompt），撤回的偏好会告诉画像去掉
import asyncio
import json

import pytest

from conftest import finish, step_of
from pam.feeds.feed import FeedUnavailable
from pam.feeds.feed import FeedUnavailable
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError


def seed_unit(app, title="某大厂再裁员 20%", reaction=None):
    app.feed.set_prompt("AI 与互联网公司")
    pid = app.feed.get_prompt("default")["prompt_id"]
    with app.db.write() as c:
        c.execute("INSERT INTO editions(edition_id,prompt_id,kind,day,title,trigger,generated_at) VALUES('ed1',?,'morning','2026-10-31','t','x',1)", (pid,))
        c.execute("INSERT INTO units(unit_id,edition_id,prompt_id,position,kicker,title,body_md,sources,origin,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  ("u1", "ed1", pid, 0, "互联网", title, "管理层称是为了 AI 转型。", json.dumps([{"title": "36氪", "url": "https://36kr.com/x"}]), "generated", 1))
    return "u1"


def rpc(app):
    return Rpc(app, lambda c: asyncio.ensure_future(c))


async def test_any_emoji_with_reading_and_receipt(app, fake_llm):
    seen = {}

    def r(messages, role, tools):
        st = step_of(messages)
        if st == "feed_signal/reaction_read":
            seen["task"] = messages[0]["content"]
            return finish(items=[{"id": "u1", "meaning": "在嘲讽裁员理由，不代表不想看", "signal": "neutral", "target": "card", "strength": 0.2, "receipt": "收到，不影响推荐"}])
        return "好的。"
    fake_llm.responder = r
    uid = seed_unit(app)
    app.feed.seen(uid, 4000)
    out = await rpc(app).call("feed.unit.reaction", {"unit_id": uid, "reaction": "😂"}, None)
    n = len(app.feed.unit(uid)["body_md"] or "")
    assert f"| 4 秒 / {n} 字" in seen["task"]  # D-09：停留给事实（几秒、正文多长），不折成占预期时长的比例
    assert out["reaction"] == "😂" and out["reading"]["signal"] == "neutral" and out["reading"]["receipt"] == "收到，不影响推荐"
    assert "😂" in seen["task"] and "某大厂再裁员" in seen["task"]  # 表情连同卡片内容一起给模型
    lst = await rpc(app).call("feed.list", {}, None)
    assert lst["editions"][0]["units"][0]["reaction"] == "😂"
    # 取消：清掉表情和解读
    out = await rpc(app).call("feed.unit.reaction", {"unit_id": uid, "reaction": None}, None)
    u = app.feed.unit(uid)
    assert out == {"reaction": None} and u["reaction"] is None and u["reaction_read"] is None
    with pytest.raises(RpcError):
        await rpc(app).call("feed.unit.reaction", {"unit_id": uid, "reaction": "abc"}, None)


async def test_reading_failure_still_keeps_reaction(app, fake_llm):
    fake_llm.responder = lambda m, role, t: "不是 JSON"
    uid = seed_unit(app)
    out = await rpc(app).call("feed.unit.reaction", {"unit_id": uid, "reaction": "❤️"}, None)
    assert out == {"reaction": "❤️"} and app.feed.unit(uid)["reaction"] == "❤️"


async def test_mentions_extract_list_delete(app, fake_llm):
    calls = []

    def r(messages, role, tools):
        st = step_of(messages)
        if st == "feed_signal/mention_read":
            calls.append(messages[0]["content"])
            mid = next(l.split(" | ")[0] for l in messages[0]["content"].split("\n") if "融资" in l and " | " in l)
            return finish(items=[{"id": mid, "quote": "别再给我推融资新闻了", "kind": "avoid", "what": "融资新闻", "topic": "创业", "days": 0, "confidence": 0.9},
                                 {"id": mid, "quote": "x", "kind": "interest", "what": "低把握", "topic": "", "days": 0, "confidence": 0.3}])
        return "好的。"
    fake_llm.responder = r
    app.session_store.add_message("main", "user", "帮我把这个 PR 合了")            # 没有提示词：不送模型
    app.session_store.add_message("main", "user", "最近别再给我推融资新闻了，看着烦")
    assert (await rpc(app).call("feed.mentions.list", {}, None))["mentions"] == [] and not calls  # 读接口不读聊天
    await app.feed.read_mentions()
    out = await rpc(app).call("feed.mentions.list", {}, None)
    assert len(calls) == 1 and "帮我把这个 PR 合了" not in calls[0]
    assert [(m["kind"], m["what"]) for m in out["mentions"]] == [("avoid", "融资新闻")]  # 低于 0.6 的丢掉
    assert out["mentions"][0]["quote"] == "别再给我推融资新闻了"
    await app.feed.read_mentions()
    again = await rpc(app).call("feed.mentions.list", {}, None)
    assert len(calls) == 1 and len(again["mentions"]) == 1  # 水位之前的不再读
    await rpc(app).call("feed.mentions.delete", {"mention_id": out["mentions"][0]["mention_id"]}, None)
    assert (await rpc(app).call("feed.mentions.list", {}, None))["mentions"] == []


async def test_taste_uses_readings_not_raw_chat(app, fake_llm):
    tasks = {}

    def r(messages, role, tools):
        st = step_of(messages)
        sysmsg = messages[0]["content"]
        if st == "feed_signal/reaction_read":
            return finish(items=[{"id": "u1", "meaning": "同情", "signal": "neutral", "target": "card", "strength": 0.1, "receipt": "收到"},
                                 {"id": "u2", "meaning": "觉得这条有料", "signal": "more", "target": "topic", "strength": 0.7, "receipt": "记下了"}])
        if st == "feed_signal/mention_read":
            mid = next(l.split(" | ")[0] for l in sysmsg.split("\n") if "成都" in l and " | " in l)
            return finish(items=[{"id": mid, "quote": "这周要去成都，多推点那边的", "kind": "temporary", "what": "成都", "topic": "旅行", "days": 7, "confidence": 0.9}])
        if st == "feed/taste_summary":
            tasks["taste"] = sysmsg
            return finish(summary="关注开源模型", likes=["开源模型"], avoid=[])
        if st == "feed/plan":
            tasks["plan"] = sysmsg
            return finish(beats=[{"beat": "AI", "query": "开源模型 本周"}])
        if st == "feed/write_edition":
            cid = next(t.split("]")[0][1:] for t in sysmsg.split("\n") if t.startswith("[c"))
            return finish(title="t", units=[{"beat": "AI", "kicker": "AI", "title": "x", "body_md": "y", "source_ids": [cid], "why_did_i_see_this": "", "verify_hint": "无",
                                             "stake_type": "none", "act_by": "", "category": "ai"}])
        if st == "feed/judge":
            return finish(reviews=[{"index": 0, "grounded": True, "fresh": True, "verdict": "keep", "fix": ""}])
        return "好的。"
    fake_llm.responder = r
    seed_unit(app, title="以色列爆发麻疹疫情")
    with app.db.write() as c:
        c.execute("INSERT INTO units(unit_id,edition_id,prompt_id,position,kicker,title,body_md,sources,origin,created_at) SELECT 'u2',edition_id,prompt_id,1,'AI','Mistral Large 4 权重开源','z','[]','generated',1 FROM units WHERE unit_id='u1'")
    app.feed.react("u1", "😢")
    app.feed.react("u2", "😮")
    app.session_store.add_message("main", "user", "这周要去成都，多推点那边的")
    await app.feed.generate()
    t = tasks["taste"]
    readings = {uid: json.loads(app.feed.unit(uid)["reaction_read"]) for uid in ("u1", "u2")}
    assert readings["u1"]["signal"] == "neutral" and readings["u2"]["signal"] == "more"
    assert readings["u2"]["target"] == "topic"
    assert "Mistral Large 4" in t and "麻疹" not in t  # neutral 的反应不进画像
    [mention] = app.feed.mentions()
    assert (mention["kind"], mention["what"], mention["topic"]) == ("temporary", "成都", "旅行")
    assert mention["until"] > mention["created_at"]
    assert mention["what"] in t and mention["quote"] not in t  # 只给提取结果，不给原话
    assert mention["what"] in tasks["plan"]
    # 撤回：下一次折叠时告诉画像去掉
    mid = app.feed.mentions()[0]["mention_id"]
    app.feed.delete_mention(mid)
    with pytest.raises(FeedUnavailable):  # 假模型又写了同一个标题：整期都是写过的，不出空的一期（选题和口味折叠照常跑过）
        await app.feed.generate()
    assert app.feed.mentions() == []
    assert app.db.one("SELECT deleted_at FROM feed_mentions WHERE mention_id=?", (mid,))["deleted_at"] is not None
    assert mention["what"] in tasks["taste"] and mention["what"] not in tasks["plan"]


async def test_taste_never_falls_back_to_raw_chat_when_mention_read_fails(app, fake_llm, monkeypatch):
    """F-07：读偏好那一步失败时，口味折叠跳过「聊天里说的」这一块，不把主聊天里用户的原话直接交给模型。"""
    seen = {}

    def r(messages, role, tools):
        st = step_of(messages)
        if st == "feed/taste_summary":
            seen["taste"] = messages[0]["content"]
            return finish(summary="关注开源模型", likes=["开源模型"], avoid=[])
        if st == "feed_signal/reaction_read":
            return finish(items=[{"id": "u1", "meaning": "觉得有料", "signal": "more", "target": "topic", "strength": 0.7, "receipt": "记下了"}])
        return "好的。"
    fake_llm.responder = r

    async def boom():
        raise RuntimeError("mention_read down")

    monkeypatch.setattr(app.feed, "read_mentions", boom)
    seed_unit(app, title="Mistral Large 4 权重开源")
    app.feed.react("u1", "😮")
    app.session_store.add_message("main", "user", "这周要去成都，帮我订个酒店")
    from pam.jobs.pipeline import Workflow

    wf = Workflow(app, "feed", "t")
    await app.feed.taste(wf)
    assert "Mistral Large 4" in seen["taste"] and "成都" not in seen["taste"] and "帮我订个酒店" not in seen["taste"]


async def test_mentions_not_lost_when_model_unavailable(app, fake_llm, monkeypatch):
    """读偏好那一步模型连不上 / 额度用完：这批话不能算「已读」，模型好了之后照常读到（以前水位先走，只有输出不合格才退回，别的错误这批话就丢了）。"""
    from pam.jobs import pipeline
    from pam.model.llm import LLMError

    real, down = pipeline.Workflow.model, {"on": True}

    async def flaky(self, *a, **k):
        if down["on"]:
            raise LLMError("quota")
        return await real(self, *a, **k)

    monkeypatch.setattr(pipeline.Workflow, "model", flaky)
    fake_llm.responder = lambda m, role, t: finish(items=[{"id": next(l.split(" | ")[0] for l in m[0]["content"].split("\n") if "融资" in l and " | " in l),
                                                           "quote": "别再给我推融资新闻了", "kind": "avoid", "what": "融资新闻", "topic": "", "days": 0, "confidence": 0.9}])
    app.session_store.add_message("main", "user", "最近别再给我推融资新闻了，看着烦")
    with pytest.raises(LLMError):
        await app.feed.read_mentions()
    assert app.feed.mentions() == [] and not app.db.kv_get("feed.mentions_at")
    down["on"] = False
    got = await app.feed.read_mentions()
    assert [m["what"] for m in got] == ["融资新闻"] and app.db.kv_get("feed.mentions_at")
    assert await app.feed.read_mentions() == []  # 读成功之后水位走了，不重读


async def test_mentions_without_cue_still_advance_watermark(app, fake_llm):
    app.session_store.add_message("main", "user", "帮我把这个 PR 合了")
    assert await app.feed.read_mentions() == [] and app.db.kv_get("feed.mentions_at")
