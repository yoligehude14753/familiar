# 同一 agent.* 被多台不同平台的设备上报时，ingest_sources 只有一个 platform（最后同步的那台会改写它）；
# sources.list 必须稳定带出 devices 里每台设备各自的 platform，端上才能按设备所属平台稳定分组，不在 Mac / Windows 间乱跳。
from __future__ import annotations

import asyncio

from pam.entry.rpc import Rpc


def test_agent_source_keeps_each_device_platform_when_last_reporter_flips(app):
    app.nodes.register("mac1", "MacBook", "macos", [])
    app.nodes.register("ll", "ll", "windows", [])
    app.ingest.register_source("agent.workbuddy", platform="macos", origin_kind="agent_runtime")
    app.ingest.put_observations("agent.workbuddy", [{"kind": "agent.transcript", "text": "mac"}], device_id="mac1")
    # 另一台 Windows 上报同一来源（remote.py 会按上报设备登记，改写 ingest_sources.platform）。
    app.ingest.register_source("agent.workbuddy", platform="windows", origin_kind="agent_runtime")
    app.ingest.put_observations("agent.workbuddy", [{"kind": "agent.transcript", "text": "win"}], device_id="ll")

    async def check():
        r = Rpc(app, background=lambda c: None)
        page = await r.call("sources.list", {"include_agent_ingest": True})
        row = next(s for s in page["sources"] if s["source"] == "agent.workbuddy")
        assert row["label"] == "WorkBuddy 会话"
        assert app.first_screen.label("agent.workbuddy") == "WorkBuddy 会话"
        assert {d["device_id"]: (d["name"], d["platform"]) for d in row["devices"]} == {
            "mac1": ("MacBook", "macos"), "ll": ("ll", "windows"),
        }
        # 再被 Mac 同步一次：单值 platform 跟着换，但 devices 里两台设备的平台仍然各自稳定。
        app.ingest.register_source("agent.workbuddy", platform="macos", origin_kind="agent_runtime")
        again = await r.call("sources.list", {"include_agent_ingest": True})
        row = next(s for s in again["sources"] if s["source"] == "agent.workbuddy")
        assert {d["device_id"]: d["platform"] for d in row["devices"]} == {"mac1": "macos", "ll": "windows"}

    asyncio.run(check())


def test_windows_device_without_node_row_uses_remote_platform_and_registered_name(app):
    """Windows Electron 节点不写 nodes 表：sources.list 设备行的 platform 回落 agent_ingest.remote，
    名字回落 devices 表已登记的 display_name（非空且不等于 device_id），不再显示 platform="" / 未命名设备。"""
    import json

    source = "agent.workbuddy"
    device_id = "win-85bcace1f80b"
    app.ingest.register_source(source, platform="windows", origin_kind="agent_runtime")
    app.ingest.put_observations(source, [{"kind": "agent.transcript", "text": "win"}], device_id=device_id)
    with app.db.write() as conn:
        conn.execute(
            "INSERT INTO devices(node_id,platform,device_family,display_name,last_seen_at,created_at) VALUES(?,?,?,?,?,?)",
            (device_id, "web", "windows", "LL", 0, 0),
        )
    app.db.kv_set("agent_ingest.devices", json.dumps({device_id: {"platform": "windows"}}))

    devices = app.ingest.devices(source)
    assert [(d["device_id"], d["name"], d["platform"]) for d in devices] == [(device_id, "LL", "windows")]
