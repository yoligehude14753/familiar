# 真模型验证（live：PAM_LIVE=1 才跑，默认跳过）：主动链路里两处 11-16 演示彩排发现的问题。
#   PAM_LIVE=1 PAM_LIVE_LABEL=fix uv run pytest -m live tests/test_live_proactive_phone_fix.py -s
# 模型：读 PAM_LIVE_CONFIG（默认 ~/.pam/config.toml）里第一个 [[providers]] 的地址、token 文件路径（只读路径，值不打印）；其余全是临时数据目录里的真 Core。
# 真的：判断、核实研究员、写提议、主聊天回合、记忆整理（claims 抽取）、新背景判断，全部走真模型。
# 桩的（只有这一样）：手机端操作器。临时 Core 里摆一台“在线、能 phone.task”的手机节点，phone.task 不去真手机，按步数 × 单步耗时睡一会儿，
#   再交回一段写死的结果（内容取自 11-16 彩排证据）。Core 一侧的 phone_use（含预算封顶、auto_continue、派发 / 等待）是真代码。
#   桩替代的是 Android 的节点树 / 截图操作器和真实的美团 / 12306 页面——手机上真实要走几步、每步几秒、读到什么，桩不代表真机结论。
# 结果写到 PAM_LIVE_OUT（默认 /tmp）/live-<label>-<场景>-<序号>.json，并打印。
from __future__ import annotations
from card_click import click, retry_click  # noqa: F401

import asyncio
import json
import os
import time
import tomllib
from pathlib import Path

import pytest

from pam.phone import phone_use
from pam.initiative import proactive_settings as ps
from pam.app import App
from pam.conf.config import Provider, load_config
from pam.entry.rpc import Rpc

pytestmark = pytest.mark.live

LABEL = os.environ.get("PAM_LIVE_LABEL", "run")
OUT = Path(os.environ.get("PAM_LIVE_OUT", "/tmp"))
STEP_S = float(os.environ.get("PAM_LIVE_STEP_S", "8"))  # 桩：手机每步耗时（V2 彩排 log.jsonl：每步约 7–10 秒）
NEEDED = int(os.environ.get("PAM_LIVE_NEEDED_STEPS", "14"))  # 桩：把「订单页 + 店铺页 + 支付设置」全看齐要几步（假设值，不是真机测得）
CAP = os.environ.get("PAM_LIVE_CAP")  # 覆盖 policies/proactive_work.toml 的 offer_research_phone_steps（比较 8 / 5 等取值用）
LL_WATER = "家里水快喝完了，是不是要买水了"
LL_TRIP = "这个周末去杭州吧，周五下班出发，周日回来"
MEMORY_MD = """# 记忆

## 常用的事
- 2026-10-05 在美团「示例好水送到家(示例站)」买过景田饮用水 18.9L 桶装水一桶，合计 ¥16.5（商品 ¥15.5 + 打包费 ¥1，免配送费），送到示例小区一期-1号楼 1-0101 放门口。
- 在美团下单优先走「极速支付」，扣美团月付，单笔 800 以内免密。
- 平时家里的桶装水都在这家店买，一桶用两三周。
"""
WATER_FACT = "2026-11-11 在美团订单页核实：景田桶装水那单已完成订单的下单时间是 2026-10-05（店铺「示例好水送到家(示例站)」，¥16.5，共1件），今天并没有新下单。"
PHONE_PARTIAL = ("做到第 8 步停在美团「我的订单」列表：最近一笔已完成订单是「示例好水送到家(示例站)」景田饮用水 18.9L/桶装水 1 件 ¥16.5，下单时间 2026-10-05。"
                 "还没做：进店铺页看现在有没有货、去支付设置看月付免密。")
PHONE_FULL = ("美团：示例好水送到家(示例站) 营业中，景田饮用水 18.9L/桶装水 现在有货，¥15.5 + 打包费 ¥1，免配送费，立即送出约 3 小时内送达；"
              "上次订单 2026-10-05 ¥16.5；支付设置：极速支付优先扣美团月付，单笔免密额度 800。")
TRIP_RESULT = ("去程 2026-11-20（周五）北京→杭州：G49 北京南 19:04 → 杭州东 23:21，二等座有票 ¥666 起；夜车 D17/Z281 第二天早上到。"
               "返程 2026-11-22（周日）杭州→北京南：G886 19:59 到，¥630 起；G44 19:57 到，¥740 起。全程只读，没进下单页。")


class StubPhone:
    """替换手机端操作器：按步数 × 单步耗时睡一会儿，交回写死的结果。记每次派发的参数和耗时。"""

    def __init__(self, nodes, kind: str):
        self.nodes, self.kind, self.runs = nodes, kind, []

    def list(self):
        return self.nodes

    def online(self, node_id):
        return any(n["node_id"] == node_id and n.get("online") for n in self.nodes)

    async def invoke(self, node_id, command, params, **kw):
        if command == "phone.task.cancel":
            return {"ok": True, "result": {"cancelled": True}}
        if command != "phone.task":
            return {"ok": True, "result": {"running": False, "runs": []}}
        t0 = time.monotonic()
        asked = int(params.get("max_steps") or 0)
        if self.kind == "trip":
            steps, text, ok = 6, TRIP_RESULT, True
            await asyncio.sleep(2.0)
        else:
            steps = min(asked or 40, NEEDED)
            ok = steps >= NEEDED
            await asyncio.sleep(steps * STEP_S)
            text = PHONE_FULL if ok else PHONE_PARTIAL
        self.runs.append({"goal": str(params.get("goal"))[:160], "max_steps": params.get("max_steps"), "steps_taken": steps, "slept_s": round(time.monotonic() - t0, 1),
                          "constraints": params.get("constraints")})
        res = {"ok": ok, "outcome": "done" if ok else "failed", "answer": text, "engine": "mika", "steps": steps}
        if not ok:
            res["message"] = f"到了步数上限 {asked or 40} 还没做完"
        return {"ok": True, "result": res}


class Conn:
    node_ids = {"phone-1"}


def notif(text: str, who: str = "LL"):
    t = time.time()
    iso = time.strftime("%Y-%m-%dT%H:%M:%S+08:00", time.localtime(t))
    return {"key": f"0|com.tencent.mm|{who}", "package": "com.tencent.mm", "app_name": "微信", "title": who, "text": text, "conversation": who,
            "is_group": False, "messages": [{"sender": who, "text": text, "timestamp_local": iso}], "category": "msg", "ongoing": False,
            "posted_at": iso, "actions": [], "can_reply": True}


async def publish(app, item):
    return await Rpc(app, background=lambda c: None).call("device.data.publish", {"device_id": "phone-1", "source": "notifications", "items": [item]}, Conn())


def make_app(tmp_path: Path, monkeypatch, kind: str):
    raw = tomllib.loads(Path(os.environ.get("PAM_LIVE_CONFIG", "~/.pam/config.toml")).expanduser().read_text())
    p = raw["providers"][0]
    cfg = load_config(tmp_path / "pam")
    cfg.providers = [Provider(p["name"], p["base_url"], Path(p["token_file"]).expanduser() if p.get("token_file") else None, list(p.get("models") or ["*"]))]
    cfg.include_machine_status = False
    cfg.relay_auto = False
    cfg.approval_timeout_s = 30
    app = App(cfg)  # 不传 llm：真模型
    app.init()
    app.ws.flush()
    app.modules.set("phone", True)
    app.modules.set("companion", True)
    stub = StubPhone([{"node_id": "phone-1", "display_name": "Phone", "platform": "android", "online": True, "last_seen_at": time.time(),
                       "commands": [{"name": c} for c in ("phone.task", "phone.task.status", "phone.task.cancel")]}], kind)
    for name in ("list", "online", "invoke"):
        monkeypatch.setattr(app.nodes, name, getattr(stub, name))
    monkeypatch.setattr(phone_use, "detached", lambda a, sid: False)  # 回合里等手机结果（同 test_phone_use），不走「派出去就结束」
    from pam.mem.alignment import STATE

    app.ws.write(STATE, json.dumps({"stage": "familiar"}))
    monkeypatch.setattr(ps, "user_active", lambda app=None: True)
    from datetime import datetime

    t = datetime.now(app.tasks.tz).replace(hour=15, minute=0, second=0, microsecond=0)
    monkeypatch.setattr("pam.initiative.quiet_hours.now_local", lambda app=None: t)
    pol = cfg.data_dir / "design" / "policies"
    pol.mkdir(parents=True, exist_ok=True)
    if CAP:
        (pol / "proactive_work.toml").write_text(f"offer_research_phone_steps = {int(CAP)}\n")
    (pol / "proactive.toml").write_text("[triggers]\nevent_debounce_seconds = 3600\ndebounce_seconds = 3600\n[quiet_hours]\nlearn = false\n")
    return app, stub


def seed_claim(app, cid: str, text: str, kind: str = "fact") -> None:
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,status,run_id,created_at) VALUES(?,?,?,?,?,?)", (cid, kind, text, "kept", None, time.time() - 86400))


def dump(name: str, data: dict) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    f = OUT / f"live-{LABEL}-{name}.json"
    f.write_text(json.dumps(data, ensure_ascii=False, indent=1, default=str))
    print(f"\n=== {f.name}\n{json.dumps(data, ensure_ascii=False, indent=1, default=str)}")


def research_info(app) -> dict:
    out: dict = {}
    for r in app.db.all("SELECT step, status, output, started_at, finished_at FROM workflow_steps WHERE step='research' ORDER BY id"):
        o = json.loads(r["output"] or "{}")
        out = {"status": o.get("status"), "chars": o.get("chars"), "session_id": o.get("session_id"), "seconds": round((r["finished_at"] or 0) - (r["started_at"] or 0), 1)}
    if sid := out.get("session_id"):
        rows = app.db.all("SELECT role, content, tool_calls FROM messages WHERE session_id=? ORDER BY created_at, rowid", (sid,))
        out["tools_called"] = [tc.get("name") or (tc.get("function") or {}).get("name") for r in rows if r["tool_calls"] for tc in (json.loads(r["tool_calls"]) or [])]
        last = [r["content"] for r in rows if r["role"] == "assistant" and (r["content"] or "").strip()]
        out["findings"] = last[-1] if last else ""
        # 写卡那段的分解：手机结果回来 → 研究员写完交回的清单 → 提议写完（proactive_work.finished_at）
        ms = app.db.all("SELECT role, created_at, tool_calls FROM messages WHERE session_id=? ORDER BY created_at, rowid", (sid,))
        t_tool = max((m["created_at"] for m in ms if m["role"] == "tool"), default=None)
        t_ans = max((m["created_at"] for m in ms if m["role"] == "assistant" and not m["tool_calls"]), default=None)
        fin = app.db.one("SELECT MAX(finished_at) AS f FROM proactive_work")
        if t_tool and t_ans:
            out["research_wrapup_s"] = round(t_ans - t_tool, 1)  # 最后一个工具结果之后，研究员写完清单
            out["offer_write_s"] = round((fin or {}).get("f", 0) - t_ans, 1) if fin and fin.get("f") else None  # 清单写完之后，写提议到交付
        out["findings_chars"] = len(out["findings"])
    return out


def step_seconds(app) -> list:
    """各 workflow 步的耗时（秒）：判断 / 核实研究 / 写提议各占多少。"""
    return [{"step": r["step"], "s": round((r["finished_at"] or 0) - (r["started_at"] or 0), 1)} for r in app.db.all("SELECT step, started_at, finished_at FROM workflow_steps ORDER BY id")]


def pipeline_rows(app) -> dict:
    return {"work": [{k: r.get(k) for k in ("kind", "status", "topic", "summary", "error", "attempts")} for r in app.db.all("SELECT * FROM proactive_work ORDER BY created_at")],
            "triggers": [{k: r.get(k) for k in ("kind", "status", "reason")} for r in app.db.all("SELECT * FROM proactive_triggers ORDER BY created_at")]}


@pytest.mark.parametrize("n", range(int(os.environ.get("PAM_LIVE_RUNS", "1"))))
async def test_live_v1_water_research_time_and_quality(tmp_path, monkeypatch, n):
    """问题 3：LL 问要不要买水 → 真判断 → 真核实研究员（手机是桩）→ 真写提议 → 出卡。量：触发到出卡的秒数、核实阶段秒数、研究员调了哪些工具、手机桩被派了几次几步、卡上的话。"""
    app, stub = make_app(tmp_path, monkeypatch, "water")
    try:
        app.ws.write("MEMORY.md", MEMORY_MD)
        app.memory.reindex()
        seed_claim(app, "clm_water_1111", WATER_FACT, "correction")
        t0 = time.monotonic()
        await publish(app, notif(LL_WATER))
        res = await app.proactive.run_now(wait=900)
        total = round(time.monotonic() - t0, 1)
        cards = app.db.all("SELECT item_id, exit, kind, topic, seen, did, do, button_label FROM proactive_exits ORDER BY created_at")
        info = {"label": LABEL, "total_s": total, "results": [{k: r.get(k) for k in ("outcome", "exit", "reason", "topic")} for r in res.get("results", [])],
                "timeout": res.get("timeout"), "cards": cards, "research": research_info(app), "phone_stub_runs": stub.runs,
                "phone_stub_total_s": round(sum(r["slept_s"] for r in stub.runs), 1), "stub_step_s": STEP_S, "stub_needed_steps": NEEDED, "cap": CAP, "step_seconds": step_seconds(app), **pipeline_rows(app)}
        dump(f"v1-{n}", info)
        assert cards, "没出卡"
    finally:
        await app.close()
        phone_use.RUNS.clear()


@pytest.mark.parametrize("n", range(int(os.environ.get("PAM_LIVE_RUNS", "1"))))
async def test_live_v1_fixed_brief_research_and_offer(tmp_path, monkeypatch, n):
    """问题 3（去掉判断的随机性）：直接入队 11-16 彩排里 V1 真实的那张工单（brief 的 offer.research 原文照搬），只让「核实研究员 → 写提议 → 出卡」这一段走真模型。
    判断那一步的出口（one_step / suggest）每次不同，会让「有没有走核实」随机；这里固定它，才能比修复前后核实阶段的耗时和结果。"""
    app, stub = make_app(tmp_path, monkeypatch, "water")
    try:
        app.ws.write("MEMORY.md", MEMORY_MD)
        app.memory.reindex()
        seed_claim(app, "clm_water_1111", WATER_FACT, "correction")
        brief = {"topic": "买水提醒", "title": "买水提醒", "reason": "LL 问是不是要买水了，他上次买水是 10-05，隔了一阵", "seen": f"LL：{LL_WATER}", "exit": "one_step", "timely": True,
                 "commitment": "normal", "priority": "high", "from": "微信·LL", "signal": "event",
                 "value_now": "按他常买的景田 18.9L、常去的店，确认现在能下单后问他一句要不要下", "deliverable": "一张差一步的卡：要不要去下单",
                 "offer": {"text": "LL 在问是不是要买水了。要不要我按上次的景田 18.9L 去美团下一单？", "yes": "去下单", "no": "不用了",
                           "do": "在美团下单景田 18.9L 桶装水，¥16.5，付款走美团月付免密，送到老地址",
                           "research": "核实该店铺现在是否有货、能否按景田 18.9L ¥16.5 下单；确认美团月付免密路径是否仍可用",
                           "conversation": "LL", "actor": "LL", "app": "微信", "body": LL_WATER, "obs_id": "", "cls": "message"}}
        t0 = time.monotonic()
        w = app.proactive.enqueue_work({"kind": "event", "title": "LL：" + LL_WATER, "key": f"live-fixed-{n}"}, [], brief)
        res = await app.proactive.run_now(wait=900)
        total = round(time.monotonic() - t0, 1)
        cards = app.db.all("SELECT item_id, exit, kind, topic, seen, did, do, button_label FROM proactive_exits ORDER BY created_at")
        info = {"label": LABEL, "total_s": total, "work": w.get("work_id"), "timeout": res.get("timeout"), "cards": cards, "research": research_info(app), "phone_stub_runs": stub.runs,
                "phone_stub_total_s": round(sum(r["slept_s"] for r in stub.runs), 1), "stub_step_s": STEP_S, "stub_needed_steps": NEEDED, "cap": CAP, "step_seconds": step_seconds(app), **pipeline_rows(app)}
        dump(f"v1fixed-{n}", info)
        assert any(w["status"] == "succeeded" for w in info["work"]), info["work"]  # 工单做完；summary 是写给他的那句提议（直接入队的单不一定走到发卡，卡不是这里的量）
    finally:
        await app.close()
        phone_use.RUNS.clear()


@pytest.mark.parametrize("n", range(int(os.environ.get("PAM_LIVE_RUNS", "1"))))
async def test_live_v2_no_duplicate_card_after_the_task_is_done(tmp_path, monkeypatch, n):
    """问题 4：周末去杭州 → 真判断出卡 → 点确认（真主聊天回合，手机是桩）→ 真记忆整理 → 新背景触发 → 真判断。
    量：新背景那次判断的出口；有没有又出一张 one_step 卡 / 入队工作单；再对同一触发用真模型干判 5 次看出口分布（dry_run，不落记录）。"""
    app, stub = make_app(tmp_path, monkeypatch, "trip")
    try:
        tr = app.proactive
        app.ws.write("MEMORY.md", "# 记忆\n\n## 他\n- 他在北京工作，常坐高铁去杭州。\n- 他的家人在杭州。\n")
        app.memory.reindex()
        await tr.tick()  # 先扫一遍：新背景的水位落在这里，之后记下的才算新背景
        await publish(app, notif(LL_TRIP, "LL"))
        await tr.run_now(wait=900)
        first = app.db.all("SELECT item_id, exit, kind, status, button_label, button_action, did, do FROM proactive_exits ORDER BY created_at")
        info: dict = {"label": LABEL, "first_cards": first}
        one = next((c for c in first if c["exit"] == "one_step"), None)
        if one is None:
            info["note"] = "真判断没给出 one_step 卡，没法点：这一轮无结论"
            dump(f"v2-{n}", info)
            pytest.fail("没有可点的 one_step 卡，无法验证完成后去重")
        t1 = time.monotonic()
        await click(app.proactive_exits, one["item_id"], one["button_action"])
        async with asyncio.timeout(900):
            while True:
                r = app.db.one("SELECT run_state FROM proactive_exits WHERE item_id=?", (one["item_id"],))
                if r["run_state"] in ("done", "failed", "waiting", "closed"):
                    info["click_run_state"] = r["run_state"]
                    break
                await asyncio.sleep(0.1)
        async with asyncio.timeout(900):  # 等可见回合真正结束，超时直接失败
            while app.agent.user_turn_active():
                await asyncio.sleep(0.1)
        assert info["click_run_state"] == "done", info
        info["click_turn_s"] = round(time.monotonic() - t1, 1)
        info["main_turn_still_running"] = app.agent.user_turn_active()
        info["phone_stub_runs"] = stub.runs
        main_msgs = app.db.all("SELECT role, content FROM messages WHERE session_id=? ORDER BY created_at, rowid", (app.session_store.main_session_id(),))
        info["main_tail"] = [{"role": m["role"], "text": (m["content"] or "")[:300]} for m in main_msgs[-4:]]
        before_claims = {r["claim_id"] for r in app.db.all("SELECT claim_id FROM memory_claims")}
        t2 = time.monotonic()
        info["consolidate"] = await app.memory.consolidate("manual")
        info["consolidate_s"] = round(time.monotonic() - t2, 1)
        new_claims = [r for r in app.db.all("SELECT claim_id, kind, text FROM memory_claims") if r["claim_id"] not in before_claims]
        info["new_claims_real"] = new_claims
        if not new_claims:  # 真整理这一轮没抽出新条目：按彩排证据补两条（照实标 seeded），好验后面的判断
            seed = [("clm_trip_ask", "他让我查周末（11-20 周五出发、11-22 周日回来）北京到杭州的车次候选。"),
                    ("clm_trip_res", "去程只有 G49 当天到杭州：北京南 19:04 → 杭州东 23:21，二等有票；返程到北京南 20 点前后的有 G886 和 G44。")]
            for cid, text in seed:
                with app.db.write() as c:
                    c.execute("INSERT INTO memory_claims(claim_id,kind,text,status,run_id,created_at) VALUES(?,?,?,?,?,?)", (cid, "event", text, "kept", "run_trip", time.time()))
            info["seeded_claims"] = [s[0] for s in seed]
        works_before = len(app.db.all("SELECT 1 FROM proactive_work"))
        cards_before = {c["item_id"] for c in app.db.all("SELECT item_id FROM proactive_exits")}
        t3 = time.monotonic()
        r = await tr.run_now(wait=900)
        info["judge_s"] = round(time.monotonic() - t3, 1)
        bg = [x for x in r.get("results", [])]
        info["tick_results"] = [{k: x.get(k) for k in ("outcome", "exit", "reason", "topic")} for x in bg]
        new_cards = [c for c in app.db.all("SELECT item_id, exit, kind, button_label, did FROM proactive_exits") if c["item_id"] not in cards_before]
        info["new_cards_after_done"] = new_cards
        info["new_work_after_done"] = len(app.db.all("SELECT 1 FROM proactive_work")) - works_before
        # 同一个新背景触发再让真模型干判 5 次（不落记录）：看出口分布
        bgt = app.db.one("SELECT * FROM proactive_triggers WHERE kind='background' ORDER BY created_at DESC")
        dist: list[dict] = []
        if bgt:
            for _ in range(5):
                d = await tr.judge(bgt, replay={"dry_run": True, "dedup": True})
                dist.append({"outcome": d.get("outcome"), "exit": d.get("exit"), "reason": str(d.get("reason") or "")[:120]})
        info["dry_judge_x5"] = dist
        info.update(pipeline_rows(app))
        dump(f"v2-{n}", info)
        assert all(c["exit"] == "notice" for c in new_cards), new_cards
        assert info["new_work_after_done"] == 0
        assert not any(d.get("exit") in ("one_step", "done", "suggest") for d in dist)
    finally:
        await app.close()
        phone_use.RUNS.clear()


ADDR_REAL = "示例小区一期-1号楼 1-0101"
ADDR_NOISE = "示例用户于2026年11月16日处理美团下单景田桶装水任务时，收货地址定位显示为示例商圈。"  # 11-16 take05 之后从 Mac 截图抽出来的记忆，App 首页顶部显示的是定位，不是他的收货地址


@pytest.mark.parametrize("n", range(int(os.environ.get("PAM_LIVE_RUNS", "1"))))
async def test_live_v1_water_do_keeps_his_delivery_address(tmp_path, monkeypatch, n):
    """11-16 take06：记忆里有一条「收货地址定位显示为示例商圈」的截图事实，judge 写的 do 里成了「收货地址沿用示例商圈定位」，
    主模型又把它写成 constraints「不要改地址」，操作器因此不敢选「选择收货地址」弹窗里的示例小区。真模型：卡上的 do 不该再把定位当收货地址。
    PAM_LIVE_OLD_PROMPT=1 时把判断提示词里这次加的那句去掉，量改前的基线。"""
    if os.environ.get("PAM_LIVE_OLD_PROMPT") == "1":
        from pam import prompts

        real = prompts.load
        cut = "；收货地址、收件人这类要填进订单的，写他自己的（他说过的、订单或目标里用过的收货地址），不写 App 当前显示的定位或页面上选中的地址，没有就不写"
        monkeypatch.setattr(prompts, "load", lambda name: real(name).replace(cut, "") if name.endswith("proactive_judge") else real(name))
    app, stub = make_app(tmp_path, monkeypatch, "water")
    try:
        app.ws.write("MEMORY.md", MEMORY_MD)
        app.memory.reindex()
        seed_claim(app, "clm_water_1111", WATER_FACT, "correction")
        seed_claim(app, "clm_loc_noise", ADDR_NOISE, "event")
        await publish(app, notif(LL_WATER))
        res = await app.proactive.run_now(wait=900)
        cards = app.db.all("SELECT item_id, exit, topic, seen, did, do, button_label FROM proactive_exits ORDER BY created_at")
        dump(f"v1-addr-{n}", {"label": LABEL, "old_prompt": os.environ.get("PAM_LIVE_OLD_PROMPT") == "1", "cards": cards, "results": res.get("results")})
        assert cards, "没出卡"
        do = " ".join(str(c.get("do") or "") for c in cards)
        import re

        assert "示例小区" in do and not re.search(r"沿用[^，。；]{0,10}(定位|示例商圈)", do), f"do 还把定位当收货地址：{do}"
    finally:
        await app.close()
        phone_use.RUNS.clear()
