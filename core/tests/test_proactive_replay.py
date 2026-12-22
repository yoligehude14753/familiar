# 事件重放钩子 proactive.replay / 读取钩子 proactive.trace（proto/CONTRACT.md「主动产出工作单」）与安静时段的生效值（bugs-0.3.9.3 A5）。
# 重放 = 同一条真实事件再投一次（借 Stripe events resend / Resend replay）：记新触发、马上 judge；不占判断额度（worth_it_*_cap）、默认不看之前办过同主题（dedup=true 才让模型点名的那一件作数），
# 但「不要」（他说过的话、不相关、别再做这类、👎）和总开关 / 暂停 / 主动程度照旧。假模型。
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import finish, step_of, tool_call, mk
from test_proactive_pipeline import _companion_defaults, _restore_design_state, at  # noqa: F401
from test_proactive_triggers import BASE, _manual_ticks, _three_triggers, claim, obs, recognises, steps, upload, work_rows, worth_responder  # noqa: F401

from pam.base import design
from pam.initiative import proactive_settings as ps
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError

TOPICS = {"西藏": "西藏自驾资料包", "蓝湖": "蓝湖会前准备", "JLPT": "JLPT 报名提醒", "桶装水": "桶装水下单提醒"}
# 动手那一轮（_act）写出来的成品：uploads 类材料走 act（act_origins 里有裸 upload），不进 make。
# 每一轮写在各自子目录里（同一路径只会登记一份产物，同名再写会被拒）
ACT_DIR, ACT_NAME = "outputs/replay-upload", "上传材料整理.md"


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def executor(app, monkeypatch, fake_llm, decide=None) -> None:
    """接上 C1'-2 的真执行器：research 交一句话，make 按触发里的关键词出不同标题的 md；
    uploads 类材料走动手那一轮（_act，role=tasks）：先写一份成品、再在末行标「成品：」交回来。"""
    from pam.initiative import proactive_work as pw

    monkeypatch.setattr(pw.ProactiveWork, "foreground", lambda self: False)
    app.proactive_work.attach()
    base = worth_responder(decide)
    act_written: list[str] = []  # 已经开写的那几轮各自的成品路径（末行「成品：」要标同一份）

    def r(m, role, tools):
        st = step_of(m)
        if st == "proactive_work/make":
            name = next((v for k, v in TOPICS.items() if k in m[0]["content"]), "其他资料")
            return finish(title=name, format="md", summary=f"{name}摘要", content=f"# {name}\n- 正文只属于{name}")
        if role == "tasks" and not st:  # 动手那一轮（没走管线步骤）：先写成品，写过了就只交代成品在哪
            if any(x.get("role") == "tool" for x in m):
                return f"整理了他上传的材料。\n成品：{act_written[-1]}"
            n = len(act_written) + 1
            path = f"{ACT_DIR}/{n}/{ACT_NAME}"
            act_written.append(path)
            # 逐轮写不同的正文：同一份内容换路径只登记一次（collect 的 same_content），重放那一轮就交不出自己的产物
            return tool_call("file.write", path=path, content=f"# 上传材料整理\n- 第 {n} 轮：一件一条，带出处")
        if st in ("proactive/judge", "proactive/sweep"):
            return base(m, role, tools)
        return "一句话结论：整理好了。\n出处：https://example.com/x"
    fake_llm.responder = r


def trig(app, like: str) -> str:
    return app.db.one("SELECT trigger_id FROM proactive_triggers WHERE key LIKE ? ORDER BY created_at LIMIT 1", (like,))["trigger_id"]


# ---------- C1：三个不同触发 → 三份不同产出；重放不被去重吞掉 ----------
async def test_replay_three_triggers_three_outputs_not_swallowed_by_dedup(app, fake_llm, monkeypatch):
    executor(app, monkeypatch, fake_llm)
    _three_triggers(app)
    tr = app.proactive
    assert tr.collect() == 3
    ids = [trig(app, "upload:%"), trig(app, "cal:%"), trig(app, "feed:%")]
    outs = [await rpc(app).call("proactive.replay", {"trigger_id": i, "wait": 20}) for i in ids]
    assert [o["outcome"] for o in outs] == ["enqueued"] * 3 and all(o["stage"] == "worth_it" and o["run_id"] for o in outs)
    assert [o["kind"] for o in outs] == ["material", "calendar", "feed"]
    works = [o["work"] for o in outs]
    assert all(w["status"] == "succeeded" and len(w["artifact_ids"]) == 1 for w in works), [w["error"] for w in works]
    arts = [app.db.one("SELECT * FROM artifacts WHERE artifact_id=?", (w["artifact_ids"][0],)) for w in works]
    # 上传那一路走动手那一轮（act_origins 里的裸 upload），成品是 worker 自己写的那一份；另两路照旧走 make
    assert sorted(a["title"] for a in arts) == sorted(["上传材料整理", "蓝湖会前准备", "JLPT 报名提醒"])
    assert len({(Path(a["path"]) if Path(a["path"]).is_absolute() else app.cfg.workspace / a["path"]).read_text() for a in arts}) == 3
    assert outs[0]["key"] == "replay:upload:file_c1#1" and outs[0]["of"] == {"type": "trigger", "id": ids[0], "key": "upload:file_c1"}
    # 原触发不动（还等着整点判）
    assert {app.db.one("SELECT status FROM proactive_triggers WHERE trigger_id=?", (i,))["status"] for i in ids} == {"queued"}
    # 同一触发再重放：不看之前办过同主题，照样再出一份；按工作单 id 重放找回同一条事件
    again = await rpc(app).call("proactive.replay", {"work_id": works[0]["work_id"], "wait": 20})
    assert again["outcome"] == "enqueued" and again["key"] == "replay:upload:file_c1#2" and again["work"]["status"] == "succeeded"
    assert again["work"]["artifact_ids"] != works[0]["artifact_ids"]
    # dedup=true 模拟「同一事件自然再到一次」：模型认出是做过的那件、觉得不值得再说 → 不出声
    plain = fake_llm.responder
    fake_llm.responder = recognises(app, plain)
    d = await rpc(app).call("proactive.replay", {"trigger_id": ids[0], "dedup": True})
    assert d["outcome"] == "quiet" and "同一件事" in d["reason"] and "work" not in d
    fake_llm.responder = plain
    # dry_run 只判：不入队、不落记录
    n_work, n_log, n_trg = len(work_rows(app)), app.db.one("SELECT COUNT(*) AS n FROM proactive_log")["n"], app.db.one("SELECT COUNT(*) AS n FROM proactive_triggers")["n"]
    dry = await rpc(app).call("proactive.replay", {"trigger_id": ids[1], "dry_run": True})
    assert dry["outcome"] == "worth" and dry["replay_id"] is None and dry["brief"]["topic"]
    assert len(work_rows(app)) == n_work and app.db.one("SELECT COUNT(*) AS n FROM proactive_log")["n"] == n_log
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_triggers")["n"] == n_trg


# ---------- D3：说了不要之后重放不再提，其他触发照常 ----------
async def test_replay_after_saying_no_stays_quiet_others_still_work(app, fake_llm):
    claim(app, "clm_water", "他每一两周在美团买水，20L 桶装水")
    claim(app, "clm_lanhu", "他在和蓝湖谈合作")
    obs(app, "obs_ll", "android.notifications", "notification", "通知 微信 · LL：是不是要买水了")
    obs(app, "obs_cal", "mac.eventkit_calendar", "event", "和蓝湖开会 地点：望京 SOHO", time.time() + 3 * 3600, '[{"type": "org", "value": "蓝湖"}]')

    def decide(task, ids, out):
        trg, body = task.split("信号（", 1)[1].split("他的背景", 1)[0], task.split("他的背景", 1)[1].split("USER.md", 1)[0]
        if "买水" in trg and "这周不买桶装水" in body:
            return {**out, "worth": False, "reason": "他说过这周不买桶装水"}
        return {**out, "topic": "桶装水" if "买水" in trg else "蓝湖会前准备"}
    seen: dict = {}
    fake_llm.responder = worth_responder(decide, seen=seen)
    r = rpc(app)
    # 通知不算触发：如实说，不硬判；显式按「新材料」判才进 judge
    na = await r.call("proactive.replay", {"observation_id": "obs_ll"})
    assert na["outcome"] == "not_a_trigger" and "notification" in na["reason"] and fake_llm.calls == []
    first = await r.call("proactive.replay", {"observation_id": "obs_ll", "kind": "material"})
    assert first["outcome"] == "enqueued" and first["key"] == "replay:obs:obs_ll#1"
    main = app.session_store.main_session_id()
    fake_llm.push(tool_call("memory.note", kind="boundary", text="这周不买桶装水", quote="这周不买"), "好，这周不提了。")
    await app.agent.run_turn("这周不买", session_id=main)
    fake_llm.responder = worth_responder(decide, seen=seen)
    seen.clear()
    again = await r.call("proactive.replay", {"observation_id": "obs_ll", "kind": "material"})
    assert again["outcome"] == "quiet" and "这周不买桶装水" in again["reason"] and again["stage"] == "worth_it"
    assert any("这周不买桶装水" in w for w in seen["worth"])
    other = await r.call("proactive.replay", {"observation_id": "obs_cal"})
    assert other["kind"] == "calendar" and other["outcome"] == "enqueued"
    # 预览卡「不相关」只记在那一单上，重放不因此静默（P-09）
    await r.call("proactive.work.feedback", {"work_id": other["work_id"], "action": "irrelevant"})
    assert "被标过不相关" not in str(await r.call("proactive.replay", {"observation_id": "obs_cal"}))
    from pam.initiative import proactive_dont

    # 预览卡上的「这类事以后不用管」（旧的 never）：记下是哪一类交给模型认，不再把这一大类整个关掉
    await r.call("proactive.work.feedback", {"work_id": other["work_id"], "action": "never"})
    assert [d["type"] for d in proactive_dont.muted(app.db)] == ["muted"] and proactive_dont.active(app.db, "never") == []
    assert (await r.call("proactive.replay", {"observation_id": "obs_cal"})).get("stage") != "gate"
    # 升级前按大类关掉的照旧由程序挡、不调模型
    proactive_dont.add(app.db, "never", "calendar", label="calendar", scope="kind")
    fake_llm.calls.clear()
    nv = await r.call("proactive.replay", {"observation_id": "obs_cal"})
    assert nv["outcome"] == "quiet" and "已被关掉" in nv["reason"] and nv["stage"] == "gate" and fake_llm.calls == []


async def test_replay_sees_his_own_recent_words_and_hides_the_natural_verdict_on_the_same_event(app, fake_llm):
    """真模型（daheng 临时 Core）把「这周不买水了，别再提」记成引了原话、到期日一周后的 state，不是 boundary：也要给 judge 看，过期的不给。
    后台按日程 key 判过的那条日程，按 obs:<id> 重放时算同一件事：模型看不到上次的判定（真机上模型据此说「刚安排好了」把重放吞掉）。"""
    claim(app, "clm_lanhu", "他在和蓝湖谈合作")
    claim(app, "clm_water", "他每一两周在美团买水")
    obs(app, "obs_ll", "android.notifications", "notification", "通知 微信 · LL：是不是要买水了")
    obs(app, "obs_cal", "mac.eventkit_calendar", "event", "和蓝湖开会 地点：望京 SOHO", time.time() + 3 * 3600, '[{"type": "org", "value": "蓝湖"}]')
    with app.db.write() as c:  # clm_week 和触发一个词都不重合，按字面挑背景挑不到
        for cid, text, quote, until in (("clm_week", "这周家里桶装水还够，本周内别提醒补货", "这周不买水了，别再提", time.time() + 6 * 86400),
                                        ("clm_gone", "上周说先别提快递", "先别提快递", time.time() - 3600),
                                        ("clm_plain", "他住在望京", None, None)):
            c.execute("INSERT INTO memory_claims(claim_id,kind,text,status,quote,valid_until,created_at) VALUES(?,?,?,?,?,?,?)",
                      (cid, "state", text, "pending", quote, until, time.time()))
    seen: dict = {}
    fake_llm.responder = worth_responder(seen=seen)
    r = rpc(app)
    dr = await r.call("proactive.replay", {"observation_id": "obs_ll", "kind": "material", "dry_run": True})
    assert "worth" in seen, {k: dr.get(k) for k in ("outcome", "reason", "stage")}
    body = seen["worth"][-1].split("他的背景", 1)[1].split("USER.md", 1)[0]
    assert "本周内别提醒补货" in body and "先别提快递" not in body and "他住在望京" not in body
    first = await app.proactive.tick()
    natural = [x for x in first["results"] if app.db.one("SELECT key FROM proactive_triggers WHERE trigger_id=?", (x["trigger_id"],))["key"].startswith("cal:")]
    assert [x["outcome"] for x in natural] == ["enqueued"]
    seen.clear()
    again = await r.call("proactive.replay", {"observation_id": "obs_cal"})
    recent = seen["worth"][-1].rsplit("最近办过 / 提过的和判过没出声的（", 1)[1].split("）：\n", 1)[1]
    assert again["outcome"] == "enqueued" and "蓝湖" not in recent


# ---------- D5：主动关 / 暂停时重放不出，调回后出 ----------
async def test_replay_respects_switch_and_snooze(app, fake_llm):
    claim(app, "clm_tibet", "他在准备十月去西藏自驾")
    upload(app, "file_s", "西藏自驾路书.pdf")
    tr = app.proactive
    tr.collect()
    tid = trig(app, "upload:%")
    fake_llm.responder = worth_responder()
    r = rpc(app)
    await r.call("proactive.settings.update", {"enabled": False})
    off = await r.call("proactive.replay", {"trigger_id": tid})
    assert off["outcome"] == "quiet" and "主动消息已关闭" in off["reason"] and fake_llm.calls == []
    await r.call("proactive.settings.update", {"enabled": True, "snooze_until": (datetime.now(app.tasks.tz) + timedelta(days=1)).isoformat(timespec="minutes")})
    sn = await r.call("proactive.replay", {"trigger_id": tid})
    assert "暂停到" in sn["reason"] and fake_llm.calls == []
    # 不再有「每天 0 条 = 主动程度最低」：取消暂停后照常判、照常出
    await r.call("proactive.settings.update", {"snooze_until": ""})
    on = await r.call("proactive.replay", {"trigger_id": tid})
    assert on["outcome"] == "enqueued" and steps(fake_llm) == ["proactive/judge"]


# ---------- 安静时段：不压卡（只是不往外推通知），respect_quiet 不再起作用；没有每天条数 / 最小间隔 ----------
async def test_replay_card_quiet_hours_and_rate_limits(app, fake_llm, monkeypatch):
    # 0.3.9.8 起卡由 proactive_exits 发；安静时段里重放出来的卡也照常进对话（用户 11-12）。
    executor(app, monkeypatch, fake_llm)
    _three_triggers(app)
    app.proactive.collect()
    at(app, monkeypatch, 23, 30)
    r = rpc(app)
    held = await r.call("proactive.replay", {"trigger_id": trig(app, "upload:%"), "wait": 20})
    assert held["work"]["status"] == "succeeded" and held["card"]["message_id"] and held["card"]["held"] is None
    it = app.db.one("SELECT * FROM proactive_exits WHERE work_id=?", (held["work"]["work_id"],))
    assert it["exit"] == "done" and it["held_reason"] is None and it["presentation_id"]  # 安静时段卡照常进对话
    # uploads 材料走动手那一轮（act_origins 里的裸 upload）：谁把 upload 撤出去，这里就红
    run_steps = [x["step"] for x in (await r.call("proactive.trace", {"work_id": held["work"]["work_id"]}))["run"]["steps"]]
    assert "act" in run_steps and "make" not in run_steps, run_steps
    loud = await r.call("proactive.replay", {"trigger_id": trig(app, "cal:%"), "wait": 20, "respect_quiet": False})
    assert loud["card"]["message_id"] and loud["card"]["held"] is None, loud
    m = app.db.one("SELECT content, meta FROM messages WHERE message_id=?", (loud["card"]["message_id"],))
    meta = json.loads(m["meta"])
    assert meta["category"] == "proactive_card" and meta["proactive_category"] == "proactive_card"
    pid = app.db.one("SELECT presentation_id FROM proactive_exits WHERE work_id=?", (loud["work"]["work_id"],))["presentation_id"]
    assert app.presentations.get(pid)["kind"] == "proactive_card"
    # 白天：刚发过一条，普通工作单和重放的都不挡（没有两条之间的最小间隔）
    plain = app.proactive.enqueue_work({"kind": "material", "key": "p:1", "origin": "upload", "title": "p"}, ["clm_tibet"], {"topic": "普通"})
    at(app, monkeypatch, 11)
    assert app.proactive.notify_gate(plain["work_id"]) is None
    assert app.proactive.notify_gate(held["work"]["work_id"]) is None


# ---------- 读取钩子：判定、工作单、执行步骤、工具调用、目标、定时任务、产物、卡 ----------
async def test_trace_reads_everything_a_replay_left(app, fake_llm, monkeypatch):
    executor(app, monkeypatch, fake_llm)
    _three_triggers(app)
    app.proactive.collect()
    r = rpc(app)
    out = await r.call("proactive.replay", {"trigger_id": trig(app, "upload:%"), "wait": 20, "respect_quiet": False})
    w = out["work"]
    gid = w["goal_id"]
    with app.db.write() as c:  # 后台给这件事建的定时任务挂在同一个目标下
        c.execute("INSERT INTO tasks(job_id,title,prompt,schedule_key,goal_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                  ("job_tibet", "跟进西藏行程", "看看行程有没有变", "daily@09:00", gid, time.time(), time.time()))
    t = await r.call("proactive.trace", {"work_id": w["work_id"]})
    assert t["trigger"]["trigger_id"] == out["replay_id"] and t["trigger"]["payload"]["replay"]["of"] == "upload:file_c1"
    assert t["judge"]["run_id"] == out["run_id"] and [s["step"] for s in t["judge"]["steps"]] == ["judge"]
    assert t["work"]["work_id"] == w["work_id"] and isinstance(t["work"]["created_at"], int)
    # 上传这条走动手那一轮：步骤表里是 act，没有 research / make（撤出 act_origins 会变回 research+make，这条会红）
    steps_run = [s["step"] for s in t["run"]["steps"]]
    assert t["run"]["status"] == "succeeded" and "act" in steps_run and not {"research", "make"} & set(steps_run), steps_run
    assert t["goal"]["goal_id"] == gid and [a["artifact_id"] for a in t["artifacts"]] == w["artifact_ids"]
    assert t["card"]["message_id"] == w["message_id"] and isinstance(t["tool_calls"], list)
    assert [x["job_id"] for x in t["tasks"]] == ["job_tibet"]
    # 研究子 agent 的会话按 workflow_run 找得到：还在跑、没写进步骤表时也能看到它调了哪些工具
    sid = app.session_store.new_session("workflow", title="研究", context={"workflow_run": t["run"]["run_id"], "agent_type": "researcher"})
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,tool_calls,created_at) VALUES(?,?,?,?,?,?)",
                  ("msg_r1", sid, "assistant", "", json.dumps([{"id": "c1", "type": "function", "function": {"name": "web_search", "arguments": '{"query": "318 冬季路况"}'}}]), time.time()))
    calls = (await r.call("proactive.trace", {"work_id": w["work_id"]}))["tool_calls"]
    assert {"session_id": sid, "name": "web_search"}.items() <= next(x for x in calls if x["message_id"] == "msg_r1").items() and "318" in calls[-1]["args"]
    by_trigger = await r.call("proactive.trace", {"trigger_id": out["replay_id"]})
    assert by_trigger["work"]["work_id"] == w["work_id"]
    quiet = await r.call("proactive.trace", {"trigger_id": trig(app, "feed:%")})
    assert quiet["work"] is None and quiet["judge"] is None
    with pytest.raises(RpcError) as e:
        await r.call("proactive.trace", {"work_id": "pwk_nope"})
    assert e.value.code == "not_found"


async def test_replay_params_and_permission(app, fake_llm):
    r = rpc(app)
    for bad in ({}, {"trigger_id": "a", "work_id": "b"}, {"observation_id": "x", "kind": "bogus"}, {"trigger_id": "a", "wait": -1}, {"trigger_id": "a", "dry_run": "yes"}):
        with pytest.raises(RpcError) as e:
            await r.call("proactive.replay", bad)
        assert e.value.code in ("bad_request", "not_found")
    with pytest.raises(RpcError) as e:
        await r.call("proactive.replay", {"trigger_id": "trg_nope"})
    assert e.value.code == "not_found"
    for who in ({"platform": "web", "node_id": "drv-chat"}, {"platform": "web", "node_id": "vnc-viewer"}):
        with pytest.raises(RpcError) as e:
            await r.call("proactive.replay", {"trigger_id": "trg_nope"}, SimpleNamespace(who=who, platform=who["platform"]))
        assert e.value.code == "forbidden"
        with pytest.raises(RpcError) as e:
            await r.call("proactive.trace", {"trigger_id": "trg_nope"}, SimpleNamespace(who=who, platform=who["platform"]))
        assert e.value.code == "forbidden"


# ---------- 安静时段：显示值 = 生效值（bugs-0.3.9.3 A5） ----------
def _fresh_process(app) -> None:
    ps._learned.pop(str(design.design_dir()), None)


def test_quiet_hours_new_process_every_path_uses_learned_window(app, monkeypatch):
    """新进程里拦截、通知、安静时刻先于设置页问到安静时段：也按 kv 里学到的 05:00–10:00，不回落默认 23:00–08:00。"""
    app.db.kv_set(ps.QUIET_LEARNED, json.dumps({"at": time.time(), "window": [300, 600], "n": 191}))
    _fresh_process(app)
    t = at(app, monkeypatch, 23, 23)
    assert not ps.in_quiet(t)
    _fresh_process(app)
    from pam.mem.quiet_moment import _in_quiet_hours

    assert not _in_quiet_hours(t) and _in_quiet_hours(t.replace(hour=6))
    _fresh_process(app)
    six = at(app, monkeypatch, 6)
    assert ps.in_quiet(six) and ps.quiet_end_after(six).hour == 10
    s = ps.settings(app)
    assert s["quiet_hours"] == {"enabled": True, "start": "05:00", "end": "10:00", "learned": True}
    assert ps.in_quiet(six) and "安静时段 05:00–10:00（按他平时的作息）" in ps.summary(app)


def test_quiet_hours_not_enough_messages_is_retried_within_the_hour(app):
    """新装头一天：「消息不够、学不出」只缓存一小时，消息够了就按作息；够了以后的结果仍一天一算。"""
    from test_proactive_companion import msg

    tz = app.tasks.tz
    app.db.kv_set(ps.QUIET_LEARNED, json.dumps({"at": time.time() - 600, "window": None, "n": 6}))
    base = datetime.now(tz).replace(minute=10, second=0, microsecond=0)
    for d in range(1, 10):  # 每天 9 点到次日 1 点都发消息，1–9 点没有
        for h in list(range(9, 24)) + [0]:
            msg(app, "x", (base - timedelta(days=d)).replace(hour=h).timestamp())
    _fresh_process(app)
    assert ps.learn_quiet(app) is None  # 10 分钟前刚算过：还在缓存里
    app.db.kv_set(ps.QUIET_LEARNED, json.dumps({"at": time.time() - 2 * 3600, "window": None, "n": 6}))
    assert ps.learn_quiet(app) == (60, 9 * 60) and ps.quiet_window() == (60, 9 * 60)
    assert json.loads(app.db.kv_get(ps.QUIET_LEARNED))["n"] >= 30
    app.db.kv_set(ps.QUIET_LEARNED, json.dumps({"at": time.time() - 2 * 3600, "window": [120, 480], "n": 200}))
    assert ps.learn_quiet(app) == (120, 480)  # 学出来的照旧缓存一天
    app.db.kv_set(ps.QUIET_LEARNED, json.dumps({"at": time.time() - 2 * 3600, "window": None}))  # 旧格式没有 n：按不够数处理
    assert ps.learn_quiet(app) == (60, 9 * 60)
    assert ps.settings(app)["quiet_hours"]["start"] == "01:00"


async def test_executor_resumes_by_itself_when_the_failure_pause_ends(app, monkeypatch):
    """daheng 临时 Core 上连续 3 次研究超时后暂停 60 分钟；到点后排着的工作单一直不开工（只有下一个回合结束或下一张工作单入队才 pump）。"""
    import asyncio

    import test_proactive_work as tw
    from pam.initiative import proactive_work as pw

    ex, started = app.proactive_work, []

    async def run_one(wid):
        started.append(wid)
        with app.db.write() as c:
            c.execute("UPDATE proactive_work SET status='succeeded', finished_at=? WHERE work_id=?", (time.time(), wid))
    monkeypatch.setattr(ex, "run_one", run_one)
    app.modules.set("proactive", True)  # enqueue 要看开关；设置里的总开关在这组用例里可能是关的，钉成开
    monkeypatch.setattr(ps, "enabled", lambda: True)
    app.proactive.register_executor(ex._execute)  # 本文件引入的 test_proactive_triggers 夹具把执行器摘了
    app.db.kv_set(pw.PAUSE_KV, str(time.time() + 1.5))
    ids = [tw.claim(app)]
    wid = ex.enqueue(tw.TRIGGER, ids, tw.BRIEF)["work_id"]
    assert ex.pump() == 0 and started == []  # 暂停中：留在队里
    ex._later(30)  # 前台忙排的更早一次会换掉等暂停到点的那次，反过来不会
    assert ex._retry_due < time.time() + 3
    await asyncio.sleep(3)
    await ex.wait_idle()
    assert started == [wid]


async def test_executor_picks_up_the_queue_left_by_the_last_process(app, monkeypatch):
    """daheng 临时 Core 重启后，上次留在队里的工作单一直 queued（启动时没有事件循环，只等下一个回合结束才 pump）：进程起来后的第一个事件就排一次。"""
    import asyncio

    import test_proactive_work as tw
    from pam.initiative import proactive_work as pw
    from pam.initiative.proactive_work import ProactiveWork

    started = []
    ids = [tw.claim(app)]
    old = app.proactive_work
    app.modules.set("proactive", True)
    monkeypatch.setattr(ps, "enabled", lambda: True)
    app.proactive.register_executor(old._execute)
    monkeypatch.setattr(old, "pump", lambda: 0)  # 上一个进程：入了队、没来得及开工
    wid = old.enqueue(tw.TRIGGER, ids, tw.BRIEF)["work_id"]
    real = pw.pol
    monkeypatch.setattr(pw, "pol", lambda k, d: 0.05 if k == "resume_delay_seconds" else real(k, d))
    ex = mk(app, ProactiveWork)  # 新进程：订阅总线、还没 pump 过

    async def run_one(wid):
        started.append(wid)
        with app.db.write() as c:
            c.execute("UPDATE proactive_work SET status='succeeded', finished_at=? WHERE work_id=?", (time.time(), wid))
    monkeypatch.setattr(ex, "run_one", run_one)
    app.bus.emit("ingest.updated", {"source": "mac.documents"})
    await asyncio.sleep(0.3)
    await ex.wait_idle()
    assert started == [wid]
