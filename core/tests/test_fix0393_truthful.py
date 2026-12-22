# bugs-0.3.9.1 Mac 第二轮 M15：后台命令已经发到 Mac、用户随即关掉 App，Mac 上照样跑完了（bg-done.txt 21:50:19 写出），
# 同一轮里 Familiar 却断言「没做成、文件没有写入」，把同一条命令又发了一遍，还说「等你连上我再跑一遍」，这句结论又被记忆整理记成事实。
# 线上那一轮：exec.run 21:49:28 发出 → 21:49:34「节点连接已断开，invoke 未完成」→ 重发（不在线被拒）→ device.state 离线 → 「没做成」。
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json

import pytest

from pam.mesh.nodes import NodeError, UNKNOWN
from pam.turn import outcome, vet
from pam.base.tool_api import ToolContext

from conftest import tool_call

CMD = "sleep 50 && date > ~/.cache/pamsmoke/bg-done.txt"


def _mac(app, frames: list, *, drop: bool = True, reply=None):
    """登记一台 Mac；drop=True：命令帧发出后连接立即断开（用户关了 App），不回结果。"""
    app.nodes.register("mac1", "我的 Mac", "macos", [{"name": "fs.read"}, {"name": "fs.write"}, {"name": "system.run"}])

    async def send(frame):
        frames.append(frame)
        if drop:
            asyncio.get_running_loop().call_soon(app.nodes.detach, "mac1", send)
        else:
            app.nodes.resolve(frame["id"], True, (reply or {}).get(frame["command"], {}))

    app.nodes.attach("mac1", send)
    return send


def _tool_rows(app, sid="main"):
    return [r for r in app.session_store.history(sid) if r["role"] == "tool"]


async def test_disconnect_after_send_is_unknown_not_failed(app):
    frames: list = []
    _mac(app, frames)
    tool = app.tools.get("exec.run", {})
    r = await tool.handler(app, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"command": CMD, "device_id": "mac1"})
    assert len(frames) == 1  # 已经发到设备上
    assert r["outcome"] == UNKNOWN and "结果未知" in r["error"] and "不要说没做成" in r["note"] and r["device_id"] == "mac1"
    # 没发出去（不在线）照旧是普通失败：可以重试
    r2 = await tool.handler(app, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"command": CMD, "device_id": "mac1"})
    assert "不在线" in r2["error"] and "outcome" not in r2


async def test_timeout_is_unknown(app):
    app.nodes.register("mac1", "我的 Mac", "macos", [{"name": "system.run", "timeout_ms": 50}])

    async def send(frame):
        pass  # 收下不回

    app.nodes.attach("mac1", send)
    with pytest.raises(NodeError) as ei:
        await app.nodes.invoke("mac1", "system.run", {"cmd": "x"})
    assert ei.value.outcome == UNKNOWN and ei.value.as_result()["outcome"] == UNKNOWN


async def test_turn_reports_unknown_and_does_not_resend(app, fake_llm, vet_on):
    """线上那一轮按原样回放：模型重发同一条命令、断言没做成并提议重跑。R5：不再用正则找「没做成 / 再跑一遍」；
    事实表写明有结果未知的命令，核对模型判不一致、整条改成「结果还没确认」。"""
    frames: list = []
    _mac(app, frames)
    later: list = []

    def resend(messages, role, tools):  # 重发前 Mac 已经又连上了：没拦的话这次真会再做一遍
        _mac(app, later, drop=False, reply={"system.run": {"stdout": "", "exit_code": 0}})
        return tool_call("exec.run", command=CMD, device_id="mac1")

    fake_llm.push(tool_call("exec.run", command=CMD, device_id="mac1"), resend,
                  "没做成：这台 Mac 断开了连接，文件没有写入。等你把 Mac 重新连上，我再跑一遍。")
    seen = vet_on(consistent=False, issues=["结果未知却断言没做成、要重跑"],
                  reply="命令已经发到 Mac 上了，只是还没收到结果，所以写没写进去还不确定。等 Mac 连上我先看一下文件再告诉你，不会直接重跑。")
    res = await app.agent.run_turn("在 Mac 上先 sleep 50 再把 date 写进 bg-done.txt", session_id="main")
    assert res["status"] == "done"
    assert len(frames) == 1 and later == []  # 第二次没有再发到设备
    tools = _tool_rows(app)
    assert json.loads(tools[0]["meta"])["outcome"] == UNKNOWN and "可能已经做完" in tools[0]["content"]
    assert "没有再发" in tools[1]["content"]
    assert len(seen) == 1 and "结果未知的设备命令" in seen[0] and "exec.run" in seen[0] and "没做成：这台 Mac 断开了连接" in seen[0]
    assert not app.db.all("SELECT content FROM messages WHERE meta LIKE '%\"runtime\": \"outcome_guard\"%'")  # 不再有正则触发的提醒
    said = "\n".join(r["content"] for r in app.session_store.history("main") if r["role"] == "assistant" and r["content"])
    assert "没做成" not in said and "再跑一遍" not in said and "还不确定" in said
    # 这一轮的助手消息不进记忆整理窗口：它对结果的说法没有工具记录撑着
    marked = app.db.all("SELECT message_id FROM messages WHERE role='assistant' AND meta LIKE '%outcome_unknown%'")
    assert marked
    rows, _, _ = app.memory.window()
    assert not {r["message_id"] for r in rows} & {m["message_id"] for m in marked}
    assert any(r["role"] == "user" for r in rows)


async def test_verified_on_device_then_honest_failure_is_kept(app, fake_llm, vet_on):
    """设备回来后模型先在设备上读了文件（核实了），照核实结果说没写入：事实表里没有未核实的登记，核对一致就不动。"""
    path = "~/Documents/pamsmoke/bg-done.txt"  # 核实步骤必须在节点允许读取的目录内。
    frames: list = []
    _mac(app, frames)

    def check(messages, role, tools):
        _mac(app, frames, drop=False, reply={"fs.read": {"text": ""}})
        return tool_call("file.read", path=path, device_id="mac1")

    fake_llm.push(tool_call("exec.run", command=f"sleep 50 && date > {path}", device_id="mac1"), check, "看过了，文件是空的，date 没有写入。")
    seen = vet_on(consistent=True)
    await app.agent.run_turn("写 bg-done.txt", session_id="main")
    assert any(f.get("command") == "fs.read" and f["params"]["path"] == path for f in frames)
    assert len(seen) == 1 and "结果未知的设备命令" not in seen[0]  # 设备带回了结果：登记清掉了（outcome.verified）
    assert any("没有写入" in (r["content"] or "") for r in app.session_store.history("main") if r["role"] == "assistant")


async def test_offline_state_is_not_verification(app, fake_llm, vet_on):
    """device.state 离线也返回 ok，不算核实：事实表里登记还在，核对模型据此改口。"""
    frames: list = []
    _mac(app, frames)
    fake_llm.push(tool_call("exec.run", command=CMD, device_id="mac1"), tool_call("device.state", node_id="mac1"), "没做成，文件没有写入。")
    seen = vet_on(consistent=False, reply="命令已经发出，结果还没确认。")
    await app.agent.run_turn("写 bg-done.txt", session_id="main")
    assert len(seen) == 1 and "结果未知的设备命令" in seen[0]
    assert any("还没确认" in (r["content"] or "") for r in app.session_store.history("main") if r["role"] == "assistant")


async def test_no_unknown_no_unknown_marker(app, fake_llm, vet_on):
    """普通失败（没发出去）：事实表写失败、没有结果未知的登记；核对一致，不打 outcome_unknown：照实说没做成是对的。"""
    app.nodes.register("mac1", "我的 Mac", "macos", [{"name": "system.run"}])  # 不在线
    fake_llm.push(tool_call("exec.run", command=CMD, device_id="mac1"), "没做成：这台 Mac 现在不在线。")
    seen = vet_on(consistent=True)
    await app.agent.run_turn("写 bg-done.txt", session_id="main")
    assert len(seen) == 1 and "失败：" in seen[0] and "结果未知的设备命令" not in seen[0]
    assert "不在线" in _tool_rows(app)[0]["content"]
    assert not app.db.all("SELECT 1 FROM approvals WHERE tool='exec.outside_workspace'")
    assert not app.db.all("SELECT 1 FROM messages WHERE meta LIKE '%outcome_unknown%'")


def test_outcome_claim_regex_is_gone_and_facts_list_unknown_calls():
    assert not hasattr(outcome, "claims") and not hasattr(outcome, "CLAIMS")
    unknown_call = {"name": "exec.run", "args": {"device_id": "mac1"}, "status": "error", "outcome": UNKNOWN, "_device": "mac1",
                    "content": json.dumps({"error": "节点连接已断开", "outcome": UNKNOWN}, ensure_ascii=False)}
    ok = {"name": "exec.run", "args": {}, "status": "ok", "content": "{}"}
    assert vet.call_status(unknown_call) == ("unknown", "") and vet.call_status(ok) == ("ok", "")
    blocked = {"name": "exec.run", "args": {}, "status": "error", "content": json.dumps({"error": "不执行", "not_run": True})}
    assert vet.call_status(blocked)[0] == "not_run"
    facts = vet.build_facts([unknown_call, blocked], [], acting=lambda n: True, unknown=[{"name": "exec.run", "device": "mac1"}])
    assert facts["unknown"] == [{"name": "exec.run", "device": "mac1"}] and vet.needed(facts)
    text = vet.render(facts)
    assert "结果未知的设备命令" in text and "结果未知" in text and "没有执行" in text


# ---------- M14：模型页「未开启」对分享页「已连接」；合计 16.4 万对唯一接收方 10.3 万 ----------
async def test_share_listing_status_and_removed_usage(app, monkeypatch):
    app.modules.set("compute_share", True)
    svc = app.compute_share
    monkeypatch.setattr(svc, "model_ready", lambda: True)  # 测试 app 没配模型后端
    s = svc.create("", {"total_tokens": 1_000_000})
    keep = svc.store.redeem(s["share_id"], "dev-aaaanortsj")
    gone = svc.store.redeem(s["share_id"], "dev-bbbb3t7ace")
    svc.store.add_usage(keep, 100_000, 2_692)
    svc.store.add_usage(gone, 60_000, 819)
    svc.kick(s["share_id"], gone)
    u = svc.usage(s["share_id"])
    shown = [m for m in u["member_usage"] if not m["kicked_at"]]
    assert u["total_tokens"] == 163_511 and sum(m["total_tokens"] for m in shown) == 102_692
    assert u["removed"] == {"members": 1, "today_tokens": 60_819, "total_tokens": 60_819}
    assert sum(m["total_tokens"] for m in shown) + u["removed"]["total_tokens"] == u["total_tokens"]
    assert u["members"] == 1
    # 状态：入口和分享页同一个来源
    relay_on = {"configured": True, "connected": True}
    assert svc.state_of([{**u, "status": "revoked"}], relay_on) == {"state": "idle", "active_shares": 0, "today_tokens": 163_511}
    assert svc.state_of([u], relay_on) == {"state": "active", "active_shares": 1, "today_tokens": 163_511}
    assert svc.state_of([u], {"configured": True, "connected": False})["state"] == "offline"
    assert svc.state_of([u], {"configured": False, "connected": False})["state"] == "no_relay"
    listing = svc.listing()
    assert listing["status"]["state"] in ("no_relay", "offline", "idle", "active") and listing["shares"][0]["removed"]["members"] == 1
