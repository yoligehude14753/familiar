# C1'-4 冷启动：studying 的可研究主题（模型读画像条目判断，输入没变不重复调）、没东西学不调模型；每日两问（问不问、问什么由投递回合的模型定，程序只给事实）、回答写 origin=user_said；
# 设计：pam-muse-ref product/FAMILIAR-C0-C1-理解用户与主动产出设计 §4.4、§5.2。
# 跑：cd core && uv run pytest tests/test_coldstart.py -q
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from conftest import finish, step_of
from pam.initiative import proactive_settings as ps
from pam.initiative import restraint
from pam.store.db import now
from pam.store.events import DELTA_TURN_DONE, DEVICES_UPDATED

GUITAR = ["- 最近在学吉他，每周练三次", "- 想买一把民谣吉他", "- 周末喜欢弹吉他放松"]


def _memory(app, lines: list[str]) -> None:
    app.ws.write("MEMORY.md", "# MEMORY\n\n## 近况\n" + "\n".join(lines) + "\n\n## 偏好\n\n## 长期事实\n\n## 进行中\n\n## 边界\n")


def _ensure_c0_cols(app) -> None:
    """C0-1 迁移加的 origin / hypothesis 列；那个包还没合时这里补上，模拟合入后的库。"""
    cols = {r["name"] for r in app.db.all("PRAGMA table_info(memory_claims)")}
    with app.db.write() as c:
        if "origin" not in cols:
            c.execute("ALTER TABLE memory_claims ADD COLUMN origin TEXT")
        if "hypothesis" not in cols:
            c.execute("ALTER TABLE memory_claims ADD COLUMN hypothesis INTEGER NOT NULL DEFAULT 0")


def _claim(app, cid: str, text: str, status: str = "kept", **extra) -> None:
    cols = ["claim_id", "kind", "text", "status", "created_at", *extra]
    with app.db.write() as c:
        c.execute(f"INSERT INTO memory_claims({','.join(cols)}) VALUES({','.join('?' * len(cols))})", (cid, "state", text, status, now(), *extra.values()))


# ---------- studying：可研究主题 ----------
STUDY_OK = dict(note_md="## 发现\n入门琴选单板", keyword_variants=["吉他", "入门"], evidence_delta="入门琴怎么选", briefing_disposition="create", briefing_reason="新",
                review_on="2999-01-01")


def _topics(entries=(1,), title="吉他", why="他在学，也想买琴"):
    return finish(topics=[{"title": title, "entries": list(entries), "why": why}])


async def test_topic_judged_by_model_is_studied_without_goal(app, fake_llm):
    # G-10：他有哪些值得研究的兴趣由模型读画像条目判断；不再要「同一个词出现在 3 条里」，不靠停用词表切词
    o = app.cfg.data_dir / "design" / "policies" / "self_improvement.toml"
    o.parent.mkdir(parents=True, exist_ok=True)  # 旧的线上覆盖还留着被删的键：不报错、也不起作用
    o.write_text('[studying]\ntopic_min_mentions = 9\ntopic_max = 0\ntopic_stop_terms = ["吉他"]\ntopic_glue_chars = "吉"\ntopic_lead_chars = "吉"\n')
    _memory(app, ["- 想买一把民谣吉他", "- 在做一个推荐系统项目"])  # 只提过一次的事也可以是主题
    app.goals.create("练好口语", "")
    seen, asked = [], {}

    def r(m, role, t):
        st = step_of(m)
        seen.append(st)
        s = m[0]["content"]
        if st == "studying/topics":
            asked["task"] = s
            return finish(topics=[{"title": "吉他", "entries": [1], "why": "他想买琴"}, {"title": "编出来的", "entries": [9], "why": "x"}])
        if st.startswith("studying/study_") and "# 主题：" not in s:  # 他建的那个目标照学
            return finish(**{**STUDY_OK, "briefing_disposition": "no_material_change"})
        if st.startswith("studying/study_"):
            assert "# 主题：吉他" in s and "不是他建的目标" in s and "- 想买一把民谣吉他" in s and "他想买琴" in s and "- 在做一个推荐系统项目" not in s
            return finish(**STUDY_OK)
        if st.startswith("studying/push"):
            return finish(muted_id="", button="看一眼")
        if st.startswith("studying/write_brief"):
            return finish(title="入门吉他怎么选", letter_md="单板入门更耐弹。", delivery_message="我查了入门吉他怎么选。")
        if st.startswith("studying/verify_brief"):
            return finish(verdict="pass")
        raise AssertionError(st)

    fake_llm.responder = r
    res = await app.studying.run(trigger="scheduled")
    t = asked["task"]
    assert "1. 想买一把民谣吉他" in t and "2. 在做一个推荐系统项目" in t and "- 练好口语" in t  # 事实：条目、他已有的目标
    assert "已经在学的主题：\n（无）" in t and "他说过不要的：\n（无）" in t  # 没有的照实写没有
    assert res["outcome"] == "studied" and any(n.startswith("topics/吉他/agent_notes/") for n in res["notes"])
    assert app.studying.learning("topic:吉他")["studies"] == 1 and not app.studying.learning("topic:编出来的")  # 引的条目不存在：不要
    n = len(fake_llm.calls)
    again = await app.studying.run(trigger="scheduled")  # 刚学过、没到复习：只为「已经在学的主题」变了再认一次主题，不重学
    assert again["outcome"] == "nothing_due" and seen.count("studying/topics") == 2 and len(fake_llm.calls) == n + 1
    assert "已经在学的主题：\n- 吉他" in fake_llm.calls[-1]["messages"][0]["content"]
    third = await app.studying.run(trigger="scheduled")  # 条目、目标、在学的、拒过的都没变：不再问模型
    assert third["outcome"] == "nothing_due" and len(fake_llm.calls) == n + 1


async def test_topic_with_claims_is_handed_to_work_order(app, fake_llm):
    app.proactive._executor = None  # 只看入队；执行器（C1'-2）有自己的测试
    _memory(app, GUITAR)
    _claim(app, "clm_guitar000001", "最近在学吉他，每周练三次")
    _claim(app, "clm_coffee000001", "喜欢喝咖啡")

    def r(m, role, t):
        st = step_of(m)
        if st == "studying/topics":
            return _topics((1, 2, 3))
        if st.startswith("studying/study_"):
            return finish(**STUDY_OK)
        raise AssertionError(st)  # 不再写信、不再审信

    fake_llm.responder = r
    res = await app.studying.run(trigger="scheduled")
    assert res["outcome"] == "studied" and res["letters"] == [] and len(res["works"]) == 1
    w = app.proactive.get_work(res["works"][0])
    assert w["status"] == "queued" and w["claim_ids"] == ["clm_guitar000001"] and w["topic"] == "吉他"
    assert w["trigger"]["origin"] == "studying" and w["trigger"]["refs"][0].startswith("file:topics/吉他/agent_notes/")
    assert w["commitment"] == "low"
    assert app.studying.learning("topic:吉他")["briefs"] == 1


async def test_topic_inputs_skip_hypothesis_and_carry_goals_and_dismissed(app, fake_llm):
    from pam.jobs.pipeline import Workflow
    _ensure_c0_cols(app)
    _memory(app, GUITAR[:2])
    _claim(app, "clm_hyp000000001", "周末喜欢弹吉他放松", status="pending", hypothesis=1)  # 推测不给模型
    _claim(app, "clm_said00000001", "上周买了一把吉他", status="pending")
    app.goals.create("练好吉他", "")
    app.studying.dismiss_lead("学尤克里里")
    tasks = []

    def r(m, role, t):
        tasks.append(m[0]["content"])
        return finish(topics=[{"title": "学尤克里里", "entries": [1], "why": "x"}])

    fake_llm.responder = r
    got = await app.studying.topics(Workflow(app, "studying", "test"))
    t = tasks[0]
    assert "上周买了一把吉他" in t and "周末喜欢弹吉他放松" not in t
    assert "- 练好吉他" in t.split("他已有的目标：")[1] and "- 学尤克里里" in t.split("他说过不要的：")[1]  # 是不是已有目标、是不是拒过的：列给模型判断
    assert got == []  # 他原话拒过的那个名字：模型照交也不要


async def test_nothing_due_does_not_call_model(app, fake_llm):
    def r(m, role, t):
        raise AssertionError("不该调模型")

    fake_llm.responder = r
    res = await app.studying.run(trigger="scheduled")  # 一条画像都没有：不问模型有什么主题
    assert res["outcome"] == "nothing_due" and fake_llm.calls == []
    assert app.studying.leads_due() is False  # 没有新对话：线索也不推


# ---------- 每日两问 ----------
async def test_only_main_user_chat_arms_daily_questions(app, fake_llm, monkeypatch, tmp_path):
    # 设备上线同时触发年度邀请检查。空白账号不能借用开发机上的其他 Agent 会话。
    monkeypatch.setenv("PAM_AGENT_HOME", str(tmp_path))
    sid = app.session_store.main_session_id()
    cold = app.coldstart
    monkeypatch.setattr("pam.initiative.quiet_hours.in_quiet", lambda at: False)
    with monkeypatch.context() as m:
        m.setattr(app.hybrid, "gateway", SimpleNamespace(conns=[SimpleNamespace(last_seen=now())]))
        app.bus.emit(DEVICES_UPDATED, {"change": "connected", "node_id": "phone"})
        assert cold._timer is None and not cold.user_online()
        assert (await cold.maybe_ask())["outcome"] == "skipped" and not fake_llm.calls
    app.bus.emit(DELTA_TURN_DONE, {"session_id": sid, "origin": "chat", "status": "done"})  # 桌面同步通知
    await app.agent.run_turn("旁聊", session_id=app.session_store.new_session())
    await app.agent.run_turn("隐藏说明", session_id=sid, hidden_input=True)
    await app.agent.run_turn("外部消息", session_id=sid, input_meta={"input": {"via": "browser_steer", "origin": "outside"}})
    assert cold._timer is None and not cold.user_online()
    assert not app.db.one("SELECT 1 FROM proactive_log")

    first = await app.agent.run_turn("想练吉他", session_id=sid)
    timer = cold._timer
    assert timer and cold.user_online() and not cold.user_idle()
    app.bus.emit(DEVICES_UPDATED, {"change": "connected", "node_id": "phone"})
    assert cold._timer is timer
    second = await app.agent.run_turn("周末有空", session_id=sid)
    assert timer.cancelled() and cold._timer is not timer
    with app.db.write() as c:
        c.execute("DELETE FROM messages WHERE message_id=?", (second["user_mid"],))
    assert not cold.user_online()  # 第一轮用户消息还在，也不能替代已删除的本轮输入
    assert first["user_mid"] != second["user_mid"]


async def test_main_chat_after_idle_respects_quiet_and_books_one_delivery(app, fake_llm, monkeypatch):
    sid = app.session_store.main_session_id()
    await app.agent.run_turn("我最近在练吉他", session_id=sid)
    cold = app.coldstart
    monkeypatch.setattr("pam.datalife.coldstart.now", lambda: now() + 200)
    monkeypatch.setattr("pam.initiative.quiet_hours.in_quiet", lambda at: True)
    assert (await cold.maybe_ask("idle"))["reason"] == "安静时段"
    assert not cold.state() and restraint.used(app) == 0
    monkeypatch.setattr("pam.initiative.quiet_hours.in_quiet", lambda at: False)
    fake_llm.push("你平时在哪儿练琴？不想说也没事。")
    results = await asyncio.gather(cold.maybe_ask("idle"), cold.maybe_ask("idle"))
    assert sorted(r["outcome"] for r in results) == ["delivered", "skipped"]
    mid = cold.state()["pending"]["message_id"]
    rows = app.db.all("SELECT item_key, run_id, fp, fp_text, message_id, outcome FROM proactive_log")
    assert len(rows) == 1 and rows[0]["outcome"] == "delivered" and rows[0]["message_id"] == mid
    assert rows[0]["item_key"] == f"msg:coldstart:{cold.today()}" and rows[0]["fp"] == f"coldstart:{cold.today()}"
    assert rows[0]["run_id"] and rows[0]["fp_text"] and restraint.used(app) == 1


@pytest.fixture
def ready(app, monkeypatch):
    """在线、空闲、不在安静时段。"""
    monkeypatch.setattr(app.coldstart, "user_online", lambda: True)
    monkeypatch.setattr(app.coldstart, "user_idle", lambda: True)
    monkeypatch.setattr("pam.initiative.quiet_hours.in_quiet", lambda at: False)
    return app


async def test_daily_questions_model_decides_what_to_ask(ready, fake_llm, monkeypatch):
    # P-17：没有题库、不数画像条目；问不问、问什么由投递回合的模型定，程序只给事实（以前问过什么、进门那一屏跳过了哪项）
    app = ready
    o = app.cfg.data_dir / "design" / "policies" / "proactive.toml"
    o.parent.mkdir(parents=True, exist_ok=True)  # 旧的线上覆盖还留着被删的键：不报错、也不起作用
    o.write_text('[coldstart]\nenough_entries = 0\nquestions_zh = ["最近在忙什么？"]\nquestions_en = ["What keeps you busy?"]\n')
    _memory(app, [f"- 条目{i}" for i in range(12)])  # 已经记了不少：以前到 8 条就不问了，现在照样交给模型看
    fake_llm.push("你平时几点下班？想到时候提醒你吃饭。不想说也没事。")
    d = await app.coldstart.maybe_ask()
    assert d["outcome"] == "delivered"
    sent = fake_llm.calls[-1]["messages"][-1]["content"]
    assert "最近在忙什么？" not in sent and "nothing_to_do" in sent
    assert "你以前问过他的：\n（没有）" in sent and "进门那一屏他跳过没答的：\n（没有）" in sent  # 没有的照实写没有
    st = app.coldstart.state()
    assert st["day"] == app.coldstart.today() and st["pending"]["message_id"] == d["message_id"]
    assert [x["text"] for x in st["asked"]] == [d["text"]] == st["pending"]["questions"] and "几点下班" in d["text"]
    n = len(fake_llm.calls)
    assert (await app.coldstart.maybe_ask())["reason"] == "今天看过了" and len(fake_llm.calls) == n
    # 第二天：把问过的原话给它；它觉得没什么值得问的就不出声，程序不替它凑题
    monkeypatch.setattr(app.coldstart, "today", lambda: "2099-01-02")
    st["asked"] = [0, 1, *st["asked"]]  # 旧版存的题号：不读、不报错
    st.pop("pending")
    app.coldstart._save(st)
    fake_llm.push({"text": "", "tool_calls": [("nothing_to_do", {"reason": "该知道的都知道了"})]})
    d2 = await app.coldstart.maybe_ask()
    sent = fake_llm.calls[-1]["messages"][-1]["content"]
    assert d2["outcome"] == "nothing_to_do" and "- 你平时几点下班？想到时候提醒你吃饭。不想说也没事。" in sent
    st = app.coldstart.state()
    assert st["day"] == "2099-01-02" and "pending" not in st and app.coldstart.asked() == [d["text"]]


async def test_daily_questions_stop_conditions(ready, fake_llm, monkeypatch):
    app = ready
    monkeypatch.setattr(app.coldstart, "user_online", lambda: False)
    assert (await app.coldstart.maybe_ask())["reason"] == "他不在线"
    monkeypatch.setattr(app.coldstart, "user_online", lambda: True)
    monkeypatch.setattr(app.coldstart, "user_idle", lambda: False)
    assert (await app.coldstart.maybe_ask())["reason"] == "他正在聊或刚说完"
    monkeypatch.setattr(app.coldstart, "user_idle", lambda: True)
    monkeypatch.setattr(ps, "category_on", lambda k: k != "coldstart")  # 设置里关了
    assert (await app.coldstart.maybe_ask())["reason"] == "设置里关了每日两问"
    app.modules.set("proactive", False)  # 主动消息模块关着：不跑
    monkeypatch.setattr(ps, "category_on", lambda k: True)
    assert (await app.coldstart.maybe_ask())["reason"] == "主动消息模块关着"
    assert fake_llm.calls == []


async def test_skipped_first_screen_items_given_as_facts(ready, fake_llm, monkeypatch):
    app = ready
    from pam.chat import intro
    monkeypatch.setattr(intro, "followups", lambda a: [(-1, "最想让我帮你哪类事？")])
    await app.coldstart.maybe_ask()
    assert "进门那一屏他跳过没答的：\n- 最想让我帮你哪类事？" in fake_llm.calls[-1]["messages"][-1]["content"]


async def test_answers_written_as_user_said(ready, fake_llm):
    app = ready
    _ensure_c0_cols(app)
    await app.coldstart.maybe_ask()
    app.session_store.add_message("main", "user", "最近在准备考研，想学会弹吉他")

    def r(m, role, t):
        assert step_of(m) == "coldstart/extract" and "最近在准备考研" in m[0]["content"]
        return finish(answers=[{"kind": "state", "text": "最近在准备考研", "quote": "最近在准备考研"},
                               {"kind": "commitment", "text": "想学会弹吉他", "quote": "想学会弹吉他"},
                               {"kind": "fact", "text": "住在北京", "quote": "住在北京"}])  # 原话不在回复里：丢掉

    fake_llm.responder = r
    out = await app.coldstart.capture()
    assert out["outcome"] == "noted" and len(out["claims"]) == 2
    rows = app.db.all("SELECT text, origin, confidence, hypothesis, status FROM memory_claims WHERE claim_id IN (?,?)", out["claims"])
    assert {r["text"] for r in rows} == {"最近在准备考研", "想学会弹吉他"}
    assert all(r["origin"] == "user_said" and r["confidence"] == 1 and r["hypothesis"] == 0 and r["status"] == "accepted" for r in rows)
    assert "pending" not in app.coldstart.state()
    assert (await app.coldstart.capture())["outcome"] == "no_pending"


async def test_dodged_answer_writes_nothing(ready, fake_llm):
    app = ready
    await app.coldstart.maybe_ask()
    app.session_store.add_message("main", "user", "先帮我看下明天天气")
    fake_llm.responder = lambda m, role, t: finish(outcome="no_change", reason="没回答")
    assert (await app.coldstart.capture())["outcome"] == "no_answer"
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_claims")["n"] == 0
