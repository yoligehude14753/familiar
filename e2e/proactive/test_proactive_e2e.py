# 主动消息链路的端到端验收：从「手机通知这条观察入库」（device.data.publish）一直断言到「主聊天 chat.history 返回什么、有没有推送」。
# 临时 Core 是真的（真表、真调度：去抖 2 秒后自己判，不调 run_now；真模型门），只有模型换成按脚本回答的假模型。
# 场景（编号同 pro-e2e 任务单）：
#   1 明确的请求 → 一张卡，在对话最新位置
#   2 卡还在时同一件事又来 → 还是一张卡、内容更新、位置在最新
#   3 他删了卡那条消息 / 清空对话后同一件事又来 → 他得看得见（不能悄悄并进看不见的卡）
#   4 点了「先不用」后同一件事又来 → 那张不改，另出一张在最新位置（「先不用」只收起那一张）
#   5 同一会话几秒内五条，前三条一件事、后两条另一件事 → 两件都有结果
#   6 Familiar 在主聊天投递 / 目标 loop 占着后台位子 / 他正在和 Familiar 说话时来消息 → 判断和开工在 SCHED-IDLE 档位限时内
#   7 安静时段 → 只压往外的通知，App 里照常出现
#   8 消息进来、还没判时 Core 重启 → 重启后照样判
#   9 判断不出声 → 记下原因、不出卡
#   10 点了办、中途停下、同一件事又来 → 最新位置有一张新卡（用户 11-13：识别到就再发）
#   11 点了「这类事以后不用管」后同类的事又来 → 不出卡、不推
#   12 判成「建议」的消息 → 卡也在 chat.history 最新几条里，「主动发现」照常列着
#   13 后台查完没有他用得上的东西 → 不出卡，记下原因
# 用例数据是中性的假数据（「室友」「小周」、订水、看电影），不含任何真实联系人和内容。
# 这些场景现在都要过，没有预期失败的；以后在基线上不过、要别的会话修的，标 xfail(strict=False) 并写明断在哪一步、归谁，修好后去掉。
# 怎么跑：e2e/proactive/run.sh（见那里的头注释）；并行 6 路约 3 分钟，场景 6 有两种情形要等过「他刚说过话」的 120 秒。
from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime, timedelta

import pytest
from fake_model import Req, finish, tool_call

WHO, WHO2 = "室友", "小周"
ASK = "家里水快喝完了，是不是要订水了"
MORE = "订两桶吧，顺便带一提纸"
MOVIE = "周六要不要一起看电影"
WATER_TOPIC, MOVIE_TOPIC = "订桶装水", "周六看电影"
JUDGE_LIMIT = 15.0  # 消息入库到判断那一步发出模型调用：去抖 2 秒 + 「几秒内」（SCHED-IDLE 验收：第 4 档不等第 5 / 6 档的活）
START_LIMIT = 15.0  # 判成要做到工单开工（第一次核实 / 提议调用）
CARD_WAIT = 60.0
RECENT_GAP = 125.0  # 他刚在对话里说过话的那段（policies 里 proactive_work 的 yield_recent_seconds = 120）再多 5 秒


# ---------- 假模型的脚本 ----------
def matter(topic: str, who: str, seen_text: str, **kw) -> dict:
    if topic == MOVIE_TOPIC:
        base = {"exit": "one_step", "weight": "useful", "reason": f"{who}约他周六看电影", "topic": MOVIE_TOPIC, "seen": f"{who}：{seen_text}",
                "standing": "open", "plan": "看看周六的场次，挑好了给你确认", "button": "帮我看场次", "no": "不用了", "do": "查周六晚上的场次，挑两个给他选",
                "research": "", "claim_ids": []}
    else:
        base = {"exit": "one_step", "weight": "useful", "reason": f"{who}在问订水", "topic": WATER_TOPIC, "seen": f"{who}：{seen_text}", "standing": "open",
                "plan": "找上次那家下单，付款那一下出卡给你确认", "button": "好，帮我下单", "no": "先不用", "research": "",
                "do": "在外卖 App 找上次订的桶装水下单，付款那一下出卡给他确认", "claim_ids": []}
    return {**base, **kw}


def prior_id(prompt: str, topic: str) -> str:
    """判断提示里「还开着的 / 最近办过 / 提过的」那几段：方括号里的 id，那一行说的是这件事（主题或原话里的字眼）。"""
    words = ("电影",) if topic == MOVIE_TOPIC else (WATER_TOPIC, "水")
    for line in prompt.splitlines():
        m = re.search(r"\[((?:pci|pwk)_\w+)\]", line)
        if m and any(w in line for w in words):
            return m.group(1)
    return ""


class Script:
    """judge 按信号里的字眼认事：水 → 订水，电影 → 看电影，「谢谢」之类 → 不出声；同一件事之前提过就交 same_as。
    exit：判成哪种出口（默认差一步）。hooks：在判断 / 提议之外的回合上插手（拖住某类回合、让对话调工具）。"""

    def __init__(self, quiet_words: tuple[str, ...] = ("谢谢", "好的"), urgent: bool = False, exit: str = ""):
        self.quiet_words, self.urgent, self.exit = quiet_words, urgent, exit
        self.judged: list[tuple[float, str, dict]] = []
        self.hooks: list = []

    def decide(self, r: Req) -> dict:
        sig = r.signal
        if not sig.startswith("新消息 / 新事件）"):
            return {"exit": "quiet", "weight": "none", "reason": "不是消息", "topic": "其他", "claim_ids": []}
        found = []
        if "水" in sig:
            found.append(WATER_TOPIC)
        if "电影" in sig:
            found.append(MOVIE_TOPIC)
        if not found:
            return {"exit": "quiet", "weight": "none", "reason": "寒暄，没有要他做的事", "topic": "闲聊", "claim_ids": []}
        outs = []
        for topic in found:
            line = MORE if topic == WATER_TOPIC and "两桶" in sig else (ASK if topic == WATER_TOPIC else MOVIE)
            for t in (MORE, ASK, "周末订两桶水行不行", MOVIE):
                if t in sig and (("电影" in t) == (topic == MOVIE_TOPIC)):
                    line = t
                    break
            who = WHO2 if topic == MOVIE_TOPIC and WHO2 in sig else WHO
            kw: dict = {}
            same = prior_id(r.prompt, topic)
            if same:
                kw.update(same_as=same)
            if self.exit:
                kw.update(exit=self.exit)
            if self.urgent:
                kw.update(weight="urgent", timely=True)
            if line == MORE:
                kw.update(plan="订两桶水加一提纸，付款那一下出卡给你确认", button="好，都下单", do="在外卖 App 订两桶水和一提纸，付款那一下出卡给他确认")
            outs.append(matter(topic, who, line, **kw))
        first, rest = outs[0], outs[1:]
        if rest and "more" in r.finish_props():  # 判断的 schema 能交一批里的另外几件事时才交（真模型同样只能按 schema 交）
            first = {**first, "more": rest}
        return first

    async def __call__(self, r: Req):
        for h in self.hooks:
            out = h(r)
            if asyncio.iscoroutine(out):
                out = await out
            if out is not None:
                return out
        if r.step == "proactive/judge":
            d = self.decide(r)
            if r.signal.startswith("新消息 / 新事件）"):
                self.judged.append((r.at, r.signal, d))
            return finish(**d)
        if r.step == "proactive_work/offer":
            p = r.everything
            if MOVIE_TOPIC in p and WATER_TOPIC not in p:
                return finish(text=f"{WHO2}约你周六看电影。周六晚上 7 点和 9 点各有一场。要我帮你看座位吗？", yes="帮我看场次", no="不用了", do="查周六晚上的场次，挑两个给他选")
            two = "两桶" in p
            return finish(text=f"{WHO}说家里水快喝完了。上次订的那家今天还能送{'，两桶水加一提纸' if two else ''}。要我下单吗？",
                          yes="好，都下单" if two else "好，帮我下单", no="先不用", do="在外卖 App 找上次订的桶装水下单，付款那一下出卡给他确认")
        if r.step:
            return finish(outcome="no_change", reason="查过")
        if "开口问他之前的只读核实" in r.everything:
            return "查过了，上次那家今天还能送。"
        return "好的。"


def water_cards(cards: list[dict], topic: str = WATER_TOPIC) -> list[dict]:
    """看得见的、还没收掉的这件事的卡（挪到最新后原处那一条是 expired）。"""
    return [c for c in cards if c["item"].get("topic") == topic and c["item"].get("status") not in ("expired",)]


async def until(fn, timeout: float, what: str, every: float = 0.5):
    end = time.monotonic() + timeout
    while True:
        v = await fn()
        if v:
            return v
        if time.monotonic() > end:
            raise AssertionError(f"{timeout:.0f}s 内没等到：{what}")
        await asyncio.sleep(every)


async def card_for(core, topic: str = WATER_TOPIC, n: int = 1, timeout: float = CARD_WAIT) -> list[dict]:
    async def got():
        cs = water_cards(await core.cards(), topic)
        return cs if len(cs) >= n else None
    return await until(got, timeout, f"主聊天里出现「{topic}」的卡")


def triggers(core, since: float = 0) -> list[dict]:
    return core.rows("SELECT trigger_id, status, reason, created_at, handled_at FROM proactive_triggers WHERE kind='event' AND created_at>=? "
                     "ORDER BY created_at", (since,))


async def settled(core, since: float, timeout: float = CARD_WAIT) -> list[dict]:
    """since 之后进来的事件触发都判完了（不再是 new / judging）。"""
    async def done():
        ts = triggers(core, since)
        return ts if ts and all(t["status"] not in ("new", "judging") for t in ts) else None
    return await until(done, timeout, "新到的消息判完")


async def first_card(core, fake, script: Script) -> dict:
    fake.reset(script)
    await core.notify(WHO, ASK)
    [c] = await card_for(core)
    return c


# ---------- 1 ----------
async def test_1_clear_request_one_card_at_latest(core, fake):
    script = Script()
    c = await first_card(core, fake, script)
    assert len(script.judged) == 1, "同一条消息只判一次"
    assert c["item"]["exit"] == "one_step" and c["item"]["status"] == "new"
    assert c["pos"] == await core.last_pos(), "新卡在对话最新位置"
    assert len(water_cards(await core.cards())) == 1


# ---------- 2 ----------
async def test_2_same_matter_again_updates_the_card_at_latest(core, fake):
    script = Script()
    old = await first_card(core, fake, script)
    await core.phone.req("chat.stream", {"text": "收到"})  # 卡上面又聊了几句：卡不再是最后一条
    await until(lambda: _turn_done(core), 30, "那一轮聊完")
    assert (await core.cards())[-1]["pos"] < await core.last_pos()
    t0 = time.time()
    await core.notify(WHO, MORE)
    await settled(core, t0)
    cs = water_cards(await core.cards())
    assert len(cs) == 1, f"还是一张卡（看到 {len(cs)} 张）"
    assert cs[0]["item"]["item_id"] == old["item"]["item_id"] and "两桶" in (cs[0]["item"].get("seen") or "") + (cs[0]["item"].get("did") or ""), "内容换成新的"
    assert cs[0]["pos"] == await core.last_pos(), "改过的卡在对话最新位置"


async def _turn_done(core) -> bool:
    return bool(core.phone.events("delta.turn_done")) or bool(core.phone.events("turn_done"))


# ---------- 3 ----------
@pytest.mark.parametrize("how", ["delete", "clear"])
async def test_3_card_gone_then_same_matter_is_visible_again(core, fake, how):
    script = Script()
    old = await first_card(core, fake, script)
    if how == "delete":
        await core.phone.req("messages.delete", {"message_id": old["message_id"]})
        assert not water_cards(await core.cards()), "删掉后对话里没有这张卡"
    else:
        await core.phone.req("chat.clear", {})  # 清空时还没办的差一步卡按设计留在分界点上面（chat_clear.kept），留没留下都行
    kept = bool(water_cards(await core.cards()))
    t0 = time.time()
    await core.notify(WHO, MORE)
    await settled(core, t0)
    [t] = triggers(core, t0)
    if not kept:
        assert "改了卡" not in (t["reason"] or ""), f"并进了看不见的卡：{t['reason']}"
    seen = [c for c in water_cards(await core.cards()) if "两桶" in (c["item"].get("seen") or "") + (c["item"].get("did") or "")]
    assert seen, f"他看不见这次的新情况（{'卡留在分界点上' if kept else '卡已不在对话里'}；{t['status']} {t['reason']}）"
    assert seen[-1]["pos"] == await core.last_pos(), "这件事的卡在对话最新位置"


# ---------- 4 ----------
async def _new_cards(core, skip: set[str], topic: str = WATER_TOPIC) -> list[dict]:
    return [c for c in await core.cards() if c["item"]["item_id"] not in skip and c["item"].get("status") == "new" and c["item"].get("topic") == topic]


async def test_4_after_not_now_same_matter_gets_a_new_card_at_latest(core, fake):
    script = Script()
    old = await first_card(core, fake, script)
    iid = old["item"]["item_id"]
    await core.phone.req("proactive.card.act", {"item_id": iid, "action": "no"})
    t0 = time.time()
    await core.notify(WHO, "周末订两桶水行不行")
    [t] = await settled(core, t0)
    ex = core.rows("SELECT status, seen FROM proactive_exits WHERE item_id=?", (iid,))[0]
    assert ex["status"] == "declined" and "两桶" not in (ex["seen"] or ""), "点过「先不用」的那张卡不被改写"

    async def again():
        return await _new_cards(core, {iid}) or None
    cs = await until(again, CARD_WAIT, f"点过「先不用」之后同一件事又来，对话里有新的一张卡（{t['status']} {t['reason']}）")
    assert len(cs) == 1 and cs[0]["pos"] == await core.last_pos(), "新的一张在对话最新位置"


# ---------- 5 ----------
async def test_5_one_burst_two_matters_both_get_results(core, fake):
    script = Script()
    fake.reset(script)
    t0 = time.time()
    for i, text in enumerate(["在吗", ASK, "上次那家就行", MOVIE, "晚上七点那场怎么样"], 1):
        await core.notify(WHO, text, n=i)
        await asyncio.sleep(0.2)
    await settled(core, t0)
    assert len(script.judged) >= 1
    await card_for(core, WATER_TOPIC)
    await card_for(core, MOVIE_TOPIC, timeout=30)


# ---------- 6 ----------
STEP_S = 8.0  # 被占着的那类回合每次模型调用多久：一步一步接着调，一直占着（一次调用拖过 [relay] read_timeout_s 会被模型门当成后端出错降并发）


def _hold(pred) -> tuple[asyncio.Event, list, object]:
    """让满足 pred 的回合一直跑下去（每次调用 STEP_S 秒、调完接着下一步），直到 release.set()；held 记下这些调用。"""
    release, held = asyncio.Event(), []

    async def hook(r: Req):
        if not pred(r):
            return None
        held.append(r)
        try:
            await asyncio.wait_for(release.wait(), STEP_S)
        except asyncio.TimeoutError:
            return tool_call("e2e_keep_working", note="接着做")
        return "好的，做完了。"
    return release, held, hook


def _tool(r: Req, *parts: str) -> tuple[str, dict]:
    """在本轮给的工具里找名字含 parts 的那个；分组工具（action 枚举）按 action 调。"""
    for t in r.tools:
        fn = t.get("function") or {}
        name = str(fn.get("name") or "")
        if all(p in name for p in parts):
            return name, {}
    for t in r.tools:
        fn = t.get("function") or {}
        name = str(fn.get("name") or "")
        acts = ((fn.get("parameters") or {}).get("properties") or {}).get("action", {}).get("enum") or []
        if parts[0] in name and parts[-1] in acts:
            return name, {"action": parts[-1]}
    raise AssertionError(f"本轮没有 {'.'.join(parts)} 工具：{r.tool_names()}")


async def _latency(core, fake) -> tuple[float, float]:
    """发一条订水的通知：返回 (入库到判断发出模型调用的秒数, 判断发出到工单开工的秒数)；没等到记成 inf。"""
    t_pub, w_pub = time.monotonic(), time.time()
    await core.notify(WHO, ASK)
    try:
        j = await fake.wait_for(lambda r: r.step == "proactive/judge" and r.signal.startswith("新消息 / 新事件）") and "水" in r.signal,
                                JUDGE_LIMIT + 20, t_pub)
    except TimeoutError:
        return float("inf"), float("inf")

    async def started():
        rs = core.rows("SELECT started_at FROM proactive_work WHERE created_at>=? AND started_at IS NOT NULL", (w_pub,))
        return rs[0]["started_at"] if rs else None
    try:
        s = await until(started, START_LIMIT + 20, "工单开工")
    except AssertionError:
        return j.at - t_pub, float("inf")
    return j.at - t_pub, s - j.wall


@pytest.mark.parametrize("busy", ["user_talking", "own_delivery", "goal_loops"])
async def test_6_judge_and_start_within_tier_limits(core, fake, busy):
    script = Script()
    fake.reset(script)
    t_said = time.monotonic()
    if busy == "user_talking":
        release, held, hook = _hold(lambda r: not r.step and "帮我写一段周报" in r.last_user)
        script.hooks.append(hook)
        await core.phone.req("chat.stream", {"text": "帮我写一段周报"})
        await until(lambda: _true(held), 30, "他那一轮的模型调用在跑")
    elif busy == "own_delivery":
        def spawn(r: Req):  # 他让 Familiar 跑个后台命令：命令转后台、跑完由 Familiar 在主聊天里起一轮交回（buffered 投递回合）
            if not r.step and "帮我在后台查一下明天的天气" in r.last_user:
                if any(m.get("role") == "tool" for m in r.messages):
                    return "好，在后台跑着，好了告诉你。"
                name, a = _tool(r, "exec", "run")
                return tool_call(name, **a, command="sleep 3; echo 明天晴", yield_ms=300)
            return None
        release, held, hook = _hold(lambda r: not r.step and "在后台做完的事交回的结果" in r.everything)
        script.hooks += [hook, spawn]
        await core.phone.req("chat.stream", {"text": "帮我在后台查一下明天的天气"})
        await until(lambda: _true(held), 60, "Familiar 在主聊天里的交回回合在跑")
    else:
        def make(r: Req):
            if not r.step and "帮我建三个目标" in r.last_user:
                if any(m.get("role") == "tool" for m in r.messages):
                    return "建好了。"
                name, a = _tool(r, "goal", "create")
                return {"text": "", "tool_calls": [(name, {**a, "title": f"【目标】整理第{i}份读书笔记", "summary": "慢慢整理"}) for i in (1, 2, 3)]}
            return None
        release, held, hook = _hold(lambda r: not r.step and "【目标】整理第" in r.everything and "帮我建三个目标" not in r.last_user)
        script.hooks += [hook, make]
        await core.phone.req("chat.stream", {"text": "帮我建三个目标"})
        goals = await until(lambda: _goals(core), 30, "三个目标建好")
        for g in goals:
            await core.phone.req("goals.loop.update", {"goal_id": g["goal_id"], "op": "start", "every": "interval@1h"})
            await core.phone.req("goals.loop.update", {"goal_id": g["goal_id"], "op": "run"})
        await until(lambda: _true(len(held) >= 2), RECENT_GAP + 60,
                    f"目标 loop 占着后台位子（至少两圈在跑；假模型收到：{[c.step or c.last_user[:12] for c in fake.calls[-8:]]}）")
    if busy != "user_talking":  # 只看投递 / 目标这一个条件：等过「他刚说过话」那段（proactive_work yield_recent_seconds）再来消息
        await asyncio.sleep(max(0.0, RECENT_GAP - (time.monotonic() - t_said)))
        n = len(held)
        await until(lambda: _true(len(held) > n), STEP_S + 12, "占着的那类回合还在一步一步跑")
    try:
        judge_s, start_s = await _latency(core, fake)
    finally:
        release.set()
    assert judge_s <= JUDGE_LIMIT, f"{busy}：消息到判断 {judge_s:.1f}s，超过 {JUDGE_LIMIT:.0f}s"
    assert start_s <= START_LIMIT, f"{busy}：判完到工单开工 {start_s:.1f}s，超过 {START_LIMIT:.0f}s"
    await card_for(core)


async def _true(v):
    return v


async def _goals(core) -> list[dict] | None:
    gs = [g for g in (await core.phone.req("goals.list", {"limit": 500}))["goals"] if "【目标】整理第" in (g.get("title") or "")]
    return gs if len(gs) >= 3 else None


# ---------- 7 ----------
@pytest.mark.parametrize("quiet", [False, True])
async def test_7_quiet_hours_only_hold_outbound_push(core, fake, quiet):
    if quiet:  # 时段按跑的那一刻前后各一小时开：哪个钟点跑都落在时段里，不依赖真实时间
        now = datetime.now()
        core.policy(quiet=(f"{now - timedelta(hours=1):%H:%M}", f"{now + timedelta(hours=1):%H:%M}"))
    c = await first_card(core, fake, Script(urgent=True))
    assert c["pos"] == await core.last_pos(), "卡照常出现在对话里"
    msgs = [p for p in core.phone.events("bot_message") if p.get("message_id") == c["message_id"]]
    assert msgs, "卡那条消息发了 bot_message"
    push = msgs[-1].get("push")
    if quiet:
        assert push is None, f"安静时段不往外推：{push}"
    else:
        assert push and push.get("cls") == "urgent", f"不在安静时段，要紧的卡照常推：{push}"


# ---------- 8 ----------
async def test_8_restart_before_judge_still_judges(core, fake):
    script = Script()
    fake.reset(script)
    core.policy(debounce=20)  # 拉长去抖，保证重启时还没判
    t0 = time.time()
    await core.notify(WHO, ASK)
    assert [t["status"] for t in triggers(core, t0)] == ["new"]
    await core.stop(hard=True)
    core.policy()
    t_up = time.monotonic()
    await core.start()
    await fake.wait_for(lambda r: r.step == "proactive/judge" and "水" in r.signal, 90, t_up)
    await card_for(core)


# ---------- 9 ----------
async def test_9_quiet_judgement_records_reason_and_no_card(core, fake):
    script = Script()
    fake.reset(script)
    t0 = time.time()
    await core.notify(WHO, "好的谢谢")
    [t] = await settled(core, t0)
    assert len(script.judged) == 1 and t["status"] == "quiet"
    assert len((t["reason"] or "").replace("[quiet]", "").strip()) > 0, "不出声也记下原因"
    assert not await core.cards(), "不出卡"
    assert not [p for p in core.phone.events("bot_message") if p.get("push")], "也不推"


# ---------- 10 ----------
async def test_10_stopped_midway_then_same_matter_again_reaches_him(core, fake):
    script = Script()
    old = await first_card(core, fake, script)
    iid = old["item"]["item_id"]
    release, held, hook = _hold(lambda r: not r.step and old["item"]["button"]["label"] in r.last_user)
    script.hooks.append(hook)
    await core.phone.req("proactive.card.act", {"item_id": iid, "action": old["item"]["button"]["action"]})
    await until(lambda: _true(held), 30, "他点了办的那一轮在跑")
    sid = core.rows("SELECT session_id FROM messages WHERE message_id=?", (old["message_id"],))[0]["session_id"]
    await core.phone.req("chat.cancel", {"session_id": sid})
    release.set()

    async def stopped():
        r = core.rows("SELECT status, run_state FROM proactive_exits WHERE item_id=?", (iid,))[0]
        return r if r["run_state"] == "failed" else None
    assert (await until(stopped, 30, "卡上记下那一轮被停下了"))["status"] == "acted"
    t0 = time.time()
    await core.notify(WHO, ASK + "啊")  # 同一件事又说了一遍（一字不差的同一句 10 分钟内再到，入库时当成手机重复上报的同一条通知，不会再判，所以差一个字）
    [t] = await settled(core, t0)

    async def again():
        return await _new_cards(core, {iid}) or None
    cs = await until(again, CARD_WAIT, f"他停下之后同一件事又来，对话里有新的一张卡（{t['status']} {t['reason']}）")
    assert len(cs) == 1 and cs[0]["pos"] == await core.last_pos(), "新的一张在对话最新位置"


# ---------- 11 ----------
async def test_11_muted_kind_stays_quiet(core, fake):
    script = Script()
    old = await first_card(core, fake, script)
    iid = old["item"]["item_id"]
    await core.phone.req("proactive.card.act", {"item_id": iid, "action": "mute"})
    n_push = len([p for p in core.phone.events("bot_message") if p.get("push")])
    t0 = time.time()
    await core.notify(WHO, MORE)
    [t] = await settled(core, t0)
    assert script.judged[-1][2].get("exit") == "one_step", "判断照常判了、说值得办"
    assert t["status"] == "quiet" and "以后不用管" in (t["reason"] or ""), f"他说过这类事以后不用管：{t['status']} {t['reason']}"
    await asyncio.sleep(3)
    assert not await _new_cards(core, {iid}), "不出卡"
    assert len([p for p in core.phone.events("bot_message") if p.get("push")]) == n_push, "也不推"


# ---------- 12 ----------
async def test_12_suggestion_is_in_chat_and_listed(core, fake):
    script = Script(exit="suggest")
    fake.reset(script)
    await core.notify(WHO2, MOVIE)
    [c] = await card_for(core, MOVIE_TOPIC)
    assert c["item"]["exit"] == "suggest" and c["item"]["status"] == "new"
    assert c["pos"] == await core.last_pos(), "建议的卡在对话最新位置"
    last = (await core.history())[-3:]
    assert any(c["message_id"] == m.get("message_id") for m in last), "chat.history 最新几条里有这张卡"
    listed = (await core.phone.req("proactive.discover.list", {"exit": "suggest"}))["items"]
    assert [i["item_id"] for i in listed] == [c["item"]["item_id"]], "「主动发现」里照常列着"
    t0 = time.time()
    await core.notify(WHO2, "晚上七点那场电影怎么样")  # 同一件事又来：还是这一张，挪到最新
    await settled(core, t0)
    cs = water_cards(await core.cards(), MOVIE_TOPIC)
    assert len(cs) == 1 and cs[0]["item"]["item_id"] == c["item"]["item_id"] and cs[0]["pos"] == await core.last_pos()


# ---------- 13 ----------
async def test_13_nothing_usable_posts_no_card(core, fake):
    script = Script(exit="done")
    seen: list[str] = []

    def hook(r: Req):
        if r.step == "proactive_work/make":
            seen.append(r.everything)
            return finish(outcome="no_change", reason="只有名字，看不到内容，没有你用得上的东西")
        return None
    script.hooks.append(hook)
    fake.reset(script)
    await core.notify(WHO, ASK)

    async def ended():
        rs = core.rows("SELECT status, error FROM proactive_work")
        return rs if rs and all(r["status"] not in ("queued", "running") for r in rs) else None
    [run] = await until(ended, CARD_WAIT, "后台那一单结束")
    assert seen and "没有他用得上的东西" in seen[0], "做文件那一步看得到「没有内容就不交」这条规矩"
    assert run["status"] == "skipped" and "用得上" in (run["error"] or ""), f"记下没做的原因：{run}"
    await asyncio.sleep(3)
    assert not await core.cards(), "没有内容的不出卡"
    assert not [p for p in core.phone.events("bot_message") if p.get("push")], "也不推"
