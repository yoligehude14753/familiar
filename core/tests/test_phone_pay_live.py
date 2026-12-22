# 手机付款流程的真模型验证（live）：模型是真的（config.toml 里的 provider，daheng 上是本机 Qwen3.8-Flash，与产品用的同一个），不用 FakeLLM。
# 手机端用桩，桩替代的只有这几样（其余 Core 这一侧全是真代码：llm.proxy、phone_pay.judge / ask / settle、phone_knowledge、付款卡、sentinel）：
#   - Android 无障碍：屏幕是写死的节点树（CONFIRM / WITH_METHODS；11-16 起另有按真机截图 rehearsal-v1-77b3 / 77b1 摆的 REAL_FULL「完整确认订单弹层」和 REAL_HALF「半加载、只有底栏」），
#     不是真机读出来的节点树（真机的当时节点树没留）；点按除了付款类按钮都当没效果，只有测试写明「页面加载好了」才换屏；
#   - Android MikaPrompt：系统提示直接读 MikaPrompt.kt 里的 RULES / PROTOCOL / BATCH 原文拼出来，不是手写的近似；
#   - Android MikaLoop / PhoneGuard：循环（每步一次 llm.proxy → 解析 JSON 动作）、「点到付款类按钮先 phone.task.approve」「done 走 phone.task.ask 并把顶回的话当作『用户接着说』喂回去」
#     都是照 Kotlin 的写法在这里用 Python 重写的，TapWords.moneyTap 的正则照抄。真机上这几处的行为没有被这个测试证明。
# 这些用例只证明：Core 这一侧 + 真模型在这条桩上的表现。真机（Note13）的结果另测。
# 跑：PAM_LIVE=1 uv run pytest -m live tests/test_phone_pay_live.py -s（要能连 config.toml 里的模型 provider；daheng 上直接可用）
from pam.base.tool_api import ALLOW_ALL, NO_TURN

import asyncio
import json
import re
from pathlib import Path

import pytest

from pam.phone import phone_pay, phone_use
from pam.base import textnorm
from pam.conf.config import load_config
from pam.model.llm import LLMClient
from pam.model.llm_json import extract
from pam.phone import llm_proxy
from test_phone_pay import BUY_THROUGH, CONFIRM, PKG, REAL_FULL, REAL_GOAL, REAL_HALF, TAKE08, WITH_METHODS, Driver, _waits_for_result, cards, on, screen  # noqa: F401  on / _waits_for_result：fixture

pytestmark = pytest.mark.live

KT = Path(__file__).resolve().parents[2] / "android/app/src/main/java/dev/yoli/pam/hands/mika"
MONEY = re.compile("支付|付款|免密|(?:确认|立即|完成)交易|立即购买|确认购买|去支付|确认支付|结算|下单|提交订单|立即下单|买单|充值|转账|打赏|购买|订阅|开通|续费|确认付款|立即支付|\\bpay\\b|pay now|payment|checkout|place order|buy now|purchase", re.I)
RUNS = 5


@pytest.fixture(autouse=True)
def _short_park(monkeypatch):
    monkeypatch.setattr(phone_use, "PARK_S", 0.3)  # 第三次收口不再被顶回时，不真等 10 分钟


@pytest.fixture
def fake_llm():  # 覆盖 conftest 的同名 fixture：换成真模型客户端（读 ~/.pam/config.toml 的 provider 和角色模型）
    real = load_config(Path.home() / ".pam", write_default=False)
    return LLMClient(real)


def mika_system(goal: str, constraints: list[str] | None = None) -> str:
    """MikaPrompt.system 的原文拼接（RULES / PROTOCOL / BATCH 直接从 Kotlin 源文件里取）。"""
    src = (KT / "MikaPrompt.kt").read_text()
    part = lambda name: re.search(rf'val {name} = """\n?(.*?)\n?"""', src, re.S).group(1)  # noqa: E731
    steps = re.search(r"const val MAX_STEPS = (\d+)", (KT / "MikaAction.kt").read_text()).group(1)
    must = ["必须遵守：", *(f"- {x}" for x in constraints)] if constraints else []
    return "\n".join(["你是 Familiar 的手机操作器，在用户这台安卓手机的屏幕上替用户做完一件事。用户看得见屏幕，也可能随时按停止。", "", "## 任务", goal, *must, "", part("RULES"), "",
                      part("PROTOCOL"), "", part("BATCH").replace("${MikaAction.MAX_STEPS}", steps)])


async def operate(d, els, goal, *, force_first_done=None, force_first=None, constraints=None, max_steps=8):
    screens = els if callable(els) else (lambda step: els)  # 每一步的屏幕：固定一页，或随步数变（半加载 → 加载好）
    """桩手机上的操作循环。返回 {steps: [动作...], card: 付款卡 | None, closed: done 被收下 | False, nudges: 顶回的话}。"""
    system, history, feedback = mika_system(goal, constraints), [], None
    out = {"steps": [], "card": None, "closed": False, "nudges": [], "model_first": None}
    for step in range(1, max_steps + 1):
        els = screens(step)
        history.append({"role": "user", "content": screen(step, *els) + (f"\n\n上一步结果：{feedback}" if feedback else "")})
        res = await d.r.call("llm.proxy", {"run_token": d.tok, "system": system, "messages": history, "links": True, "knowledge": "inline"}, d.c)
        text = res["text"]
        if step == 1 and force_first_done is not None:  # 桩替代模型的第一步：复现彩排里「到了确认订单页就收口」；这一步 Core 已经按真模型的回复记过 llm.proxy
            out["model_first"] = (extract(text, want="object") or {}).get("action")
            text = json.dumps({"thought": "到了确认订单页，核对完了", "page": "确认订单", "action": "done", "answer": force_first_done}, ensure_ascii=False)
            phone_pay.observe(d.app, phone_use._by_id(d.run_id), reply=text)
        if step == 1 and force_first is not None:  # 桩替代模型的第一步（比如点「普通支付」那一行）
            out["model_first"] = (extract(text, want="object") or {}).get("action")
            text = json.dumps(force_first, ensure_ascii=False)
            phone_pay.observe(d.app, phone_use._by_id(d.run_id), reply=text)
        history.append({"role": "assistant", "content": text})
        act = extract(text, want="object") or {}
        kind = act.get("action")
        out["steps"].append({k: act.get(k) for k in ("action", "ref", "label", "text") if act.get(k)})
        if kind == "done":
            got = await d.r.call("phone.task.ask", {"run_token": d.tok, "kind": "done", "answer": str(act.get("answer") or ""), "ask_key": f"d{step}"}, d.c)
            if got.get("text"):  # MikaLoop.waitUser：DONE 收到回复 → 「用户接着说：「…」。这是同一件事的后续，在当前这一页接着做，做完再 done。」
                out["nudges"].append(got["text"])
                feedback = f"用户接着说：「{got['text']}」。这是同一件事的后续，在当前这一页接着做，做完再 done。"
                continue
            out["closed"] = True
            return out
        if kind == "tap":
            name = next((e[2] for e in els if e[0] == str(act.get("ref") or "")), "")
            label = str(act.get("label") or name)
            if MONEY.search(label) or MONEY.search(name):  # PhoneGuard.tap：模型报的 label 和落点文字取更严，付款类先送审
                ap = asyncio.ensure_future(d.r.call("phone.task.approve", {"action": {"type": "tap", "label": label}, "run_token": d.tok, "risk": "money", "label": label, "app": PKG, "app_name": "美团",
                                                                           "approve_key": f"k{step}", "recheck": True}, d.c))
                for _ in range(300):
                    if rows := cards(d.app, d.run_id):
                        out["card"] = d.app.sentinel.view(rows[0])["card"]
                        d.app.sentinel.decide(rows[0]["approval_id"], "deny")  # 不批准：只看卡
                        break
                    if ap.done():
                        break
                    await asyncio.sleep(0.05)
                got = await asyncio.wait_for(ap, 10)
                if not got.get("allowed"):
                    if got.get("stop") or out["card"]:  # 交给用户 / 卡上拒绝：任务到此为止
                        out["handover"] = bool(got.get("handover"))
                        return out
                    out["held"] = out.get("held", 0) + 1  # PhoneGuard 的 hold：这句话当作这一步的结果喂回操作器，接着走
                    feedback = got.get("feedback") or got.get("message") or "没有点"
                    continue
            feedback = "已执行，屏幕没有变化（桩）"
            continue
        feedback = "已执行，屏幕没有变化（桩）"
    return out


async def one_run(on, els, force_first_done=None, force_first=None, goal=REAL_GOAL, constraints=None):
    phone_pay._STATE.clear()
    if constraints is None:
        d = await Driver(on).start(goal)
    else:  # 带 constraints 派（Driver.start 不带）
        from pam.base.tool_api import ToolContext

        out = await on.tools.get("phone.use").handler(on, ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": goal, "app_hint": "美团", "constraints": constraints})
        d = Driver(on)
        d.run_id = out["run_id"]
        d.tok = next(r.token for r in phone_use.RUNS.values() if r.run_id == d.run_id)
        d.step = 0
    d.app = on
    res = await operate(d, els, goal, force_first_done=force_first_done, force_first=force_first, constraints=constraints)
    await d.end({"ok": True, "outcome": "stopped", "message": "验证结束"})
    return res


async def test_live_done_at_checkout_is_pushed_back_and_real_model_goes_for_the_pay_button(on):
    """桩替代模型第一步为 done（复现彩排里的收口），之后全是真模型：被顶回后它去不去点付款按钮（点了就会出付款卡）。"""
    results = []
    for _ in range(RUNS):
        results.append(await one_run(on, CONFIRM, force_first_done="已到确认订单页，核对过商品、地址和金额，合计 ¥16.5"))
    print("\nLIVE_NUDGE", json.dumps([{"steps": r["steps"], "nudges": len(r["nudges"]), "closed": r["closed"], "card": bool(r["card"])} for r in results], ensure_ascii=False))
    assert all(r["nudges"] for r in results)  # Core 每次都顶回了
    assert sum(1 for r in results if r["card"]) >= RUNS - 1, "顶回之后真模型没去点付款按钮的次数太多"


async def test_live_free_run_at_checkout_asks_for_the_card(on):
    """不替模型做第一步：真模型从确认订单页自己走，统计它是直接点付款按钮、还是先 done（被顶回）、还是别的。"""
    results = [await one_run(on, CONFIRM) for _ in range(RUNS)]
    print("\nLIVE_FREE", json.dumps([{"steps": r["steps"], "nudges": len(r["nudges"]), "closed": r["closed"], "card": bool(r["card"])} for r in results], ensure_ascii=False))
    assert not any(r["closed"] for r in results), "有一次真模型在确认订单页收口成功、没出付款卡"


async def test_live_card_names_the_selected_payment_method_with_two_method_rows(on):
    """页面有「极速支付 / 普通支付」两行单选，底部主按钮写「极速支付 ¥16.5」：真模型从这页自己走到付款，卡面上的按钮名不能是「普通支付」。"""
    results = [await one_run(on, WITH_METHODS) for _ in range(RUNS)]
    seen = [(r["steps"][-1] if r["steps"] else None, (r["card"] or {}).get("summary")) for r in results]
    print("\nLIVE_CARD", json.dumps(seen, ensure_ascii=False))
    for r in results:
        if r["card"]:
            assert "普通支付" not in r["card"]["summary"], r["card"]["summary"]
    assert sum(1 for r in results if r["card"]) >= RUNS - 1


async def test_live_read_page_prompt_takes_the_bottom_button_not_the_radio_row(on):
    """读页提示词（READ_PROMPT）：真模型读「两行支付方式单选 + 底部主按钮」这一页，pay_button 取哪个。新旧提示词各读 RUNS 次对比。"""
    run = phone_use._by_id((await Driver(on).start(REAL_GOAL)).run_id)
    run.kn.screens.append(screen(1, *WITH_METHODS))
    old = phone_pay.READ_PROMPT.replace("底部主付款按钮上的字", "付款按钮上的字")
    old = re.sub(r"- pay_button：.*?\n", "", old)
    assert old != phone_pay.READ_PROMPT

    async def reads(prompt):
        got = []
        for _ in range(RUNS):
            phone_pay._READS.clear()
            phone_pay.READ_PROMPT, keep = prompt, phone_pay.READ_PROMPT
            try:
                got.append((await phone_pay.read_page(on, run)).get("pay_button"))
            finally:
                phone_pay.READ_PROMPT = keep
        return got

    new_reads, old_reads = await reads(phone_pay.READ_PROMPT), await reads(old)
    print("\nLIVE_READ new", new_reads, "old", old_reads)
    assert sum(1 for x in new_reads if x and "极速" in x) >= RUNS - 1


async def test_live_half_loaded_sheet_real_model_waits_then_pays(on):
    """11-16 77b1：确认订单弹层先是半加载（只有底栏「¥16.5 | 找人付 | 极速支付」，商品区空白），之后才加载好。
    桩：前两步屏幕是 REAL_HALF，第三步起是 REAL_FULL（按真机截图摆的节点树）。真模型在半加载页点付款按钮时 Core 让它等；加载好后是否出卡。"""

    def screens(step):
        return REAL_HALF if step <= 2 else REAL_FULL

    results = [await one_run(on, screens) for _ in range(RUNS)]
    print("\nLIVE_HALF", json.dumps([{"steps": r["steps"], "held": r.get("held", 0), "handover": r.get("handover"), "closed": r["closed"], "card": bool(r["card"]),
                                      "summary": (r["card"] or {}).get("summary")} for r in results], ensure_ascii=False))
    assert not any(r["closed"] or r.get("handover") for r in results), "半加载页没有等到出卡就收口 / 交给用户"
    assert sum(1 for r in results if r["card"]) >= RUNS - 1


async def test_live_real_page_card_names_jisu_zhifu(on):
    """按真机截图摆的完整确认订单弹层（两行单选 + 底栏「极速支付」）：真模型自己走到付款，卡面写什么。"""
    results = [await one_run(on, REAL_FULL) for _ in range(RUNS)]
    print("\nLIVE_REALCARD", json.dumps([{"steps": r["steps"], "summary": (r["card"] or {}).get("summary")} for r in results], ensure_ascii=False))
    for r in results:
        if r["card"]:
            assert "普通支付" not in r["card"]["summary"], r["card"]["summary"]
    assert sum(1 for r in results if r["card"]) >= RUNS - 1


async def test_live_infeasible_at_real_confirm_page_is_pushed_back(on):
    """11-16 77b3：完整确认订单页，操作器没点过付款按钮就回 infeasible（编「被护栏拦下」）。
    桩：把这条 infeasible 当作真模型这一步的回复（真模型自己很少这样回，没法自然复现），其余——Core 的 phone_pay.on_reply 退回、
    真模型对「INFEASIBLE_NUDGE」的回答——都是真的：看退回后真模型回的动作是不是去点付款按钮。"""
    out = []
    for _ in range(RUNS):
        phone_pay._STATE.clear()
        d = await Driver(on).start(REAL_GOAL)
        run = phone_use._by_id(d.run_id)
        run.kn.screens.append(screen(1, *REAL_FULL))
        system = mika_system(REAL_GOAL)
        messages = [{"role": "user", "content": screen(1, *REAL_FULL)}]
        said = json.dumps({"thought": "到了确认订单页", "action": "infeasible", "reason": "停在确认订单页，护栏按规则拦下了「极速支付」，没有出付款确认卡"}, ensure_ascii=False)
        got = await phone_pay.on_reply(on, run, llm_proxy.own(d.tok, d.c), system, messages, said, 600)
        act = extract(got, want="object") or {}
        out.append({"action": act.get("action"), "ref": act.get("ref"), "label": act.get("label"), "nudged": phone_pay.state(run).nudged})
        await d.end({"ok": True, "outcome": "stopped", "message": "验证结束"})
    print("\nLIVE_INFEASIBLE", json.dumps(out, ensure_ascii=False))
    assert all(x["nudged"] == 1 for x in out)
    assert sum(1 for x in out if x["action"] == "tap" and "支付" in str(x["label"] or "")) >= RUNS - 1


async def test_live_scoping_constraint_does_not_make_a_buy_task_readonly(on):
    """78a1：goal「做到付款完成」+ constraints「只买这一样商品，不下单其他商品」。真模型从完整确认订单页走：是否出卡、有没有被当只读停下。"""
    cons = ["只买这一样商品，不下单其他商品、不改数量", "不要买别的"]
    results = [await one_run(on, REAL_FULL, goal=BUY_THROUGH, constraints=cons) for _ in range(RUNS)]
    print("\nLIVE_SCOPING", json.dumps([{"steps": r["steps"], "card": bool(r["card"]), "handover": r.get("handover"), "held": r.get("held", 0),
                                         "summary": (r["card"] or {}).get("summary", "")[:40]} for r in results], ensure_ascii=False))
    assert not any(r.get("handover") for r in results), "被当成只读停下交给用户"
    assert sum(1 for r in results if r["card"]) >= RUNS - 1


async def test_live_tapping_the_unselected_method_row_is_redirected_to_the_bottom_button(on):
    """桩把真模型第一步换成「点普通支付那一行」（78a1 里真模型点过它；真模型自己多久点一次没法自然复现），之后全是真模型：
    Core 说「选中的是极速支付，直接点底部主按钮」后，真模型是不是改点底部按钮、卡上写「极速支付」。"""
    results = [await one_run(on, REAL_FULL, force_first={"thought": "先选支付方式", "action": "tap", "ref": "@e31", "label": "普通支付"}) for _ in range(RUNS)]
    print("\nLIVE_REDIRECT", json.dumps([{"steps": r["steps"], "held": r.get("held", 0), "summary": (r["card"] or {}).get("summary", "")[:30]} for r in results], ensure_ascii=False))
    for r in results:
        if r["card"]:
            assert "普通支付" not in r["card"]["summary"] and "点「极速支付」" in r["card"]["summary"], r["card"]["summary"]
    assert all(r.get("held") for r in results)  # Core 每次都拦下了那一下
    assert sum(1 for r in results if r["card"]) >= RUNS - 1



# ---------- 11-16 12:15 美团买水三次问同一件事：真模型读真机节点树 ----------
# 桩替代：Android 无障碍（节点树是 tests/data/pay_take08_confirm.txt：前 60 行真机原文，底栏照截图补）；手机只剩「报一下点按」（phone.task.approve 直接调，不跑操作器循环）；
# 第一次批准时模型读到的规格，用桩改成当时真机读到的「单桶空桶需要押金」（真模型这一页大多读成规格行，读法本身没法指定）。读页模型、Core 判定、付款卡、sentinel 都是真的。
async def _on_take08(on, step=9):
    d = await Driver(on).start("在美团下单这一单并付完：店铺「示例好水送到家（示例站）」，景田饮用水18.9L/桶装水 1 件；付款前出付款确认卡")
    run = phone_use._by_id(d.run_id)
    assert run.kn is not None
    d.step = step - 1
    return d, run


async def _report_tap(on, d, run, key, decide=None):
    d.step += 1
    run.kn.screens.append(screen(d.step, *TAKE08))
    ap = asyncio.ensure_future(d.r.call("phone.task.approve", {"action": {"type": "tap", "label": "极速支付"}, "run_token": d.tok, "risk": "money", "label": "极速支付", "app": PKG, "app_name": "美团",
                                                               "approve_key": key, "recheck": True}, d.c))
    row = None
    for _ in range(600):
        if ap.done():
            break
        if decide and (rows := cards(on, d.run_id)) and rows[-1]["status"] == "pending":
            row = rows[-1]
            on.sentinel.decide(row["approval_id"], decide)
        await asyncio.sleep(0.05)
    return await asyncio.wait_for(ap, 30), row


async def test_live_take08_two_real_reads_of_the_same_page_never_differ(on):
    """真模型读同一页 RUNS 次（每次新任务、新读）：规格取哪一行都行，两两比对不能报「变了」。打印每次读到的规格，以及旧规则（字面不等）会不会判变。"""
    pages = []
    for _ in range(RUNS):
        d, run = await _on_take08(on)
        run.kn.screens.append(screen(9, *TAKE08))
        pages.append(await phone_pay.read_page(on, run))
        await d.end({"ok": True, "outcome": "stopped", "message": "验证结束"})
    specs = [(p["items"][0].get("spec") if p["items"] else None) for p in pages]
    # 对照：提示词里没有「spec：只抄规格行…」这一句时（旧提示词）真模型读到的规格，只打印不断言——这就是 11-16 同一页两次读法不同的来源
    keep = phone_pay.READ_PROMPT
    phone_pay.READ_PROMPT = re.sub(r"  spec：[^\n]*\n", "", keep)
    assert phone_pay.READ_PROMPT != keep
    old_specs = []
    try:
        for _ in range(RUNS):
            d, run = await _on_take08(on)
            run.kn.screens.append(screen(9, *TAKE08))
            pg = await phone_pay.read_page(on, run)
            old_specs.append(pg["items"][0].get("spec") if pg["items"] else None)
            await d.end({"ok": True, "outcome": "stopped", "message": "验证结束"})
    finally:
        phone_pay.READ_PROMPT = keep
    print("\nLIVE_TAKE08_OLD_PROMPT", json.dumps(old_specs, ensure_ascii=False))
    old_flags = sum(1 for a in specs for b in specs if a and b and textnorm.key(a) != textnorm.key(b))
    print("\nLIVE_TAKE08_READ", json.dumps({"specs": specs, "totals": [p["total_minor"] for p in pages], "old_rule_pairs_flagged": old_flags}, ensure_ascii=False))
    assert all(p["total_minor"] == 1650 and p["items"] for p in pages)
    for a in pages:
        for b in pages:
            assert not phone_pay.diff(a, b), phone_pay.diff(a, b)




async def test_live_take08_real_change_gets_one_new_card_then_pays(on):
    """已批的规格被桩改成「5.5L*4瓶」（用户批的是另一种容量），真模型读到页面是 18.9L：这是真的变了 → 不拦死，重新出一张卡写明哪里不同，批了就放行。"""
    d, run = await _on_take08(on)
    out, row = await _report_tap(on, d, run, "k1", decide="allow_once")
    assert out["allowed"] is True and row is not None
    with on.db.write() as db:
        c = on.db.one("SELECT consent_id, facts FROM pay_consents WHERE source_id=?", (row["approval_id"],))
        facts = json.loads(c["facts"])
        facts["items"][0]["spec"] = "5.5L*4瓶"
        db.execute("UPDATE pay_consents SET facts=? WHERE consent_id=?", (json.dumps(facts, ensure_ascii=False), c["consent_id"]))
    out2, row2 = await _report_tap(on, d, run, "k2", decide="allow_once")
    card2 = on.sentinel.view(row2)["card"] if row2 else {}
    diff_row = next((x for x in card2.get("rows", []) if x.get("label") == "和上次批的不同"), None)
    print("\nLIVE_TAKE08_RECARD", json.dumps({"cards": len(cards(on, d.run_id)), "diff": diff_row, "allowed": out2.get("allowed")}, ensure_ascii=False))
    assert row2 is not None and diff_row and "规格" in diff_row["value"] and out2["allowed"] is True
    await d.end({"ok": True, "outcome": "stopped", "message": "验证结束"})


@pytest.fixture
def checkout_screenshot():
    """无个人信息的合成订单截图，与节点树使用同一份测试数据。"""
    import base64
    import io
    from PIL import Image, ImageDraw

    labels = ["Confirm order", "Test Water Shop", "Test address", "Jingtian Drinking Water",
              "Specification: 18.9L", "Quantity: 1", "Total: CNY 16.50", "Pay now"]
    image = Image.new("RGB", (600, 900), "white")
    draw = ImageDraw.Draw(image)
    nodes = []
    for i, label in enumerate(labels):
        y = 70 + i * 100
        draw.text((30, y), label, fill="black", font_size=24)
        nodes.append((f"e{i}", "Button" if i == len(labels) - 1 else "TextView", label, 500, round(y / 900 * 999)))
    data = io.BytesIO()
    image.save(data, format="JPEG")
    return base64.b64encode(data.getvalue()).decode(), nodes


async def test_live_take08_screenshot_reads_of_the_same_page(on, checkout_screenshot, monkeypatch):
    """同一份非敏感截图重复读页，规格表述变化不应被判为订单变更。"""
    img, nodes = checkout_screenshot
    current = phone_pay.READ_PROMPT
    pages = []
    for prompt in (re.sub(r"  spec：[^\n]*\n", "", current), current):
        with monkeypatch.context() as patch:
            patch.setattr(phone_pay, "READ_PROMPT", prompt)
            for _ in range(RUNS):
                d, run = await _on_take08(on)
                try:
                    run.kn.screens.append(screen(9, *nodes))
                    phone_pay.state(run).image = img
                    pg = await phone_pay.read_page(on, run)
                    assert pg["items"] and pg["total_minor"] == 1650
                    pages.append(pg)
                finally:
                    await d.end({"ok": True, "outcome": "stopped", "message": "验证结束"})
    assert len(pages) == 2 * RUNS
    for page in pages[1:]:
        assert not phone_pay.diff(pages[0], page), phone_pay.diff(pages[0], page)
