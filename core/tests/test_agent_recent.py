# context.agent_sessions（pam.agent_recent）：他问其他 AI 工具现在在做什么、进度怎样，从已采集的会话记录里答，不向设备发命令。
# 假模型 + 假节点：设备没响应 / 不在线时照样答得出、设备上一条命令都没发；数据源开关关着照实说；任何一家工具都走同一条路。
# 怎么跑：cd core && uv run pytest -q tests/test_agent_recent.py
from pam.base.tool_api import ALLOW_ALL, Origin

import json

from conftest import tool_call, unwrap_external
from pam.ingest.agent_recent import agent_sessions
from pam.store.db import new_id, now
from pam.base.tool_api import ToolContext

CMDS = [{"name": "x", "timeout_ms": 20000}, {"name": "computer.read_screen", "timeout_ms": 20000}]


def add(app, agent, path, sid, cwd, ts, title, *, pending=None, done="", turns=2, parent=None, files=None, obs_device=None):
    """一段会话：pending 是还没结束的那个回合（在 state 里）；done 是已经入库的原文结尾。"""
    st = {"sid": sid, "cwd": cwd, "title": title, "turns": turns, "last_ts": ts, "files": files or [f"{cwd}/a.py"], "pending": pending or []}
    if parent:
        st["parent"] = parent
    with app.agent_db.write() as c:
        c.execute("INSERT INTO agent_ingest_files(path, source_id, agent, size, mtime, offset, state, closed, seen_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (path, agent, agent, 10, ts, 10, json.dumps(st, ensure_ascii=False), 0 if pending else 1, ts, ts))
    if done:
        dev = path.split(":", 2)[1] if path.startswith("node:") else ""
        ref = path.split(":", 2)[-1] if path.startswith("node:") else path
        row = {"source": f"agent:{agent}", "kind": "agent.transcript", "observed_at": ts, "raw_ref": f"file://{ref}#seg0.0",
               "text": f"{agent} · {cwd} · 会话 {sid}\n\n{done}", "content_hash": f"h-{sid}"}
        if obs_device is not None:
            dev = obs_device
        if dev:
            row["device_id"] = dev
        app.agent_ingest.sink([row])


def msgs(ask, *steps):
    out = [{"role": "user", "text": ask, "ts": 1.0}]
    for s in steps:
        out.append({"role": "tool", "tool": s[1], "files": list(s[2:]), "text": "很长的工具输出 " * 200} if s[0] == "tool" else {"role": "assistant", "text": s[1]})
    return out


def silent_mac(app):
    """一台连接还在、没答心跳的 Mac：记下发给它的每一帧和每一次「先试」。"""
    seen, tries = [], []

    async def send(frame):
        seen.append(frame)

    async def prober(node_id):
        tries.append(node_id)
        return False

    app.nodes.register("mac", "书房的电脑", "macos", CMDS)
    app.nodes.attach("mac", send)
    app.nodes.silence("mac", send, keep_running=True)
    app.nodes.prober = prober
    return seen, tries


async def ask(app, **args):
    return await agent_sessions(app, ToolContext("main", turn_id="t-recent", origin=Origin.CHAT, allow=ALLOW_ALL), args)


async def test_answers_from_records_without_touching_the_device(app, fake_llm):
    """整轮：模型查会话记录就答得出；那台 Mac 没响应，但没有一帧发给它、也没去试它。"""
    seen, tries = silent_mac(app)
    t = now()
    add(app, "cursor", "node:mac:/h/.cursor/a.jsonl", "s1", "/p/shop", t - 120, "把结算页改成两步",
        pending=msgs("把结算页改成两步", ("tool", "Edit", "/p/shop/checkout.tsx"), ("say", "第一步的表单改好了，正在跑测试，还剩地址校验没接。")))
    fake_llm.push(tool_call("context", action="agent_sessions"), "在改结算页：表单好了，测试在跑，地址校验还没接。记录新到 2 分钟前。")
    await app.agent.run_turn("现在那个 AI 工具的进度怎么样", session_id="main")

    offered = json.dumps(fake_llm.calls[0]["tools"], ensure_ascii=False)
    assert "agent_sessions" in offered and "先查这里" in offered  # 模型看得到这条路
    result = json.loads(unwrap_external(next(m["content"] for m in reversed(fake_llm.calls[-1]["messages"]) if m["role"] == "tool")))
    s = result["sessions"][0]
    assert s["tool"] == "Cursor" and s["project"] == "/p/shop" and s["device"] == "书房的电脑" and s["minutes_ago"] == 2
    assert s["asked"] == "把结算页改成两步" and "地址校验没接" in s["recent"] and "[tool Edit] /p/shop/checkout.tsx" in s["recent"]
    assert result["tools"] == [{"tool": "Cursor", "records_until": s["last_active"], "minutes_ago": 2}]
    assert seen == [] and tries == []


async def test_works_with_no_device_connected_and_for_any_tool(app):
    t = now()
    add(app, "codex", "node:gone:/h/.codex/a.jsonl", "c1", "/p/api", t - 600, "加分页", pending=msgs("加分页", ("say", "接口加好了。")))
    add(app, "claude", "/h/.claude/projects/app/s.jsonl", "k1", "/p/app", t - 60, "修登录", pending=msgs("修登录", ("say", "在查 token 过期。")))
    r = await ask(app)
    assert [s["tool"] for s in r["sessions"]] == ["Claude Code", "Codex"]  # 新的在前；不分哪一家
    assert "device" not in r["sessions"][0] and r["sessions"][1]["device"] == "gone"  # Core 本机的会话不带设备；没登记名字的给设备 id
    assert {t["tool"] for t in r["tools"]} == {"Claude Code", "Codex"}
    only = await ask(app, tool="codex")
    assert [s["tool"] for s in only["sessions"]] == ["Codex"] and [t["tool"] for t in only["tools"]] == ["Codex"]
    assert [s["project"] for s in (await ask(app, project="/p/app"))["sessions"]] == ["/p/app"]
    assert [s["project"] for s in (await ask(app, queries=["token 过期"]))["sessions"]] == ["/p/app"]
    assert (await ask(app, queries=["没有这个词"]))["sessions"] == []


async def test_finished_turn_reads_ingested_transcript(app):
    """回合已经结束（state.pending 空）：读入库的原文结尾，工具输出只留头一行。"""
    t = now()
    add(app, "cursor", "node:mac:/h/.cursor/b.jsonl", "s2", "/p/shop", t - 3600, "修购物车",
        done="[user] 修购物车数量不更新\n\n[tool Edit] /p/shop/cart.ts\n" + "输出 " * 500 + "\n\n[assistant] 修好了，原因是状态没同步。")
    s = (await ask(app))["sessions"][0]
    assert s["asked"] == "修购物车数量不更新" and s["recent"] == "[tool Edit] /p/shop/cart.ts\n[assistant] 修好了，原因是状态没同步。"
    assert s["minutes_ago"] == 60 and s["files"] == ["a.py"]  # 项目里的文件写相对路径


async def test_ask_survives_idle_flush_mid_turn(app):
    """回合中途闲置收过一次尾：他那句要求在已入库的前半段里，后半段还在 pending。"""
    t = now()
    add(app, "cursor", "node:mac:/h/.cursor/c.jsonl", "s3", "/p/shop", t - 30, "重构订单",
        done="[user] 重构订单模块\n\n[assistant] 先拆 service。", pending=[{"role": "assistant", "text": "service 拆完了，在改调用方。"}])
    s = (await ask(app))["sessions"][0]
    assert s["asked"] == "重构订单模块" and s["recent"].endswith("[assistant] service 拆完了，在改调用方。")


async def test_wrong_device_observation_does_not_generate_asked(app):
    """入库原文挂在另一台设备上：不能串给这台设备的会话，不能因此生成 asked。"""
    t = now()
    add(app, "cursor", "node:mac:/h/.cursor/wrong.jsonl", "s4", "/p/shop", t - 60, "别台的要求",
        done="[user] 别台的要求\n\n[assistant] 别台的回复。", obs_device="other")
    s = (await ask(app))["sessions"][0]
    assert "asked" not in s and s["recent"] == ""


async def test_window_and_freshness(app):
    t = now()
    add(app, "cursor", "node:mac:/h/.cursor/old.jsonl", "o1", "/p/old", t - 72 * 3600, "很久以前", pending=msgs("很久以前", ("say", "做完了。")))
    r = await ask(app)
    assert r["sessions"] == [] and r["tools"][0]["minutes_ago"] == 72 * 60  # 窗口里没有：仍说得出最近一次记录是什么时候
    assert "没有符合条件的会话" in r["note"]
    assert len((await ask(app, since_hours=100))["sessions"]) == 1


async def test_subsessions_count_toward_parent(app):
    t = now()
    add(app, "codex", "/h/.codex/p.jsonl", "p1", "/p/api", t - 3 * 3600, "拆任务", pending=msgs("拆任务", ("say", "派了两个子任务。")))
    add(app, "codex", "/h/.codex/k1.jsonl", "k1", "/p/api", t - 60, "子任务一", pending=msgs("子任务一", ("say", "在跑。")), parent="p1")
    add(app, "codex", "/h/.codex/k2.jsonl", "k2", "/p/api", t - 300, "子任务二", pending=msgs("子任务二", ("say", "完了。")), parent="p1")
    r = await ask(app)
    assert len(r["sessions"]) == 1  # 子会话不单独列
    s = r["sessions"][0]
    assert s["subsessions"] == 2 and s["minutes_ago"] == 1  # 最后活动取父子里最新的
    assert r["tools"][0]["minutes_ago"] == 1


async def test_secrets_are_masked_and_output_is_bounded(app):
    t = now()
    key = "sk-" + "a1B2c3D4" * 5
    for i in range(12):
        add(app, "cursor", f"node:mac:/h/.cursor/n{i}.jsonl", f"n{i}", f"/p/n{i}", t - 60 * i, f"任务 {i}",
            pending=msgs(f"任务 {i}，密钥是 {key}", *[("tool", "Bash") for _ in range(30)], ("say", "进展说明。" * 2000)))
    r = await ask(app)
    text = json.dumps(r, ensure_ascii=False)
    assert len(r["sessions"]) == 6 and key not in text and len(text) < 9500  # 默认 6 段；整个结果在工具结果的截断线以内
    assert len((await ask(app, limit=50))["sessions"]) == 12 and len(json.dumps(await ask(app, limit=50), ensure_ascii=False)) < 9500


async def test_limits_come_from_policy(app):
    t = now()
    for i in range(4):
        add(app, "cursor", f"node:mac:/h/.cursor/m{i}.jsonl", f"m{i}", f"/p/m{i}", t - 60 * i, f"任务 {i}", pending=msgs(f"任务 {i}", ("say", "好。")))
    o = app.cfg.data_dir / "design" / "policies" / "tools.toml"
    o.parent.mkdir(parents=True, exist_ok=True)
    o.write_text("[agent_sessions]\nlimit = 2\n")
    assert len((await ask(app))["sessions"]) == 2


async def test_read_switches_are_respected(app):
    t = now()
    add(app, "cursor", "node:mac:/h/.cursor/a.jsonl", "s1", "/p/shop", t - 60, "改结算页", pending=msgs("改结算页", ("say", "在改。")))
    add(app, "codex", "node:mac:/h/.codex/a.jsonl", "c1", "/p/api", t - 90, "加分页", pending=msgs("加分页", ("say", "在加。")))
    app.ingest.register_source("agent.cursor", platform="macos", origin_kind="agent_runtime")
    app.ingest.register_source("agent.codex", platform="macos", origin_kind="agent_runtime")
    app.ingest.set_switches("agent.cursor", read_enabled=False)  # 数据源页关掉一家
    r = await ask(app)
    assert [s["tool"] for s in r["sessions"]] == ["Codex"] and r["read_off"] == ["Cursor"] and "Cursor" in r["note"]
    assert [t["tool"] for t in r["tools"]] == ["Codex"]
    app.ingest.set_device_switch("agent.codex", "mac", False)  # 那台设备单独关
    r = await ask(app)
    assert r["sessions"] == [] and r["read_off"] == ["Codex", "Cursor"]
    app.modules.set("agent_ingest", False)  # 整个模块关掉
    r = await ask(app)
    assert r["read_off"] is True and r["sessions"] == [] and r["tools"] == []


async def test_reachable_through_the_context_tool(app):
    t = now()
    add(app, "cursor", "node:mac:/h/.cursor/a.jsonl", "s1", "/p/shop", t - 60, "改结算页", pending=msgs("改结算页", ("say", "在改。")))
    out = await app.tool_executor.exec_tool(new_id("call"), "context", {"action": "agent_sessions", "tool": "Cursor"}, ToolContext("main", turn_id="t-recent", origin=Origin.CHAT, allow=ALLOW_ALL), "recent-host")
    r = json.loads(unwrap_external(out["content"]))
    assert out["status"] == "ok" and r["category"] == "agent_sessions" and r["sessions"][0]["asked"] == "改结算页"


def test_proactive_delivery_turns_cannot_read_other_ai_sessions(app):
    """S-21：主动投递回合（delivery）读不到他用其他 AI 工具的会话；他自己在聊天里问仍可以。"""
    acts = app.tools.get("context").actions
    assert "delivery" not in acts["agent_sessions"].audiences and {"chat", "side"} <= acts["agent_sessions"].audiences
    assert "delivery" in acts["notifications"].audiences  # 通知有 ingest 开关兜底，不在本条范围
