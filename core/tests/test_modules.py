# 功能模块（docs/design/modules.md、proto/CONTRACT.md「功能模块」）：注册表自检；每个可选模块关掉后它的 RPC / 工具 / 作业 / 提示块 / HTTP / 搜索分组 / 事件
# 都拿掉，打开后原样回来、数据不丢；modules.list / modules.set（依赖、owner、热生效）；config.toml [modules] 与旧键 [features] diaries。
from __future__ import annotations
from task_run_helpers import run_task

import json
import os
import re
from datetime import datetime
from pathlib import Path

import pytest

from pam.chat import avatar
from pam.base import design
from pam import prompts
from pam.conf import group_variant
from pam.conf.config import load_config
from pam.store.events import is_real
from pam.modules import OWN_KEYS, REGISTRY as REGISTRY_TOML, STOP_ACTIONS, load_registry
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.chat.search import TYPES as SEARCH_TYPES
from pam.tasking.tasks import KINDS

SPECS = load_registry()
SWITCHABLE = [s.id for s in SPECS if not s.core]
# diaries、pupu_persona、pupu_avatar…；高敏手机能力（sensitive）没选过时跟着无限制模式走，夹具（conftest _legacy_unrestricted_mode）开着无限制模式，
# 所以在这里算默认开；正式版下默认关由 test_phone_modules.py 按 real_edition 验
DEFAULT_OFF = {s.id for s in SPECS if not s.core and not s.default and not s.sensitive}
NO_SUMMARY = {"inspiration_demo_run"}  # 行名就是按钮文字，不写说明（用户 11-17 指定）


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


class Conn:
    def __init__(self, platform="android", node_id="phone1"):
        self.who = {"platform": platform, "node_id": node_id}


# ---------- 注册表自检 ----------
def test_registry_fields_and_refs(app):
    ids = [s.id for s in SPECS]
    assert len(ids) == len(set(ids)), "模块 id 重复"
    units = {u["id"]: u for u in design.registry()}
    methods = set(rpc(app).route_names())
    tools = set(app.tools.names())
    for s in SPECS:
        assert s.name_zh and s.name_en, s.id
        assert (s.summary_zh and s.summary_en) or s.id in NO_SUMMARY, s.id
        assert all(r in ids and r != s.id for r in s.requires), f"{s.id} requires 里有不存在的模块"
        assert set(s.platforms) <= {"android", "macos", "windows", "linux", "web", "ios"}, f"{s.id}: platforms 只能写 android / macos / windows / linux / web / ios"
        if s.core:
            assert not any(s.owns[k] for k in OWN_KEYS), f"基础功能 {s.id} 不该拥有可关的东西"
            continue
        for u in s.owns["prompts"]:
            assert u in units and units[u]["kind"] in ("prompt_block", "pipeline_prompt"), f"{s.id}: 提示单元 {u} 不在 prompts/REGISTRY.toml"
        for k in s.owns["jobs"]:
            assert k in KINDS, f"{s.id}: 作业 kind {k} 不在 tasks.KINDS"
        for g in s.owns["search"]:
            assert g in SEARCH_TYPES, f"{s.id}: 搜索分组 {g} 不存在"
        for p in s.owns["rpc"]:  # 每条前缀至少管着一个已注册的方法（写错前缀等于没关）
            assert any(m.startswith(p) if p.endswith(".") else m == p for m in methods), f"{s.id}: RPC {p} 没有对应的方法"
        for p in s.owns["tools"]:
            if p == "mcp.":  # MCP 工具按用户配的 server 动态注册（mcp.<server>.<tool>），测试环境里没有
                continue
            assert any(t.startswith(p) if p.endswith(".") else t == p for t in tools), f"{s.id}: 工具 {p} 没有对应的工具"


def test_ownership_does_not_overlap(app):
    """同一个方法 / 工具 / 作业 / 提示块只归一个模块。"""
    methods, tools = rpc(app).route_names(), app.tools.names()
    for key, names in (("rpc", methods), ("tools", tools)):
        for n in names:
            owners = [s.id for s in SPECS if any(n.startswith(p) if p.endswith(".") else n == p for p in s.owns[key])]
            assert len(owners) <= 1, f"{key} {n} 同时归 {owners}"
    for key in ("jobs", "prompts", "search", "proactive", "events", "http"):
        seen: dict[str, str] = {}
        for s in SPECS:
            for v in s.owns[key]:
                assert v not in seen, f"{key} {v} 同时归 {seen[v]} 和 {s.id}"
                seen[v] = s.id


# ---------- owns.events ↔ proto/events{,.nogroup}.json 对账（合并后 review 补的门禁）----------
# 为什么要有这一条：上面只校验 owns.rpc / owns.tools 有没有对应的方法 / 工具，owns.events 一直是「写什么就是什么」。
# 于是 REGISTRY.toml 里能写下代码里根本不发的事件（team 的 member.updated / audit.appended 就是），841 条全绿也发现不了：
#   ① 任何一条 owns.events 里的名字在 proto/events.json（= 源码里 events.py 常量 + 静态 emit 的机器表）里不存在 → 假登记，删掉；
#   ② 反过来，发布点在组模块自己目录里的事件（events.json 的 files 命中 core/src/pam/<模块 id>/）必须由该模块 owns.events 声明
#      → 漏登记就补上，归属写错了就改发布点或改声明。
# 事件表由 ops/ci/contract_export.build_events 从源码生成（PAM_CONTRACT_WRITE=1），不是手写；这里只读它，不改它。
ROOT = Path(__file__).resolve().parents[2]
# 变体（conf/group_variant.py 的 PAM_GROUP）在收集时读一次：conftest 的 _own_environment 每个用例前会清掉 PAM_*，
# 只能跟上面的 SPECS 用同一个导入期环境口径。PAM_GROUP=0 的构建里模块清单没有那 5 个组模块，事件表也必须读
# 同一变体的产物（events.nogroup.json = 全集 − Group 事件），否则会把整组不存在的发布点误报成漏登记。
EVENTS_JSON = ROOT / "proto" / ("events.json" if group_variant.current() else "events.nogroup.json")
GROUP_MODULES = ("team", "project", "iteration", "review", "share_sync")  # U26 五个组模块：源码目录名 == 模块 id


def contract_events(path: Path = EVENTS_JSON) -> dict[str, tuple[str, ...]]:
    """{事件名: 发布它的源码文件}；就是当前变体的事件表（events.json / events.nogroup.json）。"""
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {e["name"]: tuple(e.get("files") or ()) for e in raw["events"]}


def events_gate(specs: list, table: dict[str, tuple[str, ...]], dirs: tuple[str, ...] = GROUP_MODULES) -> list[str]:
    """两个方向的对账，返回问题清单（每条写清 模块 / 事件 / 该加还是该删）；空 = 对上了。"""
    out: list[str] = []
    for s in specs:  # ① 声明了不存在的事件 = 假登记
        for ev in s.owns.get("events", ()):
            if ev not in table:
                out.append(
                    f"{s.id}: owns.events 声明了 “{ev}”，但 proto/events.json 里没有这个事件（源码里没有发布点，也没有 events.py 常量）"
                    f" —— 该删：REGISTRY.toml 的 [[module]] id = \"{s.id}\" 的 owns.events 去掉这条；"
                    f"确实要发就先补发布点（app.bus.emit(\"{ev}\", ...)）再 PAM_CONTRACT_WRITE=1 重新生成 events.json，别只留声明"
                )
    for ev, files in table.items():  # ② 发在组模块目录里、却没人认领的事件 = 漏登记 / 认错主
        for d in dirs:
            hit = [f for f in files if f.startswith(f"core/src/pam/{d}/")]
            if not hit:
                continue
            owners = [s.id for s in specs if ev in s.owns.get("events", ())]
            if not owners:
                out.append(
                    f"{d}: proto/events.json 里有 “{ev}”（发布点 {hit[0]}），但没有任何模块的 owns.events 声明它"
                    f" —— 该加：REGISTRY.toml 的 [[module]] id = \"{d}\" 的 owns.events 补上 \"{ev}\"；不归它就改发布点"
                )
            elif d not in owners:
                out.append(
                    f"{d}: “{ev}” 的发布点在 {hit[0]}（{d} 的目录），却声明给了 {', '.join(owners)}"
                    f" —— 归属要跟发布点一致：owns.events 改到 \"{d}\"，或把发布点挪出 {d}"
                )
    return out


def test_owns_events_match_contract():
    """模块登记的事件必须在当前变体的事件表里存在；组模块目录里发出的事件必须被登记（两个方向）。"""
    bad = events_gate(SPECS, contract_events())
    assert not bad, f"模块登记表和 {EVENTS_JSON.relative_to(ROOT)} 对不上（每条都写了该加还是该删）：\n" + "\n".join(bad)


def test_events_gate_catches_phantom_declaration(tmp_path):
    """门禁自证（两个方向都会红）：① 往注册表拷贝里塞一个不存在的事件 → 多一条「该删」；② 事件表里多一个没人声明的发布点 → 多一条「该加」。
    跟「原样拷贝的问题数」比增量，不写死条数：这样门禁自己写错（比如永远返回空）时这条也会红。"""
    src = REGISTRY_TOML.read_text(encoding="utf-8")
    probe = 'events = ["project.updated"]'
    assert probe in src
    base_reg = tmp_path / "same.toml"
    base_reg.write_text(src, encoding="utf-8")
    base = events_gate(load_registry(base_reg), contract_events())  # 原样拷贝：这就是当前登记表的真实状态
    reg = tmp_path / "REGISTRY.toml"
    reg.write_text(src.replace(probe, 'events = ["project.updated", "ghost.event"]'), encoding="utf-8")
    added = [m for m in events_gate(load_registry(reg), contract_events()) if m not in base]
    assert len(added) == 1 and "project" in added[0] and "ghost.event" in added[0] and "该删" in added[0], added
    ghost = dict(contract_events())
    ghost["ghost.dropped"] = ("core/src/pam/team/rpc.py",)
    added2 = [m for m in events_gate(SPECS, ghost) if m not in events_gate(SPECS, contract_events())]
    assert len(added2) == 1 and "team" in added2[0] and "ghost.dropped" in added2[0] and "该加" in added2[0], added2


def test_defaults_keep_current_behaviour(app):
    flags = app.modules.flags()
    assert flags["diaries"] is False  # 日记默认关（同旧 [features] diaries = false）
    assert flags["pupu_persona"] is False  # 噗噗人设默认关：默认人设不变
    assert flags["pupu_avatar"] is False  # 小窝默认关
    assert all(flags[m] == (m not in DEFAULT_OFF) for m in SWITCHABLE)
    assert app.modules.skip_blocks() == _default_skip(app)


def _default_skip(app) -> set[str]:
    """默认关着的模块拥有的提示块（打开 / 关掉其他模块后应回到这个集合）。"""
    out: set[str] = set()
    for mid in DEFAULT_OFF:
        for u in app.modules.specs[mid].owns["prompts"]:
            path = next(x["path"] for x in design.registry() if x["id"] == u).removesuffix(".md")
            out.add(path.removeprefix("blocks/"))  # 同 skip_blocks：顶层提示（feed_discuss）也算
    return out


# ---------- 每个模块关掉 / 打开 ----------
def _owned(app, mid):
    s = app.modules.specs[mid]
    methods = [m for m in rpc(app).route_names() if app.modules.owner_of_rpc(m) == mid and m.rsplit(".", 1)[-1] not in STOP_ACTIONS]
    tools = [t for t in app.tools.names() if app.modules.owner_of_tool(t) == mid]
    jobs = [r for r in app.db.all("SELECT job_id, kind FROM tasks") if app.modules.owner_of_job(r["kind"], r["job_id"]) == mid]
    return s, methods, tools, jobs


@pytest.mark.parametrize("mid", SWITCHABLE)
async def test_module_off_removes_and_on_restores(app, mid):
    app.modules.set(mid, True)
    s, methods, tools, jobs = _owned(app, mid)
    r = rpc(app)
    before_rows = app.db.one("SELECT COUNT(*) AS n FROM tasks")["n"]
    for t in tools:
        assert app.tools.get(t) is not None
    out = app.modules.set(mid, False)
    assert app.modules.enabled(mid) is False and mid in out["changed"]
    for m in methods:
        with pytest.raises(RpcError) as e:
            await r.call(m, {})
        assert e.value.code == "module_disabled"
    offered = {t.name for t in app.tools.for_audience("chat")}
    for t in tools:
        assert app.tools.get(t) is None and t not in offered
    with app.db.write() as c:  # 作业到点了也不调度，行还在
        c.executemany("UPDATE tasks SET next_run_at=1, enabled=1 WHERE job_id=?", [(j["job_id"],) for j in jobs])
    due = {t["job_id"] for t in app.tasks.due(at=9e12)}
    assert not {j["job_id"] for j in jobs} & due
    assert app.db.one("SELECT COUNT(*) AS n FROM tasks")["n"] == before_rows
    skip = app.modules.skip_blocks()
    for u in s.owns["prompts"]:
        path = next(x["path"] for x in design.registry() if x["id"] == u).removesuffix(".md")
        assert not app.modules.prompt_ok(path)
        if path.startswith("blocks/"):
            assert path.removeprefix("blocks/") in skip
    for g in s.owns["search"]:
        assert not app.modules.search_ok(g)
    for ev in s.owns["events"]:
        assert app.bus.emit(ev, {}).get("muted") is True
    # 打开：全部回来
    app.modules.set(mid, True)
    assert app.modules.enabled(mid)
    for t in tools:
        assert app.tools.get(t) is not None
    units = [u for m in (mid, *app.modules.requirements(mid)) for u in app.modules.specs[m].owns["prompts"]]  # 打开时依赖一并打开（groups → session_comm）
    own = {next(x["path"] for x in design.registry() if x["id"] == u).removesuffix(".md").removeprefix("blocks/") for u in units}
    assert app.modules.skip_blocks() == _default_skip(app) - own
    for ev in s.owns["events"]:
        assert is_real(app.bus.emit(ev, {}))  # 写进 events 表的有 seq，只在进程内传的（device.data 等）带 internal
    if mid in DEFAULT_OFF:  # 查完「打开后事件照发」再关回默认（session_comm 这类默认关、又有自己事件的模块）
        app.modules.set(mid, False)


def test_prompt_blocks_leave_system_prompt(app):
    full = app.agent.prompt.build_system("main", "帮我看看", None)
    soul = prompts.load("blocks/shared/soul").strip().splitlines()[0]
    browser = prompts.load("blocks/shared/browser_routing").strip().splitlines()[0]
    recurring = prompts.load("blocks/user_chat/recurring_work").strip().splitlines()[0]
    assert soul in full and browser in full and recurring in full
    # 问快递时读到没发货 / 在路上的单：同一轮建跟进任务，不受「只建他同意的范围」限制（W2 起只在他明确说到点提醒 / 问到等的事时建）
    assert "例外，明确说到点提醒" in full and "他问到一件在等的事" in full
    assert full.index("例外，明确说到点提醒") < full.index("只建他同意的范围")
    # T3 连跑（0.3.9.5）：他同意查杭州的票，查了车次却没建目标、没建出发前提醒——出行定了就同一轮建，去程 / 回程做子目标。
    # W2：只问方案的那一轮不建（先给提议），建的结构没变
    assert "他要是只问方案" in full and "不建目标、不建定时任务" in full
    assert "各建一个子目标（goal.create 带 parent_id）" in full and "出发前一天的一次性提醒" in full
    for m in ("soul", "browser", "goals"):
        app.modules.set(m, False)
    cut = app.agent.prompt.build_system("main", "帮我看看", None)
    assert soul not in cut and browser not in cut and recurring in cut
    assert "soul_tag" not in cut and len(cut) < len(full)
    app.modules.set("cron", False)
    without_cron = app.agent.prompt.build_system("main", "帮我看看", None)
    assert recurring not in without_cron
    for m in ("soul", "browser", "goals", "cron"):
        app.modules.set(m, True)
    # 系统提示里有精确到分钟的「现在」，前后两次构建跨分钟（闸门机器忙时常见）会不同：比较前去掉 HH:MM
    hm = lambda x: re.sub(r"\b\d{2}:\d{2}\b", "HH:MM", x)
    assert hm(app.agent.prompt.build_system("main", "帮我看看", None)) == hm(full)


async def test_data_survives_off_on(app):
    g = app.goals.create("学吉他", "每周练三次")
    app.modules.set("goals", False)
    with pytest.raises(RpcError):
        await rpc(app).call("goals.list", {})
    assert app.db.one("SELECT title FROM goals WHERE goal_id=?", (g["goal_id"],))["title"] == "学吉他"
    app.modules.set("goals", True)
    got = await rpc(app).call("goals.get", {"goal_id": g["goal_id"]})
    assert got["goals"][0]["title"] == "学吉他"


async def test_search_groups_follow_modules(app):
    app.modules.set("search", True)  # search 默认关
    app.goals.create("学吉他练习计划", "")
    r = await rpc(app).call("search", {"query": "吉他"})
    assert "goal" in {g["type"] for g in r["groups"]}
    app.modules.set("goals", False)
    r = await rpc(app).call("search", {"query": "吉他"})
    assert "goal" not in {g["type"] for g in r["groups"]}
    app.modules.set("search", False)
    with pytest.raises(RpcError) as e:
        await rpc(app).call("search", {"query": "吉他"})
    assert e.value.code == "module_disabled"


async def test_reenabled_job_reschedules_not_backfills(app):
    app.modules.set("feed", False)  # 显式关一次，不依赖默认值
    with app.db.write() as c:
        c.execute("UPDATE tasks SET next_run_at=1 WHERE kind='feed'")
    assert not [t for t in app.tasks.due(at=9e12) if t["kind"] == "feed"]
    app.modules.set("feed", True)
    nxt = [r["next_run_at"] for r in app.db.all("SELECT next_run_at FROM tasks WHERE kind='feed'")]
    assert all(n and n > 1000 for n in nxt)  # 从现在重算，不补跑


async def test_disabled_job_manual_run_skips(app):
    app.modules.set("ideas", False)
    run = await run_task(app, 'heartbeat-ideas', trigger='manual')
    assert "modules.ideas = false" in (run["result"] or "")


# ---------- RPC / 依赖 / owner ----------
def test_module_texts_are_plain():
    """管理页给普通用户看：中文名字和说明不写内部词（M26）。"""
    jargon = ("子 agent", "hook", "说明书加命令行", "只在端上", "API", "旋钮", "观察记录", "审计", "并发", "踢人")
    for s in SPECS:
        for text in (s.name_zh, s.summary_zh):
            assert not any(j in text for j in jargon), f"{s.id}: {text}"


async def test_modules_list_and_set(app):
    r = rpc(app)
    lst = (await r.call("modules.list", {}))["modules"]
    on = app.modules.specs["feed"].default  # 按注册表默认值断言（不写死默认值）
    assert lst["feed"]["enabled"] is on and lst["chat"]["core"] is True and lst["feed"]["name"] == "动态"
    assert lst["feed"]["client"]["nav"] == ["feed"]
    assert lst["default_assistant"]["platforms"] == ["android"] and lst["feed"]["platforms"] == []  # 管理页按端过滤（M26）
    out = await r.call("modules.set", {"id": "feed", "enabled": not on}, Conn())
    assert out["enabled"] is (not on) and out["changed"] == ["feed"] and out["modules"]["feed"]["enabled"] is (not on)
    assert (await r.call("core.status", {}))["modules"]["feed"]["enabled"] is (not on)
    for bad, code in (({"id": "chat", "enabled": False}, "forbidden"), ({"id": "nope", "enabled": False}, "not_found"),
                      ({"id": "feed", "enabled": "no"}, "bad_request"), ({"enabled": True}, "bad_request")):
        with pytest.raises(RpcError) as e:
            await r.call("modules.set", bad, Conn())
        assert e.value.code == code
    with pytest.raises(RpcError) as e:  # 浏览器任务查看器这类内部连接不是 owner 设备
        await r.call("modules.set", {"id": "feed", "enabled": True}, Conn("macos", "vnc-viewer"))
    assert e.value.code == "forbidden"


async def test_requires_cascade(app):
    from dataclasses import replace

    specs = dict(app.modules.specs)
    specs["ideas"] = replace(specs["ideas"], requires=("feed",))
    app.modules.specs = specs
    app.modules._blocks = None
    app.modules.set("feed", True)  # 不依赖 feed 的默认值
    app.modules.set("ideas", True)
    out = app.modules.set("feed", False)
    assert out["dependents_disabled"] == ["ideas"] and not app.modules.enabled("ideas")
    assert app.modules.wanted("ideas") is True  # 自己的开关没动，依赖回来就回来
    out = app.modules.set("feed", True)
    assert set(out["changed"]) == {"feed", "ideas"}
    app.modules.set("feed", False)
    out = app.modules.set("ideas", True)  # 打开依赖方：依赖一并打开
    assert out["requirements_enabled"] == ["feed"] and app.modules.enabled("feed")


async def test_public_includes_locked_off(app):
    """r2 S21-F1：没做完且关着的模块也下发最小条目，端上「表里没有当开着」不会再误判（Lean hidden_off_seen_on）。"""
    pub = app.modules.public()
    assert pub["accounts"]["enabled"] is False and pub["accounts"]["hidden"] is True
    assert set(pub["accounts"]) == {"enabled", "hidden", "core", "name"}


async def test_modules_updated_event(app):
    seen = []
    app.bus.observe(lambda ev: seen.append(ev) if ev["event"] == "modules.updated" else None)
    app.modules.set("goals", False)
    app.modules.set("goals", False)  # 没变化不发
    assert len(seen) == 1 and seen[0]["payload"]["changed"] == ["goals"]
    assert seen[0]["payload"]["modules"]["goals"]["enabled"] is False


async def test_modules_reset_restores_defaults(app):
    """管理页「恢复默认」：清掉模块和工具的运行时覆盖，回到注册表 / config.toml，发一次 modules.updated。"""
    seen = []
    app.bus.observe(lambda ev: seen.append(ev) if ev["event"] == "modules.updated" else None)
    r = rpc(app)
    feed_on = app.modules.specs["feed"].default
    await r.call("modules.set", {"id": "feed", "enabled": not feed_on}, Conn())
    await r.call("modules.set", {"id": "workflows", "enabled": True}, Conn())  # 默认关、未下线（日记已封死，打不开）
    await r.call("modules.set", {"tool": "file.write", "enabled": False}, Conn())
    seen.clear()
    out = await r.call("modules.reset", {}, Conn())
    assert set(out["changed"]) == {"feed", "workflows"} and out["tools_reset"] is True
    assert out["modules"]["feed"]["enabled"] is feed_on and out["modules"]["workflows"]["enabled"] is False
    assert app.modules.overrides() == {} and app.modules.tool_ok("file.write")
    assert any(t["name"] == "file.write" and t["enabled"] for t in out["tools"])
    assert len(seen) == 1 and set(seen[0]["payload"]["changed"]) == {"feed", "workflows"}
    again = await r.call("modules.reset", {}, Conn())  # 已经是默认：不变、不发事件
    assert again["changed"] == [] and again["tools_reset"] is False and len(seen) == 1
    with pytest.raises(RpcError) as e:
        await r.call("modules.reset", {}, Conn("macos", "vnc-viewer"))
    assert e.value.code == "forbidden"


# ---------- 配置 ----------
def test_config_modules(tmp_path):
    d = tmp_path / "a"
    d.mkdir()
    (d / "config.toml").write_text("[modules]\nfeed = false\ndiaries = true\n")
    cfg = load_config(d)
    assert cfg.modules == {"feed": False, "diaries": True}


@pytest.mark.cfg(modules={"feed": False})
def test_config_off_runtime_override(app):
    assert not app.modules.enabled("feed")
    app.modules.set("feed", True)  # 运行时打开：存覆盖
    assert app.modules.enabled("feed") and app.modules.overrides() == {"feed": True}
    app.modules.set("feed", False)  # 回到 config 的值：覆盖去掉
    assert app.modules.overrides() == {} and not app.modules.enabled("feed")


@pytest.mark.cfg(modules={"diaries": True})
def test_config_diaries_on(app):
    assert app.modules.enabled("diaries")
    assert app.db.one("SELECT enabled FROM tasks WHERE job_id='heartbeat-diary'")["enabled"] == 1
    app.modules.set("diaries", False)
    assert app.db.one("SELECT enabled FROM tasks WHERE job_id='heartbeat-diary'")["enabled"] == 0


def test_pupu_persona_layers_without_touching_files(app, monkeypatch):
    """噗噗人设：默认关不拼；打开后叠在默认人设后面；开关都不改工作区人设文件；依赖 soul，soul 关着时也不拼。"""
    from pam.guard import safety

    current = datetime(2026, 11, 9, 8, 32, 59, tzinfo=app.tasks.tz)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return current.astimezone(tz) if tz else current.replace(tzinfo=None)

    monkeypatch.setattr(safety, "datetime", Clock)
    monkeypatch.setattr("pam.turn.agent.now", lambda: current.timestamp())
    ws = app.ws.root
    files = {n: (ws / n).read_bytes() for n in ("SOUL.md", "IDENTITY.md")}
    standing = app.agent.prompt.runtime_files()
    head = prompts.load("blocks/shared/pupu_persona").strip().splitlines()[0]
    off = app.agent.prompt.build_system("main", "你好", None)
    assert head not in off
    app.modules.set("pupu_persona", True)
    on = app.agent.prompt.build_system("main", "你好", None)
    assert head in on and "# SOUL" in on  # 常驻文件在系统提示末尾（前缀缓存），噗噗块写明冲突时以文件为准
    app.modules.set("soul", False)
    assert head not in app.agent.prompt.build_system("main", "你好", None)
    app.modules.set("soul", True)
    app.modules.set("pupu_persona", False)
    current = current.replace(minute=33, second=0)
    restored = app.agent.prompt.build_system("main", "你好", None)
    assert "2026-11-09 08:32" in off and "2026-11-09 08:33" in restored
    assert restored != off and head not in restored
    assert standing in restored and app.agent.prompt.runtime_files() == standing
    current = current.replace(minute=32, second=59)
    assert app.agent.prompt.build_system("main", "你好", None) == off
    assert {n: (ws / n).read_bytes() for n in files} == files


def test_pupu_avatar_module(app):
    """小窝（模块 id 还叫 pupu_avatar，形象只剩一套后只管小窝）：默认关；依赖 soul；和 pupu_persona 互不牵连。"""
    mods = app.modules
    assert mods.enabled("pupu_avatar") is False and mods.public()["pupu_avatar"]["requires"] == ["soul"]
    mods.set("pupu_avatar", True)
    assert mods.enabled("pupu_avatar") and not mods.enabled("pupu_persona")
    mods.set("pupu_avatar", False)
    mods.set("pupu_persona", True)
    assert mods.enabled("pupu_persona") and not mods.enabled("pupu_avatar")
    mods.set("pupu_persona", False)
    mods.set("pupu_avatar", True)
    mods.set("soul", False)  # 依赖关着也算关
    assert not mods.enabled("pupu_avatar")
    mods.set("soul", True)
    assert mods.enabled("pupu_avatar")


async def test_feed_off_stops_jobs_and_hides_entries(app):
    """feed 关着时生成作业不调度、主动消息设置里不列 feed 类目、搜索不返回动态组；打开后都回来，数据不删。"""
    from pam.initiative import proactive_settings

    assert app.modules.enabled("feed") and not app.modules.enabled("feed_stream")  # 动态默认开（用户 11-12 主入口），无限流默认关
    app.modules.set("search", True)
    app.modules.set("feed", False)
    rows = app.db.all("SELECT job_id FROM tasks WHERE kind='feed'")
    assert rows  # 作业行保留（关掉不删数据）
    with app.db.write() as c:
        c.execute("UPDATE tasks SET next_run_at=1 WHERE kind='feed'")
    assert not [t for t in app.tasks.due(at=9e12) if t["kind"] == "feed"]
    assert "feed" not in {c["key"] for c in proactive_settings.settings(app)["categories"]}
    r = await rpc(app).call("search", {"query": "吉他"})
    assert "feed" not in {g["type"] for g in r["groups"]}
    app.modules.set("feed", True)
    assert "feed" in {c["key"] for c in proactive_settings.settings(app)["categories"]}
    assert [r["job_id"] for r in app.db.all("SELECT job_id FROM tasks WHERE kind='feed'")] == [r["job_id"] for r in rows]


# ---------- V0.1 默认值（FAMILIAR-V0.1 执行计划 D7；0.3.8 起这 13 个模块按用户 11-10 决定全部默认开） ----------
V01_ON = ("compute_share", "share_receive", "data_controls", "permissions", "phone", "connectors", "feed",
          "relationships", "skills", "search", "computer_use", "voice_input", "inspiration")  # inspiration：11-10 T4 前提定为默认开
V01_OFF = ("feed_stream", "companion")  # companion：11-12 T-109 改为默认关；feed 按用户 11-12 12:09 仍默认开


def test_v01_defaults(app):
    flags = app.modules.flags()
    assert {m: flags[m] for m in V01_ON} == dict.fromkeys(V01_ON, True)
    assert {m: flags[m] for m in V01_OFF} == dict.fromkeys(V01_OFF, False)


def test_skills_off_drops_skill_search(app):
    assert app.tools.get("skill_search") is not None
    app.modules.set("skills", False)
    assert app.tools.get("skill_search") is None
    assert "skill_search" not in {t.name for t in app.tools.for_audience("chat")}


async def test_search_off_keeps_web_search_and_fetch(app):
    """search 只是本地搜索页；web_search / web_fetch 归 web_search（DEC-73），不跟着 search 关。"""
    assert app.modules.enabled("search") and app.modules.enabled("browser")
    app.modules.set("search", False)
    with pytest.raises(RpcError) as e:
        await rpc(app).call("search", {"query": "吉他"})
    assert e.value.code == "module_disabled"
    web = [n for n in app.tools.names() if n.split(".")[0] in ("web_search", "web_fetch")]
    assert {n.split(".")[0] for n in web} == {"web_search", "web_fetch"}
    for n in web:
        assert app.modules.owner_of_tool(n) == "web_search" and app.tools.get(n) is not None
