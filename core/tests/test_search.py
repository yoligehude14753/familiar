# 应用内搜索 search RPC（A1:app-search C05）：中文 1–2 字与 ≥3 字、大小写、多词 AND、可见范围、归档标记、软删除、触发器同步、
# 回填只一次、摘录省略号、offset 翻页（不封顶）、空查询、特殊字符、全角、动态只搜最近 15 期、记忆同记忆页数据源。
# 跑：~/Documents/pam-muse-ref/tools/slot.sh pytest 3 env PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_search.py
import json
import time

import pytest

from pam.store.db import new_id
from pam.entry.rpc import Rpc


def msg(app, sid, role, text, meta=None, t=None):
    mid = new_id("msg")
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,meta,created_at) VALUES(?,?,?,?,?,?)",
                  (mid, sid, role, text, json.dumps(meta or {}), t or time.time()))
    return mid


def sess(app, kind, title, archived=0):
    sid = app.session_store.new_session(kind, title=title)
    if archived:
        with app.db.write() as c:
            c.execute("UPDATE sessions SET archived=1 WHERE session_id=?", (sid,))
    return sid


def ids(r, t):
    return [it["id"] for g in r["groups"] if g["type"] == t for it in g["items"]]


@pytest.mark.cfg(modules={"feed": True})  # 测动态本身：feed 11-05 起默认关，这里显式打开
@pytest.mark.parametrize("term", ["针", "窗口测试"])
def test_feed_search_matches_visible_editions(app, term):
    """fill / 已删除指令不能占用 feed.show 的 15 期窗口，也不能被搜到。"""
    prompt = app.feed.set_prompt("test")
    pid = prompt["prompt_id"]
    with app.db.write() as c:
        for i in range(16):
            eid, uid = f"edition_{i}", f"unit_{i}"
            c.execute("INSERT INTO editions(edition_id,prompt_id,kind,day,generated_at) VALUES(?,?,'morning','d',?)", (eid, pid, i + 1))
            c.execute("INSERT INTO units(unit_id,edition_id,prompt_id,title,body_md,created_at) VALUES(?,?,?,?,?,?)",
                      (uid, eid, pid, f"{term} 第{i}条", "body", i + 1))  # 各期标题不同：同题的卡 feed.show 只出一张（MC17）
        for i in range(16):
            for kind, prompt_id in [("fill", pid), ("morning", "removed_prompt")]:
                eid = f"hidden_{kind}_{i}"
                c.execute("INSERT INTO editions(edition_id,prompt_id,kind,day,generated_at) VALUES(?,?,?,'d',?)", (eid, prompt_id, kind, 100 + i))
                c.execute("INSERT INTO units(unit_id,edition_id,prompt_id,title,body_md,created_at) VALUES(?,?,?,?,?,?)",
                          (eid, eid, prompt_id, term, "body", 100 + i))
    visible = {u["unit_id"] for e in app.feed.show() for u in e["units"]}
    assert len(visible) == 15 and "unit_0" not in visible
    assert set(ids(app.search.query(term, types=["feed"], limit=50), "feed")) == visible


@pytest.mark.cfg(modules={"feed": True})  # 测动态本身：feed 11-05 起默认关，这里显式打开
async def test_search(app):
    app.modules.set("search", True)  # search、relationships 默认关（MVP V0.1）；memory 组里的人物命中归 relationships
    app.modules.set("relationships", True)
    app.modules.set("ideas", True)  # 11-05 起点子默认关，这里测点子本身
    rpc = Rpc(app, background=lambda c: None)
    S = lambda **p: rpc.call("search", p)  # noqa: E731
    main = app.session_store.main_session_id()
    m1 = msg(app, main, "user", "周末想去喝咖啡，顺便看看 Python 的书")
    m2 = msg(app, main, "assistant", "好的，周末那家咖啡店十点开门。")
    msg(app, main, "assistant", "隐藏的咖啡", meta={"hidden": True})
    msg(app, main, "tool", "工具输出咖啡")
    msg(app, main, "user", "> 引用里提到咖啡\n\n我同意")  # 引用块不参与匹配
    side = sess(app, "side", "咖啡豆采购")
    m3 = msg(app, side, "user", "咖啡豆要中烘")
    arch = sess(app, "side", "旧话题", archived=1)
    m4 = msg(app, arch, "user", "去年的咖啡计划")
    sub = sess(app, "subagent", "子任务咖啡")
    msg(app, sub, "assistant", "子 agent 里的咖啡")
    run = sess(app, "idea", "点子执行咖啡")  # 点子执行会话不进旁聊列表，也不搜
    msg(app, run, "assistant", "点子执行里的咖啡")
    sess(app, "side", "空的咖啡旁聊")  # 没有可见消息：列表不显示，标题命中也不出

    r = await S(query="咖啡")  # 二字词走 LIKE
    assert r["terms"] == ["咖啡"]
    assert ids(r, "chat") == [m2, m1]
    side_items = next(g for g in r["groups"] if g["type"] == "side")["items"]
    assert side_items[0]["match"] == "title" and side_items[0]["id"] == side  # 标题命中排前
    assert {it["id"] for it in side_items[1:]} == {m3, m4}
    assert next(it for it in side_items if it["id"] == m4)["archived"] is True
    assert all("score" not in it for g in r["groups"] for it in g["items"])

    r = await S(query="咖啡店")  # ≥3 字走 FTS
    assert ids(r, "chat") == [m2]
    r = await S(query="PYTHON 周末")  # 大小写 + 多词 AND
    assert ids(r, "chat") == [m1]
    assert (await S(query="咖啡 不存在的词"))["groups"] == []

    # 多段引用回复：只剥开头引用块，后面几段都参与匹配；卡片/回复/分段记号不进摘录、不参与匹配
    mq = msg(app, main, "user", "> 引用\n\n第一段 拿铁\n\n第二段")
    mw = msg(app, main, "assistant", "给你做了一张卡 [[widget:wgt_0123456789ab]]<message_break/>[[reply:u1a2b3c]]另一段拿铁")
    r = await S(query="拿铁", types=["chat"])
    assert set(ids(r, "chat")) == {mq, mw}
    assert all("widget" not in it["snippet"] and "wgt" not in it["snippet"] and "message_break" not in it["snippet"]
               for it in r["groups"][0]["items"])
    assert ids(await S(query="widget", types=["chat"]), "chat") == []
    with app.db.write() as c:
        c.execute("DELETE FROM messages WHERE message_id IN (?,?)", (mq, mw))

    # 动态 / 点子 / 目标 / 产物；软删除不出现；触发器同步插入、更新、删除
    with app.db.write() as c:
        c.execute("INSERT INTO feed_prompts(prompt_id,name,prompt,created_at,updated_at) VALUES('p','search_fixture','test',?,?)", (time.time(), time.time()))
        c.execute("INSERT INTO editions(edition_id,prompt_id,kind,day,generated_at) VALUES('e','p','daily','d',?)", (time.time(),))
        c.execute("INSERT INTO units(unit_id,edition_id,prompt_id,title,body_md,created_at) VALUES('u1','e','p','手冲咖啡入门','先磨豆',?)", (time.time(),))
        c.execute("INSERT INTO units(unit_id,edition_id,prompt_id,title,body_md,deleted,created_at) VALUES('u2','e','p','咖啡已删','x',1,?)", (time.time(),))
        c.execute("INSERT INTO ideas(idea_id,title,summary,dedup_key,expires_at,created_at) VALUES('i1','做一张咖啡地图','标出附近店','k',?,?)",
                  (time.time() + 999, time.time()))
    g = app.goals.create("每天少喝咖啡", "控制咖啡因")
    gid = g["goal_id"] if isinstance(g, dict) else g
    (app.ws.root / "outputs").mkdir(exist_ok=True)
    (app.ws.root / "outputs/plan.md").write_text("# 计划\n" + "无关文字。" * 30 + "这里写到咖啡烘焙" + "后文。" * 60)
    art = app.artifacts.register("outputs/plan.md", title="周计划")
    r = await S(query="咖啡")
    assert ids(r, "feed") == ["u1"] and ids(r, "idea") == ["i1"] and ids(r, "goal") == [gid] and ids(r, "artifact") == [art["artifact_id"]]
    a = next(g for g in r["groups"] if g["type"] == "artifact")["items"][0]
    assert a["snippet"].startswith("…") and a["snippet"].endswith("…") and "咖啡烘焙" in a["snippet"] and len(a["snippet"]) <= 122
    assert a["ext"] == "md" and a["art_type"] == "doc"
    # 已完成的目标也能搜到，排在进行中之后；代码块按语言换占位
    g2 = app.goals.create("咖啡因戒断记录", "")
    g2id = g2["goal_id"] if isinstance(g2, dict) else g2
    app.goals.update(g2id, status="completed")
    gs = next(g for g in (await S(query="咖啡", types=["goal"]))["groups"])["items"]
    assert [x["id"] for x in gs] == [gid, g2id] and gs[1]["status"] == "completed"
    from pam.chat.search import body_of as _body, snippet as _sn
    assert "[code]" in _sn("看 ```x=1``` 咖啡", ["咖啡"], "en") and "[代码]" in _sn("看 ```x=1``` 咖啡", ["咖啡"])
    for raw in ("年度总结正在生成（job_id arbg_2026_572a966a1441），稍后回来。",
                "年度总结正在生成 (jobid job_572a966a1441)，稍后回来。"):
        shown = _sn(raw, ["年度总结"])
        assert "jobid" not in shown.lower() and "job_id" not in shown.lower() and "arbg" not in shown.lower()
        assert "job_572a" not in shown.lower()
        assert "arbg" not in _body("assistant", raw).lower()
    assert "job_id 字段" in _body("user", "请解释 job_id 字段")  # 不带内部值的普通正文不误删
    focused = _sn("前文" * 80 + "匹配关键词" + "后文" * 80, ["匹配关键词"])
    assert focused.index("匹配关键词") <= 13 and len(focused) <= 122
    ligature = _sn("前文" * 80 + "oﬃce" + "后文" * 80, ["office"])
    assert ligature.index("oﬃce") <= 13 and len(ligature) <= 122
    expanded_lower = _sn("İ" * 30 + "MATCH keyword tail", ["keyword"])
    assert expanded_lower.index("keyword") <= 13 and len(expanded_lower) <= 122
    decomposed = _sn("前文" * 80 + "e\u0301clair", ["éclair"])
    assert decomposed.index("e\u0301clair") <= 13 and len(decomposed) <= 122
    assert "(job id jobless)" in _body("user", "保留 (job id jobless) 与 (job_id job_description)")
    internal = msg(app, main, "assistant", "年报正在生成（job_id arbg_2026_572a966a1441）")
    assert internal not in ids(await S(query="arbg", types=["chat"]), "chat")
    with app.db.write() as c:
        c.execute("UPDATE units SET title='拿铁拉花' WHERE unit_id='u1'")
        c.execute("DELETE FROM messages WHERE message_id=?", (m2,))
    assert ids(await S(query="拿铁拉花"), "feed") == ["u1"]
    assert ids(await S(query="咖啡店"), "chat") == []

    # 记忆：和记忆页同一份数据。刚记下没整理的 claim、已整理的 claim、关于你、人物页正文都能搜到；节标题不算命中
    app.ws.write("USER.md", "# USER\n\n- 称呼：小周\n- 每天早上一杯咖啡\n")
    app.ws.write("MEMORY.md", "# MEMORY\n\n## 偏好\n- 喜欢喝美式咖啡\n")
    app.ws.write("memory/people/ann.md", "---\ndisplay_name: 安妮\nsummary: 同事\n---\n\n## 关系\n- 爱喝咖啡\n")
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at) VALUES('clm_p','preference','用户想试冷萃咖啡','x','','pending','r',?)", (time.time(),))
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at) VALUES('clm_k','preference','用户喝美式咖啡','x','','kept','r',?)", (time.time() - 9,))
    mem = next(g for g in (await S(query="咖啡", types=["memory"]))["groups"])["items"]
    src = {it["id"]: it["source"] for it in mem}
    assert src == {"USER.md": "profile", "clm_p": "pending", "clm_k": "long_term", "person:ann": "person"}
    assert next(it for it in mem if it["id"] == "person:ann")["name"] == "安妮"
    assert all(not it["snippet"].startswith("#") for it in mem)
    assert (await S(query="偏好", types=["memory"]))["groups"] == []  # MEMORY.md / 人物页的节标题不算命中
    assert (await S(query="关系", types=["memory"]))["groups"] == []

    # 全角正文用半角词搜（≥3 字 MATCH、<3 字 LIKE 都要预筛得到）
    mf = msg(app, main, "user", "在学ＲＵＳＴ和ＧＯ")
    assert ids(await S(query="rust", types=["chat"]), "chat") == [mf]
    assert ids(await S(query="go", types=["chat"]), "chat") == [mf]

    # 动态只搜 feed.list 看得到的最近 15 期
    with app.db.write() as c:
        for i in range(16):
            c.execute("INSERT INTO editions(edition_id,prompt_id,kind,day,generated_at) VALUES(?,'p','daily','d',?)", (f"n{i}", time.time() + 10 + i))
    assert ids(await S(query="拿铁拉花"), "feed") == []

    # offset 翻页 + total（不封顶：超过 100 条也能翻到最早的）
    for i in range(120):
        msg(app, main, "user", f"翻页测试第{i}条", t=time.time() + i)
    r1 = await S(query="翻页", types=["chat"], limit=3)
    r2 = await S(query="翻页", types=["chat"], limit=3, offset=3)
    assert r1["groups"][0]["total"] == 120 and len(r1["groups"][0]["items"]) == 3
    assert not set(ids(r1, "chat")) & set(ids(r2, "chat"))
    assert len(ids(await S(query="翻页", types=["chat"], limit=50, offset=110), "chat")) == 10

    # 空查询、特殊字符、参数校验
    assert await S(query="   ") == {"query": "", "terms": [], "groups": []}
    for q in ['"', '%', '_', '"咖啡"', 'a"b"c']:
        await S(query=q)
    with pytest.raises(Exception):
        await S(query="x", types=["nope"])

    # 回填只跑一次：清空索引后去掉标记，backfill 重建；再调不做事
    assert app.search.backfill() is False
    with app.db.write() as c:
        c.execute("INSERT INTO messages_fts(messages_fts) VALUES('delete-all')")
        c.execute("DELETE FROM kv WHERE key='search_index_v1'")
    assert app.search.backfill() is True and app.search.backfill() is False
    assert ids(await S(query="咖啡豆要中烘"), "side") == [m3]  # ≥3 字走 FTS，回填后能搜到旧消息
