# 忘掉的连带清理（docs/design/forget-cascade.md「忘掉」）：T-098 同一份清理清单、T-099 后台读者排除遗忘围栏、T-100 备份和导出包、T-101 忘掉这个人先过「说法太宽」。
# 跑：PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_forget_cleanup.py
from __future__ import annotations

import logging
import sqlite3

import pytest

from pam.store.db import dumps, now


def seed_everywhere(app):
    """「阿杰」这件事散落在记忆文件之外的各处。"""
    t = now()
    src = app.session_store.add_message("main", "user", "我前任叫阿杰，周末又碰见他了")
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at,source_message_id) VALUES('clm_a','fact','用户的前任叫阿杰','x','','kept','r',?,?)", (t, src))
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at) VALUES('clm_c','fact','养了一只橘猫','x','','kept','r',?)", (t,))
        c.execute("INSERT INTO memory_changes(change_id,claim_id,action,text,reason,other_claim_id,created_at) VALUES('chg1','clm_c','merged','养了一只橘猫','和「前任阿杰送的猫」合并','clm_a',?)", (t,))
        c.execute("INSERT INTO memory_changes(change_id,claim_id,action,text,reason,created_at) VALUES('chg2','clm_c','added','养了一只橘猫','',?)", (t,))
        c.execute("INSERT INTO workflow_runs(run_id, workflow, trigger, status, started_at) VALUES('wf1','consolidate','t','succeeded',?)", (t,))
        c.execute("INSERT INTO workflow_steps(run_id, step, kind, status, output, started_at) VALUES('wf1','extract','llm','succeeded',?,?)", (dumps({"rows": ["前任阿杰"]}), t))
        c.execute("INSERT INTO proactive_triggers(trigger_id,kind,key,title,detail,created_at) VALUES('tr1','chat','k1','问问阿杰的事','',?)", (t,))
        c.execute("INSERT INTO proactive_triggers(trigger_id,kind,key,title,detail,refs,created_at) VALUES('tr2','chat','k2','周末计划','',?,?)", (dumps([f"msg:{src}"]), t))
        c.execute("INSERT INTO events(type,payload,ts) VALUES('event.in',?,?)", (dumps({"text": "阿杰：周末有空吗"}), t))
        c.execute("INSERT INTO phone_runs(run_id,node_id,session_id,goal,status,started_at,updated_at) VALUES('prun_aj','n1','main','给阿杰发条消息','done',?,?)", (t, t))
        c.execute("INSERT INTO pay_orders(order_id,session_id,run_id,app,amount_minor,facts,seen_at,last_at) VALUES('po1','main','prun_aj','淘宝',100,?,?,?)",
                  (dumps({"items": ["送阿杰的生日礼物"]}), t, t))
        c.execute("INSERT INTO feed_mentions(mention_id,message_id,quote,kind,what,created_at) VALUES('fm1',?,'周末又碰见他了','interest','碰见熟人',?)", (src, t))
        c.execute("INSERT INTO feed_mentions(mention_id,message_id,quote,kind,what,created_at) VALUES('fm2',NULL,'想多看看猫','interest','猫',?)", (t,))
    app.db.kv_set("feed.taste", "喜欢猫。常聊起阿杰。")
    with app.db.write() as c:
        c.execute("INSERT INTO proactive_exits(item_id,exit,seen,did,why,created_at) VALUES('px1','notice','看到阿杰发了动态','','',?)", (t,))
    app.ws.write("MEMORY.md", "# MEMORY\n\n- 前任叫阿杰\n- 养了一只橘猫\n")
    return src


async def test_chat_forget_sweeps_the_whole_list_and_blocks_topic(app):
    src = seed_everywhere(app)
    gid = app.goals.create("学做饭")["goal_id"]
    with app.db.write() as c:
        c.execute("INSERT INTO goal_loop_runs(run_id,goal_id,trigger,status,started_at,note) VALUES('lr1',?,'schedule','done',?,'帮他查阿杰推荐的菜谱')", (gid, now()))
    res = app.forget.execute(["阿杰"])
    db = app.db
    assert not db.one("SELECT 1 AS x FROM memory_changes WHERE change_id='chg1'") and db.one("SELECT 1 AS x FROM memory_changes WHERE change_id='chg2'")
    assert "阿杰" not in (db.one("SELECT output FROM workflow_steps")["output"] or "")
    assert {r["trigger_id"] for r in db.all("SELECT trigger_id FROM proactive_triggers")} == set()  # tr2 引用了被围住的消息
    assert not db.one("SELECT 1 AS x FROM events WHERE payload LIKE '%阿杰%'")
    assert "阿杰" not in db.one("SELECT goal FROM phone_runs WHERE run_id='prun_aj'")["goal"]
    assert db.one("SELECT facts FROM pay_orders")["facts"] == "{}"
    assert db.one("SELECT note FROM goal_loop_runs WHERE run_id='lr1'")["note"] is None
    assert {r["mention_id"] for r in db.all("SELECT mention_id FROM feed_mentions")} == {"fm2"}
    assert db.kv_get("feed.taste") is None
    px = db.one("SELECT status, seen FROM proactive_exits WHERE item_id='px1'")
    assert px["status"] == "expired" and px["seen"] == ""
    cats = {c["category"] for c in res["cleared"]}
    assert "后台留下的记录（步骤、主动消息、手机任务、动态）" in cats


async def test_topic_forget_scrubs_card_snapshot_and_replay_of_legacy_ack(app, monkeypatch):
    from test_proactive_card_act_rpc import make_confirm_card, rpc_handler

    monkeypatch.setattr(app.agent.queue, "draining", lambda: True)
    card = make_confirm_card(app)
    params = {"item_id": card["item_id"], "card_revision": card["card_revision"], "request_id": "remembered", "action": "confirm"}
    act = rpc_handler(app)
    ack = await act(params, None)
    assert ack["accepted"] and "开会" in ack["item"]["seen"]
    # 旧版本把当时的整张卡嵌入持久化回执。
    with app.db.write() as c:
        c.execute("UPDATE proactive_action_requests SET ack=? WHERE request_id=?", (dumps(ack), params["request_id"]))

    app.forget.execute(["开会"])
    assert app.db.one("SELECT snapshot FROM proactive_action_attempts WHERE attempt_id=?", (ack["attempt_id"],))["snapshot"] == "{}"
    assert "开会" not in app.db.one("SELECT ack FROM proactive_action_requests WHERE request_id=?", (params["request_id"],))["ack"]
    replay = await act(params, None)
    assert replay["accepted"] and replay["attempt_id"] == ack["attempt_id"] and replay["message_id"] == ack["message_id"]
    assert replay["item"]["status"] == "expired" and "开会" not in dumps(replay)


async def test_confirm_blocks_topic_and_says_so(app):
    app.ws.write("MEMORY.md", "# MEMORY\n\n- 前任叫阿杰\n")
    plan = app.forget.plan(["阿杰"], "main")
    app.session_store.add_message("main", "user", "嗯，清吧")
    out = app.forget.confirm(plan["plan_id"], "main")
    assert out["blocked"] and "以后也不再记" in out["note"]
    assert "阿杰" in app.forget.blocked()["terms"]


async def test_skills_listed_in_preview_and_scrubbed(app):
    d = app.skills.root / "weekend_plans"
    d.mkdir(parents=True)
    (d / "skill.yaml").write_text("name: weekend_plans\ntitle: 周末安排\ndescription: 帮他排周末\ncategory: life\n")
    (d / "SKILL.md").write_text("# 周末安排\n\n- 周六上午别排事\n- 别约阿杰\n")
    plan = app.forget.plan(["阿杰"], "main")
    sk = next(c for c in plan["categories"] if c["category"] == "你的技能里记着的")
    assert sk["names"] == ["周末安排"]
    app.forget.execute(["阿杰"])
    body = (d / "SKILL.md").read_text()
    assert "阿杰" not in body and "周六上午别排事" in body


async def test_memory_page_delete_sweeps_by_line_text(app):
    t = now()
    with app.db.write() as c:
        c.execute("INSERT INTO proactive_triggers(trigger_id,kind,key,title,detail,created_at) VALUES('tr9','chat','k9','他在考虑换到杭州的工作','',?)", (t,))
        c.execute("INSERT INTO proactive_triggers(trigger_id,kind,key,title,detail,created_at) VALUES('tr8','chat','k8','周末看电影','',?)", (t,))
    app.ws.write("MEMORY.md", "# MEMORY\n\n- 他在考虑换到杭州的工作\n")
    app.forget.cascade("MEMORY.md", "- 他在考虑换到杭州的工作")
    assert {r["trigger_id"] for r in app.db.all("SELECT trigger_id FROM proactive_triggers")} == {"tr8"}


async def test_pulled_goal_and_project_status_deleted(app):
    from pam.mem.history_loop import ORIGIN, SCHEMA

    with app.db.write() as c:
        for stmt in SCHEMA:
            c.execute(stmt)
        c.execute("INSERT INTO history_projects(project,name,goal,progress,updated_at) VALUES('/p/aj','aj-shop','帮阿杰做网店','做到一半',?)", (now(),))
        c.execute("INSERT INTO history_projects(project,name,goal,progress,updated_at) VALUES('/p/cat','cat','猫的日记','开头',?)", (now(),))
    g = app.goals.create("给阿杰的网店收尾", "", "要做什么：给阿杰的网店收尾\n出处：Claude Code · /p/aj · 11-10")
    app.goals.goal_dir(app.goals._row(g["goal_id"]))
    with app.db.write() as c:
        c.execute("UPDATE goals SET loop_cfg=? WHERE goal_id=?", (dumps({"origin": ORIGIN}), g["goal_id"]))
    mine = app.goals.create("给阿杰挑礼物")["goal_id"]  # 用户自己建的：只报给用户，不删
    app.forget.execute(["阿杰"])
    assert {r["project"] for r in app.db.all("SELECT project FROM history_projects")} == {"/p/cat"}
    assert not app.db.one("SELECT 1 AS x FROM goals WHERE goal_id=?", (g["goal_id"],))
    assert app.db.one("SELECT 1 AS x FROM goals WHERE goal_id=?", (mine,))


def test_diary_source_skips_fenced_hidden_and_background(app):
    from agent_diary import PamSource

    t = now()
    a = app.session_store.add_message("main", "user", "今天去了海边")
    b = app.session_store.add_message("main", "user", "和阿杰吵了一架")
    app.session_store.add_message("main", "user", "内部提示", meta={"hidden": True})
    task = app.session_store.new_session("task", title="查快递")
    app.session_store.add_message(task, "assistant", "快递到了")
    app.forget.execute(["阿杰"])  # 遗忘时原话按行删掉，空了的消息不进日记
    got = [m["content"] for m in PamSource(app.cfg.db_path).messages_between(t - 60, t + 60)]
    assert got == ["今天去了海边"] and a and b


def test_forget_scrubs_diary_db(app):
    from agent_diary.models import Diary

    # 按行删（根因 B）：命中的整行删掉，别的行不动；同一行里的无关句子会一起删，这是「只删命中的行」的代价
    app.diary.store.upsert("owner", Diary(date="2026-11-11", title="周二", diary="今天很开心。\n晚上和阿杰吵了一架。", generated_at="x"))
    app.forget.execute(["阿杰"])
    d = app.diary.store.get("owner", "2026-11-11")
    assert "阿杰" not in d.diary and d.diary == "今天很开心。"


# ---------- T-100 备份和导出包 ----------
async def test_import_old_export_keeps_local_forget_and_forgets_again(app, monkeypatch, tmp_path):
    from pam.datalife import data_controls as dc

    app.ws.write("MEMORY.md", "# MEMORY\n\n- 前任叫阿杰\n- 养了一只橘猫\n")
    old = tmp_path / "old.zip"
    dc.build_archive(app, old)  # 忘掉之前的包：包本身不重写，导入后按禁用表再删（forget_block.reapply）
    app.forget.execute(["阿杰"])
    app.forget.block(["阿杰"])
    dc.apply_archive(app, old, finish=True)
    assert "阿杰" in app.forget.blocked()["terms"]
    assert "阿杰" not in app.ws.read("MEMORY.md") and "橘猫" in app.ws.read("MEMORY.md")


async def test_reset_keeps_blocked_topics(app):
    from pam.datalife import data_controls as dc

    app.forget.block(["阿杰"])
    dc.wipe(app, finish=True)
    assert "阿杰" in app.forget.blocked()["terms"]


# ---------- T-101 忘掉这个人：先过「说法太宽」 ----------
async def test_forget_person_with_common_name_does_not_touch_rules(app):
    from pam.entry.muse_rpc import routes as muse_routes
    from rpc_util import fns

    app.ws.write("memory/people/xiao-yu.md", "---\ndisplay_name: 小雨\nrank: 1\n---\n# 小雨\n")
    rules = "# AGENTS\n\n- 下小雨时提醒带伞\n"
    app.ws.write("AGENTS.md", rules)
    app.ws.write("MEMORY.md", "# MEMORY\n\n- 小雨是用户的同学\n")

    class R:
        pass

    rpc = R()
    rpc.app = app
    out = await fns(muse_routes(rpc.app, None))["people.forget"]({"kind": "person", "slug": "xiao-yu"}, None)
    assert out["removed"] == 1 and out["too_broad"] and out["partial"] and not out["verified_clean"]
    assert app.ws.read("AGENTS.md") == rules


# ---------- FIX-FORGET：换库 / 恢复旧备份之后的墓碑回放 ----------
# V7 现场：forget.tombstone_replay 把 DB 包装传给 forget_run.tombstone_terms/claims（那两个要原始 sqlite3 连接），
# 一行 AttributeError：'DB' object has no attribute 'execute' 被 forget_block.reapply 的宽 except 吞成一条 ERROR，
# 回放整段没跑 → 包里带回来的已删内容复活，用户侧无感。这里的用例钉住「回放真的跑了」和「失败不许静默」。
def test_tombstone_readers_want_raw_connection_not_db_wrapper(app):
    """单点真源：墓碑读取只认原始 sqlite3 连接（口径同 forget_run.replay 的 c）。传 DB 包装当场 TypeError，
    不再在 SELECT 那行炸成 AttributeError 被当成「可恢复」。"""
    from pam.mem import forget_run

    app.forget.execute(["阿杰"])
    for fn in (forget_run.tombstone_terms, forget_run.tombstone_claims):
        with pytest.raises(TypeError) as e:
            fn(app.db)
        assert "sqlite3" in str(e.value) and "DB" in str(e.value)
    with app.db.write() as c:  # 调用点的同一口径：db.write() 里的原始连接
        assert forget_run.tombstone_terms(c) == ["阿杰"]
        assert forget_run.tombstone_claims(c) == []


async def test_import_old_export_replays_tombstones_and_keeps_things_forgotten(app, tmp_path):
    """P1 回归（收单口径）：造一条已遗忘的记录 → 导出旧包 → 忘掉 → 导入 → 断言它没有复活。
    「忘掉」只写墓碑、不进禁用表，换库 / 恢复旧备份之后靠墓碑回放挡住包里带回来的旧内容。
    备注：这一档连 forget_block.reapply 里那句 `forget.execute(_rules)` 一起兜（_rules 含还没解禁的墓碑说法），
    所以它同时钉住「两道都在」；只靠墓碑回放的那一档见下一个用例（解禁话题之后）。"""
    from pam.datalife import data_controls as dc

    app.ws.write("MEMORY.md", "# MEMORY\n\n- 前任叫阿杰\n- 养了一只橘猫\n")
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at)"
                  " VALUES('clm_aj','fact','用户的前任叫阿杰','x','','kept','r',1)")
    old = tmp_path / "old.zip"
    dc.build_archive(app, old)  # 忘掉之前导的包：里面还带着阿杰（包本身不重写）
    app.forget.execute(["阿杰"])
    assert "阿杰" not in app.ws.read("MEMORY.md")
    assert app.db.one("SELECT text, status FROM memory_claims WHERE claim_id='clm_aj'") == {"text": "", "status": "forgotten"}
    assert app.db.one("SELECT 1 AS x FROM forget_tombstones WHERE kind='term' AND term='阿杰'")  # 墓碑是隐私表：换库时和包里的取并集

    dc.apply_archive(app, old, finish=True)  # 换库：包里的旧内容回来了，回放再把它挡住

    assert "阿杰" not in app.ws.read("MEMORY.md") and "橘猫" in app.ws.read("MEMORY.md")
    assert app.db.one("SELECT text, status FROM memory_claims WHERE claim_id='clm_aj'") == {"text": "", "status": "forgotten"}
    assert app.forget._last_replay and app.forget._last_replay["replayed"] is True
    assert app.forget._last_replay["terms"] == 1 and app.forget._last_replay["claims"] == 1


async def test_import_old_export_replays_claim_tombstones_after_topic_release(app, tmp_path):
    """P1 咬人的那一档：话题解禁之后，说法墓碑解禁、禁用表也空了，回放之前的 `forget.execute(_rules)` 一条都不删
    ——「删掉的那几条永远不回来」只剩**编号墓碑**这一道，而它只有 tombstone_replay 会跑。
    V7 的 AttributeError 正是把这一步整段吞掉：导入旧包后 claim 原文（'用户的前任叫阿杰'）连同索引一起回到库里。
    这里断言它没回来（这条用例在修之前是红的）。"""
    from pam.datalife import data_controls as dc

    app.ws.write("MEMORY.md", "# MEMORY\n\n- 前任叫阿杰\n- 养了一只橘猫\n")
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at)"
                  " VALUES('clm_aj','fact','用户的前任叫阿杰','x','','kept','r',1)")
    old = tmp_path / "old.zip"
    dc.build_archive(app, old)
    app.forget.block(["阿杰"])
    app.forget.execute(["阿杰"])
    app.forget.unblock(["阿杰"])  # 解除话题：说法墓碑解禁（released_at 非空），编号墓碑 clm_aj 还在
    assert app.forget.blocked()["terms"] == []
    assert app.db.one("SELECT text, status FROM memory_claims WHERE claim_id='clm_aj'") == {"text": "", "status": "forgotten"}

    dc.apply_archive(app, old, finish=True)  # 换库：旧包把 claim 原文带了回来

    assert app.db.one("SELECT text, status FROM memory_claims WHERE claim_id='clm_aj'") == {"text": "", "status": "forgotten"}  # 没复活
    assert not app.db.all("SELECT ref FROM memory_fts WHERE ref='clm_aj'")  # 那条结论的索引行也没被带回来
    assert app.forget._last_replay and app.forget._last_replay["replayed"] is True
    assert app.forget._last_replay["claims"] == 1 and app.forget._last_replay["claims_settled"] == 1


def test_tombstone_replay_reports_programming_error_instead_of_swallowing(app, monkeypatch, caplog):
    """编程错误（V7 那条 AttributeError）不许静默：带 traceback 按 error 打，并把「墓碑没回放」当状态返回。"""
    from pam.mem import forget_run

    def boom(_app):
        raise AttributeError("'DB' object has no attribute 'execute'")

    monkeypatch.setattr(forget_run, "replay", boom)  # 索引回放那一步照 V7 现场炸
    with caplog.at_level(logging.ERROR, logger="pam.forget"):
        out = app.forget.tombstone_replay()
    assert out["replayed"] is False and out["failed"] == ["fts"]
    assert "墓碑没回放" in out["note"]
    assert app.forget._last_replay is out
    errs = [r for r in caplog.records if r.levelno == logging.ERROR and "墓碑没回放" in r.getMessage()]
    assert errs and errs[0].exc_info and errs[0].exc_info[0] is AttributeError  # 带 traceback、按 error


def test_tombstone_replay_keeps_going_on_recoverable_errors(app, monkeypatch, caplog):
    """可恢复的错（库忙）只记这一步、不炸整次恢复，但同样是可见状态：replayed=False，不假装跑成了。"""
    from pam.mem import forget_run

    def busy(_app):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(forget_run, "replay", busy)
    with caplog.at_level(logging.WARNING, logger="pam.forget"):
        out = app.forget.tombstone_replay()
    assert out["replayed"] is False and out["failed"] == ["fts"]
    assert [r for r in caplog.records if r.levelno == logging.WARNING and "可恢复" in r.getMessage()]
    assert "fts" not in out  # 没跑成的步不写一个 0 冒充结果
