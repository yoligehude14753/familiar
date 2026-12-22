# 0.3.9.13 / 0.3.9.16 线上真机连跑暴露的两处（progress-0.3.9.3 11-11 13:28、13:32）：
# ① T1 阶段 2：读完快递后回复末尾说「我会跟着猫抓板这单，物流显示签收就告诉你」，这一轮没调 cron.add，定时任务页里没有。承诺账本
#    （policies/restraint.toml [promise]）原来只认「提醒你 / 到时候告诉你」，这句没被拦。现在「跟着 / 盯着某件事」「到了 / 签收 / 有消息就告诉你」
#    也算承诺；已经有启用中的任务在做同一件事的不重复补建（recurring_work.md：已经有跟这单的任务就不再建）。
#    F-01（「写死的规则」清理）之后这道词表护栏整条删了：答应了就当场建只写在系统提示里，这里的用例改成断言不再补步。
# ② T2 重放：事件入口上线前入库的旧通知行「通知 Shell · LL：LL · LL：LL：家里水快喝完了…」反解出来 App 名是 Shell（adb 发的测试通知）、
#    正文里叠着发言人，触发标题成了「Shell · LL：LL：LL · LL：LL：…」，提议记录里 app=Shell。
# 假模型；夹具借 test_restraint、test_fix0396_replay_event。
from __future__ import annotations

import json

from conftest import finish, step_of, tool_call
from test_proactive_event_chain import chain, notif, phone  # noqa: F401
from test_proactive_pipeline import _companion_defaults, _restore_design_state  # noqa: F401
from test_proactive_triggers import obs, work_rows

from pam.ingest import inbox
from pam.initiative.proactive_events import event_fields
from pam.entry.rpc import Rpc

SAID = "待收货里有 5 单，真正在路上的只有 1 件：猫抓板，邮政快递，最新状态是「商家已发货，正在取件」。\n\n我会跟着猫抓板这单，物流显示签收就告诉你；不想跟说一声就停。"
TRACK = dict(title="跟进猫抓板快递", prompt="用 phone.use 打开拼多多 → 个人中心 → 待收货 → 猫抓板 → 查看物流，状态变了才告诉他", schedule_key="daily@09:00",
             done_when="物流显示已签收", object_key="猫抓板")
WATER = "家里水快喝完了，是不是要买水了"
OLD_SHELL = f"通知 Shell · LL：LL · LL：LL：{WATER}"  # 线上 obs_4a82d552bc21 的原文


def ledger(app) -> list[dict]:
    p = app.cfg.data_dir / "promises.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def hidden_checks(app) -> list[dict]:
    return app.db.all("SELECT content FROM messages WHERE meta LIKE '%promise_check%'")


# ---------- ① 说了会跟着、没建任务：不再按词表补步（F-01） ----------
async def test_t1_follow_parcel_reply_is_not_scanned(app, fake_llm):
    fake_llm.push(SAID)
    await app.agent.run_turn("我有什么快递在路上？", session_id="main")
    assert not hidden_checks(app) and len(fake_llm.calls) == 1 and ledger(app) == []


async def test_t1_task_built_in_same_turn(app, fake_llm):
    fake_llm.push(tool_call("cron.add", **TRACK), SAID)
    await app.agent.run_turn("我有什么快递在路上？", session_id="main")
    assert not hidden_checks(app) and len(fake_llm.calls) == 2 and ledger(app) == []
    assert [j["title"] for j in app.tasks.list()] == ["跟进猫抓板快递"]


# ---------- ② 提议里的 App 名和发言人 ----------
def test_legacy_row_with_stacked_speaker_and_shell_app():
    assert inbox.parse_notification_text(OLD_SHELL) == {"app": "", "conversation": "LL", "actor": "LL", "body": WATER, "group": False, "direction": "in"}
    # 真 App 的旧行照旧；群聊最后一行的发言人前缀叠了也只留一次
    assert inbox.parse_notification_text(f"通知 微信 · LL：{WATER}")["app"] == "微信"
    g = inbox.parse_notification_text(f"通知 微信 · 一家人：LL：在吗\n妈妈：妈妈：{WATER}")
    assert (g["conversation"], g["actor"], g["body"], g["group"]) == ("一家人", "妈妈", WATER, True)
    assert inbox.strip_prefix(f"LL · LL：LL：{WATER}", "LL") == WATER and inbox.strip_prefix("LL：LL", "LL") == "LL"
    assert inbox.strip_prefix("LL", "LL") == "LL" and inbox.strip_prefix("LLM 很好用", "LL") == "LLM 很好用"


def test_adb_posted_notification_has_no_app_name():
    ev = inbox.notification_event(notif(text=WATER, package="com.android.shell", app_name="Shell", key="0|com.android.shell|LL"))
    assert ev["app"] == "" and ev["package"] == "com.android.shell" and (ev["conversation"], ev["actor"], ev["body"]) == ("LL", "LL", WATER)
    assert ev["cls"] == "message"  # 事件照常进：测试和重放靠它
    assert inbox.notification_event(notif(text=WATER))["app"] == "微信"


def test_event_title_says_speaker_once():
    base = {"obs_id": "o1", "source": "android.notifications", "cls": "message", "conversation": "LL", "actor": "LL", "body": WATER}
    assert event_fields({**base, "app": "微信", "package": "com.tencent.mm"})["title"] == f"微信 · LL：{WATER}"
    f = event_fields({**base, "app": ""})
    assert f["title"] == f"LL：{WATER}" and f["line"] == f"LL：{WATER}" and f["detail"] == f"- LL：{WATER}" and f["payload"]["app"] == ""
    # 群聊保留发言人；没有 app 字段的源（短信）照旧写源名
    assert event_fields({**base, "app": "微信", "conversation": "一家人", "actor": "妈妈"})["title"] == f"微信 · 一家人：妈妈：{WATER}"
    assert event_fields({"obs_id": "o2", "source": "android.sms", "cls": "message", "conversation": "10086", "actor": "10086", "body": "话费余额不足"})["title"] \
        == "android.sms · 10086：话费余额不足"


async def test_t2_replay_of_shell_row_offer_has_clean_body_and_no_shell(phone, fake_llm):
    app, seen = phone, {}
    base = chain(seen)

    def r(m, role, tools):
        if step_of(m) == "proactive/event":
            seen.setdefault("event", []).append(m[0]["content"])
            return finish(worth=True, reason="LL 问要不要买水", topic="买桶装水", offer="LL 说家里水快喝完了，要我按上次的备好吗？", yes="去备复购方案", no="先不用买水",
                          do="在美团把上次那桶水加进购物车，停在付款前", research="", claim_ids=[], standing="open", when="")
        return base(m, role, tools)
    fake_llm.responder = r
    obs(app, "obs_water", "android.notifications", "notification", OLD_SHELL)
    out = await Rpc(app, background=lambda c: None).call("proactive.replay", {"observation_id": "obs_water", "kind": "event"})
    assert out["outcome"] == "enqueued", out
    t = app.db.one("SELECT * FROM proactive_triggers WHERE trigger_id=?", (out["replay_id"],))
    assert t["title"] == f"LL：{WATER}" and t["detail"] == f"- LL：{WATER}" and t["origin"] == "event:android.notifications:LL"
    assert "Shell" not in seen["event"][0] and "LL · LL" not in seen["event"][0] and "LL：LL：" not in seen["event"][0]
    offer = json.loads(next(x for x in work_rows(app) if x["work_id"] == out["work_id"])["brief"])["offer"]
    assert (offer["conversation"], offer["actor"], offer["app"], offer["body"]) == ("LL", "LL", "", WATER)
