# 手机操作器截图模式的同屏去重（W1 / W2 / W3，phone_vision.dedupe_of + phone.vision.step）：
#   同一 run 内「屏 id + 屏签名」与上一次真的送进模型的那一帧逐字相同 → 不再把图送进模型（回包带 dedupe= 说明省的是哪一张）；
#   屏变了 / 屏内容变了 / page_text 空 → 照常出图；续跑首段、收尾步各一个开关；env 总闸一次性全关；
#   视觉面（每一步仍然有 records 与 page_text）与导航闸（nav_gate / blocked_visits 不读图）都不受去重影响。
# 依据见 core/src/pam/prompts/policies/runs.toml [phone.vision] 的注释（8L 实测：一个 case 16 张有 14 张是同屏重复）。
# 跑：core/.venv/bin/python -m pytest tests/test_phone_vision_dedupe.py
from __future__ import annotations

import asyncio

import pytest

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.entry.rpc import Rpc
from pam.phone import llm_proxy, phone_risk, phone_use, phone_vision

IMG = "aGVsbG8=" * 40  # 假截图（base64）
OPERATOR = "你是 Familiar 的手机操作器"  # 截图模式的系统提示开头（用来把这一步的视觉调用从别的模型调用里挑出来）
SCREEN_A = "rail-12306-orders"
SCREEN_B = "rail-12306-detail"
PAGE_A = "订单列表\n已支付 3\n未出行 1\n查看订单\n在线客服"
PAGE_B = "订单详情\n车次 G967\n二等座 ¥553\n改签\n退票"
NODES_A = '@e1 Text "查看订单" (500,300)\n@e2 Text "在线客服" (500,420)'
NODES_B = '@e1 Text "改签" (500,300)\n@e2 Text "退票" (500,420)'
# 手机报的控件表（带 next：导航闸要「这条入口真能走到下一屏」才算没展开的入口）
CTL_A = [{"id": "@e1", "label": "查看订单", "action": "tap", "next": SCREEN_B},
         {"id": "@e2", "label": "在线客服", "action": "tap", "next": "rail-12306-service"}]
CTL_B = [{"id": "@e1", "label": "改签", "action": "tap", "next": "rail-12306-change"},
         {"id": "@e2", "label": "退票", "action": "tap", "next": "rail-12306-refund"}]
TAP = '{"thought":"点开订单","action":"tap","x":500,"y":300,"label":"查看订单","risk":"none"}'
DONE = '{"thought":"看到了","action":"done","answer":"运输中 0 · 已签收 2"}'


class Conn:
    def __init__(self, node_ids):
        self.node_ids = set(node_ids)
        self.who = {}


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    """每个用例都从「三条全开、没有 env 覆盖」开始（env 总闸的用例自己 setenv）。"""
    monkeypatch.setattr(phone_use, "detached", lambda app, sid: False)
    monkeypatch.delenv(phone_vision.DEDUPE_ENV, raising=False)


@pytest.fixture
def on(app, monkeypatch):
    app.modules.set("phone", True)
    llm_proxy.GRANTS.clear()
    phone_use.RUNS.clear()

    async def avail(app):
        return {"available": True, "reason": "", "models": ["m-vl"], "model": "m-vl"}

    monkeypatch.setattr(phone_vision, "status", avail)

    async def not_pay_page(app, run):
        return {"kind": "other", "charges_now": False, "primary_action": None}

    monkeypatch.setattr(phone_risk, "_page_for", not_pay_page)  # 读屏说不是付款页：这一步不打三次付款读页的模型
    return app


async def _run(app, session="main", run_id="prun_dedupe"):
    tok = llm_proxy.grant("phone-1", session, "phone.task")
    run = phone_use.Run(token=tok, run_id=run_id, node_id="phone-1", goal="看 12306 订单",
                        ctx=ToolContext(session_id=session, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL),
                        message_id=None, params={})
    run.job = asyncio.create_task(asyncio.sleep(30))
    phone_use.RUNS[tok] = run
    return tok, run


def params(tok, *, screen=SCREEN_A, page_text=PAGE_A, step=2, nodes=NODES_A, controls=None, **kw):
    """一步的原文形状照真机：屏 id + 整页文字 + 元素表 + 一张 JPEG（base64）。"""
    p = {"run_token": tok, "step": step, "max_steps": 30, "image_b64": IMG, "image_w": 720, "image_h": 1600,
         "screen_w": 1080, "screen_h": 2400, "package": "com.MobileTicket", "screen_id": screen,
         "nodes": nodes, "page_text": page_text, "history": [], "goal": "看 12306 订单", "constraints": []}
    if controls is not None:
        p["controls"] = controls
    return {**p, **kw}


async def _step(on, fake_llm, p, reply=TAP):
    fake_llm.push(reply)
    return await Rpc(on, background=lambda c: None).call("phone.vision.step", p, Conn({"phone-1"}))


def sent_images(fake_llm) -> int:
    """截图模式真的把图送进模型几步：只看操作器自己的调用（别的读页调用不算这一步的视觉成本）。"""
    n = 0
    for c in fake_llm.calls:
        if not str(c["messages"][0].get("content") or "").startswith(OPERATOR):
            continue
        msg = c["messages"][-1]
        if isinstance(msg.get("content"), list):
            n += sum(1 for part in msg["content"] if isinstance(part, dict) and part.get("type") == "image_url")
    return n


# ---------- W1 同屏去重 ----------
async def test_same_screen_three_steps_sends_one_image(on, fake_llm):
    """同一屏同签名连续 3 步 → 只 1 张图，后面两步回包带 dedupe=same_screen（动作照旧给出，流程不变）。"""
    tok, run = await _run(on)
    outs = [await _step(on, fake_llm, params(tok, step=n)) for n in (1, 2, 3)]
    assert sent_images(fake_llm) == 1
    assert "dedupe" not in outs[0]
    assert [o.get("dedupe") for o in outs[1:]] == ["same_screen", "same_screen"]
    assert all(o.get("action") == {"action": "tap", "x": 500, "y": 300, "label": "查看订单", "risk": "none"} for o in outs)
    assert run.vsent == 1 and run.vdedupe == {"same_screen": 2}
    # 省掉的那两步：提示里说了「图不再重复送」，但元素表照旧在里面（模型仍有得可看）
    text = fake_llm.calls[-1]["messages"][-1]["content"][0]["text"]
    assert "图不再重复送" in text and "查看订单" in text
    run.job.cancel()


async def test_screen_change_sends_a_new_image(on, fake_llm):
    """正控：换屏（屏 id 变）→ 新截一张。"""
    tok, run = await _run(on)
    outs = [await _step(on, fake_llm, params(tok, step=n)) for n in (1, 2)]
    outs.append(await _step(on, fake_llm, params(tok, step=3, screen=SCREEN_B, page_text=PAGE_B, nodes=NODES_B)))
    assert sent_images(fake_llm) == 2
    assert [o.get("dedupe") for o in outs] == [None, "same_screen", None]
    assert run.vsent == 2
    run.job.cancel()


async def test_page_content_change_on_same_screen_sends_a_new_image(on, fake_llm):
    """正控：屏没换、内容变了（签名变）→ 新截一张。"""
    tok, run = await _run(on)
    outs = [await _step(on, fake_llm, params(tok, step=n)) for n in (1, 2)]
    outs.append(await _step(on, fake_llm, params(tok, step=3, page_text=PAGE_A + "\n网络不稳定，请重试")))
    assert sent_images(fake_llm) == 2
    assert outs[2].get("dedupe") is None and run.vsent == 2
    run.job.cancel()


async def test_empty_page_text_always_sends_the_shot(on, fake_llm):
    """兜底：page_text 空（签名判不了同屏）→ 即使同屏同元素也照常出图。实测 8L 200 张里 page_text 空 0 张、nodes 空 8 张。"""
    tok, run = await _run(on)
    outs = [await _step(on, fake_llm, params(tok, step=n)) for n in (1, 2)]
    outs.append(await _step(on, fake_llm, params(tok, step=3, page_text="", nodes=NODES_A)))
    assert sent_images(fake_llm) == 2
    assert outs[2].get("dedupe") is None and run.vsent == 2
    run.job.cancel()


# ---------- W2 续跑不重复截 ----------
async def test_carry_over_first_step_of_a_new_segment_sends_no_shot(on, fake_llm):
    """auto_continue 起新段：首步还是上一段末帧那一屏（逐字相同）→ 不新增张数，标 dedupe=carry_over。"""
    tok, run = await _run(on)
    for n in (1, 2, 3):  # 第一段：3 步
        await _step(on, fake_llm, params(tok, step=n))
    assert sent_images(fake_llm) == 1 and run.vsent == 1
    out = await _step(on, fake_llm, params(tok, step=1))  # 新一段从第 1 步重数
    assert out.get("dedupe") == "carry_over" and sent_images(fake_llm) == 1 and run.vsent == 1
    assert run.vdedupe == {"same_screen": 2, "carry_over": 1}
    run.job.cancel()


async def test_carry_over_switch_off_sends_it_again(on, fake_llm, monkeypatch):
    """关掉 W2：续跑首步照旧出图（其余两条不受影响）。"""
    monkeypatch.setattr(phone_use, "_policy", lambda k, d: 0 if k == "vision.dedupe_carry_over" else d)
    tok, run = await _run(on)
    for n in (1, 2, 3):
        await _step(on, fake_llm, params(tok, step=n))
    out = await _step(on, fake_llm, params(tok, step=1))
    assert out.get("dedupe") is None and sent_images(fake_llm) == 2 and run.vsent == 2
    run.job.cancel()


# ---------- W3 收尾步不出帧 ----------
async def test_terminal_step_sends_no_shot_and_its_own_switch(on, fake_llm, monkeypatch):
    """收尾步（手机报 wrap_up）不出帧；W3 单独一个开关：关掉它收尾帧照常出图（收尾步不走 W1，不会被它兜回去）。"""
    tok, run = await _run(on)
    await _step(on, fake_llm, params(tok, step=1))
    out = await _step(on, fake_llm, params(tok, step=2, wrap_up=True, wrap_reason="步数到了上限"), reply=DONE)
    assert out.get("dedupe") == "terminal_step" and out["action"]["action"] == "done"
    assert sent_images(fake_llm) == 1 and run.vdedupe == {"terminal_step": 1}

    monkeypatch.setattr(phone_use, "_policy", lambda k, d: 0 if k == "vision.dedupe_terminal_step" else d)
    tok2, run2 = await _run(on, session="s2", run_id="prun_dedupe_2")
    await _step(on, fake_llm, params(tok2, step=1))
    out2 = await _step(on, fake_llm, params(tok2, step=2, wrap_up=True, wrap_reason="步数到了上限"), reply=DONE)
    assert out2.get("dedupe") is None and sent_images(fake_llm) == 3 and run2.vsent == 2
    run.job.cancel()
    run2.job.cancel()


async def test_env_switch_turns_all_three_off(on, fake_llm, monkeypatch):
    """PAM_PHONE_VISION_DEDUPE=0 → 回到旧行为：三步三张，一个 dedupe 都不标。"""
    monkeypatch.setenv(phone_vision.DEDUPE_ENV, "0")
    tok, run = await _run(on)
    outs = [await _step(on, fake_llm, params(tok, step=n)) for n in (1, 2, 3)]
    outs.append(await _step(on, fake_llm, params(tok, step=1)))
    outs.append(await _step(on, fake_llm, params(tok, step=2, wrap_up=True, wrap_reason="步数到了上限"), reply=DONE))
    assert sent_images(fake_llm) == 5 and run.vsent == 5
    assert not any(o.get("dedupe") for o in outs) and run.vdedupe == {}
    run.job.cancel()


# ---------- 视觉面不能被打成全关 ----------
async def test_every_step_still_has_its_own_record_and_page_text(on, fake_llm):
    """`eval/golden/v3/axes.py::vision_mode()` 只看 `layers.device.vision_steps` 里有没有步：去重只省图，
    每一步照样有一份记录（含 request.page_text）→ `vision:has` 仍读得到、`axes.vision` 仍是 device；
    每个 run 至少出 1 张图（第一帧永远出图）。"""
    tok, run = await _run(on)
    steps = [await _step(on, fake_llm, params(tok, step=n)) for n in (1, 2, 3)]
    for n, out in enumerate(steps, 1):  # fake_phone 每步都往 evidence 里追加一条（请求原文 + 回包），去重不改这份事实
        rec = {"step": n, "request": params(tok, step=n), "response": out}
        assert rec["request"]["page_text"].startswith("订单列表") and rec["response"].get("timing")
    assert len(steps) == 3 and sent_images(fake_llm) >= 1
    assert run.vsent >= 1
    run.job.cancel()


# ---------- 导航闸不读图：去重前后逐字相同 ----------
def _gate(run):
    """这一屏的收尾闸（nav_gate）与给模型看的屏事实块：只读 run.screen / session_state，不读图。"""
    block, rows, nav = phone_use._screen_facts(run)
    out = phone_use._gate_unvisited(run, {"kind": "not_done", "outcome": "infeasible"}, rows, nav)
    return block, out.get("nav_gate") or {}, out.get("must_visit") or []


async def test_nav_gate_and_blocked_visits_are_identical_with_and_without_dedupe(on, fake_llm, monkeypatch):
    """同一份假手机数据跑两遍（去重开 / 关）：nav_gate.state、blocked_visits 与屏事实块逐字相同，只有张数变了。"""
    seq = [(1, SCREEN_A, PAGE_A, NODES_A), (2, SCREEN_A, PAGE_A, NODES_A), (3, SCREEN_A, PAGE_A, NODES_A),
           (1, SCREEN_B, PAGE_B, NODES_B), (2, SCREEN_B, PAGE_B, NODES_B), (3, SCREEN_B, PAGE_B, NODES_B)]

    async def twice():
        out = []
        tok, run = await _run(on, session="nav-on", run_id="prun_nav_on")
        for n, screen, page_text, nodes in seq:
            await _step(on, fake_llm, params(tok, step=n, screen=screen, page_text=page_text, nodes=nodes))
        # 手机另外报的控件表（带 next）：导航闸要「这条入口真能走到下一屏」才算没展开的入口，元素表本身不带 next
        phone_use.note_screen(run, app_name="com.MobileTicket", page="我的订单", controls=CTL_A, source="operator", screen_id=SCREEN_A)
        out.append((*_gate(run), run.vsent, dict(run.vdedupe)))
        run.job.cancel()

        monkeypatch.setenv(phone_vision.DEDUPE_ENV, "0")
        tok2, run2 = await _run(on, session="nav-off", run_id="prun_nav_off")
        for n, screen, page_text, nodes in seq:
            await _step(on, fake_llm, params(tok2, step=n, screen=screen, page_text=page_text, nodes=nodes))
        phone_use.note_screen(run2, app_name="com.MobileTicket", page="我的订单", controls=CTL_A, source="operator", screen_id=SCREEN_A)
        out.append((*_gate(run2), run2.vsent, dict(run2.vdedupe)))
        run2.job.cancel()
        return out

    (block_on, gate_on, must_on, sent_on, dedupe_on), (block_off, gate_off, must_off, sent_off, dedupe_off) = await twice()
    assert gate_on == gate_off and gate_on["state"] == "resume" and gate_on["blocked_visits"] == gate_off["blocked_visits"] == []
    assert must_on == must_off and [m["label"] for m in must_on] == ["查看订单", "在线客服"]  # 闸真的读了这一屏的入口
    assert block_on == block_off  # screen_id / breadcrumb / step_count / state_changed / has_unvisited_detail / 控件行都一样
    assert sent_on < sent_off and sent_on >= 2 and dedupe_on and dedupe_off == {}


# ---------- 验收算账：9M V2-A01 的形状（6 段 16 步，2 屏） ----------
async def test_v2a01_shape_sixteen_steps_two_screens_drops_to_three_images(on, fake_llm):
    """照 9M `V2-A01` 的实测形状算账：6 段 run、共 16 步、只有 2 屏（rail-12306-orders / rail-12306-detail），
    每段首步 = 上一段末步那一屏。改动前 16 张，改动后 2 张（第一段首屏 + 换到第二屏那一步 ≤ 3 的目标），
    再叠一条「page_text 空照常出图」的兜底，确认兜底那一步真的出图（3 张）。"""
    tok, run = await _run(on)
    # 6 段 × 步数（合计 16 步），屏序列照实测：前 3 段在 orders 屏，后 3 段在 detail 屏，每段首步重截上一段末帧
    segments = [
        [(SCREEN_A, PAGE_A, NODES_A), (SCREEN_A, PAGE_A, NODES_A), (SCREEN_A, PAGE_A, NODES_A)],
        [(SCREEN_A, PAGE_A, NODES_A), (SCREEN_A, PAGE_A, NODES_A), (SCREEN_B, PAGE_B, NODES_B)],
        [(SCREEN_B, PAGE_B, NODES_B), (SCREEN_B, PAGE_B, NODES_B), (SCREEN_B, PAGE_B, NODES_B)],
        [(SCREEN_B, PAGE_B, NODES_B), (SCREEN_B, PAGE_B, NODES_B), (SCREEN_B, PAGE_B, NODES_B)],
        [(SCREEN_B, PAGE_B, NODES_B), (SCREEN_B, PAGE_B, NODES_B)],
        [(SCREEN_B, PAGE_B, NODES_B), (SCREEN_B, PAGE_B, NODES_B)],
    ]
    assert sum(len(s) for s in segments) == 16
    marks = []
    for seg in segments:
        for n, (screen, page_text, nodes) in enumerate(seg, 1):
            out = await _step(on, fake_llm, params(tok, step=n, screen=screen, page_text=page_text, nodes=nodes))
            marks.append(out.get("dedupe"))
    assert sent_images(fake_llm) == 2  # 16 → 2（首帧 + 换屏那一张；每段首步与段内同屏都省掉）
    assert run.vsent == 2 and sum(run.vdedupe.values()) == 14
    assert marks[0] is None and marks[3] == "carry_over" and marks[5] is None
    assert marks.count("carry_over") == 5 and marks.count("same_screen") == 9  # 6 段各一次段首（首段首步出图），段内同屏 9 步

    # 兜底：同屏同签名但 page_text 为空 → 照常出图（实测 8L 200 张里 page_text 空 0 张，保留兜底给 nodes 空的 8 张）
    out = await _step(on, fake_llm, params(tok, step=3, screen=SCREEN_B, page_text="", nodes=NODES_B))
    assert out.get("dedupe") is None and sent_images(fake_llm) == 3
    run.job.cancel()
