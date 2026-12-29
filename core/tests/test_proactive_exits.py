# 主动出口（proactive_exits.py，接口 proto/CONTRACT.md「主动出口卡」）的单元行为：post 去重（同 kind + 主题 7 天）、建议也进主聊天并在 list() 里、
# 每件事各发一条到对话最新的位置（不并进当天早先那张卡）、主动消息暂停 → held_reason → flush 各发各的、
# act 的 open / undo（撤销任务 enabled=-1 finished_reason=undone）/ wrong（撤回 claim）/ no、ignored_streak、text_of 三行、模型出问题的 notice；
# tasks.track 不按标题用词拒 / 自建上限 / 新建后 notice 带撤销、没动静的跟进不按天数收（F-04）。
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta

import pytest

from pam.initiative import proactive_dont
from pam.initiative import proactive_settings as ps
from pam.store.db import now
from pam.store.events import PROACTIVE_OFFER_ACTED
from pam.initiative.proactive_exits import MODEL_NOTICE, _topic_title


def at(app, monkeypatch, hour: int, minute: int = 0, day: int = 0) -> datetime:
    t = (datetime.now(app.tasks.tz) + timedelta(days=day)).replace(hour=hour, minute=minute, second=0, microsecond=0)
    monkeypatch.setattr("pam.initiative.quiet_hours.now_local", lambda app=None: t)
    return t


@pytest.fixture(autouse=True)
def daytime(app, monkeypatch):
    at(app, monkeypatch, 15)


def proactive_policy(app, text: str) -> None:
    """写运行时覆盖 policies/proactive.toml；mtime 往后挪，design.policy 一定重读。"""
    f = app.cfg.data_dir / "design" / "policies" / "proactive.toml"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    st = f.stat()
    os.utime(f, (st.st_atime, st.st_mtime + 5 + time.time() % 1))


def post(app, topic="猫粮快没了", exit="done", kind="material", button=("打开", "open"), **kw):
    return app.proactive_exits.post(exit=exit, seen=kw.pop("seen", f"看到{topic}"), did=kw.pop("did", f"处理了{topic}"), button=button, topic=topic, kind=kind, **kw)


def row(app, iid: str) -> dict:
    return app.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (iid,))


def main_msgs(app) -> list[dict]:
    return app.db.all("SELECT * FROM messages WHERE session_id=? AND role='assistant' ORDER BY created_at, rowid", (app.session_store.main_session_id(),))


def delivered_text(app, iid: str) -> str:
    """这张卡实际投递到主聊天的那条消息正文（与 text_of 对账）。"""
    r = row(app, iid)
    assert r["message_id"] and r["presentation_id"]
    return app.db.one("SELECT content FROM messages WHERE message_id=?", (r["message_id"],))["content"]


def drain(q) -> list[dict]:
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


def assistant_task(app, title: str, *, done_when="物流显示已签收", object_key=None, created_by="assistant", age_days: float = 0) -> str:
    t = app.tasks.create(title, "去看一眼", "interval@4h", done_when=done_when or None, object_key=object_key if object_key is not None else title,
                         created_by=created_by)
    if age_days:
        with app.db.write() as c:
            c.execute("UPDATE tasks SET created_at=? WHERE job_id=?", (now() - age_days * 86400, t["job_id"]))
    return t["job_id"]


# ---------- post：去重、建议、并卡、时效 ----------
@pytest.mark.parametrize(("topic", "expected"), [
    ("Review the customer onboarding experience across all desktop devices", "Review the customer onboarding…"),
    ("Review quarterly launch (North America and European markets) before publishing", "Review quarterly launch…"),
    ("主动跟进国际版发布计划（包括北美、欧洲、东南亚、南美、中东和非洲六个区域的详细排期和责任人）之后再汇总", "主动跟进国际版发布计划…"),
    ("Review launch readiness and major risks:", "Review launch readiness and major…"),
])
def test_post_trims_topic_at_clean_title_boundaries(app, topic, expected):
    item = post(app, topic=topic, kind=topic)
    stored = row(app, item["item_id"])["topic"]
    assert stored == expected == item["topic"]
    assert len(stored) <= 40 and stored.endswith("…")
    assert not stored.endswith((":…", "：…"))
    assert stored.count("(") == stored.count(")") and stored.count("（") == stored.count("）")


def test_unbroken_long_topic_keeps_a_recognizable_prefix(app):
    topic = "A" * 40
    item = post(app, topic=topic, kind="opaque")
    assert item["topic"] == "A" * 39 + "…"
    for i, (opener, gap, body) in enumerate((("(", "", "A"), ("（", "", "甲"), ("(", " ", "A"), ("（", " ", "甲"))):
        got = post(app, topic=opener + gap + body * (39 - len(gap)), kind=f"opaque-{i}")["topic"]
        assert got != "…" and opener not in got and got.endswith("…")
        assert _topic_title(got) == got


def test_update_card_swap_uses_the_same_clean_topic_trimming(app):
    item = post(app, topic="发布准备", exit="one_step", kind="release", button=("继续", "confirm"))
    topic = "Review quarterly launch (North America and European markets) before publishing"
    updated = app.proactive_exits.update_card(item["item_id"], swap={"topic": topic})
    assert updated and updated["topic"] == "Review quarterly launch…"
    assert row(app, item["item_id"])["topic"] == "Review quarterly launch…"


@pytest.mark.parametrize("template", ["你在 DSH 里做到一半的「{}」", "“{}”, left half done in DSH"])
def test_handoff_topic_read_recovers_old_title_without_rewriting_key(app, template):
    title = "核对" + "甲" * 34 + " Core 的发布检查"
    item = post(app, topic=title, seen=template.format(title), exit="notice", kind="handoff_goal", button=("撤销", "undo"))
    iid = item["item_id"]
    assert item["topic"] == title
    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET topic=? WHERE item_id=?", (title[:40], iid))
    assert app.proactive_exits.get(iid)["topic"] == title
    assert row(app, iid)["topic"] == title[:40]
    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET seen='另一件事' WHERE item_id=?", (iid,))
    assert app.proactive_exits.get(iid)["topic"] == title.split(" ")[0] + "…"


def test_cleaned_topic_still_merges_the_same_open_card(app):
    topic = "Review the customer onboarding experienc"  # 判断链旧入口已经硬切成恰好 40 字
    ask = {"topic": topic, "exit": "one_step", "kind": "review", "button": ("继续", "confirm")}
    first = post(app, **ask)
    second = post(app, **ask)
    assert second["item_id"] == first["item_id"]
    assert row(app, first["item_id"])["topic"] == "Review the customer onboarding…"
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_exits WHERE kind='review'")["n"] == 1

    cjk = {"topic": "汉" * 50, "exit": "one_step", "kind": "review-cjk", "button": ("继续", "confirm")}
    cjk_first = post(app, **cjk)
    assert post(app, **cjk)["item_id"] == cjk_first["item_id"]
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_exits WHERE kind='review-cjk'")["n"] == 1


@pytest.mark.parametrize(("legacy", "topic", "kind"), [
    ("汉" * 40, "汉" * 50, "legacy-cjk"),
    ("汉" * 39 + " ", "汉" * 39 + " 后续内容", "legacy-space"),
])
def test_same_topic_matches_legacy_40_char_rows(app, legacy, topic, kind):
    old = post(app, topic=topic, exit="one_step", kind=kind, button=("继续", "confirm"))
    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET topic=? WHERE item_id=?", (legacy, old["item_id"]))
    again = post(app, topic=topic, exit="one_step", kind=kind, button=("继续", "confirm"))
    assert again["item_id"] == old["item_id"]
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_exits WHERE kind=?", (kind,))["n"] == 1


def test_post_merges_into_the_open_card_and_settled_ones_never_block(app):
    """同一件事（kind + 主题）的卡还开着：改那张，不另出一张，过了多少天都一样；已经了结的（他处理过、做完给过他的）不挡新的一张，刚了结也一样。
    这次该不该再出是判断那一步的事（proactive_triggers），这里不按天数窗口丢。"""
    ask = dict(exit="one_step", button=("好", "confirm"))
    a = post(app, **ask)
    assert post(app, **ask)["item_id"] == a["item_id"]  # 同 kind + 主题、还开着：返回原来那条，不新记
    assert post(app, topic=" 猫粮 快没了 ", did=a["did"], **ask)["item_id"] == a["item_id"]  # 只改主题的空白，卡上做法不变
    assert post(app, kind="event", **ask)["item_id"] != a["item_id"]  # 别的类不算同一件事
    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET created_at=? WHERE item_id=?", (now() - 30 * 86400, a["item_id"]))
    assert post(app, **ask)["item_id"] == a["item_id"]  # 开着就一直是这一张，不看过了几天
    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET created_at=?, status='acted', run_state='done', acted_at=? WHERE item_id=?", (now() - 60, now(), a["item_id"]))
    b = post(app, **ask)
    assert b["item_id"] != a["item_id"]  # 一分钟前才办完：照样可以再出
    d1 = post(app, topic="做完的事")
    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET delivered_at=? WHERE item_id=?", (now(), d1["item_id"]))
    assert post(app, topic="做完的事")["item_id"] != d1["item_id"]  # 做完给过他的不挡下一次的结果
    n1 = post(app, topic="同一个通知", exit="notice")
    assert post(app, topic="同一个通知", exit="notice")["item_id"] != n1["item_id"]  # 通知不合并
    with pytest.raises(ValueError):
        post(app, exit="quiet")
    with pytest.raises(ValueError):
        post(app, button=("随便", "irrelevant"))


def test_suggest_goes_to_main_chat_and_is_listed(app):
    """建议也和别的卡一样发进主聊天（用户 11-13），「主动发现」照常列着。"""
    s = post(app, topic="周末去看展", exit="suggest", button=("看看", "go"))
    r = row(app, s["item_id"])
    assert r["presentation_id"] and r["message_id"] and r["held_reason"] is None
    assert len(main_msgs(app)) == 1 and app.db.one("SELECT COUNT(*) AS n FROM presentations WHERE kind='proactive_card'")["n"] == 1
    assert [x["item_id"] for x in app.proactive_exits.list("suggest")] == [s["item_id"]]
    assert s["item_id"] in [x["item_id"] for x in app.proactive_exits.list()]
    assert app.proactive_exits.list("done") == []
    with pytest.raises(ValueError):
        app.proactive_exits.list("notice")


@pytest.mark.parametrize("limit", [1, 2, 50])
async def test_discovery_limit_counts_visible_pending_cards_not_hidden_history(app, limit):
    """目标页名额不被最后一步、处理过的或删掉的卡占满，较早的待处理建议仍要列出来。"""
    from types import SimpleNamespace

    from pam.initiative.proactive_exits import routes as exit_routes
    from rpc_util import fns
    from pam.chat.sessions import delete_card

    proactive_policy(app, "[budget.tiers]\nnormal = 1000\n")  # 这里验的是目标页列表，不是软预算：放宽预算免得 100+ 张卡被存着
    first = post(app, topic="待处理建议一", exit="suggest", button=("看看", "go"))
    second = post(app, topic="待处理建议二", exit="suggest", button=("看看", "go"))
    for i in range(55):
        deleted = post(app, topic=f"已删的卡{i}")
        r = row(app, deleted["item_id"])
        delete_card(app, r["message_id"], r["presentation_id"])
    acted = post(app, topic="处理过的卡")
    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET status='acted' WHERE item_id=?", (acted["item_id"],))
    result = await fns(exit_routes(app))["proactive.discover.list"]({"limit": limit}, None)
    assert [x["item_id"] for x in result["items"]] == [second["item_id"], first["item_id"]][:limit]
    # 通用 list 保留处理记录的旧语义，只有目标页查询专用过滤。
    assert acted["item_id"] in [x["item_id"] for x in app.proactive_exits.list()]


async def test_discovery_lists_goal_last_step_cards_in_one_step_column(app):
    """接过来的目标交出的最后一步也列进主动发现的「差一步的」（用户 11-27）。"""
    from pam.initiative.proactive_exits import routes as exit_routes
    from rpc_util import fns

    last = post(app, topic="目标最后一步", exit="one_step", kind="last_step", button=("好", "confirm"), own=True)
    result = await fns(exit_routes(app))["proactive.discover.list"]({"limit": 50}, None)
    listed = {x["item_id"]: x for x in result["items"]}
    assert last["item_id"] in listed
    assert listed[last["item_id"]]["exit"] == "one_step"


def test_same_day_results_each_get_their_own_message(app):
    """同一天做完的几件事各发一条、都在对话最新的位置，不并进当天早先那张卡（那张可能早就不在他眼前了，11-12 线上 15 项并进一张清空前的卡）。"""
    a, b, c = post(app, topic="一"), post(app, topic="二"), post(app, topic="三")
    rows = [row(app, x["item_id"]) for x in (a, b, c)]
    assert len({r["presentation_id"] for r in rows}) == 3 and len({r["message_id"] for r in rows}) == 3
    msgs = main_msgs(app)
    assert [json.loads(m["meta"])["item_ids"] for m in msgs] == [[a["item_id"]], [b["item_id"]], [c["item_id"]]]
    meta = json.loads(msgs[0]["meta"])
    assert meta["source"] == "proactive" and meta["category"] == "proactive_card"
    assert msgs[2]["content"].startswith("看到了：看到三\n做了：处理了三")
    pres = app.presentations.get(rows[0]["presentation_id"])
    assert pres["kind"] == "proactive_card" and [x["item_id"] for x in pres["data"]["items"]] == [a["item_id"]]
    assert pres["data"]["day"] == ps.now_local(app).strftime("%Y-%m-%d")


def test_single_item_card_text_and_next_day_new_card(app, monkeypatch):
    a = post(app, topic="一")
    m = main_msgs(app)[0]
    assert m["content"].startswith("看到了：看到一\n做了：处理了一")
    at(app, monkeypatch, 15, day=1)  # 第二天：照样各发各的
    b = post(app, topic="二")
    assert row(app, b["item_id"])["presentation_id"] != row(app, a["item_id"])["presentation_id"]


def test_timely_gets_its_own_card(app):
    a = post(app, topic="普通的")
    t = post(app, topic="航班改了", timely=True, kind="calendar")
    ra, rt = row(app, a["item_id"]), row(app, t["item_id"])
    assert rt["presentation_id"] and rt["presentation_id"] != ra["presentation_id"] and rt["message_id"] != ra["message_id"]
    assert json.loads(main_msgs(app)[-1]["meta"])["priority"] == "high"
    assert len(main_msgs(app)) == 2
    b = post(app, topic="后来的")  # 后来的也是自己一条，在最新的位置
    assert row(app, b["item_id"])["presentation_id"] not in (ra["presentation_id"], rt["presentation_id"]) and len(main_msgs(app)) == 3


def test_one_step_gets_its_own_card_and_is_not_merged(app):
    a = post(app, topic="做完的")
    o = post(app, exit="one_step", topic="水", kind="event", seen="LL：水快喝完了", did="要我下单一桶吗？", button=("好，帮我下单", "confirm"), dismiss="这周不买")
    b = post(app, topic="又做完一件")
    ra, ro, rb = row(app, a["item_id"]), row(app, o["item_id"]), row(app, b["item_id"])
    # 每件事各一条、刚发过一条也照发（没有两条之间的间隔），按发生的先后排在对话里
    assert len({ra["presentation_id"], ro["presentation_id"], rb["presentation_id"]}) == 3 and ro["presentation_id"] and not ro["held_reason"]
    assert [json.loads(m["meta"])["item_ids"] for m in main_msgs(app)] == [[a["item_id"]], [o["item_id"]], [b["item_id"]]]
    t = post(app, exit="one_step", topic="票", kind="event", seen="小周：21 号来杭州", did="要我看票吗？", button=("帮我看票", "confirm"), timely=True)
    assert row(app, t["item_id"])["presentation_id"] not in (None, ra["presentation_id"], ro["presentation_id"], rb["presentation_id"])


# ---------- 暂停着先存，放开合发；安静时段不压卡 ----------
def test_quiet_hours_hold_cards_and_snooze_does_too_then_flush_sends_each(app, monkeypatch):
    at(app, monkeypatch, 23, 30)
    g = app.proactive_exits._gate(False)
    assert ps.in_quiet(ps.now_local(app)) and g and g[0].startswith("安静时段")  # 安静时段站内非紧急的卡也先存着（用户 Q12 推翻 11-12 的「只管通知」）
    assert app.proactive_exits._gate(True) is None  # 紧急的放行
    n = post(app, topic="夜里那件", timely=True)
    assert row(app, n["item_id"])["presentation_id"] and len(main_msgs(app)) == 1
    with app.db.write() as c:
        c.execute("DELETE FROM messages")
        c.execute("DELETE FROM proactive_exits")
        c.execute("DELETE FROM presentations")
    until = ps.now_local(app) + timedelta(hours=3)
    monkeypatch.setattr(ps, "snoozed_until", lambda app: until)
    g = app.proactive_exits._gate(False)
    assert g and g[0] == "暂停中" and g[1] > now()
    a, b = post(app, topic="夜一"), post(app, topic="夜二")
    for x in (a, b):
        r = row(app, x["item_id"])
        assert r["held_reason"] == "暂停中" and r["presentation_id"] is None and r["status"] == "new"
    assert main_msgs(app) == [] and app.proactive_exits.flush() == 0
    at(app, monkeypatch, 15)  # 白天了：暂停解除后再没有别的挡
    monkeypatch.setattr(ps, "snoozed_until", lambda app: None)
    assert app.proactive_exits._gate(False) is None
    assert app.proactive_exits.flush() == 2
    ra, rb = row(app, a["item_id"]), row(app, b["item_id"])
    assert ra["presentation_id"] and rb["presentation_id"] and ra["presentation_id"] != rb["presentation_id"] and ra["held_reason"] is None and rb["held_reason"] is None
    msgs = main_msgs(app)  # 放开了各发各的，按先后排
    assert [json.loads(m["meta"])["item_ids"] for m in msgs] == [[a["item_id"]], [b["item_id"]]]
    assert msgs[0]["content"].startswith("看到了：看到夜一\n做了：处理了夜一\n\n")
    assert app.proactive_exits.flush() == 0


def test_gate_snooze_and_off(app, monkeypatch):
    monkeypatch.setattr(ps, "snoozed_until", lambda a: datetime.now(ps.tz(a)) + timedelta(hours=1))
    s = post(app, topic="暂停时来的")
    assert row(app, s["item_id"])["held_reason"] == "暂停中"
    monkeypatch.setattr(ps, "snoozed_until", lambda a: None)
    proactive_policy(app, "enabled = false\n")
    assert app.proactive_exits._gate(False) == ("主动消息已关闭", None)
    assert app.proactive_exits.flush() == 0
    proactive_policy(app, "enabled = true\n")
    assert app.proactive_exits.flush() == 1  # 打开以后发出去


def test_housekeep_flushes_held(app, monkeypatch):
    monkeypatch.setattr(app.model_sources, "view", lambda refresh=True: {"usable": True, "sources": []})
    until = ps.now_local(app) + timedelta(hours=3)
    monkeypatch.setattr(ps, "snoozed_until", lambda app: until)
    a = post(app, topic="暂停时做完的")
    monkeypatch.setattr(ps, "snoozed_until", lambda app: None)
    out = app.proactive_exits.housekeep()
    assert out["cards_flushed"] == 1 and out["model_notice"] is False and row(app, a["item_id"])["presentation_id"]


# ---------- act ----------
async def test_act_open_returns_file(app):
    art = app.artifacts.create("猫粮比价", "# 猫粮比价\n\n正文", session_id=None)
    it = post(app, artifact_id=art["artifact_id"])
    assert it["file"]["artifact_id"] == art["artifact_id"]
    r = await app.proactive_exits.act(it["item_id"], "open")
    assert r["file"]["artifact_id"] == art["artifact_id"] and r["item"]["status"] == "acted" and r["item"]["acted_at"]
    pres = app.presentations.get(row(app, it["item_id"])["presentation_id"])
    assert pres["data"]["items"][0]["status"] == "acted"  # 卡里那一项跟着改
    with pytest.raises(KeyError):
        await app.proactive_exits.act("pci_missing", "open")
    with pytest.raises(ValueError):
        await app.proactive_exits.act(it["item_id"], "undo")


async def test_act_open_document_and_video_artifacts(app):
    """〔打开〕同一个入口：文档产物（docx）和视频成片（mp4）都回 file（扩展名、类型、产物 id），卡上记成已处理；
    卡上本来就带着同一份 file，端可以不等这一趟请求先进预览页。"""
    import docx

    root = app.ws.root
    d = root / "goals" / "完成美团桶装水下单" / "files"
    d.mkdir(parents=True)
    dp = d / "景田桶装水下单候选.docx"
    doc = docx.Document()
    doc.add_heading("景田桶装水下单候选", level=1)
    doc.save(dp)
    v = root / "outputs" / "卡点成片"
    v.mkdir(parents=True)
    (v / "卡点成片-24秒.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 4096)
    for rel, title, ext, topic in (
        (dp.relative_to(root).as_posix(), "景田桶装水下单候选", "docx", "家里水快喝完"),
        ("outputs/卡点成片/卡点成片-24秒.mp4", "卡点成片", "mp4", "相册新视频"),
    ):
        art = app.artifacts.register(rel, session_id=None, title=title)
        it = post(app, topic=topic, artifact_id=art["artifact_id"])
        assert it["file"]["artifact_id"] == art["artifact_id"] and it["file"]["ext"] == ext and it["button"]["action"] == "open"
        r = await app.proactive_exits.act(it["item_id"], "open")
        assert r["file"]["artifact_id"] == art["artifact_id"] and r["file"]["ext"] == ext and r["item"]["status"] == "acted"


async def test_act_open_missing_artifact_keeps_item(app):
    """产物已经删掉：act 回「不在了」（KeyError → not_found），这一项不记成已处理；端上的〔打开〕不靠这一趟回话，仍会进预览页。"""
    art = app.artifacts.create("猫粮比价", "# 猫粮比价\n\n正文", session_id=None)
    it = post(app, artifact_id=art["artifact_id"])
    with app.db.write() as c:
        c.execute("UPDATE artifacts SET deleted=1 WHERE artifact_id=?", (art["artifact_id"],))
    with pytest.raises(KeyError):
        await app.proactive_exits.act(it["item_id"], "open")
    assert row(app, it["item_id"])["status"] == "new"


async def test_act_undo_finishes_job(app):
    jid = assistant_task(app, "跟进猫抓板快递", object_key="猫抓板")
    it = post(app, topic="猫抓板", button=("撤销", "undo"), job_id=jid)
    r = await app.proactive_exits.act(it["item_id"], "undo")
    assert r["item"]["status"] == "undone"
    t = app.db.one("SELECT enabled, finished_reason, finished_at, next_run_at FROM tasks WHERE job_id=?", (jid,))
    assert t["enabled"] == -1 and t["finished_reason"] == "undone" and t["finished_at"] and t["next_run_at"] is None
    assert it["item_id"] not in [x["item_id"] for x in app.proactive_exits.list()]  # 撤销的不列
    r = await app.proactive_exits.act(it["item_id"], "undo")  # 再点：不重复动作
    assert r["item"]["status"] == "undone"


async def test_notice_options_always_have_a_positive_one(app):
    """陈述类（新了解到的你）的选项：主按钮是肯定项「知道了」（只收下，不撤回）；「不对」是次要的，点了撤回那几条认知；
    主按钮传「不对」（wrong）的旧写法：肯定项（ack）的字模型没写 → 没有主按钮，次要的「不对」也不单独出，一组选项不会只剩否定项。"""
    from pam.mem.memory_source import RETRACTED

    def mk(cid: str):
        with app.db.write() as c:
            c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,status,created_at) VALUES(?,?,?,?,?,?)", (cid, "fact", "他在养猫", "file", "kept", now()))

    mk("claim_ack00000001")
    it = post(app, exit="notice", topic="学到了", button=("不对", "wrong"), payload={"claim_ids": ["claim_ack00000001"], "trigger_id": "trg_x"})
    out = app.proactive_exits.get(it["item_id"])
    assert out["button"] == {"label": "", "action": "ack"} and out["dismiss"] is None and out["mute"]
    r = await app.proactive_exits.act(it["item_id"], "ack")  # 收下：认知不动
    assert r["item"]["status"] == "acted"
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id=?", ("claim_ack00000001",))["status"] == "kept"
    mk("claim_wrong0000001")
    it = post(app, exit="notice", topic="学到了2", button=("记下了", "ack"), dismiss="这条不准", payload={"claim_ids": ["claim_wrong0000001"]})  # 两个字都是模型写的
    out = app.proactive_exits.get(it["item_id"])
    assert out["button"] == {"label": "记下了", "action": "ack"} and out["dismiss"] == {"label": "这条不准"}
    r = await app.proactive_exits.act(it["item_id"], "no")  # 次要按钮：撤回
    assert r["item"]["status"] == "declined"
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id=?", ("claim_wrong0000001",))["status"] == RETRACTED


async def test_legacy_wrong_card_reads_as_ack_with_wrong_secondary(app):
    """旧版本发出的卡（库里 button_action=wrong）：读出来是没有字的 ack（不显示），次要的「不对」不单独出；旧端发来的 wrong 照旧撤回，新端发来的 ack 只收下。"""
    from pam.mem.memory_source import RETRACTED

    for cid in ("claim_old000000001", "claim_old000000002"):
        with app.db.write() as c:
            c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,status,created_at) VALUES(?,?,?,?,?,?)", (cid, "fact", "他在养猫", "file", "kept", now()))
    a = post(app, exit="notice", topic="旧1", button=("打开", "open"), payload={"claim_ids": ["claim_old000000001"]})
    b = post(app, exit="notice", topic="旧2", button=("打开", "open"), payload={"claim_ids": ["claim_old000000002"]})
    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET button_label='不对', button_action='wrong', dismiss_label=NULL WHERE item_id IN (?,?)", (a["item_id"], b["item_id"]))
    out = app.proactive_exits.get(a["item_id"])
    assert out["button"] == {"label": "", "action": "ack"} and out["dismiss"] is None
    await app.proactive_exits.act(a["item_id"], "ack")
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id=?", ("claim_old000000001",))["status"] == "kept"
    await app.proactive_exits.act(b["item_id"], "wrong")
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id=?", ("claim_old000000002",))["status"] == RETRACTED


async def test_act_no_on_one_step_only_closes_this_card(app):
    q = app.bus.subscribe()
    it = post(app, exit="one_step", topic="桶装水", kind="event", seen="LL：家里水快喝完了", did="要我在美团下单一桶吗？", button=("好，帮我下单", "confirm"),
              dismiss="这周不买", payload={"actor": "LL", "body": "家里水快喝完了", "conversation": "LL"})
    r = await app.proactive_exits.act(it["item_id"], "no")
    assert r["item"]["status"] == "declined" and r["item"]["said"] is None
    pres = app.presentations.get(row(app, it["item_id"])["presentation_id"])
    kept = pres["data"]["items"][0]  # 处理过的卡点开还要看得到原文
    assert kept["seen"] == "LL：家里水快喝完了" and kept["did"] == "要我在美团下单一桶吗？" and kept["dismiss"]["label"] == "这周不买"
    acted = [e["payload"] for e in drain(q) if e["event"] == PROACTIVE_OFFER_ACTED]
    assert acted and acted[0]["action"] == "declined" and acted[0]["item_id"] == it["item_id"]
    assert proactive_dont.active(app.db) == []  # 「先不用」只收起这一张：不记成说过不要


async def test_act_no_on_done_emits_no_decline(app):
    it = post(app, topic="做完的", kind="feed")
    q = app.bus.subscribe()
    await app.proactive_exits.act(it["item_id"], "no")
    assert not [e for e in drain(q) if e["event"] == PROACTIVE_OFFER_ACTED]
    assert proactive_dont.active(app.db) == []


def test_no_default_button_text_in_code(app):
    """卡上按钮的字只来自调用方（模型写的字段）：label 为空 = 没有这个按钮，次要按钮也跟着不出，text_of 不写空方括号；mute 是结构化操作，照常在。"""
    n = post(app, exit="notice", topic="没写字", seen="看到了一件事", did="记下一件事", button=("", "undo"), dismiss="先不用")
    out = app.proactive_exits.get(n["item_id"])
    assert out["button"] == {"label": "", "action": "undo"} and out["dismiss"] is None
    assert app.proactive_exits.text_of(n["item_id"]) == "看到了：看到了一件事\n记下一件事"
    assert row(app, n["item_id"])["button_label"] == ""


def test_text_of_three_lines(app):
    o = post(app, exit="one_step", topic="水", seen="LL：水快喝完了", did="要我下单一桶吗？", button=("好，帮我下单", "confirm"), dismiss="这周不买")
    assert app.proactive_exits.text_of(o["item_id"]) == "看到了：LL：水快喝完了\n备好了：要我下单一桶吗？\n[好，帮我下单]  [这周不买]"
    d = post(app, topic="比价", seen="猫粮快没了", did="比了三家")
    assert app.proactive_exits.text_of(d["item_id"]) == "看到了：猫粮快没了\n做了：比了三家\n[打开]"
    n = post(app, exit="notice", topic="通知", seen="模型都连不上", did="去换一个", button=("换模型", "fix"))
    assert app.proactive_exits.text_of(n["item_id"]) == "看到了：模型都连不上\n去换一个\n[换模型]"


@pytest.mark.cfg(language="en")
def test_english_card_labels_use_ascii_separator_in_text_and_delivery(app):
    """英文实例的标签尾用 ASCII 冒号加空格（Suggest: / Did: / Ready:）：text_of 和实际投递的消息正文一致，
    不再出现「Suggest：」「Did：」。只换标签分隔符，中文实例另有用例守住。"""
    for exit_name, action, label, did in (
        ("suggest", "go", "Suggest", "I can put it together"),
        ("done", "open", "Did", "Put it together"),
        ("one_step", "confirm", "Ready", "Ask whether to go ahead"),
    ):
        it = app.proactive_exits.post(exit=exit_name, seen="Saw something", did=did, button=("Go", action),
                                      topic=f"English {exit_name}", kind=f"english_{exit_name}")
        text = app.proactive_exits.text_of(it["item_id"])
        assert text.startswith("Saw: Saw something\n")
        assert f"\n{label}: {did}" in text
        assert f"{label}：" not in text
        visible = delivered_text(app, it["item_id"])
        assert f"\n{label}: {did}" in visible and "：" not in visible


@pytest.mark.cfg(language="en")
def test_english_label_fix_keeps_body_and_quoted_punctuation(app):
    """只动标签后的分隔符：正文和引文里的冒号（包括全角冒号）、引号原样留在消息正文里。"""
    did = 'He wrote "A: B" and “C：D” unchanged.'
    it = app.proactive_exits.post(exit="done", seen="Saw something", did=did, button=("Open", "open"),
                                  topic="English punctuation", kind="english_punctuation")
    assert it["did"] == did
    text = app.proactive_exits.text_of(it["item_id"])
    assert text == f"Saw: Saw something\nDid: {did}\n[Open]"
    assert f"Saw: Saw something\nDid: {did}" in delivered_text(app, it["item_id"])


def test_chinese_label_separator_stays_fullwidth_in_text_and_delivery(app):
    """中文实例原格式不变：标签后仍是全角冒号「看到了：」「做了：」；正文 / 引文里的标点也不动。"""
    did = '复核了「A：B」和“C：D”，原样保留。'
    it = app.proactive_exits.post(exit="done", seen="看到一件事：保持原样", did=did, button=("打开", "open"),
                                  topic="中文标点", kind="zh_punctuation")
    assert it["did"] == did
    text = app.proactive_exits.text_of(it["item_id"])
    assert text == f"看到了：看到一件事：保持原样\n做了：{did}\n[打开]"
    assert f"看到了：看到一件事：保持原样\n做了：{did}" in delivered_text(app, it["item_id"])


# ---------- 模型出问题 ----------
def CONFIGURED_SOURCE(usable: bool = False) -> list[dict]:
    """一条「用户真配过」的模型来源（1.3 的口径：有 user / share / 真平台 provider 才算配过）。
    连不上是一回事、从没配过是另一回事：坏的时候给一条带 state 的坏来源，才走得到「模型都连不上」那张卡；
    好了的时候同一条来源是干净的（in_use 还是它），模型恢复后不该再报出别的毛病。"""
    if usable:
        return [{"id": "u1", "kind": "user", "name": "我的 Key", "enabled": True, "in_use": True, "checks": []}]
    return [{"id": "u1", "kind": "user", "name": "我的 Key", "enabled": True, "in_use": True, "state": "unauthorized", "state_msg": "Key 不对"}]


async def test_model_notice_once_and_cleared_on_recovery(app, monkeypatch):
    state = {"usable": False}
    monkeypatch.setattr(app.model_sources, "view", lambda refresh=True: {"usable": state["usable"], "sources": CONFIGURED_SOURCE(state["usable"])})
    n = app.proactive_exits.model_notice()
    assert n and n["exit"] == "notice" and n["kind"] == "model" and n["button"] == {"label": "去设置", "action": "fix"} and n["timely"]  # 程序直接发的通知：按钮用固定文案
    assert n["topic"] == "模型" and "unusable" not in app.proactive_exits.text_of(n["item_id"])  # 卡上不露内部状态词
    assert app.proactive_exits.model_notice() is None  # 同一个问题只说一次
    assert app.db.one("SELECT COUNT(*) AS c FROM proactive_exits WHERE kind='model'")["c"] == 1
    r = await app.proactive_exits.act(n["item_id"], "fix")
    assert r["open"] == "settings.models"
    state["usable"] = True
    assert app.proactive_exits.model_notice() is None and json.loads(app.db.kv_get(MODEL_NOTICE)) == {}  # 好了清掉记录
    state["usable"] = False
    assert app.proactive_exits.model_notice() is not None  # 再坏：再说一次
    assert app.db.one("SELECT COUNT(*) AS c FROM proactive_exits WHERE kind='model'")["c"] == 2


def test_model_notice_for_in_use_source_state(app, monkeypatch):
    src = {"id": "s1", "name": "朋友的算力", "in_use": True, "state": "quota", "state_msg": "今天额度用完了"}
    monkeypatch.setattr(app.model_sources, "view", lambda refresh=True: {"usable": True, "sources": [src]})
    n = app.proactive_exits.model_notice()
    assert n and "朋友的算力" in n["seen"] and "今天额度用完了" in n["seen"] and n["topic"] == "朋友的算力"
    assert app.proactive_exits.model_notice() is None


# ---------- tasks：自建跟进的边界 ----------
def test_track_does_not_judge_by_title_words(app):
    # F-06：不按标题里的词拒（「提醒」「每天」「简报」）；该不该建由建它的那一步判断，任务说明开头仍写着只看变化
    for title in ("跟进每天的退款进度", "跟进提醒过的那张发票"):
        r = app.tasks.track(title, "x", "interval@4h", done_when="到账", object_key=title, announce=False)
        assert r["created"] and app.tasks.get(r["job_id"])["prompt"].startswith("这是 Familiar 自己建的跟进")


def test_track_caps_assistant_tasks_and_lists_what_is_followed(app):
    titles = {f"跟进第{i}单" for i in range(5)}
    for title in titles:
        assistant_task(app, title, object_key=title, age_days=2)
    with pytest.raises(ValueError):
        app.tasks.track("跟进第六单", "去看物流", "interval@4h", done_when="已签收", object_key="单号6", announce=False)
    assert app.tasks.assistant_active() == 5
    listing = app.tasks.following()
    assert all(title in listing for title in titles) and "跟进第六单" not in listing
    assistant_task(app, "他自己建的", object_key="自己的", created_by="user")
    assert app.tasks.assistant_active() == 5 and "他自己建的" not in app.tasks.following()


async def test_track_new_posts_notice_with_undo(app):
    r = app.tasks.track("跟进猫抓板快递", "去拼多多看物流", "interval@4h", done_when="物流显示已签收", object_key="猫抓板")
    assert r["created"]
    job = app.db.one("SELECT * FROM tasks WHERE job_id=?", (r["job_id"],))
    assert job["created_by"] == "assistant" and job["prompt"].startswith("这是 Familiar 自己建的跟进：只去看「猫抓板」")
    n = app.db.one("SELECT * FROM proactive_exits WHERE job_id=?", (r["job_id"],))
    assert n["exit"] == "notice" and n["kind"] == "tracking" and n["button_action"] == "undo" and "物流显示已签收" in n["did"]
    await app.proactive_exits.act(n["item_id"], "undo")
    job = app.db.one("SELECT enabled, finished_reason FROM tasks WHERE job_id=?", (r["job_id"],))
    assert job["enabled"] == -1 and job["finished_reason"] == "undone"
    # announce=False（proactive_work 的跟进由做完卡带撤销）：不另发通知
    r2 = app.tasks.track("跟进收纳盒快递", "去看物流", "interval@4h", done_when="已签收", object_key="收纳盒", announce=False)
    assert r2["created"] and not app.db.one("SELECT 1 AS x FROM proactive_exits WHERE job_id=?", (r2["job_id"],))


async def test_quiet_tracking_is_not_closed_by_day_count(app, monkeypatch):
    # F-04：不再按「几天没变化」替模型收掉；继续、放慢还是停掉由每次运行的 worker 自己决定（tests/test_track_prompts.py）
    idle = assistant_task(app, "跟进猫抓板快递", object_key="猫抓板", age_days=40)
    monkeypatch.setattr(app.model_sources, "view", lambda refresh=True: {"usable": True, "sources": []})
    assert app.proactive_exits.housekeep()["closed"] == 0
    assert app.db.one("SELECT enabled FROM tasks WHERE job_id=?", (idle,))["enabled"] == 1
    assert not app.db.one("SELECT 1 AS x FROM proactive_exits WHERE job_id=? AND kind='tracking'", (idle,))


async def test_model_card_closed_when_models_work_again(app, monkeypatch):
    """11-15 sunny 第二轮：没配模型时出的「模型都连不上」卡，配好之后不能一直留着让人去点。"""
    state = {"usable": False}
    monkeypatch.setattr(app.model_sources, "view", lambda refresh=True: {"usable": state["usable"], "sources": CONFIGURED_SOURCE(state["usable"])})
    ex = app.proactive_exits
    n = ex.model_notice()
    assert n and ex.is_open(ex.get(n["item_id"]))
    assert ex.model_notice() is None and ex.is_open(ex.get(n["item_id"])), "还连不上：卡留着"
    state["usable"] = True
    assert ex.model_notice() is None
    got = ex.get(n["item_id"])
    assert not ex.is_open(got) and got["progress"]["state"] == "closed" and "模型已经能用了" in got["progress"]["label"]
    state["usable"] = False
    n2 = ex.model_notice()
    assert n2 and n2["item_id"] != n["item_id"] and ex.is_open(ex.get(n2["item_id"])), "再坏：新说一次，不翻出旧卡"


async def test_model_card_closed_the_moment_models_change(app, monkeypatch):
    """11-15 sunny：配好模型后那张「模型都连不上」的卡要当场收，不是等下一轮例行检查（最久隔一小时）。"""
    state = {"usable": False}
    monkeypatch.setattr(app.model_sources, "view", lambda refresh=True: {"usable": state["usable"], "sources": CONFIGURED_SOURCE(state["usable"])})
    ex = app.proactive_exits
    n = ex.model_notice()
    assert n and ex.is_open(ex.get(n["item_id"]))
    app.bus.emit("models.updated", {"order": []})
    assert ex.is_open(ex.get(n["item_id"])), "模型还是连不上：卡留着"
    state["usable"] = True
    app.bus.emit("models.updated", {"order": ["x"]})
    got = ex.get(n["item_id"])
    assert not ex.is_open(got) and "模型已经能用了" in got["progress"]["label"]
    # 事件只收卡、不出卡：再坏了，要等例行检查才说，且说的是新的一张
    state["usable"] = False
    app.bus.emit("models.updated", {"order": []})
    assert not app.db.one("SELECT 1 AS x FROM proactive_exits WHERE kind='model' AND status='new'")
    n2 = ex.model_notice()
    assert n2 and n2["item_id"] != n["item_id"]


async def test_model_event_with_unreadable_models_does_not_close_cards(app, monkeypatch):
    state = {"usable": False}
    monkeypatch.setattr(app.model_sources, "view", lambda refresh=True: {"usable": state["usable"], "sources": CONFIGURED_SOURCE(state["usable"])})
    ex = app.proactive_exits
    n = ex.model_notice()

    def boom(refresh=True):
        raise RuntimeError("config unreadable")

    monkeypatch.setattr(app.model_sources, "view", boom)
    app.bus.emit("models.updated", {"order": []})
    assert ex.is_open(ex.get(n["item_id"])), "读不出模型状态：不能当成好了"


# ---------- 1.3 全新核从没配过模型：不弹「模型都连不上」 ----------
async def test_brand_new_core_never_says_no_model_is_reachable(app, monkeypatch):
    """全新 Core 一条模型来源都没有（用户 API / 共享算力 / 本地引擎都没有）：sources 是空列表。
    这不是「模型坏了」，是「还没配」——主动卡静默，交给 ModelGate 那道唯一的模型闸门（D4 / 6.1-④）。"""
    monkeypatch.setattr(app.model_sources, "view", lambda refresh=True: {"usable": False, "sources": []})
    ex = app.proactive_exits
    assert ex.model_notice() is None
    assert not app.db.one("SELECT 1 AS x FROM proactive_exits WHERE kind='model'")
    assert app.db.kv_get(MODEL_NOTICE) in (None, "", "{}")  # 连「说过了」的记录都不写：下次配好也不会翻旧账
    assert ex._model_problem({"usable": False, "sources": []}) == (None, "", "", None)


async def test_platform_row_without_providers_is_not_a_configured_model(app, monkeypatch):
    """平台模型那一行（kind=platform）是发行方自带的那条：没有 provider（或探测判死）时它等于「这核还没有能用的模型」，
    与「一条来源都没有」同样静默；真有 provider 的测试核 / 平台核照旧会得到那张卡（见上面几条）。"""
    ex = app.proactive_exits
    bare = {"usable": False, "sources": [{"id": "platform", "kind": "platform", "name": "平台模型", "providers": [], "enabled": True}]}
    assert ex._model_problem(bare)[0] is None
    dead = {"usable": False, "sources": [{"id": "platform", "kind": "platform", "name": "平台模型", "providers": ["p1"], "reachable": False, "enabled": True}]}
    assert ex._model_problem(dead)[0] is None
    live = {"usable": False, "sources": [{"id": "platform", "kind": "platform", "name": "平台模型", "providers": ["p1"], "reachable": True, "enabled": True}]}
    assert ex._model_problem(live)[0] == "unusable"  # 有真 provider 却全连不上：这才是要说的事


async def test_local_engine_and_share_count_as_configured(app):
    """本地引擎（model/engines.adopt 登记的就是一条 kind=user 的来源）和朋友的共享算力（kind=share）都算「配过」：
    它们坏了要照旧说「模型都连不上」，别被 1.3 的静默吞掉。"""
    ex = app.proactive_exits
    for row in ({"id": "e1", "kind": "user", "name": "本机 Strata", "base_url": "http://127.0.0.1:18099/v1", "enabled": True},
                {"id": "s1", "kind": "share", "name": "朋友的机器", "enabled": True}):
        assert ex._model_problem({"usable": False, "sources": [row]})[0] == "unusable", row
