# 人多的时候（people_graph.py）：按人计数、名单分页和排序、同一个人合并 / 拆开 / 确认、写手拿到的事实、存量闲时重写、索引一行摘要、只排前面的。
# 名字都是编的。跑：uv run pytest tests/test_people_graph.py
import json

import pytest

from conftest import finish, modules_on, step_of
from pam.mem import people_graph as pg
from pam.store.db import new_id, now
from pam.mem.relationships import one_line
from pam.store.workspace import PEOPLE_INDEX

_mods = modules_on("relationships")
PASS = finish(verdicts=[{"reading": "evidence_grounded", "verdict": "pass"}, {"reading": "preservation", "verdict": "pass"}])


def override(app, text: str):
    p = app.cfg.data_dir / "design" / "policies" / "relationships.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def person(app, slug, name, *, nick="", rank=1, updated="2026-01-01", summary="", facts="", history=""):
    app.ws.write(f"memory/people/{slug}.md", f"---\ndisplay_name: {name}\n" + (f"nickname: {nick}\n" if nick else "") + f"summary: {summary or name}\nrank: {rank}\n"
                 f"updated: {updated}\n---\n# {name}\n\n## Facts\n{facts}\n\n## History\n{history}\n")


def group(app, slug, name, members, *, rank=1, updated="2026-01-01"):
    app.ws.write(f"memory/groups/{slug}.md", f"---\ndisplay_name: {name}\nsummary: {name}\nrank: {rank}\nupdated: {updated}\n---\n# {name}\n\n## Members\n"
                 + "\n".join(f"- [{n}](../people/{s}.md)" for s, n in members) + "\n")


def obs(app, kind, ents, at, source="android.test"):
    i = new_id("ob")
    with app.db.write() as c:
        c.execute("INSERT INTO observations(id,source,kind,observed_at,entities,content_hash,created_at) VALUES(?,?,?,?,?,?,?)",
                  (i, source, kind, at, json.dumps(ents, ensure_ascii=False), i, at))
        c.execute("INSERT INTO observation_bodies(obs_id, text) VALUES(?,?)", (i, "x"))


def who(name, *more):
    return [{"type": "person", "value": name}, *more]


def ms(app):
    from pam.entry.muse_rpc import routes as muse_routes
    from rpc_util import fns

    class R:
        pass

    rpc = R()
    rpc.app = app
    return fns(muse_routes(rpc.app, None))


def page_of(m) -> str:
    return m[0]["content"]


def test_counts_by_person_in_batches_and_recount(app):
    """通话、短信、通讯录、聊天消息按人数进 people_seen：一批批读、游标只往前；群里的消息只算「在哪些群里出现」；他自己提到的次数另数，名单上后来才有的人把以前的补数上。"""
    rs = app.relationships
    person(app, "li-ming", "李明", nick="老李")
    person(app, "wang-fang", "王芳")
    t = now() - 86400
    for i in range(3):
        obs(app, "call", who("李明", {"type": "phone", "value": "100"}), t + i)
    for i in range(2):
        obs(app, "sms", who("李明", {"type": "chat", "value": "李明"}), t + 10 + i)
    obs(app, "contact", who("李明"), t)
    for i in range(2):
        obs(app, "notification", who("老李", {"type": "app", "value": "聊天"}, {"type": "chat", "value": "球友群"}), t + 20 + i)
    obs(app, "notification", who("王芳", {"type": "chat", "value": "球友群"}), t + 30)
    obs(app, "notification", who("王芳", {"type": "chat", "value": "王芳"}), t + 40)
    obs(app, "call", who("妈"), t)  # 一个字的名字不数
    assert pg.count_obs(app, 4) == 4 and int(app.db.kv_get(pg.KV_OBS)) > 0  # 一批只读这么多
    while pg.count_obs(app, 4) == 4:
        pass
    assert pg.count_obs(app, 4) == 0  # 读到头了，再调不重复数
    people = [r for r in rs.roster() if r["kind"] == "person"]
    st = pg.stats(app, people, {})
    li, wf = st["li-ming"], st["wang-fang"]
    assert (li["call"], li["sms"], li["chat"], li["contact"], li["n"]) == (3, 2, 2, True, 5) and li["places"] == [("球友群", 2)] and li["at"] == t + 11
    assert (wf["chat"], wf["n"], wf["places"]) == (2, 1, [("球友群", 1)])
    assert not app.db.all("SELECT 1 FROM people_seen WHERE name='妈'")

    app.session_store.add_message("main", "user", "李明约我周六打球")
    app.session_store.add_message("main", "assistant", "好的，李明那边我记下了")  # 助理说的不算
    app.session_store.add_message("main", "user", "老李说改到周日")
    app.session_store.add_message("main", "user", "赵磊下周来")
    names = lambda: {pg.key(n): {n} for r in rs.roster() if r["kind"] == "person" for n in (r["display_name"], r["nickname"]) if n}  # noqa: E731
    pg.count_said(app, names(), 100)
    assert pg.stats(app, people, {})["li-ming"]["said"] == 2
    person(app, "zhao-lei", "赵磊")  # 后来才有页的人：以前提到的补数上，之后接着数
    app.session_store.add_message("main", "user", "赵磊到了")
    pg.count_said(app, names(), 100)
    pg.count_said(app, names(), 100)
    st = pg.stats(app, [r for r in rs.roster() if r["kind"] == "person"], {})
    assert st["zhao-lei"]["said"] == 2 and st["li-ming"]["said"] == 2

    pg.recount(app)  # 按设备 / 按来源删了数据之后：清掉从头数
    assert not app.db.all("SELECT 1 FROM people_seen") and app.db.kv_get(pg.KV_OBS) is None
    while pg.count_obs(app, 100) == 100:
        pass
    assert pg.stats(app, people, {})["li-ming"]["call"] == 3


async def test_page_groups_sorts_by_facts_and_gives_a_page_at_a_time(app):
    """people.page：先圈子后散的人，每一处只给前几个和总数，接着取用 offset；排序只看事实（最近来往 → 来往条数 → 他提到的次数 → 亲近度）。"""
    for i in range(5):
        person(app, f"m{i}", f"成员{i}", rank=i + 1, facts=f"- 最近一次联系：2026-03-0{i + 1}，见面")
    for i in range(8):
        person(app, f"p{i}", f"散人{i}", rank=10 + i)
    group(app, "ball", "球友", [(f"m{i}", f"成员{i}") for i in range(5)])
    t = now()
    for _ in range(3):
        obs(app, "call", who("散人5"), t)
    obs(app, "call", who("散人6"), t)
    obs(app, "call", who("散人7"), t - 5 * 86400)
    while pg.count_obs(app, 100) == 100:
        pass
    m = ms(app)
    home = await m["people.page"]({}, None)
    c = home["circles"]["rows"][0]
    assert home["circles"]["total"] == 1 and c["slug"] == "ball" and c["last_at"] == "2026-03-05"
    assert [r["slug"] for r in c["members"]["rows"]] == ["m4", "m3", "m2"] and c["members"]["total"] == 5  # 最近有来往的在前，只露出三个
    assert home["loose"]["total"] == 8 and [r["slug"] for r in home["loose"]["rows"]][:3] == ["p5", "p6", "p7"]  # 同一天：条数多的在前；更早的在后
    assert len(home["loose"]["rows"]) == 6 and home["folded"] is True and home["ask"] == []
    assert "rank" not in c and "_n" not in home["loose"]["rows"][0]  # 计数、位次不给界面
    more = await m["people.page"]({"part": "members", "slug": "ball", "offset": 3}, None)
    assert [r["slug"] for r in more["rows"]] == ["m1", "m0"] and more["total"] == 5
    rest = await m["people.page"]({"part": "loose", "offset": 6, "limit": 1}, None)
    assert len(rest["rows"]) == 1 and rest["total"] == 8
    hit = await m["people.page"]({"q": "成员3"}, None)  # 搜：圈子自己没命中时只带命中的人
    assert hit["circles"]["rows"][0]["members"]["total"] == 1 and hit["loose"]["total"] == 0
    hit = await m["people.page"]({"q": "球友"}, None)  # 圈子自己命中：带上它所有的人
    assert hit["circles"]["rows"][0]["members"]["total"] == 5
    found = await m["people.page"]({"part": "find", "q": "散人"}, None)
    assert found["total"] == 8 and (await m["people.page"]({"part": "find", "q": ""}, None))["total"] == 0
    override(app, "[page]\npeople_head = 2\nmax = 3\n")
    assert len((await m["people.page"]({}, None))["loose"]["rows"]) == 2
    assert len((await m["people.page"]({"part": "loose", "limit": 99}, None))["rows"]) == 3  # 一次最多给 page.max 行


async def test_same_person_question_merge_and_split(app):
    """写手拿不准的一对 → 记忆页上问一句（不推送）。他说是：两页并成一页，不调模型，并掉的那页存着；并进来的名字还认得、搜得到；
    拆开：那页原样放回去，接过来的行拿掉，这一对之后不合并、不再问。忘掉一个人时他的计数和这些记录一起删。"""
    rs, m = app.relationships, ms(app)
    person(app, "zhou-qing", "周晴", rank=1, facts="- 住北京", history="- 2026-01-02 一起跑步")
    person(app, "qing-work", "晴晴（工作）", nick="周晴", rank=2, facts="- 住北京\n- 在做导出功能", history="- 2026-02-03 对了一次进度")
    group(app, "team", "项目组", [("qing-work", "晴晴（工作）")])
    before = rs.page_text("person", "qing-work")
    assert pg.ask(rs, "qing-work", "zhou-qing", "两页都记载昵称周晴") is True
    assert pg.ask(rs, "zhou-qing", "qing-work") is False
    asks = (await m["people.page"]({}, None))["ask"]
    assert len(asks) == 1 and {asks[0]["a"]["slug"], asks[0]["b"]["slug"]} == {"zhou-qing", "qing-work"}
    out = await m["people.same"]({"pair_id": asks[0]["pair_id"], "same": True}, None)
    assert out == {"slug": "zhou-qing"}  # 并进排在前面的那页
    assert not rs.page_text("person", "qing-work") and (await m["people.page"]({}, None))["ask"] == []
    kept = rs.get("person", "zhou-qing")
    assert kept["sections"]["facts"] == "- 住北京\n- 在做导出功能" and "对了一次进度" in kept["sections"]["history"]  # 重复的行不接两遍
    assert kept["meta"]["nickname"] == "晴晴（工作）" and [x["display_name"] for x in kept["merged"]] == ["晴晴（工作）"]
    assert "(../people/zhou-qing.md)" in rs.page_text("group", "team") and "qing-work" not in rs.page_text("group", "team")
    assert pg.aliases(app, rs) == {"zhou-qing": ["晴晴（工作）", "周晴"]}
    assert (await m["people.page"]({"part": "find", "q": "工作"}, None))["rows"][0]["slug"] == "zhou-qing"
    assert json.loads(app.db.kv_get(pg.KV_REDO) or "[]") == []  # 存量还没排过队：不单为这一页开头

    out = await m["people.split"]({"pair_id": kept["merged"][0]["pair_id"]}, None)
    assert out == {"slug": "qing-work"} and rs.page_text("person", "qing-work") == before
    kept = rs.get("person", "zhou-qing")
    assert kept["sections"]["facts"] == "- 住北京" and "对了一次进度" not in kept["sections"]["history"] and not kept["meta"].get("nickname") and kept["merged"] == []
    team = rs.page_text("group", "team")
    assert "(../people/zhou-qing.md)" in team and "(../people/qing-work.md)" in team
    assert pg.apart(app) == {frozenset(("zhou-qing", "qing-work"))} and pg.ask(rs, "zhou-qing", "qing-work") is False
    staged = [{"kind": "person", "slug": "qing-work", "display_name": "晴晴（工作）", "summary": "x", "merge_into": "zhou-qing"},
              {"kind": "person", "slug": "zhou-qing", "display_name": "周晴", "summary": "x"}]
    _, probs, _ = rs._reconcile(staged, rs.roster())
    assert "不是同一个人" in probs["qing-work"][0]  # 写手再想合并：对账挡下

    obs(app, "call", who("周晴"), now())
    pg.count_obs(app, 100)
    assert app.db.all("SELECT 1 FROM people_seen") and app.db.all("SELECT 1 FROM people_same")
    rs.forget(slugs=["zhou-qing"], kind="person")
    # The same nickname now remains on the other page, so forgetting this
    # person must not erase the other person's shared-name count.
    assert [r["name"] for r in app.db.all("SELECT name FROM people_seen")] == [pg.key("周晴")]
    assert not app.db.all("SELECT 1 FROM people_same")


def test_same_candidate_requires_exact_identity_evidence(app):
    rs = app.relationships
    person(app, "baby", "宝贝")
    person(app, "ll", "LL")
    person(app, "alex", "Alex Chen", nick="LL")
    person(app, "han", "韩彬", nick="宝贝")
    person(app, "wang-a", "王建国", nick="老王")
    person(app, "wang-b", "王伟", nick="老王")
    person(app, "client-a", "陈总", nick="那个客户")
    person(app, "client-b", "陈先生", nick="那个客户")
    person(app, "li-ming", "李明", nick="老李")
    person(app, "lao-li", "老李头")
    person(app, "zhou", "周晴")
    person(app, "qing", "晴晴（工作）", nick="周晴")

    # 泛称、两字母缩写、同源、仅共现、名字相近都不出候选
    assert not pg.ask(rs, "baby", "ll", "曾经出现在同一个群")
    assert not pg.ask(rs, "ll", "alex", "都叫 LL")
    assert not pg.ask(rs, "baby", "han", "都叫宝贝")
    assert not pg.ask(rs, "wang-a", "wang-b", "两页都叫老王")
    assert not pg.ask(rs, "client-a", "client-b", "两页都叫那个客户")
    for address in ("老师", "张总", "老李", "小吴", "teacher"):
        person(app, "a", "刘晨", nick=address)
        person(app, "b", "李明", nick=address)
        assert not pg.ask(rs, "a", "b", f"都叫{address}", recent_texts=["我刚见了刘晨"])
    person(app, "ann-a", "Ann")
    person(app, "ann-b", "Ann")
    assert not pg.ask(rs, "ann-a", "ann-b", "Both named Ann", recent_texts=["My annual review"])

    assert not pg.ask(rs, "alex", "han", "名字看起来可能有关")
    assert not pg.ask(rs, "li-ming", "lao-li", "似乎是同一个人")
    assert not pg.ask(rs, "li-ming", "lao-li", "都来自通讯录")
    # why 必须非空，并且说出两页实际重合的姓名或昵称
    assert not pg.ask(rs, "zhou", "qing", "")
    assert not pg.ask(rs, "zhou", "qing", "   ")
    assert not pg.ask(rs, "zhou", "qing", "两页可能是同一个人")

    # 姓名/昵称完全重合且理由点出该名字：才出候选
    assert pg.ask(rs, "zhou", "qing", "两页都记载昵称周晴") is True
    assert rs.page_text("person", "zhou") and rs.page_text("person", "qing")
    assert not app.db.all("SELECT 1 FROM people_same WHERE state='merged'")  # 候选不自动合并
    home = pg.page(rs)["ask"]
    assert len(home) == 1 and home[0]["why"] == "两页都记载昵称周晴"
    assert set(home[0]) == {"id", "pair_id", "why", "a", "b"}
    assert home[0]["id"] == home[0]["pair_id"]
    assert {home[0]["a"]["slug"], home[0]["b"]["slug"]} == {"zhou", "qing"}
    assert {"kind", "slug", "display_name", "nickname", "first_name", "summary", "last_at"} <= set(home[0]["a"])


@pytest.mark.parametrize("same", [True, False])
def test_only_one_pending_candidate_is_visible(app, same):
    rs = app.relationships
    person(app, "li-ming", "李明", nick="老李")
    person(app, "li-ming-copy", "李明", nick="老李")
    person(app, "zhou", "周晴")
    person(app, "qing", "晴晴（工作）", nick="周晴")
    person(app, "wang", "王伟")
    person(app, "wang-copy", "王伟")
    person(app, "baby", "宝贝")
    person(app, "ll", "LL")

    assert pg.ask(rs, "li-ming", "li-ming-copy", "两页都记载姓名李明和昵称老李") is True
    first = pg.page(rs)["ask"]
    assert len(first) == 1 and first[0]["a"]["slug"] in {"li-ming", "li-ming-copy"}
    assert not pg.ask(rs, "li-ming-copy", "li-ming", "重复的一对")
    # 已经有一条待确认：第二对合格候选不落库
    assert pg.ask(rs, "zhou", "qing", "两页都记载昵称周晴") is False
    assert pg.ask(rs, "wang", "wang-copy", "两页都记载姓名王伟") is False

    # 历史弱 ask 即使更早创建也不展示、不占位，且过滤是只读的（不改写成用户拒绝）
    t = now()
    with app.db.write() as c:
        c.execute("INSERT INTO people_same(pair_id,kind,a,b,state,made_by,reason,created_at,updated_at) "
                  "VALUES('legacy-weak','person','baby','ll','ask','model','同群出现',?,?)", (t - 100, t - 100))
        c.execute("INSERT INTO people_same(pair_id,kind,a,b,state,made_by,reason,created_at,updated_at) "
                  "VALUES('legacy-wrong','person','zhou','qing','ask','model','都在一个群',?,?)", (t - 99, t - 99))
    assert [x["id"] for x in pg.page(rs)["ask"]] == [first[0]["id"]]
    assert app.db.one("SELECT state FROM people_same WHERE pair_id='legacy-weak'")["state"] == "ask"
    with pytest.raises(KeyError):
        pg.answer(rs, "legacy-wrong", True)

    # 再有一条合格历史 ask：接口仍只返回最早的那一条
    with app.db.write() as c:
        c.execute("INSERT INTO people_same(pair_id,kind,a,b,state,made_by,reason,created_at,updated_at) "
                  "VALUES('legacy-second','person','zhou','qing','ask','model','两页都记载昵称周晴',?,?)", (t + 1, t + 1))
    assert [x["id"] for x in pg.page(rs)["ask"]] == [first[0]["id"]]
    assert len(pg._eligible_ask_rows(rs, pg._pairs(app), pg.aliases(app, rs))) == 2

    # 无论答是或否，其他旧问题都作废，不把没回答的配对记成用户否认。
    pg.answer(rs, first[0]["id"], same)
    assert pg.page(rs)["ask"] == []
    assert not app.db.one("SELECT 1 FROM people_same WHERE state='ask'")
    assert pg.apart(app) == (set() if same else {frozenset(("li-ming", "li-ming-copy"))})
    with pytest.raises(KeyError):
        pg.answer(rs, "legacy-second", True)
    assert pg.ask(rs, "zhou", "qing", "两页都记载昵称周晴", recent_texts=["昨天见了周晴"]) is True


def test_rejected_candidate_refreshes_other_clients(app):
    rs = app.relationships
    person(app, "li-ming", "李明", nick="老李")
    person(app, "li-ming-copy", "李明", nick="老李")
    assert pg.ask(rs, "li-ming", "li-ming-copy", "两页都记载姓名李明和昵称老李") is True
    asks = pg.page(rs)["ask"]
    assert len(asks) == 1
    pair_id = asks[0]["id"]
    seq = app.bus.last_seq()
    assert pg.answer(rs, pair_id, False) == {"slug": ""}
    events = [ev for ev in app.bus.since(seq) if ev["event"] == pg.PEOPLE_UPDATED]
    assert [ev["payload"] for ev in events] == [
        {"same": "apart", "pair_id": pair_id, "pages": ["person:li-ming", "person:li-ming-copy"]},
    ]
    assert pg.page(rs)["ask"] == []
    assert app.db.one("SELECT state, made_by FROM people_same WHERE pair_id=?", (pair_id,)) == {"state": "apart", "made_by": "user"}
    assert not pg.ask(rs, "li-ming-copy", "li-ming", "两页都记载姓名李明")


async def test_writer_gets_facts_and_records_unsure_and_merged_pairs(app, fake_llm):
    """每小时那条管线（不多调模型）：写手的输入里带上程序查到的事实；它交的 maybe_same 变成记忆页上的一句确认；它合并的页存下来，可以拆开。"""
    rs = app.relationships
    person(app, "li-ming", "李明", nick="老李")
    for i in range(3):
        obs(app, "call", who("李明"), now() - i)
    obs(app, "notification", who("李明", {"type": "chat", "value": "球友群"}), now())
    pg.count_obs(app, 100)
    app.session_store.add_message("main", "user", "我室友李明周六约我打球")
    old = {"slug": "li-ming", "display_name": "李明", "nickname": "老李", "summary": "用户的大学室友。", "facts": "- 住上海", "evidence": ["msg:x"]}
    new = {"slug": "lao-li", "display_name": "老李头", "nickname": "李明", "summary": "球场上认识的人。", "facts": "- 打球", "evidence": ["msg:x"]}
    another = {"slug": "another-li", "display_name": "小李", "nickname": "李明", "summary": "另一条记录。", "facts": "- 有别的事", "evidence": ["msg:y"]}
    seen = {}

    def r(m, role, t):
        st = step_of(m)
        if st == "relationships/pages":
            seen["pages"] = page_of(m)
            return finish(people=[old, new, another], groups=[], maybe_same=[
                {"a": "lao-li", "b": "li-ming", "why": "两页都记载姓名李明"},
                {"a": "another-li", "b": "li-ming", "why": "两页也都记载姓名李明"},
                {"a": "lao-li", "b": "nobody", "why": "名字相同"},
            ])
        return PASS if st.startswith("relationships/verify_pages") else finish(outcome="no_change")

    fake_llm.responder = r
    await rs.run()
    assert "程序查到的" in seen["pages"] and "- li-ming：通话 3 次" in seen["pages"] and "球友群（1 条）" in seen["pages"] and "用户在对话里提到" not in seen["pages"]
    rows = app.db.all("SELECT a, b, state, made_by, reason FROM people_same")
    assert rows == [{"a": "lao-li", "b": "li-ming", "state": "ask", "made_by": "model", "reason": "两页都记载姓名李明"}]  # 页不在的那一对不记

    app.session_store.add_message("main", "user", "老李头就是李明")
    fake_llm.responder = lambda m, role, t: (finish(people=[{**old, "facts": "- 住上海\n- 打球"}, {**new, "merge_into": "li-ming"}], groups=[])
                                             if step_of(m) == "relationships/pages" else PASS if step_of(m).startswith("relationships/verify_pages")
                                             else finish(outcome="no_change"))
    await rs.run()
    assert not rs.page_text("person", "lao-li")
    row = app.db.one("SELECT * FROM people_same")
    assert (row["a"], row["b"], row["state"], row["made_by"]) == ("lao-li", "li-ming", "merged", "model") and "老李头" in row["page"]  # 问的那一行收掉了
    pg.split_pages(rs, row["pair_id"])
    assert "老李头" in rs.page_text("person", "lao-li") and pg.apart(app) == {frozenset(("lao-li", "li-ming"))}


async def test_backfill_does_not_create_same_candidates(app, fake_llm):
    rs = app.relationships
    person(app, "li-ming", "李明", nick="老李")
    person(app, "lao-li", "老李头", nick="李明")
    old = {"slug": "li-ming", "display_name": "李明", "nickname": "老李", "summary": "用户的朋友。", "facts": "", "evidence": []}
    new = {"slug": "lao-li", "display_name": "老李头", "nickname": "李明", "summary": "经常来往。", "facts": "", "evidence": []}

    def responder(m, role, task):
        if step_of(m) == "relationships/pages":
            return finish(people=[old, new], groups=[], maybe_same=[
                {"a": "li-ming", "b": "lao-li", "why": "两页都记载姓名李明"},
            ])
        return PASS if step_of(m).startswith("relationships/verify_pages") else finish(outcome="no_change")

    fake_llm.responder = responder
    await rs._run(trigger="backfill", force=False, only=[("person", "li-ming"), ("person", "lao-li")])
    assert not app.db.all("SELECT 1 FROM people_same WHERE state='ask'")
    # 只有助理消息、没有新用户对话的整理也不新增候选
    app.session_store.add_message("main", "assistant", "见到了李明和老李头。")
    await rs.run(force=True)
    assert not app.db.all("SELECT 1 FROM people_same WHERE state='ask'")
    # 新用户输入必须直接涉及候选，不能用助理上一句或旧记忆替代。
    app.session_store.add_message("main", "user", "今天天气怎么样？")
    await rs.run()
    assert not app.db.all("SELECT 1 FROM people_same WHERE state='ask'")
    app.session_store.add_message("main", "user", "我和李明约了周六打球")
    await rs.run()
    assert len(pg.page(rs)["ask"]) == 1


async def test_rejection_during_review_blocks_whole_merge(app, fake_llm, monkeypatch):
    rs = app.relationships
    person(app, "zhou", "周晴", rank=1)
    person(app, "qing", "晴晴", nick="周晴", rank=2)
    group(app, "work", "工作室", [("qing", "晴晴")])
    assert pg.ask(rs, "zhou", "qing", "两页都记载姓名周晴")
    pair_id = pg.page(rs)["ask"][0]["pair_id"]
    paths = [("person", "zhou"), ("person", "qing"), ("group", "work")]
    before = [rs.page_text(*path) for path in paths]
    app.session_store.add_message("main", "user", "周晴和晴晴都去工作室了")
    fake_llm.responder = lambda m, role, t: finish(people=[
        {"slug": "zhou", "display_name": "周晴", "summary": "已混合两页的资料", "evidence": ["msg:x"]},
        {"slug": "qing", "display_name": "晴晴", "summary": "待合并", "merge_into": "zhou", "evidence": ["msg:x"]},
    ], groups=[])

    async def judge(wf, staged, probs, transcript, roster):
        assert not probs
        pg.answer(rs, pair_id, False)
        return staged

    monkeypatch.setattr(rs, "_judge", judge)
    result = await rs.run()
    assert result["pages"] == []
    assert [rs.page_text(*path) for path in paths] == before
    assert pg.apart(app) == {frozenset(("zhou", "qing"))}
    assert not app.db.one("SELECT 1 FROM people_same WHERE state='merged'")


async def test_roster_line_carries_merged_names(app, fake_llm):
    """并进来的那一页原来的名字写在名单里那个人的那一行，写手不会为它再建一页；对话里出现这个名字时附上留下的那页。"""
    rs = app.relationships
    person(app, "li-ming", "李明")
    person(app, "lao-li", "老李头")
    pg.merge_pages(rs, "lao-li", "li-ming")
    app.session_store.add_message("main", "user", "老李头明天来")
    got = {}

    def r(m, role, t):
        if step_of(m) == "relationships/pages":
            got["p"] = page_of(m)
        return finish(outcome="no_change")

    fake_llm.responder = r
    await rs.run()
    assert "li-ming：李明（老李头）（又叫：老李头）" in got["p"] and '<page kind="person" slug="li-ming">' in got["p"]


async def test_backfill_rewrites_existing_pages_in_small_idle_batches(app, fake_llm, monkeypatch):
    """存量：定时那一次跑完，闲着才把现有的页重写一小批（一个钟点一批），不读新对话、不动水位、不排序；有人在等的事就不做，队列不动。"""
    import pam.mem.memory_guard as mg

    rs = app.relationships
    for i in range(3):
        person(app, f"p{i}", f"甲{i}", rank=i + 1, summary="截至 2026-01-01，没有证据显示他来过。")
    group(app, "g", "同学", [("p0", "甲0")])
    override(app, "[backfill]\nbatch = 2\n")
    app.db.kv_set("relationships.watermark", "123.0")
    app.db.kv_set("relationships.ranked_at", str(now()))
    busy = {"why": "user"}
    monkeypatch.setattr(mg, "busy_ahead", lambda a: busy["why"])
    tasks = []

    def r(m, role, t):
        st = step_of(m)
        if st == "relationships/pages":
            tasks.append(page_of(m))
            slugs = [s for s in ("p0", "p1", "p2") if f'slug="{s}"' in page_of(m)]
            if not slugs:
                return finish(outcome="no_change")  # 只剩圈子时，写手明确说无需改写才出队
            return finish(people=[{"slug": s, "display_name": f"甲{s[1]}", "summary": "大学同学，最近在约饭。", "evidence": ["memory:x"]} for s in slugs], groups=[])
        return PASS if st.startswith("relationships/verify_pages") else finish(outcome="no_change")

    fake_llm.responder = r
    out = await rs.run(trigger="schedule")
    assert not tasks and out["people_graph"] == {"counted": 0, "rewritten": 0} and app.db.kv_get(pg.KV_REDO) is None  # 不闲：什么都不做
    busy["why"] = None
    out = await rs.run(trigger="schedule")
    assert out["outcome"] == "no_new_signal" and out["people_graph"]["rewritten"] == 2 and len(tasks) == 1
    assert "这次没有新对话" in tasks[0] and 'slug="p0"' in tasks[0] and 'slug="p1"' in tasks[0] and 'slug="p2"' not in tasks[0]
    assert json.loads(app.db.kv_get(pg.KV_REDO)) == [["person", "p2"], ["group", "g"]]
    assert "截至" not in rs.page_text("person", "p0") and "截至" in rs.page_text("person", "p2")
    assert app.db.kv_get("relationships.watermark") == "123.0" and not any(step_of(c["messages"]).endswith("/rank") for c in fake_llm.calls)
    await rs.run(trigger="schedule")
    assert len(tasks) == 2 and json.loads(app.db.kv_get(pg.KV_REDO)) == [["group", "g"]]  # 本轮没交圈子页，不能算已改写
    await rs.run(trigger="schedule")
    assert len(tasks) == 3 and 'slug="g"' in tasks[-1] and json.loads(app.db.kv_get(pg.KV_REDO)) == []
    await rs.run(trigger="schedule")
    assert len(tasks) == 3  # 排完了就不再调


async def test_index_line_is_one_sentence_and_rank_only_orders_the_head(app, fake_llm):
    """每轮带给聊天的索引：每人一行、只留摘要的第一句；人多时排序只排前面的（加上这次变了的），其余的接在后面。"""
    assert one_line("大学室友。最近在约打球。", 60) == "大学室友。" and one_line("Roommate from college. Plays ball.", 60) == "Roommate from college."
    assert one_line("没有句号的一长串" * 10, 12) == "没有句号的一长串没有句…" and one_line("", 60) == ""
    rs = app.relationships
    for i in range(4):
        person(app, f"p{i}", f"甲{i}", rank=i + 1, summary=f"第 {i} 个同学。最近在约饭。")
    rs.render_indexes()
    idx = app.ws.read(PEOPLE_INDEX)
    assert "- [甲0](p0.md)：第 0 个同学。\n" in idx and "约饭" not in idx
    override(app, "[rank]\nmax = 2\n")
    obs(app, "call", who("甲1"), now())
    pg.count_obs(app, 100)
    seen = {}

    def r(m, role, t):
        if step_of(m) == "relationships/rank":
            seen["rank"] = page_of(m)
            return finish(people=["p1", "p0"], groups=[])
        return finish(outcome="no_change")

    fake_llm.responder = r
    await rs.run(force=True)
    assert "- p1（现 rank 2）甲1（最近来往" in seen["rank"] and "来往 1 条" in seen["rank"] and "- p2（" not in seen["rank"] and "还有 2 个没列出来" in seen["rank"]
    assert [(x["slug"], x["rank"]) for x in rs.roster()] == [("p1", 1), ("p0", 2), ("p2", 3), ("p3", 4)]
