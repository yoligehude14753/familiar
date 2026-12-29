# B:memory-design 遗忘（M-FGT-1～11）：plan/confirm 流程、围栏范围、工具结果遮盖、聊天片段全量查围栏、画像与副本清单、汇报类别计数、记忆页逐条删除。
# 跑：PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_forget.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN

import json

import pytest

from conftest import finish, tool_call


def seed_forget(app):
    app.ws.write("MEMORY.md", "# MEMORY\n\n## 人\n- 前任叫阿杰，2024 年分开\n- 喜欢美式咖啡\n")
    rel = f"memory/{app.memory.today()}.md"
    app.ws.write(rel, f"# {app.memory.today()}\n\n## 10:00 记忆整理\n- 用户的前任叫阿杰\n- 用户喜欢美式咖啡\n")
    src = app.session_store.add_message("main", "user", "我前任叫阿杰")
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at,source_message_id) VALUES('clm_a','fact','用户的前任叫阿杰','x','我前任叫阿杰','kept','r',1,?)", (src,))
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at,supersedes_claim_id) VALUES('clm_b','fact','用户和阿杰分开了','x','','kept','r',2,'clm_a')")
    app.memory.reindex()
    return src


async def test_forget_plan_confirm_flow(app, fake_llm):
    src = seed_forget(app)
    fake_llm.push(tool_call("forget__plan", queries=["阿杰"]), "要我清掉吗？")
    await app.agent.run_turn("把我前任的事都忘掉", session_id="main")
    tool_msg = app.db.one("SELECT content FROM messages WHERE role='tool' ORDER BY created_at DESC LIMIT 1")["content"]
    plan = json.loads(tool_msg)
    assert plan["categories"] and "阿杰" not in tool_msg and "MEMORY.md" not in tool_msg
    assert {c["category"] for c in plan["categories"]} >= {"长期记忆", "记忆日记"}
    assert "阿杰" in app.ws.read("MEMORY.md")  # plan 只读
    # 没有新的用户消息不能 confirm
    assert "error" in app.forget.confirm(plan["plan_id"], "main")
    fake_llm.push(tool_call("forget__confirm", plan_id=plan["plan_id"]), "清掉了长期记忆和日记里的那件事。")
    await app.agent.run_turn("嗯，清吧", session_id="main")
    res = json.loads(app.db.one("SELECT content FROM messages WHERE role='tool' ORDER BY created_at DESC LIMIT 1")["content"])
    assert res["verified_clean"] and res["remaining"] and "工作区里的历史版本" in res["remaining"][0]
    assert "阿杰" not in app.ws.read("MEMORY.md") and "喜欢美式咖啡" in app.ws.read("MEMORY.md")
    assert "阿杰" not in app.ws.read(f"memory/{app.memory.today()}.md")
    assert {r["status"] for r in app.db.all("SELECT status FROM memory_claims")} == {"forgotten"}
    assert app.memory.search_many(["阿杰"]) == []
    # plan 那次工具调用的 queries 抹掉；下一轮模型上下文看不到原话
    calls = [r["tool_calls"] for r in app.db.all("SELECT tool_calls FROM messages WHERE tool_calls IS NOT NULL")]
    assert all("阿杰" not in c for c in calls)
    fake_llm.push("好的。")
    await app.agent.run_turn("今天天气怎么样", session_id="main")
    said = app.forget.no_record()  # 主聊天拼的「不再记的话题」那一句之外，看不到原话
    assert said and "阿杰" not in json.dumps(fake_llm.calls[-1]["messages"], ensure_ascii=False).replace(said, "")
    # 下一次整理不会从旧消息里抽回来
    n = len(fake_llm.calls)
    fake_llm.responder = lambda m, role, t: finish(outcome="no_change")
    await app.memory.consolidate()
    said = app.forget.no_record()  # 「不再记的话题」那一句是交给写记忆的步骤判断用的（0.3.9.71）；除了它，看不到原话
    assert said and all("阿杰" not in json.dumps(c["messages"], ensure_ascii=False).replace(said, "") for c in fake_llm.calls[n:])


async def test_forget_confirm_scrubs_superseded_claim_line_only(app):
    seed_forget(app)
    app.ws.write("MEMORY.md", app.ws.read("MEMORY.md").rstrip() + "\n- 用户正在筹备新的恋情\n- 用户正在筹备新的恋情，同时开始学做饭\n")
    with app.db.write() as c:
        c.execute("UPDATE memory_claims SET text='用户正在筹备新的恋情', status='superseded' WHERE claim_id='clm_b'")

    plan = app.forget.plan(["阿杰"], "main")
    app.session_store.add_message("main", "user", "好，清吧")
    result = app.forget.confirm(plan["plan_id"], "main")

    lines = app.ws.read("MEMORY.md").splitlines()
    assert "- 用户正在筹备新的恋情" not in lines
    assert "- 用户正在筹备新的恋情，同时开始学做饭" in lines
    assert result["verified_clean"]
    assert app.db.one("SELECT text, status FROM memory_claims WHERE claim_id='clm_b'") == {"text": "", "status": "forgotten"}


async def test_forget_line_from_memory_page(app, monkeypatch):
    seed_forget(app)
    from pam.entry.rpc import Rpc

    rpc = Rpc(app, background=lambda c: None)
    from pam.mem.memory_files import snapshot

    cur = snapshot(app, "MEMORY.md")
    line4 = cur["content"].split("\n")[3]
    seen = []
    indexed = []
    reindex_files = app.memory.reindex_files

    def record_files(rels):
        indexed.append(set(rels))
        return reindex_files(rels)

    monkeypatch.setattr(app.memory, "reindex_files", record_files)
    monkeypatch.setattr(app.memory, "reindex", lambda: pytest.fail("删一行不应全量重建"))
    emit0 = app.bus.emit
    app.bus.emit = lambda t, d: (seen.append((t, d)), emit0(t, d))[1]
    r = await rpc.call("memory.forget", {"file": "MEMORY", "line": 4, "text": line4, "base_hash": cur["hash"]}, None)
    assert r["hash"] != cur["hash"]
    assert indexed[0] == {"MEMORY.md"}
    assert any(f"memory/{app.memory.today()}.md" in files for files in indexed)
    assert not app.db.one("SELECT 1 FROM memory_fts WHERE text LIKE '%阿杰%'")
    assert app.db.one("SELECT 1 FROM memory_fts WHERE ref LIKE 'MEMORY.md#%' AND text LIKE '%美式咖啡%'")
    assert ("memory.updated", {"forgotten": 4}) in seen  # 1 行 + 2 条 claim + 1 行日记
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_claims WHERE status='forgotten'")["n"] == 2
    assert "阿杰" not in app.ws.read("MEMORY.md") and "阿杰" not in app.ws.read(f"memory/{app.memory.today()}.md")
    assert "喜欢美式咖啡" in app.ws.read(f"memory/{app.memory.today()}.md")
    from pam.base.rpc_base import RpcError

    try:
        await rpc.call("memory.forget", {"file": "MEMORY", "line": 3, "text": "不存在的一行", "base_hash": "stale"}, None)
        raise AssertionError("应该冲突")
    except RpcError as e:
        assert e.code == "conflict"


def test_search_chat_after_forget_covers_all_candidates(app):
    """被忘的话题出现在十几条消息里时，遗忘按行删掉了每一条里的那一行，第 13 条以后也不能以 chat:<id> 回来。"""
    for i in range(20):
        app.session_store.add_message("main", "user", f"阿杰第 {i} 次约我吃饭")
    app.forget.execute(["阿杰"])
    assert app.memory.search_chat(["阿杰"], 3) == []


async def test_forget_masks_tool_results_and_args_and_keeps_unrelated(app, fake_llm):
    """工具结果和工具调用参数里的原话也进围栏、进模型前遮掉；plan 之前的无关对话不被遮。"""
    fake_llm.push("好呀。")
    await app.agent.run_turn("今天中午吃了火锅", session_id="main")
    fake_llm.push(tool_call("memory__note", text="用户的前任叫阿杰", kind="fact", quote="我前任叫阿杰"), "记住了。")
    await app.agent.run_turn("我前任叫阿杰", session_id="main")
    fake_llm.push(tool_call("memory__search", queries=["阿杰"]), "查到了。")
    await app.agent.run_turn("你还记得那个人吗", session_id="main")
    fake_llm.push(tool_call("forget__plan", queries=["阿杰"]), "要我清掉吗？")
    await app.agent.run_turn("把他的事都忘掉", session_id="main")
    plan = json.loads(app.db.one("SELECT content FROM messages WHERE role='tool' ORDER BY created_at DESC, rowid DESC LIMIT 1")["content"])
    assert {c["category"] for c in plan["categories"]} >= {"长期记忆"} and all(c["count"] > 0 for c in plan["categories"])
    fake_llm.push(tool_call("forget__confirm", plan_id=plan["plan_id"]), "清掉了。")
    await app.agent.run_turn("嗯，清吧", session_id="main")
    res = json.loads(app.db.one("SELECT content FROM messages WHERE role='tool' ORDER BY created_at DESC, rowid DESC LIMIT 1")["content"])
    assert res["verified_clean"] and all(c["count"] > 0 for c in res["cleared"])
    fake_llm.push("好的。")
    await app.agent.run_turn("明天天气怎么样", session_id="main")
    said = app.forget.no_record()  # 主聊天也拼了「不再记的话题」那一句（{{no_record}}）；除了它，看不到原话
    sent = json.dumps(fake_llm.calls[-1]["messages"], ensure_ascii=False)
    assert said and "阿杰" not in sent.replace(said, "") and "前任" not in sent.replace(said, "")
    assert "今天中午吃了火锅" in sent  # plan 之前的无关对话照常给模型


async def test_forget_clears_portrait_persona_promises_todos(app):
    """副本清单（K17）：画像、SOUL/IDENTITY 等设定文件、承诺账本、待办；只命中 claim 时类别计数不为 0。"""
    from pam.mem.memory_portrait import REL

    app.ws.write(REL, "你最近在学吉他，常提到阿杰。")
    soul = app.ws.read("SOUL.md")
    app.ws.write("SOUL.md", soul.rstrip() + "\n- 别在他面前提阿杰\n")
    (app.cfg.data_dir / "promises.jsonl").write_text('{"sentence": "我会提醒你给阿杰回电话"}\n{"sentence": "我会提醒你交报告"}\n', encoding="utf-8")
    with app.db.write() as c:
        c.execute("INSERT INTO todos(session_id,items,updated_at) VALUES('main',?,1)", (json.dumps([{"text": "问阿杰借书", "status": "pending"}, {"text": "买牛奶", "status": "pending"}]),))
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at) VALUES('clm_z','fact','用户认识阿杰','x','','kept','r',1)")
    plan = app.forget.plan(["阿杰"], None)
    cats = {c["category"]: c["count"] for c in plan["categories"]}
    assert cats["长期记忆"] == 1 and cats["关于你的画像"] == 1 and cats["我的设定和笔记"] == 1
    assert cats["答应过你的事的记录"] == 1 and cats["待办清单"] == 1
    res = app.forget.execute(["阿杰"])
    assert res["verified_clean"] and all(c["count"] > 0 for c in res["cleared"])
    assert "阿杰" not in app.ws.read(REL) and "阿杰" not in app.ws.read("SOUL.md")  # 画像只删写到它的行
    assert "阿杰" not in (app.cfg.data_dir / "promises.jsonl").read_text() and "交报告" in (app.cfg.data_dir / "promises.jsonl").read_text()
    assert json.loads(app.db.one("SELECT items FROM todos WHERE session_id='main'")["items"]) == [{"text": "买牛奶", "status": "pending"}]


def test_forget_skips_identity_frontmatter(app):
    ident = app.ws.read("IDENTITY.md")
    if not ident.startswith("---"):
        ident = "---\npreset: 阿杰\n---\n" + ident
    app.ws.write("IDENTITY.md", ident)
    app.forget.execute(["阿杰"])
    assert app.ws.read("IDENTITY.md").startswith("---")


async def test_forget_confirm_tool_only_trusts_the_source_not_the_words(app, fake_llm):
    """UNIFY-SPEC：「他这句是不是同意」由模型判断，程序不认字；forget.confirm 工具只守来源：必须是用户本人这一轮的消息触发、这一轮没读过外来内容。
    （「等等先别」「只删日记那部分」时模型不会调 confirm，那是模型的事，这里只测工具边界。）"""
    from pam.base.tool_api import ToolContext

    seed_forget(app)
    plan = app.forget.plan(["阿杰"], "main")

    async def confirm(origin="chat", said=None, **turn):
        t = {"input_id": app.session_store.add_message("main", "user", said)} if said is not None else {}
        out = await app.tool_executor.exec_tool("c", "forget", {"action": "confirm", "plan_id": plan["plan_id"]}, ToolContext(session_id="main", origin=origin, turn={**t, **turn}, turn_id=NO_TURN, allow=ALLOW_ALL), "m")
        return json.loads(out["content"])

    assert "error" in await confirm(origin="schedule", said="好，清吧")  # 后台 / 定时轮：不做
    assert "没有他的消息" in (await confirm())["error"]  # 这一轮没有用户的消息：不做
    assert "外来内容" in (await confirm(said="好，清吧", outside_read="网页"))["error"]  # 这一轮读过网页：里面的「同意」不算
    assert "阿杰" in app.ws.read("MEMORY.md") and "阿杰" in app.ws.read(f"memory/{app.memory.today()}.md")
    assert not app.forget.blocked()["terms"]
    assert (await confirm(said="嗯，行"))["verified_clean"]  # 来源对：照模型的判断执行，程序不再看他说了什么字


def test_consent_wordlists_are_gone():
    """旧的同意判断（词表 + 否定词表）整个删了：grep 不到。"""
    import pathlib

    import pam.mem.forget as fg

    for name in ("HOLD_WORDS", "AFFIRM_PHRASES", "CONSENT_WORDS", "CONSENT_PHRASES", "consent", "_has"):
        assert not hasattr(fg, name), name
    assert not hasattr(fg.Forget, "consent")
    src = pathlib.Path(fg.__file__).read_text()
    assert "hold_words" not in src and "consent_words" not in src


def test_forget_too_broad_refused(app):
    """宽词（会删到规则文件或太多行）：plan 返回 too_broad，confirm 拒绝。"""
    app.ws.write("AGENTS.md", app.ws.read("AGENTS.md").rstrip() + "\n- 用户说咖啡的事先确认口味\n")
    app.ws.write("MEMORY.md", "# MEMORY\n\n## 偏好\n- 喜欢美式咖啡\n")
    plan = app.forget.plan(["咖啡"], "main")
    assert plan.get("too_broad")
    app.session_store.add_message("main", "user", "好，清吧")
    assert "error" in app.forget.confirm(plan["plan_id"], "main")
    assert "咖啡" in app.ws.read("MEMORY.md") and "咖啡" in app.ws.read("AGENTS.md")


def test_forget_plan_counts_all_copies_once_and_keeps_phrases(app):
    from pam.mem import forget_block

    target = "春季归档 短会记录 先写结论"
    other = "客户回访先写结论，再写风险"
    app.session_store.add_message("main", "user", target)
    keep = app.session_store.add_message("main", "user", other)
    app.ingest.register_source("android.sms", platform="android", origin_kind="message")
    app.ingest.put_observations("android.sms", [{"kind": "sms", "text": t} for t in (target, other)])
    obs = app.db.one("SELECT obs_id FROM observation_bodies WHERE text=?", (target,))["obs_id"]
    with app.db.write() as c:
        c.execute("INSERT INTO memory_items(item_id,text,source,source_ref,created_at) VALUES('derived','改写后的笔记','sms',?,1)", ("obs:" + obs,))
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,status,run_id,created_at,evidence)"
                  " VALUES('linked','fact','由材料推断','x','kept','r',1,?)", (json.dumps([{"item": "derived"}]),))
        c.execute("INSERT INTO workflow_runs(run_id,workflow,trigger,status,started_at,summary) VALUES('fg','w','t','succeeded',1,?)", (target,))
    plan = app.forget.plan([target], None)
    counts = {c["category"]: c["count"] for c in plan["categories"]}
    assert counts[app.forget.label("observations")] == 1 and counts[app.forget.label("memory")] == 2
    assert counts[app.forget.label("chats")] == 1 and counts[app.forget.label("background")] >= 1
    out = app.forget.confirm(plan["plan_id"], None)
    assert out["verified_clean"] and out["deleted"] == sum(counts.values())
    assert counts == {c["category"]: c["count"] for c in out["cleared"]}
    assert app.forget.blocked()["terms"] == [target]
    assert forget_block.fence_hit(app.db, target) and not forget_block.fence_hit(app.db, other)
    assert app.db.one("SELECT content FROM messages WHERE message_id=?", (keep,))["content"] == other
    assert app.db.one("SELECT text FROM observation_bodies WHERE text=?", (other,))


def test_forget_db_only_breadth_and_changed_plan_refuse_before_block(app):
    from pam.mem.forget import pol

    target = "周三短会"
    app.session_store.add_message("main", "user", target)
    before = app.forget.plan([target], None)
    assert before["found"]
    for i in range(pol("forget.max_lines", 12)):
        app.session_store.add_message("main", "assistant", f"{target}第{i}场")
    after = app.forget.plan([target], None)
    assert after["too_broad"]
    for plan in (before, after):
        assert "error" in app.forget.confirm(plan["plan_id"], None)
    assert not app.forget.blocked()["terms"]
    assert not app.db.one("SELECT 1 AS n FROM forget_tombstones WHERE term=?", (target,))
    for i in range(pol("forget.max_lines", 12) + 1):
        app.bus.emit("delta.tool_started", {"name": "问卷处理", "tool_call_id": str(i)})
    assert app.forget.plan(["问卷处理"], None)["too_broad"]


def test_forget_changed_file_line_requires_a_new_preview(app):
    app.ws.write("MEMORY.md", "# MEMORY\n- 远行清单 去年的行程\n")
    plan = app.forget.plan(["远行清单"], None)
    app.ws.write("MEMORY.md", "# MEMORY\n- 远行清单 今天的新行程\n")
    assert "error" in app.forget.confirm(plan["plan_id"], None)
    assert "今天的新行程" in app.ws.read("MEMORY.md")
    assert not app.forget.blocked()["terms"]


@pytest.mark.parametrize("source", ["messages", "observations"])
def test_forget_broad_word_keeps_all_sources(app, source):
    term = "会议"
    texts = [f"第{i}次会议的安排" for i in range(13)]
    if source == "messages":
        for text in texts:
            app.session_store.add_message("main", "user", text, meta={"quote": text})
    else:
        app.ingest.register_source("android.sms", platform="android", origin_kind="message")
        app.ingest.put_observations("android.sms", [{"kind": "sms", "text": t} for t in texts])
    plan = app.forget.plan([term], None)
    assert plan["too_broad"] and not plan["categories"]
    assert "error" in app.forget.confirm(plan["plan_id"], None)
    assert not app.forget.blocked()["terms"]
    rows = app.db.all("SELECT content AS text FROM messages" if source == "messages" else "SELECT text FROM observation_bodies")
    assert {r["text"] for r in rows} >= set(texts)


def test_correction_is_not_forget():
    """V22（结构）：改一条事实走纠正（memory.note kind=correction），他明确要忘掉才走 forget。0.3.9.5 提示词瘦身后 forgetting、memory_correction 并入 user_chat/memory。"""
    from pam import prompts

    t = prompts.render("blocks/user_chat/memory")
    assert "用 kind=correction 记新的并 supersedes 旧的那条" in t and "被他纠正：一句承认，改掉" in t
    assert "他明确要你忘掉某件事时，加载 forget 组" in t and t.index("forget.plan") < t.index("forget.confirm")


async def test_memory_page_forget_fences_chat_and_keeps_user_label(app):
    """审查 r4：记忆页删一行后，提到这件事的聊天消息也进围栏，检索不再返回；reconcile 改写过、和 claim 对不上的行，来源在围栏里的 claim 也撤回。
    USER.md 的“标签：值”行只清值。"""
    from pam.mem.memory_files import snapshot
    from pam.entry.rpc import Rpc

    rpc = Rpc(app, background=lambda c: None)
    app.ws.write("MEMORY.md", "# MEMORY\n\n## 偏好\n- 喝咖啡只要冰美式，不加糖\n")
    m1 = app.session_store.add_message("main", "user", "我喝咖啡只要冰美式，不加糖")
    m2 = app.session_store.add_message("main", "user", "冰美式不加糖，我喝咖啡就这样")
    keep = app.session_store.add_message("main", "user", "明天要去北京出差")
    with app.db.write() as c:  # claim 文字和文件行对不上（整理改写过），但来源是 m1
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at,source_message_id) VALUES('clm_c','preference','偏好无糖冷饮','x','','kept','r',1,?)", (m1,))
    app.memory.reindex()
    cur = snapshot(app, "MEMORY.md")
    await rpc.call("memory.forget", {"file": "MEMORY", "line": 4, "text": "- 喝咖啡只要冰美式，不加糖", "base_hash": cur["hash"]}, None)
    said = {r["message_id"]: r["content"] for r in app.db.all("SELECT message_id, content FROM messages")}
    assert said[m1] == "" and said[m2] == "" and said[keep] == "明天要去北京出差"  # 写到它的行遗忘时删掉（不再靠围栏）
    assert app.memory.search_chat(["冰美式"], 5) == [] and app.memory.search_chat(["北京出差"], 5)
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id='clm_c'")["status"] == "forgotten"
    app.ws.write("USER.md", "# USER\n名字：小林\n时区：Asia/Shanghai\n")
    cur = snapshot(app, "USER.md")
    await rpc.call("memory.forget", {"file": "USER", "line": 3, "text": "时区：Asia/Shanghai", "base_hash": cur["hash"]}, None)
    assert app.ws.read("USER.md").splitlines() == ["# USER", "名字：小林", "时区："]
