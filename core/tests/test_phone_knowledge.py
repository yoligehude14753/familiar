# 手机操作器的 App 使用知识接线（pam/phone/phone_knowledge.py）：
#   - 不操作手机的回合，提示词和工具说明里没有任何 APP.md 正文（主 agent 只有 phone.use 说明里的一行 App 名单）；
#   - 手机操作的每一步只带当前前台 App 的那一份（节点树引擎走 llm.proxy，截图引擎走 phone.vision.step）；
#   - 操作器说 done 时和读到的屏幕对一遍：对不上退回一次；任务结束仍对不上，phone.use 的 outcome 是 unconfirmed；
#   - 自学：办成后起草该 App 的补充并试用，下次注入，再办成转正式。
# 跑：uv run pytest tests/test_phone_knowledge.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin
from pam.phone.phone_knowledge import NO_CONSTRAINTS

import asyncio
import json
from dataclasses import replace

import pytest

from pam.phone import app_knowledge as ak
from pam.base import design
from pam.phone import llm_proxy, phone_knowledge, phone_use, phone_vision
from pam.model import vision_route
from pam.entry.rpc import Rpc
from pam.base.tool_api import ToolContext

MARK = "的使用知识（"  # 注入块的标题（app_knowledge.HEAD），一份知识出现一次
BASE = "你是手机操作器。只回一个 JSON。"
IMG = "/9j/4AAQSkZJRgABAQAAAQABAAD/"


class Conn:
    def __init__(self, node_ids):
        self.node_ids = set(node_ids)
        self.who = {}


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


@pytest.fixture(autouse=True)
def _read_not_pay(read_says_not_pay):
    """这些用例不测付款：读屏说不是付款页（见 conftest.read_says_not_pay）。"""


@pytest.fixture(autouse=True)
def _waits_for_result(monkeypatch):
    """这些用例测操作器本身：派出去照旧等到有结果。看得见的对话派出去这一轮就结束（R3-01）另见 test_phone_tasks 的 detached 用例。"""
    monkeypatch.setattr(phone_use, "detached", lambda app, sid: False)


@pytest.fixture
def on(app):
    app.modules.set("phone", True)
    llm_proxy.GRANTS.clear()
    phone_use.RUNS.clear()
    vision_route._CAPS.clear()
    return app


def body_marks() -> list[str]:
    """每份 APP.md 正文里有代表性的几行（够长、不是标题）：出现任何一行就算正文漏出去了。"""
    out = []
    for e in ak.store().apps:
        lines = [x.strip() for x in e.body.splitlines() if len(x.strip()) >= 16 and not x.startswith("#")]
        out += lines[:3] + lines[-2:]
    assert len(out) > 60
    return out


def obs(step: int, pkg: str, *elements: str, last: str = "") -> str:
    """节点树引擎每步发来的观察（写法同 Android MikaPrompt.observation）。"""
    lines = [f"第 {step} 步。前台：{pkg}"]
    if last:
        lines.append(f"上一步结果：{last}")
    lines.append("当前屏幕：")
    lines += [f'@e{i + 1} Text "{t}" (500,{200 + 80 * i})' for i, t in enumerate(elements)]
    return "\n".join(lines)


class Phone:
    """假手机：收到 phone.task 后按脚本逐步经 llm.proxy 问模型（像 MikaLoop 那样），最后交回 result。"""

    def __init__(self, app, script, result, node="phone-1", system=BASE):
        self.app, self.script, self.result, self.node, self.system = app, script, result, node, system
        self.params, self.replies, self.systems = None, [], []

    def list(self):
        return [{"node_id": self.node, "platform": "android", "online": True, "commands": [{"name": "phone.task"}]}]

    def online(self, node_id):
        return True

    async def invoke(self, node_id, command, params, **kw):
        if command != "phone.task":
            return {"ok": True, "result": {}}
        self.params = params
        turns = []
        for o in self.script:
            turns.append({"role": "user", "content": o})
            n = len(self.app.llm.calls)
            out = await rpc(self.app).call("llm.proxy", {"run_token": params["run_token"], "system": self.system, "messages": turns}, Conn({self.node}))
            self.systems.append(self.app.llm.calls[n]["messages"][0]["content"])
            self.replies.append(out["text"])
            turns.append({"role": "assistant", "content": out["text"]})
        res = self.result(self) if callable(self.result) else self.result
        return {"ok": True, "result": res}


async def run(app, phone, goal, **kw):
    out = await app.tools.get("phone.use").handler(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": goal, **kw})
    await asyncio.gather(*phone_knowledge._LEARNING)
    return out


def tap(label):
    return json.dumps({"action": "tap", "ref": "@e1", "label": label}, ensure_ascii=False)


def done(answer):
    return json.dumps({"action": "done", "answer": answer}, ensure_ascii=False)


# ---------- 只在手机操作的那几步里 ----------
async def test_turn_without_phone_has_no_app_knowledge(on, fake_llm):
    await on.agent.run_turn("帮我想三个周末去处", session_id="main")
    assert fake_llm.calls
    dump = "\n".join(json.dumps({"m": c["messages"], "t": c.get("tools")}, ensure_ascii=False, default=str) for c in fake_llm.calls)
    assert MARK not in dump
    leaked = [m for m in body_marks() if json.dumps(m, ensure_ascii=False)[1:-1] in dump]
    assert leaked == []
    # 主 agent 知道的只有 phone.use 说明末尾那一行 App 名单
    desc = on.tools.get("phone.use").description
    line = ak.index_line()
    assert desc.endswith(line) and line.count("\n") == 0 and "小红书" in line and len(line) < 600
    assert [m for m in body_marks() if m in desc] == []
    system = on.agent.prompt.build_system("main", "帮我在小红书存一条草稿", None)  # 话里提到 App 也不进主提示
    assert MARK not in system and [m for m in body_marks() if m in system] == []


async def test_tree_engine_gets_only_the_foreground_apps_knowledge(on, fake_llm, monkeypatch):
    xhs, wx = ak.store().by_name("xiaohongshu"), ak.store().by_name("wechat")
    phone = Phone(on, [obs(1, "com.miui.home", "小红书", "微信"), obs(2, "com.xingin.xhs", "首页", "我", last="done（界面变了）"),
                       obs(3, "com.tencent.mm", "微信", "通讯录", last="done（界面变了）"),
                       obs(4, "com.android.permissioncontroller", "仅在使用中允许", last="done（界面变了）"),
                       obs(5, "com.example.unknown", "欢迎", last="no_effect：界面没有变化")],
                  {"ok": True, "outcome": "done", "answer": "看过了", "engine": "mika", "steps": 5})
    monkeypatch.setattr(on, "nodes", phone)
    fake_llm.push(tap("小红书"), tap("我"), tap("通讯录"), json.dumps({"action": "back"}), done("看过了"))  # 系统权限框上不点按钮（phone_risk）
    out = await run(on, phone, "去小红书看一眼我的主页，再看看微信通讯录")
    assert out["outcome"] == "done"
    s1, s2, s3, s4, s5 = phone.systems
    for s in phone.systems:
        assert s.startswith(BASE) and s.count(MARK) == 1  # 操作器自己的提示在前，知识只有一份
    assert "「小红书」的使用知识（" in s1 and xhs.body[:300] in s1 and wx.body[:300] not in s1  # 还在桌面：任务点名的那个
    assert "「小红书」的使用知识（com.xingin.xhs" in s2 and wx.body[:300] not in s2
    assert "「微信」的使用知识（com.tencent.mm" in s3 and wx.body[:300] in s3 and xhs.body[:300] not in s3  # 换了 App 就换成那一份
    assert "「微信」的使用知识（" in s4 and "「微信」的使用知识（" in s5  # 权限框、没有知识的页面：沿用上一个
    kn = next(iter(phone_use.RUNS.values())).kn
    assert kn.shown == ["xiaohongshu", "wechat"]
    assert [(s["app"], s["act"], s["effect"]) for s in kn.steps] == [
        ("com.miui.home", "点 「小红书」", "done"), ("com.xingin.xhs", "点 「我」", "done"), ("com.tencent.mm", "点 「通讯录」", "done"),
        ("com.android.permissioncontroller", "返回", "no_effect")]


async def test_no_knowledge_for_unknown_app_and_switch_off(on, fake_llm, monkeypatch):
    phone = Phone(on, [obs(1, "com.example.unknown", "欢迎")], {"ok": True, "outcome": "done", "answer": "好了", "engine": "mika", "steps": 1})
    monkeypatch.setattr(on, "nodes", phone)
    fake_llm.push(done("好了"))
    await run(on, phone, "打开那个不认识的应用看一眼")
    assert phone.systems == [BASE]
    # 关掉开关：手机步骤里不注入，工具说明里也没有那一行
    monkeypatch.setattr(design, "policy", lambda d, _p=design.policy: type("P", (), {
        "data": _p(d).data, "get": lambda self, k, dflt=None: False if k == "phone_knowledge.enabled" else _p(d).get(k, dflt)})())
    phone2 = Phone(on, [obs(1, "com.xingin.xhs", "首页")], {"ok": True, "outcome": "done", "answer": "好了", "engine": "mika", "steps": 1})
    monkeypatch.setattr(on, "nodes", phone2)
    fake_llm.push(done("好了"))
    await run(on, phone2, "去小红书看一眼")
    assert phone2.systems == [BASE] and phone_use.use_desc() == phone_use.USE_DESC and "allowed_links" not in phone2.params


async def test_vision_engine_gets_only_the_foreground_apps_knowledge(on, fake_llm, monkeypatch):
    async def avail(app):
        return {"available": True, "reason": "", "models": ["m-vl"], "model": "m-vl"}

    monkeypatch.setattr(phone_vision, "status", avail)
    tok = llm_proxy.grant("phone-1", "main", "phone.task")
    r = phone_use.Run(token=tok, run_id="prun_v1", node_id="phone-1", goal="去小红书看我的主页", ctx=ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, params={})
    r.kn = phone_knowledge.Use.start(r.goal, None, constraints=NO_CONSTRAINTS)
    r.job = asyncio.create_task(asyncio.sleep(30))
    phone_use.RUNS[tok] = r
    p = {"run_token": tok, "step": 2, "max_steps": 30, "image_b64": IMG, "image_w": 720, "image_h": 1600, "screen_w": 1080, "screen_h": 2400,
         "package": "com.xingin.xhs", "nodes": "", "history": [], "goal": r.goal, "constraints": []}
    fake_llm.push('{"thought":"点我","action":"tap","x":600,"y":1500,"label":"我"}')
    await rpc(on).call("phone.vision.step", p, Conn({"phone-1"}))
    system = fake_llm.calls[-1]["messages"][0]["content"]
    xhs, wx = ak.store().by_name("xiaohongshu"), ak.store().by_name("wechat")
    assert system.count(MARK) == 1 and "「小红书」的使用知识（com.xingin.xhs" in system and xhs.body[:300] in system and wx.body[:300] not in system
    assert system.index("手机操作器") < system.index(MARK) and "open_link" not in system  # 旧版 App 不会 open_link：不提
    fake_llm.push('{"action":"tap","x":1,"y":2,"label":"通讯录"}')
    await rpc(on).call("phone.vision.step", {**p, "package": "com.tencent.mm", "feedback": "界面变了"}, Conn({"phone-1"}))
    system = fake_llm.calls[-1]["messages"][0]["content"]
    assert system.count(MARK) == 1 and "「微信」的使用知识（com.tencent.mm" in system and xhs.body[:300] not in system
    assert [(s["app"], s["act"], s["effect"]) for s in r.kn.steps] == [("com.xingin.xhs", "点 「我」", "done"), ("com.tencent.mm", "点 「通讯录」", None)]
    r.job.cancel()


# ---------- 按知识里的 pages 选元素表还是截图 ----------
def operator_calls(fake_llm) -> list[dict]:
    """手机操作器自己的模型调用（不算任务结束后起草自学补充那次）。"""
    return [c for c in fake_llm.calls if c["messages"][0]["content"].startswith(BASE)]


async def test_node_page_keeps_tree_engine_and_fixes_loose_refs(on, fake_llm, monkeypatch):
    pdd = "com.xunmeng.pinduoduo"
    camera = obs(2, pdd, "×", "评价拍摄", "暂不拍摄，先去评分 >", "暂不拍摄，先去评分", "拍照", last="done（界面变了）")
    phone = Phone(on, [obs(1, pdd, "首页", "多多视频", "聊天", "个人中心"), camera, obs(3, pdd, "发表真实评价", "匿名评价", "提交评价")],
                  {"ok": True, "outcome": "done", "answer": "到评分页了", "engine": "mika", "steps": 3})
    monkeypatch.setattr(on, "nodes", phone)
    fake_llm.push(json.dumps({"action": "tap", "ref": "4", "label": "个人中心"}),  # 编号写漏了 @e：这一屏有 @e4，改成 @e4
                  '{"action":"look"}', json.dumps({"action": "tap", "ref": "@4", "label": "暂不拍摄"}),  # node 页回 look：退回一次
                  json.dumps({"action": "tap", "ref": "@9", "label": "提交评价"}))  # 这一屏没有 @e9：不猜，原样交回
    out = await run(on, phone, "去拼多多看看待评价的订单，进评分页就停")
    assert out["outcome"] == "done"
    s1, s2, s3 = phone.systems
    assert s1.startswith(BASE) and "【当前这一页是「有底部标签的页(首页 / 聊天 / 个人中心)」：元素表读得到" in s1 and "不要回 look" in s1
    assert "【当前这一页是「评价拍摄(相机页)」" in s2 and "【当前这一页是「发表评价」" in s3
    assert [json.loads(r)["ref"] for r in phone.replies] == ["@e4", "@e4", "@9"]
    nudge = fake_llm.calls[2]["messages"]
    assert nudge[-2]["content"] == '{"action":"look"}' and "「评价拍摄(相机页)」" in nudge[-1]["content"] and "@eN" in nudge[-1]["content"]
    assert len(operator_calls(fake_llm)) == 4


async def test_shot_page_and_unknown_page_add_no_page_line(on, fake_llm, monkeypatch):
    phone = Phone(on, [obs(1, "com.xunmeng.pinduoduo", "x"), obs(2, "com.xunmeng.pinduoduo", "x", last="done（界面变了）")],
                  {"ok": True, "outcome": "done", "answer": "好了", "engine": "mika", "steps": 2})
    monkeypatch.setattr(on, "nodes", phone)
    fake_llm.push('{"action":"look"}', done("好了"))
    await run(on, phone, "去拼多多看评价领奖励")
    assert all("【当前这一页是" not in s and MARK in s for s in phone.systems)
    assert json.loads(phone.replies[0]) == {"action": "look"} and len(operator_calls(fake_llm)) == 2  # 认不出是哪页：look 照常放行


LOOKABLE = BASE + "\n- look：reason（元素表里找不到目标时用）"  # 手机有截图模式兜底时系统提示里才有这一行


def act(name, **kw):
    return json.dumps({"action": name, **kw}, ensure_ascii=False)


async def run_replies(on, fake_llm, monkeypatch, screens, replies, system=LOOKABLE, goal="去抖音看看我的订单"):
    phone = Phone(on, screens, {"ok": True, "outcome": "done", "answer": "看过了", "engine": "mika", "steps": len(screens)}, system=system)
    monkeypatch.setattr(on, "nodes", phone)
    fake_llm.push(*replies)
    await run(on, phone, goal)
    return [json.loads(r) for r in phone.replies]


async def test_sparse_screen_is_left_to_the_operator(on, fake_llm, monkeypatch):
    """HARD-RULES T-08：这一屏字少不再由程序替操作器改成 look（要不要看截图它自己定）；同一页第 2 次返回离开照旧换截图。"""
    dy = "com.ss.android.ugc.aweme"
    sparse = [obs(i + 1, dy, "返回", "我的订单") for i in range(4)]
    got = await run_replies(on, fake_llm, monkeypatch, sparse, [act("wait", ms=2000), act("wait", ms=2000), act("back"), act("back")])
    assert [r["action"] for r in got] == ["wait", "wait", "back", "look"]  # 字少的屏上等两次也不改写
    assert "第 2 次按返回离开" in got[3]["reason"]
    got = await run_replies(on, fake_llm, monkeypatch, sparse[:1], [act("tap", ref="@e9", label="全部")])
    assert [r["action"] for r in got] == ["tap"]  # 字少、要点的元素这一屏没有：第一次不改写（第 2 次才换，见上面那条规则）
    got = await run_replies(on, fake_llm, monkeypatch, sparse[:1], [act("look", reason="元素表几乎是空的")])
    assert got == [{"action": "look", "reason": "元素表几乎是空的"}]  # 它自己说要看截图：照它的
    # 没有截图兜底（系统提示里没有 look）：不改写；读得全的屏也不改写
    got = await run_replies(on, fake_llm, monkeypatch, sparse[:2], [act("back"), act("back")], system=BASE)
    assert [r["action"] for r in got] == ["back", "back"]
    full = obs(1, dy, "全部", "待支付", "待发货", "待收货/使用", "评价", "售后", "店铺名称很长的一家店", "商品标题写得也很长很长", "再来一单")
    got = await run_replies(on, fake_llm, monkeypatch, [full], [act("scroll", direction="down")])
    assert got == [{"action": "scroll", "direction": "down"}]


async def test_leaving_the_same_page_twice_or_missing_twice_switches(on, fake_llm, monkeypatch):
    dy = "com.ss.android.ugc.aweme"
    words = ("全部", "待支付", "待发货", "待收货/使用", "评价", "售后", "店铺名称很长的一家店", "商品标题写得也很长很长", "实付 ¥19.90")
    orders = lambda i, last="": obs(i, dy, *words, last=last)  # noqa: E731
    me = lambda i: obs(i, dy, "我", "更多", "作品", "喜欢", "收藏", "获赞", "关注", "粉丝", "编辑资料", "我的订单")  # noqa: E731
    got = await run_replies(on, fake_llm, monkeypatch, [orders(1), me(2), orders(3), me(4)],
                            [act("back"), act("tap", ref="@e10", label="我的订单"), act("back"), act("tap", ref="@e10")])
    assert [r["action"] for r in got] == ["back", "tap", "look", "tap"]  # 订单页第 2 次返回离开：换截图；换了以后不再管
    assert "第 2 次按返回" in got[2]["reason"]
    got = await run_replies(on, fake_llm, monkeypatch, [orders(1), orders(2, last="failed：找不到元素")],
                            [act("tap", ref="@e30", label="订单卡片"), act("tap", ref="@e31", label="订单卡片")])
    assert [r["action"] for r in got] == ["tap", "look"]


async def test_shot_page_in_knowledge_uses_screenshot_first(on, fake_llm, monkeypatch):
    xhs = ak.store().by_name("xiaohongshu")
    shot = ak.Page("相册选择页", "shot", ("相册", "最近项目"))
    monkeypatch.setattr(ak.store(), "entries", [replace(e, pages=(*e.pages, shot)) if e is xhs else e for e in ak.store().entries])
    got = await run_replies(on, fake_llm, monkeypatch, [obs(1, "com.xingin.xhs", "相册", "最近项目", "下一步", "视频", "照片", "全部", "取消选择")],
                            [act("tap", ref="@e3", label="下一步")], goal="去小红书看看相册页")
    assert got[0]["action"] == "look" and "「相册选择页」这一页元素表读不到内容" in got[0]["reason"]


# ---------- 回报和屏幕对一遍 ----------
def test_claims_and_gaps():
    a = "已把「农夫山泉 20L 桶装水」加入购物车，合计 ¥23.5，订单号 240611998877，共 2 件，运费 6元"
    assert phone_knowledge.claims(a) == ["¥23.5", "6元", "240611998877", "「农夫山泉 20L 桶装水」"]
    screen = '@e1 Text "农夫山泉20L桶装水" (1,1)\n@e2 Text "合计￥23.50" (1,2)\n@e3 Text "订单编号：240611998877" (1,3)\n@e4 Text "运费 ¥16" (1,4)'
    assert phone_knowledge.gaps(a, screen) == ["6元"]  # 16 不是 6；23.50 就是 23.5；引文不计空格
    assert phone_knowledge.gaps("没有找到这家店，购物车是空的", screen) == []
    assert phone_knowledge.gaps("共 ¥123", '"¥1234"') == ["¥123"] and phone_knowledge.gaps("共 ¥123", '"实付 123.00 元"') == []


async def test_done_with_facts_not_on_screen_is_sent_back_once(on, fake_llm, monkeypatch):
    cart = obs(2, "com.xingin.xhs", "购物车", "农夫山泉 20L", "¥23.5", last="done（界面变了）")
    phone = Phone(on, [obs(1, "com.xingin.xhs", "首页"), cart, cart],
                  lambda ph: {"ok": True, "outcome": "done", "answer": json.loads(ph.replies[-1])["answer"], "engine": "mika", "steps": 3})
    monkeypatch.setattr(on, "nodes", phone)
    fake_llm.push(tap("购物车"), done("购物车里是「怡宝 18L」，合计 ¥59.9"), done("购物车里是「农夫山泉 20L」，合计 ¥23.5"),
                  done("购物车里是「农夫山泉 20L」，合计 ¥23.5"))
    out = await run(on, phone, "看看小红书购物车里有什么（只读）", readonly=True)
    nudge = fake_llm.calls[2]["messages"]  # 第 2 步的 done 对不上：同一步里退回再问一次
    assert nudge[-2] == {"role": "assistant", "content": done("购物车里是「怡宝 18L」，合计 ¥59.9")}
    assert "找不到原文" in nudge[-1]["content"] and "- ¥59.9" in nudge[-1]["content"] and "- 「怡宝 18L」" in nudge[-1]["content"]
    assert nudge[0]["content"].count(MARK) == 1
    assert json.loads(phone.replies[1])["answer"] == "购物车里是「农夫山泉 20L」，合计 ¥23.5"  # 手机收到的是改过的
    assert len(fake_llm.calls) == 4 and out["outcome"] == "done" and out["screen_check"] == {"verdict": "pass"}  # 对上了：不再请模型核对


async def test_change_task_that_does_not_show_on_last_screen_is_unconfirmed(on, fake_llm, monkeypatch):
    last = obs(2, "com.xingin.xhs", "商品详情", "加入购物车", "立即购买", last="no_effect：界面没有变化")
    phone = Phone(on, [obs(1, "com.xingin.xhs", "商品详情", "加入购物车"), last],
                  {"ok": True, "outcome": "done", "answer": "已加入购物车", "engine": "mika", "steps": 2, "last_screen_b64": IMG})
    monkeypatch.setattr(on, "nodes", phone)
    monkeypatch.setattr(phone_vision, "status", lambda app: _no_vision())
    verdict = {"checks": [{"criterion": "商品已在购物车里", "status": "unmet", "quote": None}], "verdict": "fail", "reason": "最后一屏还是商品详情，没有加购成功的提示"}
    fake_llm.push(tap("加入购物车"), done("已加入购物车"), json.dumps(verdict, ensure_ascii=False))
    out = await run(on, phone, "在小红书把这件商品加入购物车")
    check = fake_llm.calls[2]["messages"]
    assert check[0]["content"] == phone_knowledge.VERIFY_PROMPT and MARK not in check[0]["content"]
    sent = json.loads(check[1]["content"])
    assert sent["kind"] == "change" and sent["answer"] == "已加入购物车" and "立即购买" in sent["lastScreen"] and sent["actions"] == ["点 「加入购物车」 → no_effect"]
    assert out["ok"] is False and out["outcome"] == "unconfirmed" and out["claimed"] == "已加入购物车"
    assert "对不上" in out["message"] and "商品详情" in out["message"] and out["screen_check"]["unconfirmed"] == ["商品已在购物车里"]
    assert "last_screen_b64" not in out
    assert "unconfirmed" in on.tools.get("phone.use").description


async def _no_vision():
    return {"available": False, "reason": "没有能看图的模型"}


async def test_change_task_confirmed_and_unverifiable(on, fake_llm, monkeypatch):
    monkeypatch.setattr(phone_vision, "status", lambda app: _no_vision())
    last = obs(2, "com.xingin.xhs", "草稿箱", "周末探店 草稿", last="done（界面变了）")
    phone = Phone(on, [obs(1, "com.xingin.xhs", "存草稿"), last], {"ok": True, "outcome": "done", "answer": "已存草稿", "engine": "mika", "steps": 2})
    monkeypatch.setattr(on, "nodes", phone)
    fake_llm.push(tap("存草稿"), done("已存草稿"), '{"checks":[{"criterion":"草稿箱里有这条","status":"met","quote":"周末探店 草稿"}],"verdict":"pass","reason":"草稿箱里看得到"}')
    out = await run(on, phone, "在小红书把这条笔记存草稿，不要发布")
    assert out["ok"] is True and out["outcome"] == "done" and out["screen_check"] == {"verdict": "pass"}
    # 核对的模型说看不清：不改结局，但把没确认带给主 agent
    phone = Phone(on, [obs(1, "com.xingin.xhs", "存草稿"), last], {"ok": True, "outcome": "done", "answer": "已存草稿", "engine": "mika", "steps": 2})
    monkeypatch.setattr(on, "nodes", phone)
    fake_llm.push(tap("存草稿"), done("已存草稿"), '{"checks":[],"verdict":"cannot_verify","reason":"最后一屏读不到内容"}')
    out = await run(on, phone, "在小红书把这条笔记存草稿，不要发布")
    assert out["outcome"] == "done" and out["screen_check"]["verdict"] == "cannot_verify" and "没确认" in out["screen_check"]["note"]


async def test_read_only_answer_without_checkable_facts_costs_no_model_call(on, fake_llm, monkeypatch):
    phone = Phone(on, [obs(1, "com.tencent.mm", "微信", "没有未读消息")], {"ok": True, "outcome": "done", "answer": "没有未读消息", "engine": "mika", "steps": 1})
    monkeypatch.setattr(on, "nodes", phone)
    fake_llm.push(done("没有未读消息"))
    out = await run(on, phone, "看看微信有没有未读消息")
    assert len(fake_llm.calls) == 1 and out["outcome"] == "done" and out["screen_check"] == {"verdict": "not_checked"}
    # 没成的结局（infeasible / needs_user）原样带回，不核对
    phone = Phone(on, [obs(1, "com.tencent.mm", "微信")], {"ok": False, "outcome": "infeasible", "message": "找不到入口", "engine": "mika", "steps": 1})
    monkeypatch.setattr(on, "nodes", phone)
    fake_llm.push('{"action":"infeasible","reason":"找不到入口"}')
    out = await run(on, phone, "在微信里把群名改了")
    assert out["outcome"] == "infeasible" and "screen_check" not in out


async def test_vision_done_is_checked_against_the_screenshot_once(on, fake_llm, monkeypatch):
    async def avail(app):
        return {"available": True, "reason": "", "models": ["m-vl"], "model": "m-vl"}

    monkeypatch.setattr(phone_vision, "status", avail)
    tok = llm_proxy.grant("phone-1", "main", "phone.task")
    r = phone_use.Run(token=tok, run_id="prun_v2", node_id="phone-1", goal="在小红书把这条笔记存草稿", ctx=ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, params={})
    r.kn = phone_knowledge.Use.start(r.goal, None, constraints=NO_CONSTRAINTS)
    r.job = asyncio.create_task(asyncio.sleep(30))
    phone_use.RUNS[tok] = r
    p = {"run_token": tok, "step": 6, "max_steps": 30, "image_b64": IMG, "image_w": 720, "image_h": 1600, "screen_w": 1080, "screen_h": 2400,
         "package": "com.xingin.xhs", "nodes": "", "history": [], "goal": r.goal, "constraints": []}
    fake_llm.push('{"action":"done","answer":"已存草稿"}', '{"checks":[{"criterion":"草稿已保存","status":"unmet","quote":null}],"verdict":"fail","reason":"截图还在编辑页，没有保存成功的提示"}')
    out = await rpc(on).call("phone.vision.step", p, Conn({"phone-1"}))
    assert out["action"] is None and "截图还在编辑页" in out["error"] and "只做一次" in out["error"]  # 手机把 error 当反馈带进下一步
    check = fake_llm.calls[-1]["messages"]
    assert check[0]["content"] == phone_knowledge.VERIFY_PROMPT and check[1]["content"][1]["image_url"]["url"].endswith(IMG)
    assert fake_llm.calls[-1]["model"] == "m-vl" if "model" in fake_llm.calls[-1] else True
    fake_llm.push('{"action":"done","answer":"没存成，停在编辑页"}')
    out = await rpc(on).call("phone.vision.step", p, Conn({"phone-1"}))
    assert out["action"] == {"action": "done", "answer": "没存成，停在编辑页"} and len(fake_llm.calls) == 3  # 退回过一次就不再拦
    r.job.cancel()


# ---------- 自学沉淀 ----------
async def test_learns_after_a_done_run_then_uses_and_verifies_it(on, fake_llm, monkeypatch):
    monkeypatch.setattr(phone_vision, "status", lambda app: _no_vision())
    steps = [obs(1, "com.xingin.xhs", "首页", "+")] + [obs(i, "com.xingin.xhs", f"第{i}页", "下一步", last="done（界面变了）") for i in range(2, 7)]
    result = {"ok": True, "outcome": "done", "answer": "看到了草稿箱", "engine": "mika", "steps": 6}
    phone = Phone(on, steps, result)
    monkeypatch.setattr(on, "nodes", phone)
    fake_llm.push(*[tap("下一步")] * 5, done("看到了草稿箱"), "- 草稿箱在「我」页右上角的菜单里\n- 发布页左上角返回时会问要不要存草稿")
    await run(on, phone, "去小红书找到草稿箱在哪（只读）", readonly=True)
    draft_call = fake_llm.calls[-1]["messages"]
    assert draft_call[0]["content"] == ak.DRAFT_PROMPT and "5. 点 「下一步」 → done" in draft_call[1]["content"]
    note = ak.learned(on).note("xiaohongshu")
    assert note is not None and note.trial and "草稿箱在「我」页右上角的菜单里" in note.text
    assert next(iter(phone_use.RUNS.values())).kn.screens == []  # 读到的屏幕用完就清
    first_rid = next(iter(phone_use.RUNS.values())).run_id

    # 下次进小红书：补充跟着说明一起给，标着试用中；这次也办成了 → 转正式。
    # 同一句只读派单再派一次：上一次那件**已经结束**（这一句第一次跑完了）→ 属于「已结束」场景，**必须真跑**
    # （会话级重复抑制只抑制在途，见 pam.phone.phone_use._in_flight 与 tests/test_phone_query_dedupe.py ①②）。
    # 这一次真跑才用得上试用中的补充、再核对一次转正式；回上一次的摘要会让它永远停在试用中（「没做却说做了」）。
    phone = Phone(on, steps[:2], {**result, "steps": 2})
    monkeypatch.setattr(on, "nodes", phone)
    fake_llm.push(tap("下一步"), done("看到了草稿箱"))
    out2 = await run(on, phone, "去小红书找到草稿箱在哪（只读）", readonly=True)
    assert phone.params is not None  # 真派到手机了（不是被上一次的摘要挡回来）
    assert out2["run_id"] != first_rid and out2["status"] == "finished"
    assert phone.systems[0].count(MARK) == 1 and "试用中" in phone.systems[0] and "草稿箱在「我」页右上角的菜单里" in phone.systems[0]
    assert ak.learned(on).note("xiaohongshu").trial is False

    # 别的 App 的步骤里不带小红书的补充
    phone = Phone(on, [obs(1, "com.tencent.mm", "微信")], {"ok": True, "outcome": "done", "answer": "看过了", "engine": "mika", "steps": 1})
    monkeypatch.setattr(on, "nodes", phone)
    fake_llm.push(done("看过了"))
    await run(on, phone, "看看微信首页")
    assert "草稿箱在「我」页右上角的菜单里" not in phone.systems[0]


async def test_does_not_learn_from_denied_stopped_or_short_runs(on, fake_llm, monkeypatch):
    steps = [obs(1, "com.xingin.xhs", "首页")] + [obs(i, "com.xingin.xhs", f"第{i}页", last="done（界面变了）") for i in range(2, 7)]
    for result in ({"ok": False, "outcome": "stopped", "message": "用户停下了", "engine": "mika", "steps": 6},
                   {"ok": False, "outcome": "needs_user", "question": "要登录", "engine": "mika", "steps": 6}):
        phone = Phone(on, steps, result)
        monkeypatch.setattr(on, "nodes", phone)
        fake_llm.push(*[tap("下一步")] * 6)
        n = len(fake_llm.calls)
        await run(on, phone, "去小红书看一眼")
        assert len(fake_llm.calls) == n + 6 and ak.learned(on).all() == []  # 没有起草的那次调用
    phone = Phone(on, steps[:2], {"ok": True, "outcome": "done", "answer": "看过了", "engine": "mika", "steps": 2})
    monkeypatch.setattr(on, "nodes", phone)
    fake_llm.push(tap("下一步"), done("看过了"))
    await run(on, phone, "去小红书看一眼")
    assert ak.learned(on).all() == []


# ---------- deep link ----------
async def test_links_only_for_phones_that_can_open_them(on, fake_llm, monkeypatch):
    import dataclasses

    xhs = ak.store().by_name("xiaohongshu")
    linked = dataclasses.replace(xhs, links=(ak.Link("我的主页", "xhsdiscover://user/me", None), ak.Link("订单", "https://www.xiaohongshu.com/orders", "com.xingin.xhs")))
    monkeypatch.setattr(ak, "store", lambda: ak.Store([linked]))
    assert phone_knowledge.allowed_links() == [{"uri": "xhsdiscover://user/me", "package": "com.xingin.xhs"},
                                               {"uri": "https://www.xiaohongshu.com/orders", "package": "com.xingin.xhs"}]
    tok = llm_proxy.grant("phone-1", "main", "phone.task")
    r = phone_use.Run(token=tok, run_id="prun_l1", node_id="phone-1", goal="去小红书看我的主页", ctx=ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, params={})
    r.kn = phone_knowledge.Use.start(r.goal, None, constraints=NO_CONSTRAINTS)
    phone_use.RUNS[tok] = r
    msgs = [{"role": "user", "content": obs(1, "com.xingin.xhs", "首页")}]
    fake_llm.push(tap("我"), '{"action":"open_link","uri":"xhsdiscover://user/me"}')
    await rpc(on).call("llm.proxy", {"run_token": tok, "system": BASE, "messages": msgs}, Conn({"phone-1"}))
    assert "open_link" not in fake_llm.calls[-1]["messages"][0]["content"]  # 旧版 App 不会 open_link：不列链接
    await rpc(on).call("llm.proxy", {"run_token": tok, "system": BASE, "messages": msgs, "links": True}, Conn({"phone-1"}))
    system = fake_llm.calls[-1]["messages"][0]["content"]
    assert '{"action": "open_link"' in system and "- 我的主页：xhsdiscover://user/me" in system and "（package com.xingin.xhs）" in system
    assert r.kn.steps[-1]["act"] == "打开链接「xhsdiscover://user/me」"
    assert phone_vision.parse_action('{"action":"open_link","uri":"xhsdiscover://user/me"}', 720, 1600)["uri"] == "xhsdiscover://user/me"


async def test_inline_knowledge_keeps_the_system_prompt_fixed_across_apps(on, fake_llm, monkeypatch):
    """新手机（knowledge=inline）：系统提示整件任务不变，App 知识在第一次进那个 App 时接在那一屏后面、回给手机记进历史；
    历史里已经有了就不再给，手机压缩历史丢了会再给一次。旧手机照旧接在系统提示后面。"""
    xhs, wx = ak.store().by_name("xiaohongshu"), ak.store().by_name("wechat")
    tok = llm_proxy.grant("phone-1", "main", "phone.task")
    r = phone_use.Run(token=tok, run_id="prun_i1", node_id="phone-1", goal="去小红书看我的主页，再看微信", ctx=ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, params={})
    r.kn = phone_knowledge.Use.start(r.goal, None, constraints=NO_CONSTRAINTS)
    phone_use.RUNS[tok] = r
    fake_llm.push(tap("我"), tap("返回"), tap("通讯录"), tap("我"))

    async def step(msgs):
        out = await rpc(on).call("llm.proxy", {"run_token": tok, "system": BASE, "messages": msgs, "knowledge": "inline"}, Conn({"phone-1"}))
        sent = fake_llm.calls[-1]["messages"]
        return out, sent

    msgs = [{"role": "user", "content": obs(1, "com.xingin.xhs", "首页")}]
    out, sent = await step(msgs)
    assert sent[0]["content"] == BASE  # 系统提示原样
    assert "「小红书」的使用知识（" in out["inline"] and xhs.body[:300] in out["inline"]
    assert sent[-1]["content"].endswith(out["inline"]) and sent[-1]["content"].startswith(msgs[0]["content"])
    msgs = [{"role": "user", "content": msgs[0]["content"] + "\n\n" + out["inline"]}, {"role": "assistant", "content": out["text"]},
            {"role": "user", "content": obs(2, "com.xingin.xhs", "我", last="done（界面变了）")}]
    out, sent = await step(msgs)
    assert "inline" not in out and sent[0]["content"] == BASE and sent[-1]["content"] == msgs[-1]["content"]  # 同一个 App：不再给
    msgs += [{"role": "assistant", "content": out["text"]}, {"role": "user", "content": obs(3, "com.tencent.mm", "微信", "通讯录", last="done（界面变了）")}]
    out, sent = await step(msgs)
    assert "「微信」的使用知识（" in out["inline"] and wx.body[:300] in out["inline"] and xhs.body[:300] not in out["inline"]
    assert sent[0]["content"] == BASE
    assert [m["content"] for m in sent[1:-1]] == [m["content"] for m in msgs[:-1]]  # 前面的历史原样：前缀不变，缓存能命中
    # 压缩历史时知识丢了：再给一次
    out, sent = await step([{"role": "user", "content": obs(4, "com.tencent.mm", "通讯录", last="done（界面变了）")}])
    assert "「微信」的使用知识（" in out["inline"]


async def test_inline_page_line_follows_each_screen(on, fake_llm):
    """认出了是哪一页（pages）：那一行每屏都接在这一屏后面，App 知识本身只给一次。"""
    tok = llm_proxy.grant("phone-1", "main", "phone.task")
    r = phone_use.Run(token=tok, run_id="prun_i2", node_id="phone-1", goal="看拼多多待收货", ctx=ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, params={})
    r.kn = phone_knowledge.Use.start(r.goal, None, constraints=NO_CONSTRAINTS)
    phone_use.RUNS[tok] = r
    fake_llm.push(tap("个人中心"), tap("待收货"))
    first = obs(1, "com.xunmeng.pinduoduo", "个人中心", "聊天", "多多视频")
    out = await rpc(on).call("llm.proxy", {"run_token": tok, "system": BASE, "messages": [{"role": "user", "content": first}], "knowledge": "inline"}, Conn({"phone-1"}))
    assert out["inline"].startswith("【当前这一页是「有底部标签的页(首页 / 聊天 / 个人中心)」") and "「拼多多」的使用知识（" in out["inline"]
    msgs = [{"role": "user", "content": first + "\n\n" + out["inline"]}, {"role": "assistant", "content": out["text"]},
            {"role": "user", "content": obs(2, "com.xunmeng.pinduoduo", "个人中心", "聊天", "多多视频", "我的订单", last="done（界面变了）")}]
    out = await rpc(on).call("llm.proxy", {"run_token": tok, "system": BASE, "messages": msgs, "knowledge": "inline"}, Conn({"phone-1"}))
    assert out["inline"].startswith("【当前这一页是「个人中心」") and "的使用知识（" not in out["inline"]
    assert fake_llm.calls[-1]["messages"][0]["content"] == BASE
