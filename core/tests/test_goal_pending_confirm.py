# 用户自己的目标到了截止时间 / 模型说做完了：进「待确认」（goals.awaiting_confirm，loop.display.waiting_confirm），
# 不再停在「在办」；时间线、消息、状态由 Loops.await_confirm 一个入口写；他确认（标完成）才收尾。接来的目标、系统目标不受影响。
import json

import pytest

from test_last_step import ORIGIN, finish, goal, handoff_goal

from pam.base import locale as i18n
from pam.store.db import now
from pam.tasking import goals as goals_mod
from pam.tasking.loop_display import display
from pam.tasking.loops import Round


def mine(app, title="学会做菜", **kw):
    gid = app.goals.create(title)["goal_id"]
    app.loops.start(gid, done_when="会做 5 道", first="7d", **kw)
    return gid


def last_msg(app):
    r = app.db.one("SELECT content FROM messages WHERE role='assistant' ORDER BY created_at DESC, rowid DESC LIMIT 1")
    return r["content"] if r else ""


def updates(app, gid):
    return [u["title"] for u in app.goals.get(gid).get("updates") or []] or [r["title"] for r in app.db.all("SELECT title FROM goal_updates WHERE goal_id=?", (gid,))]


def disp(app, gid):
    return display(app.loops.view(goal(app, gid)), app.tasks.tz, int(now() * 1000))


def test_model_says_done_puts_own_goal_in_confirm(app):
    gid = mine(app)
    assert not goals_mod.awaiting_confirm(goal(app, gid))
    rnd = Round(app.loops, gid, "lrun_c", "manual")
    rnd.finish("已经会做 5 道了", {})
    app.loops._decide(gid, rnd, "succeeded", "", None)
    g = goal(app, gid)
    assert g["status"] == "active" and goals_mod.awaiting_confirm(g)  # 不替他关
    assert disp(app, gid)["waiting_confirm"] is True and app.loops.view(g)["awaiting_confirm"] is True
    assert i18n.t("goal.update_maybe_done", "zh") in updates(app, gid)
    assert "已经会做 5 道了" in last_msg(app) and "已完成" in last_msg(app)
    app.goals.update(gid, status="completed")  # 他确认：才真正收尾
    g = goal(app, gid)
    assert g["status"] == "completed" and not goals_mod.awaiting_confirm(g)


def test_deadline_puts_own_goal_in_confirm_once(app):
    gid = mine(app, until_at=now() + 60)
    assert not app.loops._expired(goal(app, gid), now())  # 没到点：不动
    assert app.loops._expired(goal(app, gid), now() + 120)
    g = goal(app, gid)
    assert g["loop"] == "finished" and g["loop_reason"] == "deadline" and g["status"] == "active" and goals_mod.awaiting_confirm(g)
    assert disp(app, gid)["waiting_confirm"] is True and disp(app, gid)["finish"] == "deadline"
    assert i18n.t("goal.update_deadline_confirm", "zh") in updates(app, gid)
    assert "到期了" in last_msg(app)
    n = app.db.one("SELECT COUNT(*) AS n FROM messages")["n"]
    app.loops._sweep(now() + 99999)  # loop 已停：不会再说第二次
    assert app.db.one("SELECT COUNT(*) AS n FROM messages")["n"] == n
    app.loops.start(gid, done_when="会做 5 道", first="7d")  # 没做完：重新开始持续推进，不再待确认
    assert not goals_mod.awaiting_confirm(goal(app, gid)) and disp(app, gid)["waiting_confirm"] is False


def test_other_goals_are_not_put_in_confirm(app):
    app.loops.segments.clear()
    imp = handoff_goal(app)  # 接来的目标：照旧走「等你定」，不是待确认
    finish(app, imp, step="发布", did="做了", where="/p/x", effect="上线")
    g = goal(app, imp)
    assert g["loop_reason"] == "last_step" and not goals_mod.awaiting_confirm(g) and disp(app, imp)["waiting_confirm"] is False
    plain = handoff_goal(app, title="没说得出最后一步的接来目标")
    rnd = Round(app.loops, plain, "lrun_p", "manual")
    rnd.finish("做完了", {})
    app.loops._decide(plain, rnd, "succeeded", "", None)
    assert goal(app, plain)["loop_reason"] == "done" and not goals_mod.awaiting_confirm(goal(app, plain))
    done = mine(app, "已经完成的")
    app.goals.update(done, status="completed")
    assert not goals_mod.awaiting_confirm(goal(app, done))
    stopped = mine(app, "他自己停的")
    app.loops.stop(stopped)  # 他手动停：不是到点也不是做完
    assert not goals_mod.awaiting_confirm(goal(app, stopped))


def test_user_visible_texts_are_bilingual_and_have_no_internal_words():
    for k in ("goal.update_deadline_confirm", "loop.msg.confirm_hint", "loop.msg.deadline"):
        for lang in ("zh", "en"):
            t = i18n.t(k, lang, title="x", details="y")
            assert t and not any(w in t for w in ("Core", "loop", "Loop"))
    assert i18n.t("goal.update_deadline_confirm", "zh") != i18n.t("goal.update_deadline_confirm", "en")


@pytest.mark.parametrize("lang,deadline,progress,tried", [
    ("zh", "到期了", "进展：", "试过："),
    ("en", "deadline", "Progress:", "I tried:"),
])
def test_goal_stop_only_reports_recorded_details(app, lang, deadline, progress, tried):
    app.cfg.language = lang
    for saved in (False, True):
        gid = mine(app, "Trip", until_at=now() + 60)
        if saved:
            app.loops.save_state(gid, {"progress": "Booked"})
        assert app.loops._expired(goal(app, gid), now() + 120)
        msg = last_msg(app)
        assert deadline in msg and "—" not in msg and tried not in msg
        assert (progress in msg) == ("Booked" in msg) == saved

    for state in ({}, {"tried": ["Train", "Bus"]}, {"progress": "Booked", "blocked": "Sold out"}):
        gid = mine(app, "Tickets")
        app.loops.save_state(gid, state)
        app.loops._set(gid, loop_stall=99)
        rnd = Round(app.loops, gid, "test_stall", "manual", blocked="Waiting")
        app.loops._decide(gid, rnd, "succeeded", "", None)
        msg = last_msg(app)
        assert "Tickets" in msg and "—" not in msg and goal(app, gid)["loop"] == "stalled"
        assert (progress in msg) == ("Booked" in msg) == ("Sold out" in msg) == bool(state.get("progress"))
        assert (tried in msg) == ("Train" in msg) == ("Bus" in msg) == bool(state.get("tried"))
