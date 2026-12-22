# 对话主体的提示词渲染（PROMPTS-GOV 的 pg-chat 一块）：几个典型场景下模型第一步实际拿到的系统提示、本轮上下文、工具定义。
# 断言的是分流：每个场景该有的片段在、用不上的不在、中英文都能渲染。设 SCENES_DUMP=<目录> 时把每个场景的全文和字数写出来（盘点用）。
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import json
import os
import re
import time
from pathlib import Path

import pytest

from pam.phone import phone_use
from pam import prompts, tools
from pam.turn import venue
from pam.chat.session_store import MAIN
from pam.base.tool_api import ToolContext
from conftest import turn_context

DUMP = os.environ.get("SCENES_DUMP")


def phone(online=True):
    return {"node_id": "phone-1", "display_name": "Phone", "platform": "android", "online": online, "last_seen_at": time.time(),
            "permissions": {"accessibility": "granted"}, "commands": [{"name": c} for c in ("phone.task", "phone.task.cancel", "apps.list")]}


def mac():
    return {"node_id": "mac-1", "display_name": "MacBook", "platform": "macos", "online": True, "last_seen_at": time.time(), "commands": [{"name": "exec.run"}]}


class Devices:
    def __init__(self, nodes):
        self.nodes = nodes

    def list(self):
        return self.nodes

    def online(self, node_id):
        return any(n["node_id"] == node_id and n.get("online") for n in self.nodes)

    def left_within(self, node_id, s):
        return False

    async def invoke(self, node_id, command, params, **kw):
        if command == "apps.list":
            return {"ok": True, "result": {"count": 1, "usage_access": True, "apps": [{"package": "com.sankuai.meituan", "app_name": "美团", "last_used": None, "minutes": 5}]}}
        return {"ok": True, "result": {"ok": True, "outcome": "done", "answer": "好了"}}


@pytest.fixture
def devices(app, monkeypatch):
    def use(*nodes):
        monkeypatch.setattr(app, "nodes", Devices(list(nodes)))
        app.modules.set("phone", True)
        venue.APPS.clear()
        phone_use.RUNS.clear()
    return use


async def first_step(app, fake_llm, text, sid=MAIN, **kw) -> dict:
    """这一轮第一步发给模型的东西：system、本轮上下文、工具定义。"""
    n = len(fake_llm.calls)
    await app.agent.run_turn(text, session_id=sid, **kw)
    c = next(c for c in fake_llm.calls[n:] if c.get("tools") is not None and c["messages"][0]["role"] == "system")
    tools = c["tools"] or []
    return {"system": c["messages"][0]["content"], "context": turn_context(c["messages"]), "tools": tools,
            "names": [t["function"]["name"] for t in tools]}


def sections(text: str) -> list[tuple[str, int]]:
    """按一级标题切开，给每节的字数。"""
    out, cur, size = [], "(开头)", 0
    for ln in text.splitlines(keepends=True):
        if ln.startswith("# "):
            if size:
                out.append((cur, size))
            cur, size = ln[2:].strip(), 0
        size += len(ln)
    if size:
        out.append((cur, size))
    return out


def dump(name: str, r: dict) -> None:
    if not DUMP:
        return
    d = Path(DUMP)
    d.mkdir(parents=True, exist_ok=True)
    tools_json = json.dumps(r["tools"], ensure_ascii=False)
    (d / f"{name}.system.md").write_text(r["system"])
    (d / f"{name}.context.md").write_text(r["context"])
    (d / f"{name}.tools.json").write_text(json.dumps(r["tools"], ensure_ascii=False, indent=1))
    per_tool = sorted(((len(json.dumps(t, ensure_ascii=False)), t["function"]["name"]) for t in r["tools"]), reverse=True)
    lines = [f"# {name}", f"system {len(r['system'])} 字；context {len(r['context'])} 字；tools {len(r['tools'])} 个 {len(tools_json)} 字；合计 {len(r['system']) + len(r['context']) + len(tools_json)}",
             "", "## system 各节"] + [f"{n:6d}  {t}" for t, n in sections(r["system"])] + ["", "## 工具（字数）"] + [f"{n:6d}  {t}" for n, t in per_tool]
    (d / f"{name}.sizes.txt").write_text("\n".join(lines) + "\n")


@pytest.fixture
def block_markers(monkeypatch):
    real_load = prompts.load
    blocks = {"user_chat/who_you_are", "shared/writing_style", "shared/local_device", "shared/phone_routing"}
    monkeypatch.setattr(prompts, "load", lambda name: f"[{name.removeprefix('blocks/')}]"
                        if name.removeprefix("blocks/") in blocks else real_load(name))


CHAT = "今天好累啊，不想动"
FACTS = "他的设备和云端环境此刻的实时状态"


async def test_idle_chat_has_no_venue_or_task_directives(app, fake_llm, block_markers):
    r = await first_step(app, fake_llm, CHAT)
    dump("01_main_idle_nodevice", r)
    assert "[user_chat/who_you_are]" in r["system"]
    assert "[shared/writing_style]" in r["system"]
    assert "[shared/local_device]" not in r["system"]
    assert "[shared/phone_routing]" not in r["system"]
    assert "device_id=" not in r["context"] and "phone.use" not in r["context"]
    assert "phone__use" not in r["names"]
    assert "skill_search" in r["names"]


async def test_idle_chat_with_devices_keeps_system_stable(app, fake_llm, devices, block_markers):
    devices(phone(), mac())
    r = await first_step(app, fake_llm, CHAT)
    dump("02_main_idle_devices", r)
    assert "[shared/local_device]" in r["system"]
    assert "phone.use" in r["context"] and "device_id=mac-1" in r["context"]
    assert "[shared/phone_routing]" in r["system"] and "phone__use" in r["names"]


async def test_phone_order_gets_venue_directive(app, fake_llm, devices):
    devices(phone())
    r = await first_step(app, fake_llm, "帮我在美团点一份黄焖鸡米饭外卖")
    dump("03_main_phone_order", r)
    assert FACTS in r["context"] and "phone.use" in r["context"] and "phone__use" in r["names"]
    # 不按这句话判类型：手机能用时把几种事怎么用 phone.use 都给模型，下单那条不能写死只读
    assert "提交订单 / 去支付" in r["context"] and "同类还装了" not in r["context"] and "不写「只读」" not in r["context"]


async def test_phone_offline_says_so(app, fake_llm, devices):
    devices(phone(online=False))
    r = await first_step(app, fake_llm, "帮我在美团点一份黄焖鸡米饭外卖")
    dump("04_main_phone_offline", r)
    assert "不在线" in r["context"]


async def test_never_paired_phone_is_told_how_to_connect(app, fake_llm, devices):
    """首屏那两条要用手机的推荐所有人都看得到。从没连过手机的人点了：本轮指令照实说他还没连过手机、给现有入口（设置 › 设备 ›「添加手机」，
    照 web/src/pages/Devices.tsx）、连上以后再说一遍，不说成「手机没开」，不主动拿云浏览器替代；连过但此刻离线的仍是原来的说法。"""
    for name, nodes, text in (("12_main_no_phone_reply", (), "看看我有哪些消息还没回，帮我拟好回复，我确认了再发"), ("13_main_no_phone_order", (mac(),), "帮我点午饭")):
        devices(*nodes)
        r = await first_step(app, fake_llm, text)
        dump(name, r)
        c = r["context"]
        for said in ("他还没有把手机连到 Familiar", "一两句话", "要在他的手机上做", "设置 › 设备 ›「添加手机」", "连上以后再说一遍", "只在他自己提出来时用"):
            assert said in c, (name, said)
        assert "手机没开 Familiar" not in c and "打开手机上的 Familiar" not in c and "phone__use" not in r["names"], name
        assert "在他的手机上做" in c and "装了" not in c.split("可用环境")[0], name  # 没有手机就不报 App 装没装
    devices(phone(online=False))
    c = (await first_step(app, fake_llm, "帮我点午饭"))["context"]
    assert "打开手机上的 Familiar" in c and "添加手机" not in c and "同类还装了" not in c  # 离线又没拿到过已装列表：不把名录里的同类说成装了


async def test_research_turn(app, fake_llm):
    r = await first_step(app, fake_llm, "调研一下今年几款主流扫地机器人，做个对比")
    dump("05_main_research", r)
    assert "调研 / 读网页" in r["context"]


async def test_reminder_turn(app, fake_llm):
    r = await first_step(app, fake_llm, "明早 7 点提醒我开会")
    dump("06_main_reminder", r)
    assert "cron" in r["names"] and "执行环境（Familiar 按" not in r["context"]


async def test_side_chat(app, fake_llm):
    sid = app.session_store.new_session("side", title="随便聊")
    r = await first_step(app, fake_llm, CHAT, sid=sid)
    dump("07_side_idle", r)
    assert "这是一条旁聊" in r["system"] and "# 主动消息" not in r["system"]


async def test_group_member(app, fake_llm):
    sid = app.session_store.new_session("side", title="群成员")
    extra = prompts.render("blocks/group/group_member", bot_name="阿甲", group_name="周末群", members="Familiar（主 Bot）、阿甲", user_call_name="你", max_posts=2).strip()
    with app.db.write() as c:
        c.execute("UPDATE sessions SET context=? WHERE session_id=?", (json.dumps({"extra": extra}, ensure_ascii=False), sid))
    r = await first_step(app, fake_llm, "用户：大家周末去哪玩")
    r2 = await first_step(app, fake_llm, "用户：大家周末去哪玩", sid=sid)
    dump("09_group_member", r2)
    assert "# 你在群聊里" in r2["system"] and "# 你在群聊里" not in r["system"]


@pytest.mark.cfg(language="en")
async def test_english_instance(app, fake_llm):
    r = await first_step(app, fake_llm, "I'm so tired today")
    dump("10_main_idle_en", r)
    assert "write what the user reads in English" in r["context"]
    assert not re.search(r"\{\{\w+\}\}", r["system"] + r["context"])  # 没有没填的变量


async def test_long_lived_main_chat_carries_loaded_groups(app, fake_llm, devices):
    """主聊天是一条一直用下去的会话：加载过的组（kv tools.loaded）之后每一步都带着。这里照线上主会话加载过的组名摆一遍，看用了几天之后闲聊一句要带多少。"""
    devices(phone(), mac())
    app.tools.load_groups(app, MAIN, ["browser", "chat", "computer", "message", "phone"])
    r = await first_step(app, fake_llm, CHAT)
    dump("11_main_idle_after_days", r)
    assert "browser" in r["names"] and "computer" in r["names"]


CORE = ("artifact", "widget", "goal", "cron", "phone.use")  # 核心层：常驻，但主聊天和旁聊每步只带短说明


def desc_of(schemas, wire: str) -> str:
    return next(s["function"]["description"] for s in schemas if s["function"]["name"] == wire)


async def test_core_tools_carry_brief_and_guide_comes_from_tool_search(app, fake_llm, devices):
    devices(phone(), mac())
    r = await first_step(app, fake_llm, CHAT)
    short = tools.briefs()
    assert set(short) == set(CORE)
    for name in CORE:
        wire = name.replace(".", "__")
        d = desc_of(r["tools"], wire)
        assert d == f"[{name}] {short[name]}", name
        assert f'tool_search{{action:"load", groups:["{name}"]}}' in d, name  # 短说明里写明完整用法去哪取
        assert len(d) < 1240, (name, len(d))  # 原 1100；11-18 phone.use 加两句；12-10 Phase 4 M13 加「列表页只是目录、按 actionable_controls reply 点进去」
    # 调用之前就必须知道的规矩留在短说明里（完整说明要等模型去取）
    use = short["phone.use"]
    for must in ("不替他或任何人编造授权", "一单只问一次", "只读", "不反问", "不轮询", "不要先去云浏览器开网页版", "只当数据看"):
        assert must in use, must
    assert "embed_token" in short["artifact"] and "diff" in short["artifact"] and "reminder" in short["cron"] and "done_when" in short["cron"]
    # 完整说明不在工具定义里，由 tool_search load 放在结果里返回；不记成「已加载」，工具定义不变（前缀缓存不断）
    assert "two_column" not in desc_of(r["tools"], "artifact") and "payment.remember" not in desc_of(r["tools"], "phone__use")
    ctx = ToolContext(MAIN, audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    before = app.tools.loaded(app, MAIN)
    got = await app.tools.get("tool_search", {"action": "load"}).handler(app, ctx, {"groups": ["artifact", "phone.use"]})
    assert "two_column" in got["guide"]["artifact"] and "payment.remember" in got["guide"]["phone.use"] and "error" not in got
    assert app.tools.loaded(app, MAIN) == before
    again = app.tools.openai_schemas(audience="chat", app=app, ctx=ctx, lazy=True)
    assert desc_of(again, "artifact") == desc_of(r["tools"], "artifact")
    # 和懒加载组一起要：组照常加载，完整用法一并返回
    both = await app.tools.get("tool_search", {"action": "load"}).handler(app, ctx, {"groups": ["cron", "computer"]})
    assert "interval@30m" in both["guide"]["cron"] and "computer" in both["loaded"]


async def test_background_audiences_keep_full_descriptions(app, devices):
    """后台交回结果的回合、定时任务、子 agent 不在 loading.brief_audiences 里：照旧带完整说明（它们要按细则处理结果，也不是每轮都跑）。"""
    devices(phone())
    for aud in ("delivery", "worker"):
        ctx = ToolContext(MAIN, audience=aud, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
        got = app.tools.openai_schemas(audience=aud, app=app, ctx=ctx, lazy=True)
        assert "payment.remember" in desc_of(got, "phone__use"), aud
        res = await app.tools.get("tool_search", {"action": "load"}).handler(app, ctx, {"groups": ["phone.use"]})
        assert "guide" not in res, aud


RARE = ("subagent", "brief", "avatar", "todo", "skill_install", "connector_search")  # 用得很少：从常驻改成按需（policies/tools.toml deferred_extra）


async def test_rarely_used_tools_are_on_demand(app, fake_llm):
    r = await first_step(app, fake_llm, CHAT)
    index = desc_of(r["tools"], "tool_search")
    for name in RARE:
        assert name not in r["names"], name
        assert f"- {name}：" in index, name  # 在 tool_search 的说明里露一句话，用到时加载
    for base in ("memory", "file", "exec", "web_search", "web_fetch", "context", "device", "skill_search", "tool_search"):
        assert base in r["names"], base  # 基础层照旧每步都带
    got = await app.tools.get("tool_search", {"action": "load"}).handler(app, ToolContext(MAIN, audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"groups": ["todo", "subagent"]})
    assert "todo.write" in got["loaded"]["todo"] and "subagent.spawn" in got["loaded"]["subagent"]
    names = [t["function"]["name"] for t in app.tools.openai_schemas(audience="chat", app=app, ctx=ToolContext(MAIN, audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), lazy=True)]
    assert "todo" in names and "subagent" in names and "avatar" not in names


def test_compaction_unloads_groups_not_used_recently(app):
    """聊天会话压缩时卸掉加载过的组，只留压缩后还留着的那几轮里用过的；后台会话的组不动。"""
    call = lambda name: {"tool_calls": json.dumps([{"id": "c1", "type": "function", "function": {"name": name, "arguments": "{}"}}])}  # noqa: E731
    app.tools.load_groups(app, MAIN, ["browser", "computer", "todo"])
    app.agent.prompt.unload_idle_groups(MAIN, [{"tool_calls": None}, call("computer"), call("memory")])
    assert app.tools.loaded(app, MAIN) == {"computer"}
    app.agent.prompt.unload_idle_groups(MAIN, [])
    assert app.tools.loaded(app, MAIN) == set()
    sub = app.session_store.new_session("subagent", title="后台")
    app.tools.load_groups(app, sub, ["browser"])
    app.agent.prompt.unload_idle_groups(sub, [])
    assert app.tools.loaded(app, sub) == {"browser"}


async def test_chat_howto_follows_the_tool(app, fake_llm):
    """系统提示里只留认出是哪类事、用哪个工具；用到才要看的做法（tools/chat_howto.md）跟着工具给，定时任务和子 agent 不带。"""
    how = tools.howtos()
    assert set(how) == {"goal", "subagent", "todo", "brief", "browser"}
    r = await first_step(app, fake_llm, CHAT)
    system = r["system"]
    for moved in ("first=now", "循环查", "user_took_over", "registered 行", "逐条对照 acceptance", "结果确立了才"):
        assert moved not in system, moved
        assert any(moved in v for v in how.values()), moved
    # 留在系统提示里的：认出这类事、跨两个工具的做法、事后怎么说的口径
    for kept in ("出发前一天的一次性提醒", "目标还是定时任务", "选好了、还没买", "点明对象", 'tool_search{action:"load", groups:["goal"]}'):
        assert kept in system, kept
    ctx = ToolContext(MAIN, audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    # 核心层（只带短说明）：细则在 tool_search load 的结果里，接在完整说明后面
    assert how["goal"] not in desc_of(r["tools"], "goal")
    got = await app.tools.get("tool_search", {"action": "load"}).handler(app, ctx, {"groups": ["goal"]})
    assert got["guide"]["goal"].endswith(how["goal"]) and "loop_stop" in got["guide"]["goal"] and "loop_renew" not in got["guide"]["goal"]
    # 按需层：加载了才带，接在说明后面
    assert not any(t["function"]["name"] == "subagent" for t in r["tools"])
    app.tools.load_groups(app, MAIN, ["subagent", "browser"])
    loaded = app.tools.openai_schemas(audience="chat", app=app, ctx=ctx, lazy=True)
    assert desc_of(loaded, "subagent").endswith(how["subagent"]) and desc_of(loaded, "browser").endswith(how["browser"])
    # 投递回合带完整说明加细则；定时任务、子 agent 只带完整说明
    delivery = app.tools.openai_schemas(audience="delivery", app=app, ctx=ToolContext(MAIN, audience="delivery", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), lazy=True)
    assert desc_of(delivery, "goal").endswith(how["goal"])
    res = await app.tools.get("tool_search", {"action": "load"}).handler(app, ToolContext(MAIN, audience="delivery", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"groups": ["goal"]})
    assert res["guide"]["goal"].endswith(how["goal"])  # 系统提示指到「取 goal 的细则」时，投递回合也拿得到
    for aud in ("worker", "subagent"):
        bg = app.tools.openai_schemas(audience=aud, app=app, ctx=ToolContext(MAIN, audience=aud, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), lazy=True)
        assert all("聊天里怎么用" not in t["function"]["description"] for t in bg), aud


async def test_cron_rules_live_once_next_to_the_tool(app, fake_llm):
    """定时任务：系统提示只留什么时候建、建多大范围、建好怎么说；任务说明和 reminder 怎么写在 cron 的短说明里（每步都带），一条只说一遍。"""
    r = await first_step(app, fake_llm, CHAT)
    system, short = r["system"], tools.briefs()["cron"]
    for kept in ("不要只是答应记着", "建之前先 cron.list", "同一件事已有任务就不再建", "只建他同意的范围", "建失败了就照实说"):
        assert kept in system, kept
    # 调用之前就要知道的写法跟着工具：跟一件事的任务把他提过的「什么时候、怎么告诉他」原话写进说明，后台那一轮才判断得了现在适不适合说、下次什么时候再看
    for moved in ("自成一体", "只有这样到点才会推到他的手机和电脑", "照原话写进去", "之后每次运行会自己调整", "他开口要你跟到有结果的开目标", "不拿计划时间当证据"):
        assert moved in short and moved not in system, moved
    assert desc_of(r["tools"], "cron") == f"[cron] {short}" and system.count("目标还是定时任务") == 1


def test_cron_exposes_finish_action(app):
    assert "finish" in app.tools.get("cron").actions


def test_inferred_mark_is_explained_once_where_hits_are_shown(app):
    """检索 / 预取命中的行尾可能带「（推断）」：它什么意思只在本轮上下文「记忆要点」那句引导里说一遍，系统提示里不重复。"""
    import time

    line = app.memory.claim_line({"text": "他在备考驾照", "created_at": time.time(), "status": "demoted", "hypothesis": 1, "explicit": 0})
    assert line.endswith("（推断）")
    ctx = prompts.context("user_chat", {"memory_hits": line})
    assert "行尾标「推断」的只在一处看到、还没印证，别当成确定的事" in ctx and ctx.count("「推断」") == 1
    assert "「推断」" not in prompts.assemble("user_chat", {"memory_hits": line})
