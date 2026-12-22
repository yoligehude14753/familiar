# MVP T5（电脑本机）的三个工具卡点（0.3.9.6）：
# 1. 系统授权框在等人点：Mac 节点立刻回 permission_missing + 一句人话，exec.run 的结果里原样带给模型（Mac 端的识别在 macos/scripts/test_automation_gate.sh）；
# 2. file / exec 没给 device_id 时落在哪：选路层 venue.aim 定——这一轮的事在他的电脑上做就落在那台 Mac，不落到 Core 主机；
# 3. 看设备上的图片：file.read 带 device_id 读图片，取回工作区、交给能看图的模型，结果里是它看到的内容。
# 假 Mac 节点 + 假模型。跑：uv run pytest tests/test_device_ux_0396.py
from __future__ import annotations

import base64
import json
import time
from types import SimpleNamespace

import pytest

from pam.turn import venue
from pam.model import vision_route
from pam.conf.config import QWEN
from conftest import tool_call

MAC = "mac-a7389a55"
CMDS = [{"name": n} for n in ("system.run", "system.applescript", "fs.read", "fs.write", "computer.screenshot")]
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")  # 1×1
WAITING = "这台 Mac 上弹出了系统授权框「Familiar 想控制 System Events」，在等人点。请在电脑上点「允许」，点完告诉我再重跑；这条命令还没有执行。"


class FakeMac:
    """在线 Mac：system.run 回 stdout=on-mac；fs.read 按 self.files 回文本或 base64；self.consent 时 system.run 回「在等授权框」。"""

    def __init__(self, app, node_id=MAC):
        self.app, self.node_id = app, node_id
        self.frames: list[dict] = []
        self.files: dict[str, bytes | str] = {}
        self.consent = False
        app.nodes.register(node_id, "MacBook Air", "macos", CMDS)
        app.nodes.attach(node_id, self.send)

    async def send(self, frame):
        self.frames.append(frame)
        cmd, p = frame["command"], frame.get("params") or {}
        if cmd in ("system.run", "system.applescript") and self.consent:
            return self.app.nodes.resolve(frame["id"], False, error={"code": "permission_missing", "message": WAITING})
        if cmd == "system.run":
            return self.app.nodes.resolve(frame["id"], True, {"exit_code": 0, "stdout": "on-mac\n", "stderr": ""})
        if cmd == "system.applescript":
            return self.app.nodes.resolve(frame["id"], True, {"exit_code": 0, "output": "ok", "stderr": ""})
        if cmd == "fs.read":
            data = self.files.get(p.get("path"))
            if data is None:
                return self.app.nodes.resolve(frame["id"], False, error={"code": "failed", "message": f"找不到 {p.get('path')}。"})
            if isinstance(data, str):
                return self.app.nodes.resolve(frame["id"], True, {"text": data, "bytes": len(data)})
            return self.app.nodes.resolve(frame["id"], True, {"base64": base64.b64encode(data).decode(), "bytes": len(data)})
        self.app.nodes.resolve(frame["id"], True, {})

    def ran(self) -> list[str]:
        return [f["params"].get("cmd") or f["params"].get("script") for f in self.frames if f["command"].startswith("system.")]


def _tool_results(app, sid="main") -> list[dict]:
    out = []
    for m in app.session_store.history(sid, limit=100):
        if m["role"] == "tool":
            text = m["content"]
            if text.startswith("<<<"):  # 外部内容标记：去掉首尾标记行和来源行
                text = text.split("\n", 2)[2].rsplit("\n", 1)[0]
            try:
                out.append(json.loads(text))
            except ValueError:
                pass
    return out


def _tool_texts(app, sid="main") -> list[str]:
    return [m["content"] for m in app.session_store.history(sid, limit=100) if m["role"] == "tool"]


def _ctx(calls=None):
    return SimpleNamespace(turn={"calls": calls or []})


def _used(node_id=MAC):
    """这一轮模型已经在那台 Mac 上跑过命令（aim 唯一还认的「这一轮在哪台 Mac 上干活」）。"""
    return [{"name": "exec.run", "status": "ok", "args": {"command": "pwd", "device_id": node_id}}]


@pytest.fixture
def sees(monkeypatch):
    """模型来源报了能收图。"""
    vision_route._CAPS.clear()

    async def models(app, prov):
        return [{"id": QWEN, "architecture": {"input_modalities": ["text", "image"]}}]

    monkeypatch.setattr(vision_route, "_list_models", models)
    yield
    vision_route._CAPS.clear()


@pytest.fixture
def blind(monkeypatch):
    vision_route._CAPS.clear()

    async def models(app, prov):
        return [{"id": QWEN, "architecture": {"input_modalities": ["text"]}}]

    monkeypatch.setattr(vision_route, "_list_models", models)
    yield
    vision_route._CAPS.clear()


# ---------- 2. 没给 device_id 时落在哪（venue.aim） ----------

def test_aim_follows_the_mac_the_model_is_already_working_on(app):
    FakeMac(app)
    got = venue.aim(app, _ctx(_used()), "exec.run", {"action": "run", "command": "ls ~/Downloads"})
    assert got["device_id"] == MAC
    assert venue.aim(app, _ctx(_used()), "file.read", {"path": "~/DownloadsBar/main.swift"})["device_id"] == MAC
    assert venue.aim(app, _ctx(_used()), "file.write", {"path": "/Users/u/Documents/a.txt", "content": "x"})["device_id"] == MAC


def test_aim_leaves_workspace_when_nothing_points_at_a_mac(app):
    FakeMac(app)
    a = {"action": "run", "command": "python3 make.py"}
    assert venue.aim(app, _ctx(), "exec.run", a) == a, "这一轮没在 Mac 上干过活：照旧是工作区（要在 Mac 上做，模型自己写 device_id，设备事实里给了 id）"


def test_aim_follows_the_mac_already_used_this_turn(app):
    FakeMac(app)
    calls = [{"name": "exec.run", "status": "ok", "args": {"command": "ls", "device_id": MAC}}]
    assert venue.aim(app, _ctx(calls=calls), "exec.run", {"command": "find / -name x"})["device_id"] == MAC
    failed = [{"name": "exec.run", "status": "error", "args": {"command": "ls", "device_id": MAC}}]
    assert "device_id" not in venue.aim(app, _ctx(calls=failed), "exec.run", {"command": "ls"})
    other = [{"name": "computer", "status": "ok", "args": {"action": "screenshot", "device_id": MAC}}]
    assert "device_id" not in venue.aim(app, _ctx(calls=other), "exec.run", {"command": "ls"})


def test_aim_workspace_paths_stay_in_workspace(app):
    FakeMac(app)
    ctx = _ctx(_used())
    for path in ("memory/2026-11-11.md", "outputs/a.png", str(app.ws.root / "outputs" / "a.md")):
        assert "device_id" not in venue.aim(app, ctx, "file.read", {"path": path}), path
    assert "device_id" not in venue.aim(app, ctx, "file.write", {"path": "tmp/make.py", "content": "x"})


def test_aim_explicit_choice_wins(app):
    FakeMac(app)
    ctx = _ctx(_used())
    assert venue.aim(app, ctx, "exec.run", {"command": "ls", "device_id": "workspace"}) == {"command": "ls"}, "点名工作区"
    assert venue.aim(app, ctx, "exec.run", {"command": "ls", "device_id": "mac-other"})["device_id"] == "mac-other"
    a = {"action": "screenshot"}
    assert venue.aim(app, ctx, "computer", a) is a, "别的工具不动"


def test_aim_applescript_goes_to_the_online_mac(app):
    a = {"command": 'tell application "Finder" to activate', "lang": "applescript"}
    assert venue.aim(app, _ctx(), "exec.run", a) == a, "没有 Mac：不补，工具照旧报只能在 Mac 上跑"
    FakeMac(app)
    assert venue.aim(app, _ctx(), "exec.run", a)["device_id"] == MAC, "只有一台电脑在线：就是它"
    app.nodes.detach(MAC)
    assert venue.aim(app, _ctx(), "exec.run", a) == a
    assert "device_id" not in venue.aim(app, _ctx(_used()), "exec.run", {"command": "ls"}), "那台 Mac 掉线了不往上发"


async def test_exec_without_device_id_runs_on_the_mac_in_use(app, fake_llm):
    mac = FakeMac(app)
    fake_llm.push(tool_call("exec", action="run", device_id=MAC, command="ls ~/Downloads"),
                  tool_call("exec", action="run", command="find / -name 'upl_*' | head -3"),
                  tool_call("exec", action="run", device_id="workspace", command="echo in-workspace"),
                  "查完了。")
    await app.agent.run_turn("下载文件夹里的视频各截一张，拼成一张总览图放桌面。", session_id="main")
    assert mac.ran() == ["ls ~/Downloads", "find / -name 'upl_*' | head -3"], "漏写 device_id 的那条也落在这台 Mac，不在 Core 主机上跑"
    res = _tool_results(app)
    assert res[1]["device_id"] == MAC and res[1]["stdout"] == "on-mac\n"
    assert "device_id" not in res[2] and "in-workspace" in json.dumps(res[2], ensure_ascii=False), "点名工作区的在工作区跑"


async def test_exec_without_device_id_is_not_guessed_from_his_words(app, fake_llm):
    """R4：不再按「他说的是电脑上的事」替模型补 device_id——模型漏写就是在工作区跑；电脑在线、device_id 是多少写在本轮指令的设备事实里，模型自己带。"""
    mac = FakeMac(app)
    fake_llm.push(tool_call("exec", action="run", command="ls ~/Desktop"), tool_call("exec", action="run", device_id=MAC, command="ls ~/Desktop"), "桌面上有这些。")
    await app.agent.run_turn("看看我电脑上的桌面有哪些文件", session_id="main")
    assert mac.ran() == ["ls ~/Desktop"], "只有带了 device_id 的那条在 Mac 上跑"
    assert f"device_id={MAC}" in str(fake_llm.calls[0]["messages"])


async def test_exec_without_device_id_stays_in_workspace_otherwise(app, fake_llm):
    mac = FakeMac(app)
    fake_llm.push(tool_call("exec", action="run", command="echo in-workspace"), "好了。")
    await app.agent.run_turn("算一下 1+1", session_id="main")
    assert mac.ran() == []
    assert "in-workspace" in json.dumps(_tool_results(app)[0], ensure_ascii=False)


# ---------- 1. 系统授权框在等人点：结果里直接带那句话 ----------

async def test_consent_prompt_message_reaches_the_model(app, fake_llm):
    mac = FakeMac(app)
    mac.consent = True
    cmd = "osascript -e 'tell application \"System Events\" to get name of every process'"
    fake_llm.push(tool_call("exec", action="run", device_id=MAC, command=cmd), "电脑上弹了授权框，请点一下「允许」，点好告诉我。")
    t0 = time.monotonic()
    await app.agent.run_turn("看看我电脑上的菜单栏显示了什么", session_id="main")
    assert time.monotonic() - t0 < 10
    res = _tool_results(app)[0]
    assert res["error"] == WAITING and res["code"] == "permission_missing"
    tool_msgs = [m for m in fake_llm.calls[-1]["messages"] if m.get("role") == "tool"]
    assert any("授权框" in str(m.get("content")) and "允许" in str(m.get("content")) for m in tool_msgs), "模型下一步看到的工具结果里有这句话"
    assert mac.ran() == [cmd], "没有重发"


def test_prompts_tell_how_to_handle_consent_and_images(app):
    from pam import prompts

    block = prompts.render("blocks/shared/local_device")
    assert "授权框" in block and "不要自己重发" in block
    assert "file.read 带 device_id" in block and "device_id=workspace" in block
    tool = app.tools.get("file", {"action": "read"})
    assert "question" in tool.parameters["properties"] and "看图" in tool.description


# ---------- 3. 看设备上的图片 ----------

async def test_file_read_looks_at_an_image_on_the_mac(app, fake_llm, sees):
    mac = FakeMac(app)
    mac.files["/Users/u/Desktop/overview.png"] = PNG
    fake_llm.push(tool_call("file", action="read", device_id=MAC, path="/Users/u/Desktop/overview.png", question="拼了几个视频？"),
                  "一张 3×7 的视频缩略图总览，共 21 格，每格下面有文件名。", "总览图里拼了 21 个视频。")
    await app.agent.run_turn("看看桌面那张总览图拼了几个", session_id="main")
    assert [f["command"] for f in mac.frames] == ["fs.read"], "一次读取，不绕 fs.upload"
    res = _tool_results(app)[0]
    assert res["seen"].startswith("一张 3×7") and res["device_id"] == MAC and res["device_path"] == "/Users/u/Desktop/overview.png"
    assert res["path"] == f"from-devices/{MAC}/overview.png" and (res["width"], res["height"]) == (1, 1)
    assert app.ws.path(res["path"]).read_bytes() == PNG, "图存进工作区，widget.image 可以直接用这个 path"
    look = next(c for c in fake_llm.calls if c["role"] == "subagent")
    parts = look["messages"][-1]["content"]
    assert parts[0]["text"] == "拼了几个视频？" and parts[1]["image_url"]["url"].startswith("data:image/")
    assert "base64" not in json.dumps(res), "图片字节不进主模型上下文"
    assert _tool_texts(app)[0].startswith("<<<外部内容") and "来源：文件" in _tool_texts(app)[0], "图里的字可能是别人写的：按外部内容包（policies/safety.toml external_paths）"


async def test_file_read_image_without_vision_model_says_so(app, fake_llm, blind):
    mac = FakeMac(app)
    mac.files["/Users/u/Desktop/shot.jpg"] = PNG
    fake_llm.push(tool_call("file", action="read", device_id=MAC, path="/Users/u/Desktop/shot.jpg"), "图取回来了，但我现在看不了图里的内容。")
    await app.agent.run_turn("看看 /Users/u/Desktop/shot.jpg", session_id="main")
    res = _tool_results(app)[0]
    assert "seen" not in res and "没有能看图的模型" in res["unseen"] and "不要描述" in res["note"]
    assert app.ws.path(res["path"]).exists()
    assert not [c for c in fake_llm.calls if c["role"] == "subagent"]


async def test_file_read_looks_at_a_workspace_image(app, fake_llm, sees):
    shot = app.ws.path("computer/shots/a.png")
    shot.parent.mkdir(parents=True, exist_ok=True)
    shot.write_bytes(PNG)
    fake_llm.push(tool_call("file", action="read", path="computer/shots/a.png"), "菜单栏右侧显示「37.6 GB」。", "菜单栏现在显示 37.6 GB。")
    await app.agent.run_turn("截图里菜单栏显示多少", session_id="main")
    res = _tool_results(app)[0]
    assert res["seen"] == "菜单栏右侧显示「37.6 GB」。" and res["path"] == "computer/shots/a.png" and "device_id" not in res


async def test_file_read_on_mac_text_and_missing_unchanged(app, fake_llm):
    mac = FakeMac(app)
    mac.files["/Users/u/Documents/a.txt"] = "第一行\n第二行"
    fake_llm.push(tool_call("file", action="read", device_id=MAC, path="/Users/u/Documents/a.txt"),
                  tool_call("file", action="read", device_id=MAC, path="/Users/u/Documents/nope.png"), "读完了。")
    await app.agent.run_turn("读一下我电脑上的 a.txt", session_id="main")
    res = _tool_results(app)
    assert res[0]["content"] == "第一行\n第二行" and res[0]["device_id"] == MAC
    assert "找不到" in res[1]["error"]
