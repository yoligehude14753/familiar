# 主动产出后台执行（C1'-2）：工作单 → 研究子 agent（只读白名单）→ make → 真实文件（docx/pptx/xlsx/md 真 builder，pdf 假 builder）
# → 产物 + source_context → 挂目标 / 「主动发现」→ proactive.work.done → proactive_exits 出主聊天 proactive_card（做完的 / 只跟上一件事的带撤销）；
# 不再要求 claim；让路、并发上限、共享算力限额、失败熔断、不进动态。
# 跑：cd core && nice -n 15 uv run pytest tests/test_proactive_work.py -q
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime

import pytest
from conftest import chat_rows, finish, internal_events, schema_names, step_of

from pam.works import builders
from pam.initiative import proactive_settings as ps
from pam.initiative import proactive_work as pw
from pam.store.db import now
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError

REPORT = "一句话结论：整理了川藏线资料。\n正文……\n出处：https://example.com/tibet-route 与 https://example.com/altitude。"
DOCX = {"title": "川藏线资料包", "format": "docx", "summary": "按路段整理了海拔与补给点。",
        "content": "# 川藏线资料包\n\n我注意到你保存过一份路书，整理了沿途资料。\n\n## 来源\n- https://example.com/tibet-route"}


def claim(app, text="可能在关注西藏旅行", kind="fact", cid=None) -> str:
    cid = cid or f"claim_{int(time.time() * 1e6) % 10**12:012d}"
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,status,created_at) VALUES(?,?,?,?,?,?)", (cid, kind, text, "file", "kept", now()))
    return cid


def responder(make=DOCX, report=REPORT):
    def r(messages, role, tools):
        if step_of(messages) == "proactive_work/make":
            return make if "tool_calls" in make else finish(**make)
        return report
    return r


TRIGGER = {"kind": "ingest.updated", "ref": "file:Downloads/川藏线路书.pdf", "summary": "下载了一份川藏线路书",
           "material": [{"ref": "file:Downloads/川藏线路书.pdf", "title": "川藏线路书", "excerpt": "成都—理塘—拉萨"}]}
BRIEF = {"ask": "整理一份川藏线沿途海拔与补给资料包", "reason": "他保存了路书，可能在关注西藏旅行", "title": "川藏线资料"}


@pytest.fixture(autouse=True)
def quiet_front(monkeypatch):
    """默认没有前台活动（测试里的建库消息不算）；需要的用例自己改回。"""
    monkeypatch.setattr(pw.ProactiveWork, "foreground", lambda self: False)


def local_clock(monkeypatch, hour: int, minute: int = 0) -> None:
    """安静时段、自然日按 proactive_settings.now_local 判断：固定成当天（用户时区）hour:minute，不随跑测试的钟点。"""
    monkeypatch.setattr("pam.initiative.quiet_hours.now_local", lambda app: datetime.now(ps.tz(app)).replace(hour=hour, minute=minute, second=0, microsecond=0))


@pytest.fixture(autouse=True)
def daytime(monkeypatch):
    """预览卡要过通知节制，安静时段（默认 23:00–08:00）里先存着不发；默认白天，测安静时段的用例自己改。"""
    local_clock(monkeypatch, 15)


def events(app, name=pw.PROACTIVE_WORK_DONE) -> list[dict]:
    return internal_events(app, name)


async def run(app, trigger=TRIGGER, brief=BRIEF, claims=None) -> dict:
    cid = claims or [claim(app)]
    r = app.proactive_work.enqueue(trigger, cid, brief)
    await app.proactive_work.wait_idle()
    return app.proactive_work.get(r["work_id"])


# ---------- 工作单 → 文件 → 挂「主动发现」→ source_context → 事件 ----------
async def test_work_order_makes_docx_attached_to_discovery(app, fake_llm):
    from docx import Document

    fake_llm.responder = responder()
    feed_before = app.db.one("SELECT COUNT(*) AS n FROM events WHERE type='feed.updated'")["n"]
    cid = claim(app)
    w = await run(app, claims=[cid, "claim_missing00000"])
    assert w["status"] == "succeeded", w.get("error")
    a = app.db.one("SELECT * FROM artifacts WHERE artifact_id=?", (w["artifact_id"],))
    p = app.ws.path(a["path"])
    assert p.suffix == ".docx" and a["path"].startswith("goals/") and "/files/" in a["path"]
    assert "川藏线资料包" in "\n".join(x.text for x in Document(str(p)).paragraphs)
    # 挂到自动建的「主动发现」
    g = app.goals.get(w["goal_id"])
    assert g["title"] == "主动发现" and app.proactive_work.discovery_goal_id() == g["goal_id"]
    assert any(u["title"] == "川藏线资料包" for u in g["updates"])
    # source_context：触发材料 + 引用的 claim 快照 + worth_it 理由 + 出处
    meta = json.loads(a["meta"])
    sc = meta["source_context"]
    assert meta["origin"] == "proactive_work" and meta["work_id"] == w["work_id"] and meta["goal_id"] == g["goal_id"]
    assert sc["trigger"]["kind"] == "ingest.updated" and sc["trigger"]["material"][0]["title"] == "川藏线路书"
    assert [c["claim_id"] for c in sc["claims"]] == [cid] and sc["claims"][0]["text"] == "可能在关注西藏旅行"
    assert sc["missing_claims"] == ["claim_missing00000"]
    assert sc["reason"] == BRIEF["reason"] and sc["brief"] == BRIEF["ask"]
    assert "https://example.com/tibet-route" in sc["sources"]
    assert app.proactive_work.source_context(a["artifact_id"]) == sc
    # 事件
    ev = events(app)
    assert len(ev) == 1 and ev[0]["artifact_id"] == a["artifact_id"] and ev[0]["goal_id"] == g["goal_id"]
    assert ev[0]["summary"] == DOCX["summary"] and ev[0]["reason"] == BRIEF["reason"] and ev[0]["discovery"] is True
    # proactive_log 记完成；不进动态；执行器自己不建卡、不发消息，主聊天只有 proactive_exits 收 proactive.work.done 发的那一张出口卡
    assert app.db.one("SELECT outcome FROM proactive_log WHERE item_key=?", (f"work:{w['work_id']}",))["outcome"] == "work_done"
    assert app.db.one("SELECT COUNT(*) AS n FROM events WHERE type='feed.updated'")["n"] == feed_before
    assert app.db.one("SELECT COUNT(*) AS n FROM presentations WHERE kind!='proactive_card'")["n"] == 0
    it = app.db.one("SELECT * FROM proactive_exits WHERE work_id=?", (w["work_id"],))
    assert it["exit"] == "done" and it["button_action"] == "open" and it["artifact_id"] == a["artifact_id"] and it["presentation_id"]
    card = app.db.one("SELECT data FROM presentations WHERE kind='proactive_card'")
    assert card and json.loads(card["data"])["items"][0]["artifact_id"] == a["artifact_id"]
    msgs = app.db.all("SELECT message_id, meta FROM messages WHERE session_id='main' AND role='assistant'")
    assert len(msgs) == 1 and msgs[0]["message_id"] == it["message_id"]
    meta = json.loads(msgs[0]["meta"])
    assert meta["source"] == "proactive" and meta["category"] == "proactive_card" and meta["item_ids"] == [it["item_id"]]


async def test_quiet_hours_card_is_held_then_released_after_it_ends(app, fake_llm, monkeypatch):
    """安静时段做完的：产物照常落地，出口卡先存着、不进对话（用户 Q12：站内也不在夜里弹）；时段结束放出去，不丢。"""
    fake_llm.responder = responder({**DOCX, "title": "川藏线夜里那份"})
    local_clock(monkeypatch, 23, 30)
    w1 = await run(app, brief={**BRIEF, "fp": "night"})
    assert w1["status"] == "succeeded" and app.db.one("SELECT COUNT(*) AS n FROM artifacts WHERE deleted=0")["n"] == 1
    held = app.db.one("SELECT item_id, status, presentation_id, held_reason FROM proactive_exits WHERE work_id=?", (w1["work_id"],))
    assert held["status"] == "new" and held["presentation_id"] is None and held["held_reason"]
    assert app.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id='main' AND role='assistant'")["n"] == 0
    local_clock(monkeypatch, 15)
    assert app.proactive_exits.flush() == 1
    after = app.db.one("SELECT presentation_id, held_reason FROM proactive_exits WHERE item_id=?", (held["item_id"],))
    assert after["presentation_id"] and after["held_reason"] is None
    assert app.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id='main' AND role='assistant'")["n"] == 1


async def test_research_runs_as_readonly_researcher(app, fake_llm):
    fake_llm.responder = responder()
    w = await run(app)
    assert w["status"] == "succeeded"
    research = [c for c in fake_llm.calls if c["role"] == "subagent"]
    assert research, "研究应该经子 agent 回合"
    names = schema_names(research[0]["tools"] or [])
    allow = pw_allow()
    assert names and all(any(n == a or n.startswith(a + ".") for a in allow) for n in names), names
    assert not any(n.startswith("artifact") or n.startswith("message") for n in names)
    sess = app.db.one("SELECT kind, context FROM sessions WHERE session_id=(SELECT json_extract(output,'$.session_id') FROM workflow_steps "
                      "WHERE run_id=? AND step='research')", (w["run_id"],))
    assert sess["kind"] == "workflow" and json.loads(sess["context"])["agent_type"] == "researcher"
    # 执行提示：要求交成果，不是提醒
    task = next(m["content"] for m in chat_rows(research[0]["messages"]) if m["role"] == "user")
    assert "能直接拿来看、拿来用的成果" in task and BRIEF["reason"] in task


def pw_allow() -> set[str]:
    from pam.tools.subagent.subagents import allow_of

    return set(allow_of("researcher"))


async def test_discovery_goal_reused_and_recreated_after_delete(app, fake_llm):
    fake_llm.responder = responder()
    w1 = await run(app, brief={**BRIEF, "fp": "a"})
    w2 = await run(app, brief={**BRIEF, "fp": "b"})
    assert w1["goal_id"] == w2["goal_id"]
    app.goals.update(w1["goal_id"], title="我的发现")  # 用户改名：照用
    w3 = await run(app, brief={**BRIEF, "fp": "c"})
    assert w3["goal_id"] == w1["goal_id"]
    app.goals.delete(w1["goal_id"])  # 用户删了：下次再建
    w4 = await run(app, brief={**BRIEF, "fp": "d"})
    assert w4["goal_id"] != w1["goal_id"] and app.goals.get(w4["goal_id"])["title"] == "主动发现"


async def test_attaches_to_given_goal_or_the_one_make_picks(app, fake_llm):
    """P-21：没给 goal_id 时不再按标题对词挂目标——他进行中的目标列给 make 这一步，它填哪个就挂哪个；没填、填的不是他进行中的目标就挂「主动发现」。"""
    fake_llm.responder = responder()
    g = app.goals.create("准备川藏线自驾", "十月出发")
    done = app.goals.create("去年的滇藏线", "")
    app.goals.update(done["goal_id"], status="completed")
    w = await run(app, brief={**BRIEF, "goal_id": g["goal_id"], "fp": "x"})
    assert w["goal_id"] == g["goal_id"]
    assert events(app)[-1]["discovery"] is False
    seen = []

    def picks(messages, role, tools):
        if step_of(messages) == "proactive_work/make":
            seen.append("\n".join(str(m["content"]) for m in messages))
            return finish(**{**DOCX, "goal_id": g["goal_id"]})
        return REPORT

    fake_llm.responder = picks
    w2 = await run(app, brief={"ask": "给十月那趟出门列一份沿途补给", "reason": "他在准备出门", "fp": "y"})  # 说法和目标标题对不上词
    assert w2["goal_id"] == g["goal_id"] and events(app)[-1]["discovery"] is False
    assert "他进行中的目标" in seen[-1] and f"准备川藏线自驾：十月出发（goal_id: {g['goal_id']}）" in seen[-1] and "去年的滇藏线" not in seen[-1]
    assert app.proactive_work.discovery_goal_id() is None
    fake_llm.responder = responder(make={**DOCX, "goal_id": done["goal_id"]})  # 填了已经结束的目标：不认
    w3 = await run(app, brief={"ask": "整理川藏线自驾的沿途补给", "reason": "他在准备川藏线自驾", "fp": "z"})
    assert app.goals.get(w3["goal_id"])["title"] == "主动发现"  # 标题对得上词也不由程序挂


@pytest.mark.parametrize("made,ext", [
    ({"title": "路段对比", "format": "xlsx", "summary": "三段路对比。", "sheets": [{"name": "路段", "rows": [["路段", "海拔"], ["理塘", 4014]]}]}, ".xlsx"),
    ({"title": "路线要点", "format": "pptx", "summary": "三页要点。", "slides": [{"layout": "title", "title": "川藏线"}, {"layout": "bullets", "title": "补给", "bullets": ["理塘", "八宿"]}]}, ".pptx"),
    ({"title": "补给清单", "format": "md", "summary": "清单。", "content": "# 补给清单\n- 理塘"}, ".md"),
    ({"title": "路线页", "format": "html", "summary": "一页。", "html": "<!doctype html><html><head><title>路线</title></head><body><h1>路线</h1></body></html>"}, ".html"),
])
async def test_other_formats_are_real_files(app, fake_llm, made, ext):
    fake_llm.responder = responder(made)
    w = await run(app)
    assert w["status"] == "succeeded", w.get("error")
    a = app.db.one("SELECT * FROM artifacts WHERE artifact_id=?", (w["artifact_id"],))
    p = app.ws.path(a["path"])
    assert p.suffix == ext and p.stat().st_size > 0
    if ext == ".xlsx":
        from openpyxl import load_workbook

        assert load_workbook(str(p))["路段"]["B2"].value == 4014
    elif ext == ".pptx":
        from pptx import Presentation

        assert len(Presentation(str(p)).slides) == 2
    else:
        assert made["title"][:2] in p.read_text() or "路线" in p.read_text()


async def test_pdf_with_fake_builder(app, fake_llm, monkeypatch):
    calls = []

    async def fake_build(app_, fmt, spec, out):
        calls.append((fmt, spec))
        out.write_bytes(b"%PDF-1.4\n1 0 obj<</Type/Page>>endobj\n%%EOF\n")
        return {}

    monkeypatch.setattr(builders, "build", fake_build)
    fake_llm.responder = responder({"title": "海拔速查", "format": "pdf", "summary": "一页。", "content": "# 海拔速查"})
    w = await run(app)
    assert w["status"] == "succeeded" and calls and calls[0][0] == "pdf" and calls[0][1]["content"] == "# 海拔速查"
    assert app.ws.path(app.db.one("SELECT path FROM artifacts WHERE artifact_id=?", (w["artifact_id"],))["path"]).read_bytes().startswith(b"%PDF")
    assert builders.load_spec(app, w["artifact_id"])["format"] == "pdf"


# ---------- 不值得做、失败、熔断、重启 ----------
async def test_no_change_is_skipped_without_artifact(app, fake_llm):
    fake_llm.responder = responder(finish(outcome="no_change", reason="他已经有一份一样的"))
    w = await run(app)
    assert w["status"] == "cancelled" and w["reason_code"] == "skipped" and not w["artifact_id"] and events(app) == []
    assert app.db.one("SELECT outcome FROM proactive_log WHERE item_key=?", (f"work:{w['work_id']}",))["outcome"] == "skipped"
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_exits")["n"] == 0


async def test_no_change_with_new_follow_is_done_card_with_undo(app, fake_llm):
    """没做文件、只跟上了一件事（T1 跟单）：也发 proactive.work.done（带 follow，channel main），出口卡 done / 撤销；
    tasks.track 用 announce=False，不再另发一条「建了跟进」的通知。"""
    follow = {"title": "跟进猫抓板快递", "prompt": "去看猫抓板这单的物流", "schedule_key": "interval@4h", "done_when": "物流显示已签收", "object_key": "猫抓板"}
    fake_llm.responder = responder(finish(outcome="no_change", reason="还没签收，先跟着", follow=follow))
    w = await run(app)
    assert w["status"] == "cancelled" and w["reason_code"] == "skipped" and not w["artifact_id"]
    ev = events(app)
    assert len(ev) == 1 and ev[0]["channel"] == "main" and ev[0]["follow"]["created"] and "artifact_id" not in ev[0]
    job = app.db.one("SELECT * FROM tasks WHERE job_id=?", (ev[0]["follow"]["job_id"],))
    assert job["created_by"] == "assistant" and job["enabled"] == 1 and job["prompt"].startswith("这是 Familiar 自己建的跟进")
    rows = app.db.all("SELECT * FROM proactive_exits")
    assert len(rows) == 1, [r["exit"] for r in rows]
    it = rows[0]
    assert it["exit"] == "done" and it["button_action"] == "undo" and it["job_id"] == job["job_id"] and "跟进猫抓板快递" in it["did"]
    assert it["presentation_id"] and app.presentations.get(it["presentation_id"])["kind"] == "proactive_card"
    # 撤销：任务结束（不删，finished_reason=undone）
    r = await app.proactive_exits.act(it["item_id"], "undo")
    assert r["item"]["status"] == "undone"
    job = app.db.one("SELECT enabled, finished_reason FROM tasks WHERE job_id=?", (job["job_id"],))
    assert job["enabled"] == -1 and job["finished_reason"] == "undone"


async def test_failure_logged_not_retried_and_streak_pauses(app, fake_llm, monkeypatch):
    monkeypatch.setattr(pw, "pol", lambda k, d: {"fail_streak_max": 2, "fail_pause_minutes": 30}.get(k, d))
    fake_llm.responder = responder({"title": "坏的", "format": "pptx", "summary": "缺页"})  # pptx 没有 slides
    w1 = await run(app, brief={**BRIEF, "fp": "1"})
    assert w1["status"] == "failed" and "slides" in w1["error"] and w1["attempts"] == 1
    row = app.db.one("SELECT outcome, reason FROM proactive_log WHERE item_key=?", (f"work:{w1['work_id']}",))
    assert row["outcome"] == "failed" and "slides" in row["reason"]
    assert app.db.one("SELECT COUNT(*) AS n FROM artifacts")["n"] == 0 and events(app) == []
    w2 = await run(app, brief={**BRIEF, "fp": "2"})
    assert w2["status"] == "failed"
    assert float(app.db.kv_get(pw.PAUSE_KV)) > now() and app.proactive_work.blocked() == "连续失败，暂停中"
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_log WHERE outcome='paused'")["n"] == 1
    fake_llm.responder = responder()
    r = app.proactive_work.enqueue(TRIGGER, [claim(app)], {**BRIEF, "fp": "3"})
    await asyncio.sleep(0)
    assert app.proactive_work.get(r["work_id"])["status"] == "queued"  # 暂停中：留在队里，不开工
    n_calls = len(fake_llm.calls)
    app.proactive_work.pump()
    await app.proactive_work.wait_idle()
    assert len(fake_llm.calls) == n_calls and app.proactive_work.get(w1["work_id"])["attempts"] == 1  # 失败的不重试


async def test_recover_marks_long_interrupted_failed(app):
    """打断超过 2 小时的不再接着做，记失败（2 小时内的放回队列，见文件末尾 T-283 几条）。"""
    cid = claim(app)
    r = app.proactive_work.enqueue(TRIGGER, [cid], BRIEF)  # 没有事件循环里的 pump？这里有循环：先把它停在 queued
    await app.proactive_work.wait_idle()
    with app.db.write() as c:
        c.execute("UPDATE proactive_work SET status='running', started_at=?, finished_at=NULL WHERE work_id=?", (now() - 3 * 3600, r["work_id"]))
    assert app.proactive_work.recover() == 0
    assert app.proactive_work.get(r["work_id"])["status"] == "failed"
    assert app.db.one("SELECT reason FROM proactive_log WHERE item_key=? AND outcome='failed' ORDER BY id DESC LIMIT 1",
                      (f"work:{r['work_id']}",))["reason"] == "Familiar 重启中断"


async def test_same_thing_done_before_is_not_dropped_by_days(app, monkeypatch):
    """P-20：只防程序性重复——同一件事正排着或在做的不再开第二张；
    做完过的不按「7 天内」压掉，照常入队（要不要再做一次由判断那一步对着「最近办过的事和后来怎样」定）。"""
    monkeypatch.setattr(pw.ProactiveWork, "pump", lambda self: 0)  # 只看入队，不开工
    cid = claim(app)
    a = app.proactive_work.enqueue(TRIGGER, [cid], {**BRIEF, "fp": "same"})
    assert app.proactive_work.enqueue(TRIGGER, [cid], {**BRIEF, "fp": "same"}) == {"work_id": a["work_id"], "status": "queued", "duplicate": True}
    with app.db.write() as c:
        c.execute("UPDATE proactive_work SET status='running', started_at=? WHERE work_id=?", (now(), a["work_id"]))
    assert app.proactive_work.enqueue(TRIGGER, [cid], {**BRIEF, "fp": "same"}) == {"work_id": a["work_id"], "status": "running", "duplicate": True}
    with app.db.write() as c:
        c.execute("UPDATE proactive_work SET status='succeeded', finished_at=? WHERE work_id=?", (now(), a["work_id"]))
    again = app.proactive_work.enqueue(TRIGGER, [cid], {**BRIEF, "fp": "same"})
    assert again["work_id"] != a["work_id"] and again["status"] == "queued" and "duplicate" not in again


async def test_enqueue_validation_and_dedup(app, fake_llm):
    """不再要求 claim：空的、全不存在的都照样入队（不存在的记进 missing）；trigger / brief 不合法照样拒。"""
    fake_llm.responder = responder()
    e = app.proactive_work.enqueue(TRIGGER, [], {**BRIEF, "fp": "no-claims"})
    m = app.proactive_work.enqueue(TRIGGER, ["claim_nope00000000"], {**BRIEF, "fp": "missing-claims"})
    assert e["work_id"] and m["work_id"] and e["status"] in ("queued", "running") and m["status"] in ("queued", "running")
    await app.proactive_work.wait_idle()
    assert app.proactive_work.get(e["work_id"])["status"] == "succeeded" and app.proactive_work.get(e["work_id"])["claim_ids"] == []
    got = app.proactive_work.get(m["work_id"])
    assert got["status"] == "succeeded" and got["claims"] == [] and json.loads(
        app.db.one("SELECT claims FROM proactive_work WHERE work_id=?", (m["work_id"],))["claims"])["missing"] == ["claim_nope00000000"]
    with pytest.raises(ValueError):
        app.proactive_work.enqueue({"kind": "x"}, [claim(app)], BRIEF)
    with pytest.raises(ValueError):
        app.proactive_work.enqueue(TRIGGER, [], {"reason": "没写要做什么"})
    cid = claim(app)
    a = app.proactive_work.enqueue(TRIGGER, [cid], {**BRIEF, "fp": "same"})
    b = app.proactive_work.enqueue(TRIGGER, [cid], {**BRIEF, "fp": "same"})
    assert b == {"work_id": a["work_id"], "status": b["status"], "duplicate": True}
    s = app.proactive_work.enqueue(TRIGGER, [cid], "只给一句话的 brief")
    assert app.proactive_work.get(s["work_id"])["brief"]["ask"] == "只给一句话的 brief"
    await app.proactive_work.wait_idle()


async def test_disabled_when_proactive_off(app, monkeypatch):
    monkeypatch.setattr(app.modules, "enabled", lambda mid: mid != "proactive")
    assert app.proactive_work.enqueue(TRIGGER, [claim(app)], BRIEF) == {"work_id": None, "status": "disabled"}


# ---------- 让路与并发 ----------
async def test_yields_to_foreground_then_resumes(app, fake_llm, monkeypatch):
    fake_llm.responder = responder()
    front = {"on": True}
    monkeypatch.setattr(pw.ProactiveWork, "foreground", lambda self: front["on"])
    monkeypatch.setattr(pw, "pol", lambda k, d: {"yield_poll_seconds": 0.01, "resume_delay_seconds": 0.01}.get(k, d))
    r = app.proactive_work.enqueue(TRIGGER, [claim(app)], BRIEF)
    await asyncio.sleep(0.05)
    assert app.proactive_work.get(r["work_id"])["status"] == "queued" and app.proactive_work.active() == 0
    assert not [c for c in fake_llm.calls if c["role"] == "subagent"]
    front["on"] = False  # 前台回合结束：轮询到点自动续排
    for _ in range(100):
        await asyncio.sleep(0.02)
        if app.proactive_work.get(r["work_id"])["status"] == "succeeded":
            break
    await app.proactive_work.wait_idle()
    assert app.proactive_work.get(r["work_id"])["status"] == "succeeded"


def test_foreground_detects_busy_visible_turn_and_recent_message(app, monkeypatch):
    monkeypatch.undo()  # 用真的 foreground
    real = pw.ProactiveWork.foreground
    monkeypatch.setattr(pw, "pol", lambda k, d: {"yield_recent_seconds": 120}.get(k, d))
    assert real(app.proactive_work) is False

    class Pending:
        def done(self):
            return False

    from conftest import hold_turn

    holder = hold_turn(app.agent, "main", Pending())
    try:
        assert real(app.proactive_work) is True
    finally:
        app.agent.turns.finish(holder, "done")
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('m_front','main','user','在吗',?)", (now(),))
    assert real(app.proactive_work) is True
    with app.db.write() as c:
        c.execute("UPDATE messages SET created_at=? WHERE message_id='m_front'", (now() - 600,))
    assert real(app.proactive_work) is False


async def test_concurrency_cap(app, fake_llm, monkeypatch):
    monkeypatch.setattr("pam.jobs.run_center.limit", lambda k, d: 2 if k == "runs.background" else d)  # policies/runs.toml
    gate = asyncio.Event()
    peak = {"n": 0}

    async def hook(messages):
        if step_of(messages) != "proactive_work/make" and messages[0]["role"] == "system":
            peak["n"] = max(peak["n"], app.proactive_work.active())
            await gate.wait()

    fake_llm.hook = hook
    fake_llm.responder = responder()
    ids = [app.proactive_work.enqueue(TRIGGER, [claim(app)], {**BRIEF, "fp": str(i)})["work_id"] for i in range(4)]
    await asyncio.sleep(0.05)
    st = [app.proactive_work.get(i)["status"] for i in ids]
    assert st.count("running") == 2 and st.count("queued") == 2
    gate.set()
    for _ in range(200):
        await asyncio.sleep(0.02)
        if all(app.proactive_work.get(i)["status"] == "succeeded" for i in ids):
            break
    await app.proactive_work.wait_idle()
    final = [(app.proactive_work.get(i)["status"], app.proactive_work.get(i)["error"]) for i in ids]
    assert all(s == "succeeded" for s, _ in final), final
    assert peak["n"] <= 2


def _share_view(state=None, today_left=None, concurrency=None):
    return lambda refresh=True: {"sources": [{"id": "s1", "kind": "share", "in_use": True, "state": state, "state_msg": "", "today_left": today_left,
                                              "limits": {"concurrency": concurrency}}], "in_use": "s1"}


def test_share_compute_limits(app, monkeypatch):
    from pam.jobs import run_center

    monkeypatch.setattr(run_center, "limit", lambda k, d: {"runs.background": 4, "runs.background_share": 3}.get(k, d))  # policies/runs.toml
    assert app.proactive_work.capacity() == 4  # 不是共享来源
    monkeypatch.setattr(app.llm, "candidates", lambda role, model=None, bg=None: ["src:s1"], raising=False)  # 后台实际会先用的是这条共享
    monkeypatch.setattr(app.model_sources, "view", _share_view(concurrency=2))
    assert app.proactive_work.capacity() == 2 and app.proactive_work.blocked() is None
    monkeypatch.setattr(app.model_sources, "view", _share_view())
    assert app.proactive_work.capacity() == 3
    monkeypatch.setattr(app.model_sources, "view", _share_view(today_left=0))
    assert app.proactive_work.blocked() == "共享额度今天用完了"
    monkeypatch.setattr(app.model_sources, "view", _share_view(state="owner_offline"))
    assert "共享算力不可用" in app.proactive_work.blocked()


# ---------- RPC ----------
async def test_rpc_enqueue_list_get(app, fake_llm):
    fake_llm.responder = responder()
    rpc = Rpc(app, background=lambda c: None)
    cid = claim(app)
    r = await rpc.call("proactive.enqueue_work", {"trigger": TRIGGER, "claim_ids": [cid], "brief": BRIEF})
    await app.proactive_work.wait_idle()
    got = await rpc.call("proactive.work.run", {"work_id": r["work_id"]})
    assert got["status"] == "succeeded" and got["source_context"]["claims"][0]["claim_id"] == cid
    lst = await rpc.call("proactive.work.runs", {"goal_id": got["goal_id"]})
    assert [x["work_id"] for x in lst["items"]] == [r["work_id"]] and lst["discovery_goal_id"] == got["goal_id"]
    e = await rpc.call("proactive.enqueue_work", {"trigger": TRIGGER, "brief": {**BRIEF, "fp": "no-claims"}})  # 不带 claim_ids 也收
    assert e["work_id"] and e["status"] in ("queued", "running")
    await app.proactive_work.wait_idle()
    assert app.proactive_work.get(e["work_id"])["status"] == "succeeded"
    with pytest.raises(RpcError):
        await rpc.call("proactive.enqueue_work", {"trigger": {"kind": "x"}, "claim_ids": [], "brief": BRIEF})
    with pytest.raises(RpcError):
        await rpc.call("proactive.work.run", {"work_id": "pw_nope"})


# ---------- C1'-1 工作单队列：登记成执行器、状态写回、不重跑 ----------
async def test_brief_in_worth_it_shape(app, fake_llm):
    fake_llm.responder = responder(make={**DOCX, "format": "md"})
    brief = {"topic": "川藏线", "title": "川藏线沿途资料", "value_now": "出发前能直接用", "deliverable": "一页md摘要", "commitment": "low", "reason": "保存了路书", "format_hint": "md"}
    w = await run(app, brief=brief)
    assert w["status"] == "succeeded", w.get("error")
    b = w["brief"]
    assert b["title"] == "川藏线沿途资料" and "一页md摘要" in b["ask"] and "出发前能直接用" in b["ask"]
    assert b["format_hint"] == "md" and b["low_commitment"] is True and b["reason"] == "保存了路书"


async def test_one_table_shows_every_state_and_nothing_goes_to_runs(app, fake_llm):
    """M31：派一张工作单 → 做完，只查 proactive_work 一张表就看得到各状态；旧的执行记录表不再有任何读写。"""
    gate = await _hang_until_released(app, fake_llm)
    fake_llm.responder = responder()
    cid = claim(app)
    r = app.proactive_work.enqueue(TRIGGER, [cid], BRIEF)
    wid = r["work_id"]
    for _ in range(100):
        if app.proactive_work.alive(wid):
            break
        await asyncio.sleep(0.02)
    row = app.db.one("SELECT * FROM proactive_work WHERE work_id=?", (wid,))
    assert row["status"] == "running" and row["started_at"] and row["attempts"] == 1 and row["trigger"] and row["claims"] and not row["finished_at"]
    gate.set()
    fake_llm.hook = None
    await app.proactive_work.wait_idle()
    row = app.db.one("SELECT * FROM proactive_work WHERE work_id=?", (wid,))
    assert row["status"] == "succeeded" and row["finished_at"] and row["run_id"] and row["goal_id"] and row["summary"] and not row["error"]
    art = json.loads(row["artifact_ids"])
    assert len(art) == 1
    got = app.proactive_work.get(wid)
    assert got["status"] == "succeeded" and got["artifact_id"] == art[0] and got["trigger"]["summary"] == TRIGGER["summary"] and got["claims"][0]["claim_id"] == cid
    assert app.proactive_work.source_context(art[0])["claims"][0]["claim_id"] == cid
    assert app.proactive.get_work(wid)["status"] == "succeeded"
    assert app.db.one("SELECT status FROM proactive_triggers WHERE work_id=?", (wid,))["status"] == "succeeded"  # 触发表自己的词不变
    assert not app.db.one("SELECT 1 AS x FROM sqlite_master WHERE name='proactive_work_runs'")  # 旧的执行记录表已删（M34）
    n = len(fake_llm.calls)
    await app.proactive._executor(app, app.proactive.get_work(wid))  # 再派一次（重启后重派）：不重跑
    await app.proactive_work.wait_idle()
    assert len(fake_llm.calls) == n and app.proactive_work.get(wid)["status"] == "succeeded"


async def test_executor_runs_work_without_existing_claims(app, fake_llm):
    """Triggers 派来的单引用的 claim 都不存在：不再拒，照常做完（不存在的记进 missing_claims）。"""
    fake_llm.responder = responder()
    w = app.proactive.enqueue_work({"kind": "material", "title": "某文件", "summary": "某文件"}, ["claim_nope"], {"topic": "某文件", "ask": "整理某文件"})
    await app.proactive_work.wait_idle()
    run_ = app.proactive_work.get(w["work_id"])
    assert run_["status"] == "succeeded" and app.proactive_work.source_context(run_["artifact_id"])["missing_claims"] == ["claim_nope"]


async def test_bad_trigger_fails_with_reason_code(app, fake_llm):
    """开工快照规整不过（trigger 没有 kind / summary）：这一张记 failed，带 reason_code，不进队列。"""
    w = app.proactive.enqueue_work({"kind": "material", "title": "", "summary": ""}, [], {"ask": "x"})
    await app.proactive_work.wait_idle()
    got = app.proactive.get_work(w["work_id"])
    assert got["status"] == "failed" and got["reason_code"] == "invalid_input" and got["error"]


def test_old_db_without_new_columns_is_upgraded(tmp_path):
    """老库升新代码：缺 trigger / claims / run_id / started_at / finished_at / reason_code 的 proactive_work 启动后列被补齐；老状态词 done / skipped 换成新词；
    旧的执行记录表和旧的投递登记表直接删（M34）。"""
    import sqlite3

    from pam.store.db import DB

    path = tmp_path / "old.db"
    c = sqlite3.connect(path)
    c.executescript("""
    CREATE TABLE proactive_work (
      work_id TEXT PRIMARY KEY, trigger_id TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, origin TEXT NOT NULL DEFAULT '', topic TEXT NOT NULL DEFAULT '',
      fp TEXT, claim_ids TEXT NOT NULL DEFAULT '[]', brief TEXT NOT NULL DEFAULT '{}', commitment TEXT NOT NULL DEFAULT 'normal',
      status TEXT NOT NULL DEFAULT 'queued', artifact_ids TEXT NOT NULL DEFAULT '[]', goal_id TEXT, message_id TEXT,
      summary TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0, feedback TEXT,
      created_at REAL NOT NULL, updated_at REAL NOT NULL);
    INSERT INTO proactive_work(work_id,trigger_id,kind,status,created_at,updated_at) VALUES('a','ta','material','done',1,1),('b','tb','material','skipped',1,1),
                                                                                         ('c','tc','material','queued',1,1);
    CREATE TABLE proactive_work_runs (
      work_id TEXT PRIMARY KEY, ext INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'queued', trigger TEXT NOT NULL, claim_ids TEXT NOT NULL DEFAULT '[]',
      brief TEXT NOT NULL, claims TEXT NOT NULL DEFAULT '{}', fp TEXT, goal_id TEXT, artifact_id TEXT, summary TEXT, error TEXT, run_id TEXT,
      attempts INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, started_at REAL, finished_at REAL);
    INSERT INTO proactive_work_runs(work_id,status,trigger,brief,created_at) VALUES('c','queued','{}','{}',1),('a','done','{}','{}',1);
    CREATE TABLE proactive_items (item_id TEXT PRIMARY KEY, source TEXT NOT NULL, title TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', evidence TEXT NOT NULL DEFAULT '',
      status TEXT NOT NULL DEFAULT 'new', created_at REAL NOT NULL);
    """)
    c.commit()
    c.close()
    d = DB(path)
    cols = {r["name"] for r in d.all("PRAGMA table_info(proactive_work)")}
    assert {"trigger", "claims", "run_id", "started_at", "finished_at", "reason_code"} <= cols
    rows = {r["work_id"]: r for r in d.all("SELECT work_id, status, reason_code, trigger FROM proactive_work")}
    assert rows["a"]["status"] == "succeeded" and rows["b"]["status"] == "cancelled" and rows["b"]["reason_code"] == "skipped"
    assert rows["c"]["status"] == "queued" and rows["c"]["trigger"] is None
    assert not d.all("SELECT 1 FROM sqlite_master WHERE name IN ('proactive_work_runs', 'proactive_items')")


# ---------- T-283：被重启打断的工作单接着做；跑太久的重新派出去；做完了卡没出成的补出 ----------
async def _hang_until_released(app, fake_llm):
    gate = asyncio.Event()

    async def hook(_messages):
        await gate.wait()

    fake_llm.hook = hook
    return gate


async def test_shutdown_interrupted_work_resumes_after_restart(app, fake_llm):
    from pam.runtime import shutdown

    fake_llm.responder = responder()
    gate = await _hang_until_released(app, fake_llm)
    r = app.proactive_work.enqueue(TRIGGER, [claim(app)], BRIEF)
    wid = r["work_id"]
    for _ in range(50):
        if app.proactive_work.alive(wid) and fake_llm.calls:
            break
        await asyncio.sleep(0.02)
    assert app.proactive_work.get(wid)["status"] == "running"
    shutdown.begin()  # Familiar 正常关停：在跑的工单被取消，不记失败
    try:
        app.proactive_work.running[wid].cancel()
        await asyncio.gather(app.proactive_work.running.get(wid) or asyncio.sleep(0), return_exceptions=True)
        await asyncio.sleep(0)
    finally:
        shutdown.reset()
    row = app.proactive_work.get(wid)
    assert row["status"] == "running" and row["error"] == pw.INTERRUPTED and row["finished_at"]
    # 下次启动：2 小时内的放回队列，第一个事件后接着做完
    gate.set()
    fake_llm.hook = None
    assert app.proactive_work.recover() == 1
    assert app.proactive_work.get(wid)["status"] in ("queued", "running")  # 有事件循环时 C1'-1 立刻再派、开工
    app.proactive_work.pump()
    await app.proactive_work.wait_idle()
    assert app.proactive_work.get(wid)["status"] == "succeeded"
    assert app.db.one("SELECT 1 AS x FROM proactive_exits WHERE work_id=?", (wid,))


async def test_recover_gives_up_after_max_attempts(app, fake_llm):
    fake_llm.responder = responder()
    r = app.proactive_work.enqueue(TRIGGER, [claim(app)], BRIEF)
    await app.proactive_work.wait_idle()
    with app.db.write() as c:
        c.execute("UPDATE proactive_work SET status='running', attempts=3, started_at=?, finished_at=NULL WHERE work_id=?", (now() - 60, r["work_id"]))
    assert app.proactive_work.recover() == 0
    assert app.proactive_work.get(r["work_id"])["status"] == "failed"  # 反复被打断的不再放回，免得重启风暴


async def test_stale_running_work_live_untouched_leftover_redispatched(app, fake_llm):
    """C1'-1 的工作单 running 超过 30 分钟：执行器还在跑的不动（不改回排队）；上个进程留下的放回队列并真的重新派出去做完。"""
    tr = app.proactive
    fake_llm.responder = responder()
    gate = await _hang_until_released(app, fake_llm)
    live = app.proactive_work.enqueue(TRIGGER, [claim(app)], {**BRIEF, "fp": "live"})["work_id"]
    for _ in range(50):
        if app.proactive_work.alive(live):
            break
        await asyncio.sleep(0.02)
    old = now() - 3600
    with app.db.write() as c:
        c.execute("UPDATE proactive_work SET updated_at=? WHERE work_id=?", (old, live))
    tr._recover_stale()
    w = tr.get_work(live)
    assert w["status"] == "running" and w["updated_at"] > old and w["attempts"] == 1  # attempts = 开工次数
    gate.set()
    fake_llm.hook = None
    await app.proactive_work.wait_idle()
    assert tr.get_work(live)["status"] == "succeeded"
    # 上个进程留下的：两张表都还记着 running，这个进程里没在跑
    left = app.proactive_work.enqueue({**TRIGGER, "summary": "另一份路书"}, [claim(app)], {**BRIEF, "fp": "left"})["work_id"]
    await app.proactive_work.wait_idle()
    with app.db.write() as c:
        c.execute("UPDATE proactive_work SET status='running', updated_at=?, artifact_ids='[]' WHERE work_id=?", (old, left))
    n = len(fake_llm.calls)
    tr._recover_stale()
    await app.proactive_work.wait_idle()
    assert tr.get_work(left)["status"] == "succeeded" and tr.get_work(left)["attempts"] == 2  # 开过两次工
    assert len(fake_llm.calls) > n  # 真的重新做了，不是改回排队后丢着
    # 开工够次数的记失败
    with app.db.write() as c:
        c.execute("UPDATE proactive_work SET status='running', updated_at=?, attempts=3 WHERE work_id=?", (old, left))
    tr._recover_stale()
    assert tr.get_work(left)["status"] == "failed"


@pytest.mark.parametrize("broken", ["_from_work", "_surface"])
async def test_done_work_card_retried_by_housekeep(app, fake_llm, monkeypatch, broken):
    """工作单记了 done，出口卡出错没出成：例行检查补出，只补一张。"""
    from pam.initiative.proactive_exits import ProactiveExits

    real = getattr(ProactiveExits, broken)

    def boom(self, *a, **k):
        raise RuntimeError("出卡时出错")

    monkeypatch.setattr(ProactiveExits, broken, boom)
    fake_llm.responder = responder()
    w = await run(app)
    assert w["status"] == "succeeded"
    assert not app.db.one("SELECT 1 AS x FROM presentations WHERE kind='proactive_card'")
    monkeypatch.setattr(ProactiveExits, broken, real)
    assert app.proactive_exits.housekeep()["exits_retried"] == 0  # 刚出错，还没到补的时候
    pend = json.loads(app.db.kv_get(pw.EXIT_PENDING_KV))
    pend[w["work_id"]]["at"] = now() - 3600
    app.db.kv_set(pw.EXIT_PENDING_KV, json.dumps(pend))
    assert app.proactive_exits.housekeep()["exits_retried"] == 1
    it = app.db.one("SELECT * FROM proactive_exits WHERE work_id=?", (w["work_id"],))
    assert it["presentation_id"] and it["message_id"]
    assert app.db.one("SELECT COUNT(*) AS n FROM presentations WHERE kind='proactive_card'")["n"] == 1
    assert not app.db.kv_get(pw.EXIT_PENDING_KV)
    assert app.proactive_exits.housekeep()["exits_retried"] == 0


async def test_card_ok_leaves_nothing_pending(app, fake_llm):
    fake_llm.responder = responder()
    w = await run(app)
    assert w["status"] == "succeeded" and not app.db.kv_get(pw.EXIT_PENDING_KV)
