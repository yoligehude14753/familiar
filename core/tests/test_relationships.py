# relationships 领域（B:relationships-skills）：policy 读取、写入保护、对账并进修复、排序有界修复、窗口与水位、遗忘抑制、索引降级、提示拼装顺序。
# 跑：~/Documents/pam-muse-ref/tools/slot.sh pytest 3 env PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_relationships.py

import pytest
from conftest import finish, step_of, tool_call
from pam.base import design
from pam import prompts
from pam.mem.relationships import name_key
from pam.store.workspace import PEOPLE_INDEX
from conftest import modules_on

_mods = modules_on("relationships")  # 默认关（MVP V0.1），这里测它开着时

PAGE = {"slug": "li-ming", "display_name": "李明", "first_name": "明", "last_name": "李", "nickname": "老李", "summary": "用户的大学室友，常一起打球。",
        "facts": "- 住上海", "history": "", "relationship": "用户说他是大学室友", "in_common": "篮球", "open_threads": "- [ ] 约周六打球",
        "strengthening": "", "evidence": ["msg:x"]}
PASS = finish(verdicts=[{"reading": "evidence_grounded", "verdict": "pass"}, {"reading": "preservation", "verdict": "pass"}])


def sys_of(m) -> str:
    return m[0]["content"]


def override(app, text: str):
    p = app.cfg.data_dir / "design" / "policies" / "relationships.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def test_policy_defaults_and_override(app):
    p = design.policy("relationships")
    assert p.get("pages.max_bytes", 0) == 8192 and p.get("pages.max_updates", 0) == 24 and p.get("index.people_head", 0) == 8
    assert p.get("pages.chat_write", True) is False and p.get("window.session_kinds", [])[:2] == ["main", "side"]
    override(app, "[index]\npeople_head = 2\n")
    assert design.policy("relationships").get("index.people_head", 0) == 2 and design.policy("relationships").get("index.groups_head", 0) == 5


def test_pipeline_step_layout_order_and_blocks():
    order = prompts.blocks_of("pipeline_step")
    assert order.index("pipeline_step/person_records") == order.index("pipeline_step/ground_rules") + 1 < order.index("pipeline_step/system")



def test_attribution_comment_is_stripped_but_segment_markers_kept():
    for rel in ("steps/rel_pages.md", "steps/rel_judge.md", "blocks/shared/skills_connectors.md"):
        raw = (design.PROMPTS_DIR / rel).read_text(encoding="utf-8")
        assert raw.startswith("<!-- 出处：") and "OpenClaw" in raw.splitlines()[0]
        t = design.text(rel)
        assert "OpenClaw" not in t and not t.startswith("<!--") and t == raw.split("\n", 1)[1]
    assert "OpenClaw" not in prompts.render("steps/rel_pages", max_bytes=8192)
    assert design.text("blocks/turn_directives/persona_dials.md").startswith("<!--")

async def test_chat_cannot_write_people_pages_unless_policy(app, fake_llm):
    fake_llm.push(tool_call("file.write", path="memory/people/li-ming.md", content="# 李明"), "好")
    r = await app.agent.run_turn("记一下李明是我室友", session_id="main")
    assert r["tool_calls"][0]["status"] == "error" and "memory.note" in r["tool_calls"][0]["content"]
    assert not (app.ws.root / "memory/people/li-ming.md").exists()
    override(app, "[pages]\nchat_write = true\n")
    fake_llm.push(tool_call("file.write", path="memory/people/li-ming.md", content="# 李明"), "好")
    r = await app.agent.run_turn("再记一次", session_id="main")
    assert r["tool_calls"][0]["status"] == "ok"


async def test_reconcile_problems_go_into_the_one_repair(app, fake_llm):
    """slug 不合规、超大小不再静默丢：和审查理由一起进同一次修复；修好后写入。"""
    app.session_store.add_message("main", "user", "我室友李明周六约我打球，我妹妹小雨下周来")
    override(app, "[pages]\nmax_bytes = 600\n")
    big = {**PAGE, "slug": "xiao-yu", "display_name": "小雨", "summary": "用户的妹妹", "facts": "- 事" * 400}
    seen = {}

    def r(m, role, t):
        st = step_of(m)
        if st == "relationships/pages":
            return finish(people=[{**PAGE, "slug": "李明"}, big], groups=[])
        if st == "relationships/verify_pages":
            raise AssertionError("两页都没通过对账，不该先审")
        if st == "relationships/repair_pages":
            seen["repair"] = sys_of(m)
            return finish(people=[PAGE, {**big, "facts": "- 下周来"}], groups=[])
        if st == "relationships/verify_pages_recheck":
            return PASS
        return finish(outcome="no_change")

    fake_llm.responder = r
    res = await app.relationships.run()
    assert "slug 只能用小写字母" in seen["repair"] and "超过 600 字节" in seen["repair"]
    assert sorted(res["pages"]) == ["person:li-ming", "person:xiao-yu"]


async def test_rank_bounded_repair(app, fake_llm):
    for slug, name in (("a-a", "甲"), ("b-b", "乙"), ("c-c", "丙")):
        app.ws.write(f"memory/people/{slug}.md", f"---\ndisplay_name: {name}\nsummary: s\nrank: 1\n---\n# {name}\n")
    calls = []

    def r(m, role, t):
        st = step_of(m)
        calls.append(st)
        if st == "relationships/rank":
            return finish(people=["c-c", "a-a"], groups=[])
        if st == "relationships/rank_repair":
            assert "缺了 b-b" in sys_of(m)
            return finish(people=["c-c", "a-a", "b-b"], groups=[])
        return finish(outcome="no_change")

    fake_llm.responder = r
    wf = __import__("pam.jobs.pipeline", fromlist=["Workflow"]).Workflow(app, "relationships", "test")
    await app.relationships._rank(wf, [])
    assert [x["slug"] for x in app.relationships.roster()] == ["c-c", "a-a", "b-b"] and calls == ["relationships/rank", "relationships/rank_repair"]
    # 第二次还不完整：保留旧序
    fake_llm.responder = lambda m, role, t: finish(people=["a-a"], groups=[])
    await app.relationships._rank(wf, [])
    assert [x["slug"] for x in app.relationships.roster()] == ["c-c", "a-a", "b-b"]


async def test_window_assistant_visible_message_counts_and_require_user(app, fake_llm):
    app.session_store.add_message("main", "assistant", "定时任务结果：李明下周搬去北京")
    hidden = app.session_store.add_message("main", "user", "内部交接", meta={"hidden": True})
    assert hidden
    fake_llm.responder = lambda m, role, t: finish(outcome="no_change") if step_of(m) == "relationships/pages" else finish(outcome="no_change")
    override(app, "[window]\nrequire_user_message = true\n")
    assert (await app.relationships.run())["outcome"] == "no_new_signal"
    assert float(app.db.kv_get("relationships.watermark") or 0) == 0  # 不跑就不推进
    override(app, "[window]\nrequire_user_message = false\n")
    seen = {}

    def r(m, role, t):
        if step_of(m) == "relationships/pages":
            seen["t"] = sys_of(m)
        return finish(outcome="no_change")

    fake_llm.responder = r
    await app.relationships.run()
    assert "李明下周搬去北京" in seen["t"] and "内部交接" not in seen["t"]
    assert float(app.db.kv_get("relationships.watermark")) > 0


async def test_touched_skips_one_char_names(app, fake_llm):
    app.ws.write("memory/people/mom.md", "---\ndisplay_name: 妈\nsummary: 用户的妈妈\nrank: 1\n---\n# 妈\n\n## Facts\n- 老页全文标记\n")
    app.session_store.add_message("main", "user", "妈的，今天堵车")
    seen = {}

    def r(m, role, t):
        if step_of(m) == "relationships/pages":
            seen["t"] = sys_of(m)
        return finish(outcome="no_change")

    fake_llm.responder = r
    await app.relationships.run()
    assert "老页全文标记" not in seen["t"]


async def test_forget_removes_page_and_blocks_rewrite(app, fake_llm):
    app.session_store.add_message("main", "user", "我室友李明周六约我打球")
    fake_llm.responder = lambda m, role, t: (finish(people=[PAGE], groups=[]) if step_of(m) == "relationships/pages" else
                                             PASS if step_of(m).startswith("relationships/verify") else finish(outcome="no_change"))
    await app.relationships.run()
    app.ws.write("memory/groups/ball.md", "---\ndisplay_name: 球友\nsummary: 打球\nrank: 1\n---\n# 球友\n\n## Members\n- [李明](../people/li-ming.md)：组织者\n- 王五：后卫\n")
    res = app.relationships.forget(slugs=["li-ming"])
    assert res["removed"] == 1 and not (app.ws.root / "memory/people/li-ming.md").exists()
    grp = app.ws.read("memory/groups/ball.md")
    assert "李明" not in grp and "不记录" not in grp and "- 王五：后卫" in grp and "组织者" not in grp
    f = app.relationships._forgotten()  # 已忘人名单并进禁用表 forget_block，存原名
    assert name_key("李明") in f and name_key("明") not in f and "李明" in app.forget.blocked()["terms"]
    # 换了 slug 也挡住
    app.session_store.add_message("main", "user", "李明又约我了")
    fake_llm.responder = lambda m, role, t: (finish(people=[{**PAGE, "slug": "liming"}], groups=[]) if step_of(m) == "relationships/pages" else
                                             PASS if step_of(m).startswith("relationships/verify") else finish(outcome="no_change"))
    out = await app.relationships.run()
    assert out["pages"] == [] and not (app.ws.root / "memory/people/liming.md").exists()


async def test_people_get_and_forget_rpc(app, fake_llm):
    app.ws.write("memory/people/li-ming.md", "---\ndisplay_name: 李明\nsummary: 室友\nrank: 1\n---\n# 李明\n\n## Facts\n- 住上海\n")
    from pam.entry.muse_rpc import routes as muse_routes
    from rpc_util import fns

    class R:
        pass

    rpc = R()
    rpc.app = app
    ms = fns(muse_routes(rpc.app, None))
    page = (await ms["people.get"]({"kind": "person", "slug": "li-ming"}, None))["page"]
    assert page["sections"]["facts"] == "- 住上海" and page["meta"]["display_name"] == "李明"
    app.ws.write("memory/people/wang.md", "---\nnickname: 老王\nrank: 2\n---\n## Facts\n")
    app.ws.write("memory/people/zhao.md", "---\nrank: 3\n---\n## Facts\n")
    names = {r["slug"]: r["display_name"] for r in (await ms["people.index"]({}, None))["roster"]}
    assert names == {"li-ming": "李明", "wang": "老王", "zhao": ""}  # 名单不露 slug（memory-ui），没名字给空
    assert (await ms["people.forget"]({"kind": "person", "slug": "li-ming"}, None))["removed"] == 1
    with pytest.raises(KeyError):
        await ms["people.forget"]({"kind": "person", "slug": "li-ming"}, None)


async def test_index_injects_head_rows_only(app, fake_llm):
    """人物索引只注入头部 index.people_head 条（policy 默认 8），其余给「还有 N 条」；不再按常驻总预算减条或整份省略。"""
    app.modules.set("relationships", True)  # 人物索引归 relationships（默认关）
    rows = "\n".join(f"- [人{i}](p{i}.md)：摘要摘要摘要摘要摘要摘要{i}" for i in range(30))
    app.ws.write(PEOPLE_INDEX, "# 人物索引（按亲近度）\n\n" + rows + "\n")
    for name in ("SOUL.md", "IDENTITY.md", "USER.md", "MEMORY.md", "HEARTBEAT.md", "AGENTS.md", "TOOLS.md"):
        app.ws.write(name, "")
    txt = app.agent.prompt.runtime_files()
    assert f'<file path="{PEOPLE_INDEX}">' in txt and "人7" in txt and "人8" not in txt and "还有 22 条" in txt


@pytest.mark.cfg(language="en")
async def test_index_title_localized(app, fake_llm):
    app.ws.write("memory/people/li-ming.md", "---\ndisplay_name: Li Ming\nsummary: roommate\nrank: 1\n---\n# Li Ming\n")
    app.relationships.render_indexes()
    assert app.ws.read(PEOPLE_INDEX).startswith("# People (by closeness)") and "- [Li Ming](li-ming.md): roommate" in app.ws.read(PEOPLE_INDEX)


async def test_forget_person_rpc_also_clears_memory_but_group_does_not(app, fake_llm):
    """people.forget：人连带清 MEMORY.md 等（forget.execute）；圈子只删圈子页，不拿圈子名扫记忆。"""
    from pam.entry.muse_rpc import routes as muse_routes
    from rpc_util import fns

    app.ws.write("memory/people/li-ming.md", "---\ndisplay_name: 李明\nnickname: 老李\nsummary: 室友\nrank: 1\n---\n# 李明\n")
    app.ws.write("memory/groups/colleagues.md", "---\ndisplay_name: 同事\nsummary: 公司\nrank: 1\n---\n# 同事\n")
    app.ws.write("MEMORY.md", "# 长期记忆\n\n- 李明是用户的大学室友\n- 老李爱打球\n- 用户和同事周五聚餐\n")

    class R:
        pass

    rpc = R()
    rpc.app = app
    ms = fns(muse_routes(rpc.app, None))
    out = await ms["people.forget"]({"kind": "person", "slug": "li-ming"}, None)
    mem = app.ws.read("MEMORY.md")
    assert out["removed"] == 1 and "李明" not in mem and "老李" not in mem and "同事周五聚餐" in mem and out["verified_clean"]
    out = await ms["people.forget"]({"kind": "group", "slug": "colleagues"}, None)
    assert out["removed"] == 1 and "cleared" not in out and "同事周五聚餐" in app.ws.read("MEMORY.md")


async def test_exec_cannot_write_people_pages_or_builtin_skills(app, fake_llm):
    app.ws.write("memory/people/li-ming.md", "---\ndisplay_name: 李明\nsummary: 室友\nrank: 1\n---\n# 李明\n")
    before = app.ws.read("skills/goals/SKILL.md")
    fake_llm.push(tool_call("exec.run", command="echo x > memory/people/li-ming.md && echo y > memory/people/new.md && echo z >> skills/goals/SKILL.md"), "好")
    r = await app.agent.run_turn("记一下", session_id="main")
    assert "protected_restored" in r["tool_calls"][0]["content"]
    assert "室友" in app.ws.read("memory/people/li-ming.md") and not (app.ws.root / "memory/people/new.md").exists()
    assert app.ws.read("skills/goals/SKILL.md") == before


async def test_require_user_window_full_still_advances(app, fake_llm):
    override(app, "[window]\nrequire_user_message = true\nmax_messages = 2\n")
    for i in range(3):
        app.session_store.add_message("main", "assistant", f"定时任务结果 {i}")
    assert (await app.relationships.run())["outcome"] == "no_new_signal"
    assert float(app.db.kv_get("relationships.watermark") or 0) > 0  # 取满一批还没有用户消息：推进，不卡住


async def test_watermark_not_advanced_when_apply_fails(app, fake_llm, monkeypatch):
    app.session_store.add_message("main", "user", "我室友李明周六约我打球")
    fake_llm.responder = lambda m, role, t: (finish(people=[PAGE], groups=[]) if step_of(m) == "relationships/pages" else
                                             PASS if step_of(m).startswith("relationships/verify") else finish(outcome="no_change"))

    def boom(*a, **k):
        raise OSError("disk")

    monkeypatch.setattr(app.relationships, "_apply", boom)
    with pytest.raises(OSError):
        await app.relationships.run()
    assert float(app.db.kv_get("relationships.watermark") or 0) == 0


async def test_merge_without_target_page_keeps_source(app, fake_llm):
    app.ws.write("memory/people/li-ming.md", "---\ndisplay_name: 李明\nsummary: 室友\nrank: 1\n---\n# 李明\n\n## Facts\n- 住上海\n")
    app.ws.write("memory/people/lao-li.md", "---\ndisplay_name: 老李\nsummary: 球友\nrank: 2\n---\n# 老李\n\n## Facts\n- 打后卫\n")
    app.session_store.add_message("main", "user", "老李就是李明")
    src = {"slug": "lao-li", "display_name": "老李", "summary": "球友", "evidence": ["msg:x"], "merge_into": "li-ming"}
    fake_llm.responder = lambda m, role, t: (finish(people=[src], groups=[]) if step_of(m) in ("relationships/pages", "relationships/repair_pages") else
                                             PASS if step_of(m).startswith("relationships/verify") else finish(outcome="no_change"))
    await app.relationships.run()
    assert (app.ws.root / "memory/people/lao-li.md").exists()  # 目标页没一起交：源页不删


def _ms(app):
    from pam.entry.muse_rpc import routes as muse_routes
    from rpc_util import fns

    class R:
        pass

    rpc = R()
    rpc.app = app
    return fns(muse_routes(rpc.app, None))


def _person(app, slug, name, summary="", nick="", first=""):
    extra = (f"nickname: {nick}\n" if nick else "") + (f"first_name: {first}\n" if first else "")
    app.ws.write(f"memory/people/{slug}.md", f"---\ndisplay_name: {name}\n{extra}summary: {summary or name}\nrank: 1\n---\n# {name}\n")


@pytest.mark.cfg(language="en")
async def test_forget_person_matches_whole_words_and_spares_longer_names(app, fake_llm):
    """审查 #1：忘掉 Ann 不连带 Joanne / Anna 的页和含 annual / channel 的行；忘掉李明不连带李明华。"""
    _person(app, "ann", "Ann")
    _person(app, "joanne", "Joanne")
    _person(app, "anna", "Anna")
    app.ws.write("MEMORY.md", "# Memory\n\n- Ann moved to Boston\n- Annual review in March\n- Likes the cooking channel\n- Ann's cat is Momo\n")
    out = await _ms(app)["people.forget"]({"kind": "person", "slug": "ann"}, None)
    mem = app.ws.read("MEMORY.md")
    assert out["removed"] == 1 and out["verified_clean"] and "Ann moved" not in mem and "Momo" not in mem
    assert "Annual review" in mem and "cooking channel" in mem
    assert {r["slug"] for r in app.relationships.roster()} == {"joanne", "anna"}


async def test_forget_li_ming_keeps_li_minghua_and_can_rebuild_her(app, fake_llm):
    _person(app, "li-ming", "李明")
    _person(app, "li-minghua", "李明华")
    app.ws.write("MEMORY.md", "# 长期记忆\n\n- 李明是大学室友\n- 李明华是用户的表姐\n")
    out = await _ms(app)["people.forget"]({"kind": "person", "slug": "li-ming"}, None)
    mem = app.ws.read("MEMORY.md")
    assert out["removed"] == 1 and "大学室友" not in mem and "李明华是用户的表姐" in mem
    assert (app.ws.root / "memory/people/li-minghua.md").exists()
    assert not app.relationships._is_forgotten({"kind": "person", "slug": "li-minghua-2", "display_name": "李明华"}, app.relationships._forgotten())


async def test_forget_clears_other_pages_summary_and_index(app, fake_llm):
    """审查 #2：别的页 summary 写着“李明的女朋友”，忘掉李明后 summary 和 INDEX.md 都不再有他。"""
    _person(app, "li-ming", "李明")
    _person(app, "xiao-hong", "小红", summary="李明的女朋友")
    app.relationships.render_indexes()
    out = await _ms(app)["people.forget"]({"kind": "person", "slug": "li-ming"}, None)
    assert out["verified_clean"] and "李明" not in app.ws.read("memory/people/xiao-hong.md") and "李明" not in app.ws.read(PEOPLE_INDEX)
    assert "小红" in app.ws.read(PEOPLE_INDEX)


async def test_forget_list_is_per_kind_and_skips_shared_short_names(app, fake_llm):
    """审查 #3：名（first_name）、一个字的昵称不进遗忘清单；圈子名不挡同名的人；名单上还有人叫这个名字的成员行不删。"""
    _person(app, "mike-chen", "Mike Chen", nick="妈", first="Mike")
    _person(app, "mike-wang", "Mike Wang", first="Mike")
    app.ws.write("memory/groups/team.md", "---\ndisplay_name: 同事\nsummary: 公司\nrank: 1\n---\n# 同事\n\n## Members\n"
                 "- [Mike Chen](../people/mike-chen.md)：组长\n- Mike：后端\n")
    out = await _ms(app)["people.forget"]({"kind": "person", "slug": "mike-chen"}, None)
    assert out["removed"] == 1 and out["partial"] and not out["verified_clean"]  # Mike 别人也叫，不拿去扫
    grp = app.ws.read("memory/groups/team.md")
    assert "Mike Chen" not in grp and "- Mike：后端" in grp
    f = app.relationships._forgotten()
    assert name_key("Mike") not in f and name_key("妈") not in f
    assert not app.relationships._is_forgotten({"kind": "person", "slug": "mike-li", "display_name": "Mike Li", "first_name": "Mike"}, f)
    await _ms(app)["people.forget"]({"kind": "group", "slug": "team"}, None)
    f = app.relationships._forgotten()
    assert app.relationships._is_forgotten({"kind": "group", "slug": "work", "display_name": "同事"}, f)  # 人和圈子不再分开存：同名的人也挡


@pytest.mark.cfg(language="en")
async def test_en_prompts_use_en_user_label(app, fake_llm):
    """审查 #9：en 实例 transcript 标 user，提示里“只有标为…的行”也写 user。"""
    app.session_store.add_message("main", "user", "My sister Amy is visiting")
    seen = {}

    def r(m, role, t):
        if step_of(m) == "relationships/pages":
            seen["t"] = sys_of(m)
        return finish(outcome="no_change")
    fake_llm.responder = r
    await app.relationships.run()
    assert '标为"user"' in seen["t"] and '标为"用户"' not in seen["t"] and " user 20" in seen["t"]


# ---------- 人多的时候：名单带上按圈子分组、按最近来往排用的事实 ----------
async def test_index_carries_circles_and_last_contact_facts(app):
    """people.index 的名单：人在哪些圈子里看圈子页成员行链到谁；最近一次来往看页上「最近一次联系」那一行，没写就是这页上次更新的日期。都是页上现成的，不调模型。"""
    from pam.entry.muse_rpc import routes as muse_routes
    from rpc_util import fns
    from pam.mem.relationships import last_contact, member_slugs

    w = app.ws.write
    w("memory/people/li-ming.md", "---\ndisplay_name: 李明\nsummary: 室友\nrank: 1\nupdated: 2026-03-09\n---\n# 李明\n\n## Facts\n- 住上海\n- 最近一次联系：2026-03-02，约了打球\n")
    w("memory/people/wang-fang.md", "---\ndisplay_name: 王芳\nrank: 2\nupdated: 2026-02-01\n---\n# 王芳\n\n## Facts\n- 最近一次联系：3 月 5 日，一起吃饭\n")
    w("memory/people/zhao.md", "---\ndisplay_name: 赵磊\nrank: 3\nupdated: 2026-01-15\n---\n# 赵磊\n\n## Facts\n")
    w("memory/groups/ball.md", "---\ndisplay_name: 球友\nrank: 1\nupdated: 2026-01-01\n---\n# 球友\n\n## Members\n"
      "- [李明](../people/li-ming.md)：组织的人\n- [王芳](../people/wang-fang.md)\n- 老陈：偶尔来\n- [走了的人](../people/gone.md)\n")
    w("memory/groups/empty.md", "---\ndisplay_name: 读书会\nrank: 2\nupdated: 2026-02-20\n---\n# 读书会\n\n## Members\n")

    class R:
        pass

    rpc = R()
    rpc.app = app
    rows = {(r["kind"], r["slug"]): r for r in (await fns(muse_routes(rpc.app, None))["people.index"]({}, None))["roster"]}
    assert rows[("person", "li-ming")]["groups"] == ["ball"] and rows[("person", "li-ming")]["last_at"] == "2026-03-02"
    assert rows[("person", "wang-fang")]["last_at"] == "2026-02-01"  # 没写年份的日期不猜：用这页上次更新的日期
    assert rows[("person", "zhao")]["groups"] == [] and rows[("person", "zhao")]["last_at"] == "2026-01-15"
    ball = rows[("group", "ball")]
    assert ball["members"] == ["li-ming", "wang-fang"] and ball["size"] == 4 and ball["last_at"] == "2026-03-02"  # 链到没有页的人不算成员页；行数照实数
    assert rows[("group", "empty")]["members"] == [] and rows[("group", "empty")]["size"] == 0 and rows[("group", "empty")]["last_at"] == "2026-02-20"
    assert "groups" not in app.relationships.roster()[0]  # 管线自己用的名单不带这些
    assert member_slugs("- [甲](../people/a.md)\n- [甲](../people/a.md)\n- 乙") == ["a"]
    assert last_contact("- Last contact: 2025/12/31, call\n- 最近一次联系：2026年1月2日，见面") == "2026-01-02" and last_contact("- 生日：2026-05-01") == ""
