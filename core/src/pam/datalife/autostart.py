# 用户 Mac 上的开机启动项回读（bugs-0.3.9.1 M12）：exec.run 在 Mac 上动登录项 / LaunchAgents 时（只看命令本身认不认得出），
# 执行前后各从系统里读一次实际注册的对象，把增减、可疑之处和撤销办法放进工具结果（system_readback）。
# 只看 SMAppService.register() 的返回值会把"注册了调用进程自己"当成功；这里按系统列表说话。规则见 policies/tools.toml [local]。
# 用法：touches(command) -> bool；await snapshot(call, nid) -> dict | None；report(before, after, command, lang) -> dict
from __future__ import annotations

import re
from typing import Awaitable, Callable

from ..base import design

# zsh 下 glob 不匹配会报错退出，先开 nullglob；登录项读不到（没给自动化权限）时输出 LOGINERR 行，不让整段失败
SNAPSHOT_SH = r"""setopt null_glob 2>/dev/null || shopt -s nullglob 2>/dev/null
if o=$(/usr/bin/osascript -e 'set o to ""' -e 'tell application "System Events"' -e 'repeat with i in (every login item)' -e 'set o to o & "LOGIN" & tab & (name of i) & tab & (path of i) & linefeed' -e 'end repeat' -e 'end tell' -e 'return o' 2>&1); then printf '%s\n' "$o"; else printf 'LOGINERR\t%s\n' "$(printf '%s' "$o" | tr '\n' ' ')"; fi
for f in "$HOME"/Library/LaunchAgents/*.plist; do
  l=$(/usr/libexec/PlistBuddy -c 'Print :Label' "$f" 2>/dev/null)
  p=$(/usr/libexec/PlistBuddy -c 'Print :Program' "$f" 2>/dev/null || /usr/libexec/PlistBuddy -c 'Print :ProgramArguments:0' "$f" 2>/dev/null)
  if [ -n "$l" ] && launchctl list "$l" >/dev/null 2>&1; then s=loaded; else s=unloaded; fi
  printf 'AGENT\t%s\t%s\t%s\t%s\n' "$l" "$p" "$f" "$s"
done"""

Call = Callable[[str, str, dict], Awaitable[tuple[dict | None, dict | None]]]


def _pol() -> dict:
    return design.policy("tools")


def _any(pats: list, text: str) -> bool:
    for p in pats or []:
        try:
            if re.search(str(p), text or "", re.I):
                return True
        except re.error:
            continue
    return False


def touches(command: str) -> bool:
    """命令本身动了开机启动项（只看 shell / AppleScript 命令格式，不看用户说了什么；撤销也算）。"""
    pol = _pol()
    if not pol.get("local.autostart_readback", True):
        return False
    return _any(pol.get("local.autostart_command_patterns", []), command)


def parse(stdout: str) -> dict:
    items, agents, err = [], [], ""
    for line in (stdout or "").splitlines():
        f = line.split("\t")
        if f[0] == "LOGIN" and len(f) >= 3:
            items.append({"name": f[1], "path": f[2]})
        elif f[0] == "LOGINERR":
            err = "\t".join(f[1:]).strip()[:300]
        elif f[0] == "AGENT" and len(f) >= 5:
            agents.append({"label": f[1], "program": f[2], "plist": f[3], "loaded": f[4] == "loaded"})
    out: dict = {"login_items": items, "launch_agents": agents}
    if err:
        out["login_items_error"] = err
    return out


async def snapshot(call: Call, nid: str) -> dict | None:
    res, e = await call(nid, "system.run", {"cmd": SNAPSHOT_SH, "command": SNAPSHOT_SH})
    if e or res is None:
        return None
    return parse(str(res.get("stdout") or res.get("output") or ""))


def _key_item(x: dict) -> tuple:
    return (x.get("name"), x.get("path"))


def _key_agent(x: dict) -> tuple:
    return (x.get("plist"), x.get("label"), x.get("program"), x.get("loaded"))


def _q(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def report(before: dict | None, after: dict | None, command: str = "", lang: str = "zh") -> dict:
    """执行前后两次快照 -> 给模型的回读：系统里现在实际注册了什么、这次增减了什么、哪里不对劲、怎么撤销。"""
    zh = lang != "en"
    if after is None:
        return {"error": "没能从这台 Mac 读回登录项和 LaunchAgents，不能确认改成了什么；回复时照实说没核实" if zh else
                "Could not read back login items and LaunchAgents from this Mac; say plainly that the change is unverified"}
    tmp = _pol().get("local.temp_dir_patterns", []) or []
    b_items = {_key_item(x) for x in (before or {}).get("login_items", [])}
    a_items = {_key_item(x) for x in after.get("login_items", [])}
    b_agents = {_key_agent(x) for x in (before or {}).get("launch_agents", [])}
    a_agents = {_key_agent(x) for x in after.get("launch_agents", [])}
    added = [x for x in after["login_items"] if _key_item(x) not in b_items] if before is not None else []
    removed = [x for x in (before or {}).get("login_items", []) if _key_item(x) not in a_items]
    ag_added = [x for x in after["launch_agents"] if _key_agent(x) not in b_agents] if before is not None else []
    ag_removed = [x for x in (before or {}).get("launch_agents", []) if _key_agent(x) not in a_agents]
    warns, undo = [], []
    for x in added:
        path = str(x.get("path") or "").rstrip("/")
        if path and not path.endswith(".app"):
            warns.append(f"新增的登录项「{x['name']}」指向 {path}，不是 .app：开机时启动的就是这个文件本身，不是你要的那个 App" if zh else
                         f"New login item \"{x['name']}\" points to {path}, not an .app: at login macOS launches that file itself, not the app you meant")
        if _any(tmp, path):
            warns.append(f"登录项「{x['name']}」在临时目录（{path}），清理后会失效" if zh else f"Login item \"{x['name']}\" lives in a temp directory ({path}) and will break when it is cleaned up")
        undo.append(f"osascript -e 'tell application \"System Events\" to delete login item \"{_q(x['name'])}\"'")
    for x in ag_added:
        undo.append(f"launchctl bootout gui/$(id -u) \"{_q(x['plist'])}\"; rm \"{_q(x['plist'])}\"")
    if re.search(r"SMAppService\s*\.\s*mainApp", command or ""):
        warns.append("SMAppService.mainApp 注册 / 注销的是调用它的那个进程自己。临时编出来的小程序调它，登记的就是这个小程序；要让某个 .app 开机启动，"
                     "在那个 App 自己的代码里调，或用 System Events：make login item at end with properties {path:\"/…/X.app\", hidden:false}" if zh else
                     "SMAppService.mainApp registers/unregisters the calling process itself. A throwaway helper that calls it registers the helper; to start an .app at login, "
                     "call it inside that app, or use System Events: make login item at end with properties {path:\"/…/X.app\", hidden:false}")
    changed = bool(added or removed or ag_added or ag_removed)
    out: dict = {
        "login_items": after["login_items"],
        # LaunchAgents 常有几十上百个：只列这条命令点到的，增减在 changes 里
        "launch_agents": [x for x in after["launch_agents"] if command and ((x["label"] and x["label"] in command) or x["plist"] in command)][:10],
        "launch_agents_count": len(after["launch_agents"]),
    }
    if after.get("login_items_error"):
        out["login_items_error"] = after["login_items_error"]
    if before is not None:
        out["changes"] = {"login_items_added": added, "login_items_removed": removed, "launch_agents_added": ag_added, "launch_agents_removed": ag_removed}
        if not changed:
            warns.append("执行前后系统里的登录项和 LaunchAgents 没有任何变化：这条命令没有改到开机启动项" if zh else
                         "Login items and LaunchAgents are unchanged before vs. after: this command did not change what starts at login")
    if warns:
        out["warnings"] = warns
    out["undo"] = undo + ["系统设置 › 通用 › 登录项（「登录时打开」列表里选中，点 −；「允许在后台」里关掉开关）" if zh else
                          "System Settings › General › Login Items (select it under “Open at Login” and click −; turn it off under “Allow in the Background”)"]
    out["note"] = ("这是执行后从系统里读回的实际注册对象。回复用户时按这里的名字和路径说，不要按命令自己的返回值说；有 warnings 就先改对再说做好了；"
                   "告诉用户这次加了 / 删了什么、怎么撤销" if zh else
                   "This is what macOS actually has registered after the command. Report names and paths from here, not the command's own return value; "
                   "fix any warnings before saying it is done; tell the user what was added/removed and how to undo it")
    return out
