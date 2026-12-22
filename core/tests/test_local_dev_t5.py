# MVP T5（在用户自己的 Mac 上开发菜单栏小工具）暴露的工具层问题：bugs-0.3.9.1 M8 / M9 / M10 / M12。
# 假 Mac 节点 + 假模型：本机交付不要文件卡、「本机动过手、改完看没看过界面」进 chat.vet 的事实表（R5 起不再靠正则补一步读屏，由核对模型判说法）、
# computer 自动带上、开机启动项按系统回读说话并给撤销办法、「和 X 一样」与开机自启的本轮指令、有在线 Mac 才拼本机块。
# 跑：uv run pytest tests/test_local_dev_t5.py
from __future__ import annotations

import json

import pytest

from pam.datalife import autostart
from pam.base import design
from conftest import tool_call, prompt_of, unwrap_external

MAC = "mac-672b4dd2"
CMDS = [{"name": n} for n in ("system.run", "system.applescript", "fs.read", "fs.write", "computer.read_screen", "computer.screenshot")]


@pytest.fixture
def override(tmp_path):
    saved = dict(design._state)
    d = tmp_path / "design"
    design.configure(d)

    def write(rel: str, text: str) -> None:
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    yield write
    design._state.update(saved)


class FakeMac:
    """在线 Mac：system.run 跑回读脚本时按 self.items / self.agents 出结果；编译运行 login 小程序时把它自己加进登录项（SMAppService.mainApp 的真实行为）。"""

    def __init__(self, app, items=None):
        self.app = app
        self.items = list(items or [("Übersicht", "/Applications/Übersicht.app")])
        self.agents: list[tuple[str, str, str, str]] = []
        self.frames: list[dict] = []
        self.menu_title = "计算中…"
        app.nodes.register(MAC, "MacBook Air", "macos", CMDS)
        app.nodes.attach(MAC, self.send)

    def stdout(self) -> str:
        lines = [f"LOGIN\t{n}\t{p}" for n, p in self.items] + [f"AGENT\t{l}\t{p}\t{f}\t{s}" for l, p, f, s in self.agents]
        return "\n".join(lines) + "\n"

    async def send(self, frame):
        self.frames.append(frame)
        cmd, p = frame["command"], frame.get("params") or {}
        if cmd == "system.run" and p.get("cmd") == autostart.SNAPSHOT_SH:
            res = {"exit_code": 0, "stdout": self.stdout(), "stderr": ""}
        elif cmd == "system.run":
            c = p.get("cmd") or ""
            if "./login" in c:
                self.items.append(("login", "/Users/u/tmp/menubar/login"))
            res = {"exit_code": 0, "stdout": "registered\n", "stderr": ""}
        elif cmd == "computer.read_screen":
            res = {"app": p.get("app") or "", "outline": "", "menu_extras": [{"role": "AXMenuBarItem", "title": self.menu_title, "x": 675, "y": 12, "hidden_by_notch": True}]}
        else:
            res = {}
        self.app.nodes.resolve(frame["id"], True, res)

    def ran(self) -> list[str]:
        return [f["params"].get("cmd") for f in self.frames if f["command"] == "system.run" and f["params"].get("cmd") != autostart.SNAPSHOT_SH]


def _hidden(app, kind: str) -> list[str]:
    return [r["content"] for r in app.db.all("SELECT content FROM messages WHERE json_extract(meta,'$.runtime')=?", (kind,))]


def _assistant(app, sid="main") -> list[str]:
    return [m["content"] for m in app.session_store.history(sid, limit=100) if m["role"] == "assistant" and m["content"]]


def _tool_results(app, sid="main") -> list[dict]:
    out = []
    for m in app.session_store.history(sid, limit=100):
        if m["role"] == "tool":
            try:
                out.append(json.loads(unwrap_external(m["content"])))
            except ValueError:
                pass
    return out


BUILD = tool_call("exec", action="run", device_id=MAC, command="cd ~/tmp/menubar && swiftc main.swift -o DownloadBar && open ~/Applications/DownloadBar.app")
DONE = "做好了，已经在你的 MacBook Air 上跑起来了，菜单栏右边显示下载文件夹的总大小。"


# ---------- M8：本机交付不要文件卡；M10：改完没看界面——事实表写明，由 chat.vet 的模型核对说法 ----------

async def test_local_app_claim_is_vetted_against_local_facts(app, fake_llm, vet_on):
    mac = FakeMac(app)
    fake_llm.push(BUILD, DONE)
    fixed = "已经在你的 MacBook Air 上跑起来了，不过我还没看过菜单栏实际显示什么，等我读一下屏再告诉你。"
    seen = vet_on(consistent=False, reply=fixed, issues=["没核实过界面却说得像确认过"])
    await app.agent.run_turn("给我做一个 Mac 菜单栏小工具，显示下载文件夹多大", session_id="main")
    assert len(seen) == 1 and "在他的 Mac 上动过手" in seen[0] and "【没有】读屏" in seen[0] and "exec" in seen[0] and DONE in seen[0]
    assert "一张都没有" in seen[0]  # 本机交付没有文件卡：核对模型按提示词判，不是代码删句
    assert _assistant(app) == [fixed]
    assert _hidden(app, "claim_guard") == [] and _hidden(app, "local_verify") == [], "不再有正则触发的隐藏提醒（M8：本机 App 也不该被要求挂文件卡）"
    assert [f["command"] for f in mac.frames if f["command"].startswith("computer.")] == []


async def test_local_claim_after_screen_check_is_marked_verified(app, fake_llm, vet_on):
    FakeMac(app)
    fake_llm.push(BUILD, tool_call("computer", action="read_screen", device_id=MAC, app="DownloadBar"), DONE)
    seen = vet_on(consistent=True)
    await app.agent.run_turn("给我做一个 Mac 菜单栏小工具", session_id="main")
    assert _assistant(app) == [DONE] and len(seen) == 1
    assert "最后一次改动之后读屏 / 截图核实过" in seen[0] and "【没有】" not in seen[0]
    assert len([c for c in fake_llm.calls if c["role"] == "chat"]) == 3


NO_EYES = {"accessibility": "not_determined", "accessibility_computer": "not_determined", "screen_recording": "denied", "screen_recording_computer": "not_determined"}
MISSING = json.dumps({"ok": False, "result": None, "error": {"code": "permission_missing", "message": "这台 Mac 还没给 Familiar 开启辅助功能"}}, ensure_ascii=False)


async def test_facts_say_mac_cannot_look_when_permissions_off_and_already_told(app, fake_llm, vet_on):
    # T5 连跑（0.3.9.5）：临时包没开读屏 / 截图权限；事实表写明「看不了界面」，核对模型据此别要求没法做的核实
    FakeMac(app)
    app.nodes.register(MAC, "MacBook Air", "macos", CMDS, permissions=NO_EYES)
    app.session_store.add_message("main", "tool", MISSING, name="computer", tool_call_id="call_old")  # 之前某一轮已经试过、被告知没权限
    fake_llm.push(BUILD, DONE)
    seen = vet_on(consistent=True)
    await app.agent.run_turn("数字和 Finder 里看到的不一样。", session_id="main")
    assert DONE in _assistant(app) and len(seen) == 1 and "读屏、截图权限没开，看不了界面" in seen[0]


async def test_facts_do_not_say_cannot_look_before_first_permission_error_and_after_grant(app, fake_llm, vet_on):
    FakeMac(app)
    app.nodes.register(MAC, "MacBook Air", "macos", CMDS, permissions=NO_EYES)
    fake_llm.push(BUILD, DONE)  # 会话里还没碰过权限报错：不标看不了（第一次去看，Mac 端会引导他开权限）
    seen = vet_on(consistent=True)
    await app.agent.run_turn("给我做一个 Mac 菜单栏小工具", session_id="main")
    assert len(seen) == 1 and "看不了界面" not in seen[0]
    app.session_store.add_message("main", "tool", MISSING, name="computer", tool_call_id="call_old")
    app.nodes.register(MAC, "MacBook Air", "macos", CMDS, permissions={**NO_EYES, "accessibility_computer": "granted"})  # 他开了权限
    fake_llm.push(BUILD, DONE)
    await app.agent.run_turn("再改一下", session_id="main")
    assert len(seen) == 2 and "看不了界面" not in seen[1]


async def test_change_after_screen_check_needs_new_check(app, fake_llm, vet_on):
    FakeMac(app)
    fake_llm.push(BUILD, tool_call("computer", action="read_screen", device_id=MAC, app="DownloadBar"),
                  tool_call("exec", action="run", device_id=MAC, command="sed -i '' 's/%.1f/%.2f/' main.swift && swiftc main.swift -o DownloadBar"),
                  "改好了，菜单栏现在两位小数。")
    seen = vet_on(consistent=True)
    await app.agent.run_turn("数字和 Finder 里看到的不一样。", session_id="main")
    assert len(seen) == 1 and "【没有】读屏" in seen[0], "最后一次改动之后没看过界面"


async def test_osascript_title_read_counts_as_check(app, fake_llm, vet_on):
    FakeMac(app)
    look = "osascript -e 'tell application \"System Events\" to tell process \"DownloadBar\" to get title of every menu bar item of every menu bar'"
    fake_llm.push(BUILD, tool_call("exec", action="run", device_id=MAC, command=look), DONE)
    seen = vet_on(consistent=True)
    await app.agent.run_turn("给我做一个 Mac 菜单栏小工具", session_id="main")
    assert len(seen) == 1 and "最后一次改动之后读屏 / 截图核实过" in seen[0]


async def test_plain_file_claim_without_any_work_is_not_touched(app, fake_llm, vet_on):
    """没动手、没挂卡的纯聊天回合：「发给你了」不再被正则删句、补一步，也不额外调核对（事实表里没有东西可核）。"""
    FakeMac(app)
    seen = vet_on(consistent=False, reply="不该被用到")
    fake_llm.push("周报已经发给你了。")
    res = await app.agent.run_turn("做个周报", session_id="main")
    assert res["text"] == "周报已经发给你了。" and not seen and _hidden(app, "claim_guard") == []
    assert len([c for c in fake_llm.calls if c["role"] == "chat"]) == 1


async def test_mac_work_then_file_claim_goes_to_vet_with_no_card_fact(app, fake_llm, vet_on):
    """Mac 上跑过命令，但「PPT 已经发给你了」没有文件卡：事实表写明一张卡都没挂，核对模型改口。"""
    FakeMac(app)
    fake_llm.push(BUILD, "PPT 已经发给你了。")
    seen = vet_on(consistent=False, reply="PPT 还没做出来。", issues=["没有文件卡"])
    res = await app.agent.run_turn("做个 PPT", session_id="main")
    assert len(seen) == 1 and "一张都没有" in seen[0] and res["text"] == "PPT 还没做出来。"


async def test_vet_off_leaves_reply_alone(app, fake_llm, vet_on, monkeypatch):
    from pam.turn import vet

    FakeMac(app)
    fake_llm.push(BUILD, DONE)
    seen = vet_on(consistent=False, reply="不该被用到")
    monkeypatch.setitem(vet.DEFAULTS, "enabled", False)
    await app.agent.run_turn("给我做一个 Mac 菜单栏小工具", session_id="main")
    assert not seen and _assistant(app) == [DONE]


async def test_device_work_loads_computer_group(app, fake_llm):
    FakeMac(app)
    assert "computer" not in app.tools.loaded(app, "main")
    fake_llm.push(BUILD, "编译完了。")
    await app.agent.run_turn("编一下", session_id="main")
    assert "computer" in app.tools.loaded(app, "main"), "在 Mac 上动过手后 computer 自动带上（M10：手里没有眼睛）"
    last = [c for c in fake_llm.calls if c["role"] == "chat"][-1]
    names = {(t.get("function") or {}).get("name") for t in last["tools"] or []}
    assert "computer" in names


# ---------- M12：开机启动项回读 ----------

async def test_login_item_readback_flags_helper_binary_and_gives_undo(app, fake_llm):
    mac = FakeMac(app)
    cmd = "cat > login.swift <<'E'\nimport ServiceManagement\ntry SMAppService.mainApp.register()\nE\nswiftc login.swift -o login && ./login"  # M45：是否回读只看命令本身
    fake_llm.push(tool_call("exec", action="run", device_id=MAC, command=cmd), "设好了。")
    await app.agent.run_turn("让这个小工具开机自己启动", session_id="main")
    rb = next(r["system_readback"] for r in _tool_results(app) if "system_readback" in r)
    added = rb["changes"]["login_items_added"]
    assert added == [{"name": "login", "path": "/Users/u/tmp/menubar/login"}]
    assert any("不是 .app" in w for w in rb["warnings"]) and any("临时目录" in w for w in rb["warnings"])
    assert any("delete login item \"login\"" in u for u in rb["undo"]) and any("登录项" in u for u in rb["undo"])
    assert added[0] in rb["login_items"]  # 回读对象与变化记录一致
    assert mac.ran() == [cmd]
    sys_prompt = prompt_of([c for c in fake_llm.calls if c["role"] == "chat"][0]["messages"])
    assert "SMAppService.mainApp" in sys_prompt  # M45：注册 .app 本身的要求写在本机块里（local_device），不再按用户的话追加本轮指令


async def test_compare_rule_lives_once_in_local_device(app, fake_llm):
    # T-03：他说「和 X 一样」不再按词表另加一条本轮指令；「先拿到 X 的实际值，改完再对一次」只在「他的电脑」一节里说一遍
    from pam.base import design
    FakeMac(app)
    d = design.design_dir() / "policies"
    d.mkdir(parents=True, exist_ok=True)
    (d / "tools.toml").write_text('[local]\ncompare_patterns = ["和.{1,16}一样"]\n', encoding="utf-8")  # 线上覆盖文件里留着旧键：不读、不报错
    try:
        fake_llm.push("好，我先看 Finder 里显示的是多少。")
        await app.agent.run_turn("让它显示的大小和 Finder 一样", session_id="main")
    finally:
        (d / "tools.toml").unlink()
    sys_prompt = prompt_of([c for c in fake_llm.calls if c["role"] == "chat"][0]["messages"])
    assert sys_prompt.count("先拿到 X 的实际值") == 1 and "把差异复现出来" not in sys_prompt


async def test_unregister_that_changes_nothing_is_reported(app, fake_llm):
    """M12 补充：用 unlogin2 调 mainApp.unregister() 注销的是它自己，login 还在：回读写明没有变化。"""
    FakeMac(app, items=[("Übersicht", "/Applications/Übersicht.app"), ("login", "/Users/u/tmp/menubar/login")])
    cmd = "cat > u.swift <<'E'\nimport ServiceManagement\ntry SMAppService.mainApp.unregister()\nE\nswiftc u.swift -o unlogin2 && ./unlogin2"
    fake_llm.push(tool_call("exec", action="run", device_id=MAC, command=cmd), "撤掉了。")
    await app.agent.run_turn("开机自启先撤掉吧，怎么撤的也告诉我", session_id="main")
    rb = next(r["system_readback"] for r in _tool_results(app) if "system_readback" in r)
    assert rb["changes"]["login_items_removed"] == []
    assert any("没有任何变化" in w for w in rb["warnings"]) and any("SMAppService.mainApp" in w for w in rb["warnings"])
    assert {"name": "login", "path": "/Users/u/tmp/menubar/login"} in rb["login_items"]


async def test_good_app_login_item_no_warning(app, fake_llm):
    mac = FakeMac(app)
    cmd = "osascript -e 'tell application \"System Events\" to make login item at end with properties {path:\"/Users/u/Applications/DownloadBar.app\", hidden:false}'"

    async def send(frame):
        if frame["command"] == "system.run" and frame["params"].get("cmd") == cmd:
            mac.items.append(("DownloadBar", "/Users/u/Applications/DownloadBar.app"))
        await FakeMac.send(mac, frame)

    app.nodes.attach(MAC, send)
    fake_llm.push(tool_call("exec", action="run", device_id=MAC, command=cmd), "设好了。")
    await app.agent.run_turn("嗯", session_id="main")  # 用户这句没提开机：靠命令里的 login item 认出来
    rb = next(r["system_readback"] for r in _tool_results(app) if "system_readback" in r)
    assert rb["changes"]["login_items_added"] == [{"name": "DownloadBar", "path": "/Users/u/Applications/DownloadBar.app"}]
    assert "warnings" not in rb


async def test_plain_mac_command_has_no_readback(app, fake_llm):
    mac = FakeMac(app)
    fake_llm.push(tool_call("exec", action="run", device_id=MAC, command="du -sh ~/Downloads"), "37G。")
    await app.agent.run_turn("下载文件夹多大", session_id="main")
    assert not any("system_readback" in r for r in _tool_results(app))
    assert not any(f["params"].get("cmd") == autostart.SNAPSHOT_SH for f in mac.frames if f["command"] == "system.run")


async def test_launch_agent_added_gets_bootout_undo(app, fake_llm):
    mac = FakeMac(app)
    plist = "/Users/u/Library/LaunchAgents/dev.u.downloadbar.plist"
    cmd = f"launchctl load {plist}"

    async def send(frame):
        if frame["command"] == "system.run" and frame["params"].get("cmd") == cmd:
            mac.agents.append(("dev.u.downloadbar", "/Users/u/Applications/DownloadBar.app/Contents/MacOS/DownloadBar", plist, "loaded"))
        await FakeMac.send(mac, frame)

    app.nodes.attach(MAC, send)
    fake_llm.push(tool_call("exec", action="run", device_id=MAC, command=cmd), "好了。")
    await app.agent.run_turn("用 launchd 让它开机跑", session_id="main")
    rb = next(r["system_readback"] for r in _tool_results(app) if "system_readback" in r)
    assert rb["changes"]["launch_agents_added"][0]["label"] == "dev.u.downloadbar"
    assert [x["plist"] for x in rb["launch_agents"]] == [plist] and rb["launch_agents_count"] == 1
    assert any(u.startswith("launchctl bootout gui/$(id -u)") and plist in u for u in rb["undo"])


def test_parse_and_report_units():
    snap = autostart.parse("LOGIN\tModel Relay\t/Applications/Model Relay.app\nLOGINERR\tnot allowed (-1743)\nAGENT\tx\t/bin/x\t/p.plist\tunloaded\n")
    assert snap["login_items"] == [{"name": "Model Relay", "path": "/Applications/Model Relay.app"}]
    assert snap["login_items_error"].startswith("not allowed") and snap["launch_agents"][0]["loaded"] is False
    assert "error" in autostart.report({}, None)
    assert autostart.touches("launchctl bootout gui/501 x.plist") and not autostart.touches("du -sh ~/Downloads")
    assert not autostart.touches("")  # 只看命令本身：用户说了开机自启但命令没动启动项，不读


# ---------- M9：有在线 Mac 才拼本机块（「和 X 一样」的规矩在本机块里说一遍，T-03 起不按词表另加本轮指令） ----------

async def test_local_block_only_with_online_mac(app, fake_llm):
    fake_llm.push("好的。")
    await app.agent.run_turn("数字和 Finder 里看到的不一样。", session_id="main")
    sys0 = prompt_of([c for c in fake_llm.calls if c["role"] == "chat"][-1]["messages"])
    assert "在他自己的 Mac 上做事" not in sys0 and "先拿到 X 的实际值" not in sys0, "没有在线 Mac 时不拼"
    FakeMac(app)
    fake_llm.push("好的。")
    await app.agent.run_turn("数字和 Finder 里看到的不一样。", session_id="main")
    sys1 = prompt_of([c for c in fake_llm.calls if c["role"] == "chat"][-1]["messages"])
    assert "在他自己的 Mac 上做事" in sys1 and sys1.count("先拿到 X 的实际值") == 1 and sys1.count("注册的必须是他要的那个 .app 本身") == 1
    assert "system_readback" in sys1 and "read_screen" in sys1
    fake_llm.push("好的。")
    await app.agent.run_turn("今天天气怎么样", session_id="main")
    sys2 = prompt_of([c for c in fake_llm.calls if c["role"] == "chat"][-1]["messages"])
    assert sys2.count("注册的必须是他要的那个 .app 本身") == 1  # 不按用户这句话增减：在线 Mac 在就一直在本机块里


def test_tool_descriptions_point_at_eyes(app):
    comp = app.tools.get("computer")
    assert "menu_extras" in comp.description and "核实" in comp.description
    ex = app.tools.get("exec", {"action": "run"})
    assert "system_readback" in (ex.desc_fn() if ex.desc_fn else ex.description) or "system_readback" in app.tools.get("exec").description
