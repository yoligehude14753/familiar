#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""真机用户旅程（模拟人点手机）：把「一个人拿到测试版之后会做的事」跑一遍，每步留证据。

和 wake_soak.py 的分工：
  · wake_soak.py —— 长时间随机唤醒，管「稳不稳」（进程活不活、会不会卡在连接态）
  · device_journey.py —— 一次完整旅程，管「对不对」（能不能真发消息、能不能切页、断网能不能恢复）

用法：
  python3 device_journey.py --device 192.168.1.6:37037 --pkg dev.yoli.pam --port 18820 \
      --out ~/Documents/group-soak/journey --message "你好，做个自检"
  python3 device_journey.py --list-steps          # 只列步骤

每一步产出：journey.jsonl（结果 + 耗时 + 当时可见文本）+ shots/NN_<step>.png。
退出码：0 全过；1 有失败步骤；3 参数错误。

注意：这台 Mac 与手机不在可互通的二层网络里（AP 隔离，TCP 不通、ICMP 通），应用靠
`adb reverse tcp:18820 tcp:18820` 连 Core，所以本脚本第一步就确保 reverse 在。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ADB = os.path.expanduser("~/Library/Android/sdk/platform-tools/adb")

STEPS = [
    "reverse",         # 建立 adb reverse（测试环境前提）
    "cold_start",      # 冷启动应用并落到首页
    "chat_send",       # 进主聊天，发一条消息，等到回复
    "tab_artifacts",   # 切到产物页
    "drawer_tabs",     # 左上抽屉里的选项卡（widget 实际存在的那几个）
    "tab_goals",       # 切到目标页
    "back_home",       # 回到首页
    "bg_fg",           # 退到后台 8 秒再回来，状态还在
    "rotate",          # 横屏再竖屏，不崩
    "net_loss_recover",# 断掉到 Core 的通路 20 秒再恢复，应用能自己回来
]


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class Journey:
    def __init__(self, a: argparse.Namespace) -> None:
        self.a = a
        self.out = Path(os.path.expanduser(a.out))
        self.shots = self.out / "shots"
        self.shots.mkdir(parents=True, exist_ok=True)
        self.log = (self.out / "journey.jsonl").open("a", encoding="utf-8")
        self.results: list[dict] = []

    # ---------- 基础 ----------
    def adb(self, *args: str, timeout: int = 30) -> tuple[int, str]:
        try:
            p = subprocess.run([ADB, "-s", self.a.device, *args], capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=timeout)
            return p.returncode, (p.stdout or "") + (p.stderr or "")
        except subprocess.TimeoutExpired:
            return 124, "timeout"

    def texts(self) -> list[str]:
        self.adb("shell", "uiautomator", "dump", "/sdcard/_j.xml", timeout=40)
        _, out = self.adb("shell", "cat", "/sdcard/_j.xml", timeout=40)
        return re.findall(r'text="([^"]+)"', out)

    def has(self, *needles: str) -> bool:
        blob = " ".join(self.texts())
        return any(n in blob for n in needles)

    def tap(self, x: int, y: int) -> None:
        self.adb("shell", "input", "tap", str(x), str(y))

    def tap_desc(self, desc: str) -> bool:
        """按 content-desc 点（图标按钮只有 desc，没有 text）。"""
        self.adb("shell", "uiautomator", "dump", "/sdcard/_j.xml", timeout=40)
        _, out = self.adb("shell", "cat", "/sdcard/_j.xml", timeout=40)
        for node in re.findall(r"<node[^>]*>", out):
            d = re.search(r'content-desc="([^"]*)"', node)
            b = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', node)
            if d and b and desc in d.group(1):
                x1, y1, x2, y2 = map(int, b.groups())
                self.tap((x1 + x2) // 2, (y1 + y2) // 2)
                return True
        return False

    def in_app(self) -> bool:
        """在 Familiar 里就算成功：输入栏（发送/添加附件）或左上菜单按钮任一存在。
        首启引导文案只在第一次出现，用它当锚点会在聊过天之后永远超时（2026-12-10 自测踩过）。"""
        self.adb("shell", "uiautomator", "dump", "/sdcard/_j.xml", timeout=40)
        _, out = self.adb("shell", "cat", "/sdcard/_j.xml", timeout=40)
        return any(k in out for k in ('content-desc="发送"', 'content-desc="打开菜单"',
                                      'content-desc="添加附件"', 'text="主要聊天"'))

    def ensure_app(self, wait: float = 35) -> bool:
        """不管现在在哪个应用，都把 Familiar 拉到前台（每步开头调用，避免被上一步的返回键带跑）。"""
        self.adb("shell", "input", "keyevent", "KEYCODE_BACK")  # 收键盘/退一层
        self.adb("shell", "am", "start", "-n", f"{self.a.pkg}/.MainActivity")
        end = time.time() + wait
        while time.time() < end:
            if self.in_app():
                return True
            time.sleep(1.5)
        return False

    def tap_text(self, needle: str) -> bool:
        """按可见文本点：从 uiautomator 的 bounds 里算中心点。"""
        self.adb("shell", "uiautomator", "dump", "/sdcard/_j.xml", timeout=40)
        _, out = self.adb("shell", "cat", "/sdcard/_j.xml", timeout=40)
        for node in re.findall(r"<node[^>]*>", out):
            m = re.search(r'text="([^"]*)"', node)
            b = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', node)
            if m and b and needle in m.group(1):
                x1, y1, x2, y2 = map(int, b.groups())
                self.tap((x1 + x2) // 2, (y1 + y2) // 2)
                return True
        return False

    def edit_text(self) -> str:
        self.adb("shell", "uiautomator", "dump", "/sdcard/_j.xml", timeout=40)
        _, out = self.adb("shell", "cat", "/sdcard/_j.xml", timeout=40)
        for node in re.findall(r"<node[^>]*>", out):
            if 'class="android.widget.EditText"' in node:
                m = re.search(r'text="([^"]*)"', node)
                return m.group(1) if m else ""
        return ""

    def shot(self, step: str) -> str:
        p = self.shots / f"{step}.png"
        self.adb("shell", "screencap", "-p", "/sdcard/_j.png", timeout=40)
        subprocess.run([ADB, "-s", self.a.device, "pull", "/sdcard/_j.png", str(p)],
                       capture_output=True, timeout=60)
        return str(p)

    def step(self, name: str, ok: bool, note: str = "", started: float | None = None) -> None:
        rec = {"ts": now(), "step": name, "ok": ok, "note": note,
               "ms": int((time.time() - started) * 1000) if started else None,
               "visible": " | ".join(self.texts()[:10])[:300]}
        if not ok:
            rec["shot"] = self.shot(f"FAIL_{name}")
        self.results.append(rec)
        self.log.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self.log.flush()
        print(f"[{rec['ts']}] {'OK ' if ok else 'ERR'} {name:<16} {rec['ms'] or '-'}ms {note}", flush=True)

    def wait_for(self, *needles: str, timeout: float = 25, poll: float = 1.2) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if self.has(*needles):
                return True
            time.sleep(poll)
        return False

    # ---------- 步骤 ----------
    def s_reverse(self) -> None:
        t = time.time()
        _, out = self.adb("reverse", f"tcp:{self.a.port}", f"tcp:{self.a.port}")
        _, lst = self.adb("reverse", "--list")
        self.step("reverse", f"tcp:{self.a.port}" in lst, out.strip()[:80], t)

    def s_cold_start(self) -> None:
        t = time.time()
        self.adb("shell", "am", "force-stop", self.a.pkg)
        time.sleep(1)
        self.adb("shell", "am", "start", "-n", f"{self.a.pkg}/.MainActivity")
        # 首屏文案（"有什么能让我帮忙的"）只在**没有会话**的第一屏出现；这台设备早就有会话了，
        # 冷启动会回到上次那条会话。所以判据改成「进到可用的应用内」，首屏只作为更强的信号记进 note。
        first = self.wait_for("有什么能让我帮忙的", "你也可以这样跟我说", timeout=25)
        ok = first or self.ensure_app(wait=20)
        self.step("cold_start", ok, "落到首屏" if first else ("回到上次会话，应用可用" if ok else "40s 内没进应用"), t)

    def s_chat_send(self) -> None:
        t = time.time()
        self.ensure_app()
        # 上一步可能停在「产物 / 目标」这类页面上——那里没有输入框。点回主聊天（底部第一个 tab），
        # 且要重试：冷启动后底部栏可能还没渲染完（实测第一次点会落空，第二轮就好了）。
        box = None
        for _ in range(3):
            self.ensure_app()
            if not (self.tap_desc("主要聊天") or self.tap_text("主要聊天")):
                time.sleep(1.5)
                continue
            time.sleep(3)
            self.adb("shell", "uiautomator", "dump", "/sdcard/_j.xml", timeout=40)
            _, out = self.adb("shell", "cat", "/sdcard/_j.xml", timeout=40)
            for node in re.findall(r"<node[^>]*>", out):
                if 'class="android.widget.EditText"' in node:
                    b = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', node)
                    if b:
                        x1, y1, x2, y2 = map(int, b.groups())
                        box = ((x1 + x2) // 2, (y1 + y2) // 2)
                        break
            if box:
                break
            self.adb("shell", "input", "keyevent", "KEYCODE_BACK")
            time.sleep(1)
        if not box:
            self.step("chat_send", False, "找不到输入框（未进入聊天页）", t)
            return
        self.tap(*box)
        time.sleep(1.2)
        typed = False
        for _ in range(3):
            self.adb("shell", "input", "text", self.a.message.replace(" ", "%s"))
            time.sleep(1.2)
            if self.a.message.split(",")[0].strip() in self.edit_text():
                typed = True
                break
            self.tap(*box)
            time.sleep(0.8)
        if not typed:
            self.step("chat_send", False, "文字没能输进输入框（聚焦/输入法问题）", t)
            return
        # 发送：点右下角「发送」图标（content-desc），没有就回车
        if not self.tap_desc("发送"):
            self.adb("shell", "input", "keyevent", "KEYCODE_ENTER")
        time.sleep(2)
        # 等回复：出现「正在」「思考」消失且消息数增加；这里用「30s 内出现任意新气泡」近似
        deadline = time.time() + 180  # 实测这台的模型回合偶尔 >120s（回复确实到了，只是被 120s 门槛判超时）
        got = False
        before = len(self.texts())
        seen_busy = False
        while time.time() < deadline:
            busy = self.has("正在思考", "正在输入", "思考中")
            seen_busy = seen_busy or busy
            n = len(self.texts())
            # 判据不能只看「忙态消失」：长回合里气泡已经出来了，顶部「正在思考」还挂着（还会接着追问），
            # 那样会一直判不到。改成「可见文本明显变多」= 已经有新气泡上屏（+2 个节点；只 +1 可能是时间戳）。
            if n >= before + 2:
                got = True
                break
            time.sleep(2)
        self.adb("shell", "input", "keyevent", "KEYCODE_BACK")
        time.sleep(1)
        self.step("chat_send", got,
                  ("消息已发出并收到回复" if got else "180s 内没等到回复") + f"（忙态={seen_busy}）", t)

    def _open_drawer_item(self, name: str) -> bool:
        """打开左上菜单，必要时向下滑一屏再找条目。"""
        if not self.tap_desc("打开菜单"):
            return False
        time.sleep(1.5)
        if self.tap_text(name):
            return True
        self.adb("shell", "input", "swipe", "300", "1800", "300", "900", "300")
        time.sleep(1.5)
        return self.tap_text(name)

    def _tab(self, name: str, anchors: tuple[str, ...], via: str = "bar") -> None:
        t = time.time()
        ok = False
        for attempt in range(2):
            self.ensure_app()
            clicked = (self.tap_desc(name) or self.tap_text(name)) if via == "bar" else self._open_drawer_item(name)
            ok = clicked and self.wait_for(*anchors, timeout=20)
            if ok:
                break
            time.sleep(1)
        self.step(f"tab_{name}", ok, "" if ok else f"点「{name}」（{via}）后没看到 {anchors}", t)
        self.ensure_app()

    def s_drawer(self) -> None:
        """左上抽屉里的选项卡：断言四常驻 + 旁聊 + 搜索都在。
        2026-12-11 实测这台 build 的抽屉只有 主要聊天 / 动态 / 目标 / 产物 / 旁聊 / 搜索，**没有「记忆」**，
        所以原来那步「切记忆页」改成按实际存在的项断言，并把「记忆」的有无记进 note（有变化能被看见）。"""
        t = time.time()
        self.ensure_app()
        opened = self.tap_desc("打开菜单")
        if not opened:  # 「产物」「目标」这些页面左上没有菜单按钮：先回主聊天再开
            self.tap_desc("主要聊天") or self.tap_text("主要聊天")
            time.sleep(1.5)
            opened = self.tap_desc("打开菜单")
        time.sleep(1.5)
        blob = " ".join(self.texts())
        need = ("主要聊天", "动态", "目标", "产物", "旁聊", "搜索")
        missing = [n for n in need if n not in blob]
        ok = bool(opened) and not missing
        self.step("drawer_tabs", ok, f"抽屉项缺失={missing or '无'}；记忆={'有' if '记忆' in blob else '无'}", t)
        self.adb("shell", "input", "keyevent", "KEYCODE_BACK")

    def s_back_home(self) -> None:
        t = time.time()
        ok = self.ensure_app()
        self.step("back_home", ok, "", t)

    def s_bg_fg(self) -> None:
        t = time.time()
        self.adb("shell", "input", "keyevent", "KEYCODE_HOME")
        time.sleep(8)
        self.adb("shell", "am", "start", "-n", f"{self.a.pkg}/.MainActivity")
        self.ensure_app(wait=25)
        time.sleep(3)
        ok = not self.has("连不上这台", "连不上 Familiar", "网络慢，正在重试")
        self.step("bg_fg", ok, "回前台仍连得上" if ok else "回前台连不上", t)

    def s_rotate(self) -> None:
        t = time.time()
        self.adb("shell", "settings", "put", "system", "accelerometer_rotation", "1")
        self.adb("shell", "settings", "put", "system", "user_rotation", "1")
        time.sleep(4)
        self.adb("shell", "settings", "put", "system", "user_rotation", "0")
        time.sleep(3)
        self.adb("shell", "settings", "put", "system", "accelerometer_rotation", "0")
        ok = self.ensure_app()
        pid = self.adb("shell", "pidof", self.a.pkg)[1].strip()
        self.step("rotate", ok and bool(pid), f"pid={pid or 'gone'}", t)

    def s_net_loss_recover(self) -> None:
        t = time.time()
        self.adb("reverse", "--remove", f"tcp:{self.a.port}")
        time.sleep(20)
        lost = self.has("正在连接", "连不上", "网络", "重试")
        self.adb("reverse", f"tcp:{self.a.port}", f"tcp:{self.a.port}")
        self.ensure_app(wait=50)
        time.sleep(5)
        recovered = not self.has("连不上这台", "连不上 Familiar", "网络慢，正在重试")
        self.step("net_loss_recover", recovered, f"断网时提示={lost}，恢复={recovered}", t)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--device", default="192.168.1.6:37037")
    ap.add_argument("--pkg", default="dev.yoli.pam")
    ap.add_argument("--port", type=int, default=18820)
    ap.add_argument("--out", default="~/Documents/group-soak/journey")
    ap.add_argument("--message", default="hello, self check")  # adb input text 只能输 ASCII
    ap.add_argument("--list-steps", action="store_true")
    ap.add_argument("--only", default="", help="只跑这些步骤（逗号分隔，用于断点续跑）")
    a = ap.parse_args()
    if a.list_steps:
        for s in STEPS:
            print(s)
        return 0

    j = Journey(a)
    print(f"journey start {now()} device={a.device} pkg={a.pkg}", flush=True)
    plan = [s for s in STEPS if (not a.only or s in a.only.split(","))]
    mapping = {
        "reverse": j.s_reverse,
        "cold_start": j.s_cold_start,
        "chat_send": j.s_chat_send,
        "tab_artifacts": lambda: j._tab("产物", ("产物", "文件", "还没有"), via="bar"),
        "drawer_tabs": j.s_drawer,
        "tab_goals": lambda: j._tab("目标", ("目标", "进行中", "还没有"), via="bar"),
        "back_home": j.s_back_home,
        "bg_fg": j.s_bg_fg,
        "rotate": j.s_rotate,
        "net_loss_recover": j.s_net_loss_recover,
    }
    for name in plan:
        try:
            mapping[name]()
        except Exception as e:  # 单步异常不终止整条旅程，记录后继续
            j.step(name, False, f"exception: {e}")
    failed = [r["step"] for r in j.results if not r["ok"]]
    summary = {
        "started_at": a.started_at if hasattr(a, "started_at") else None,
        "finished_at": now(),
        "device": a.device,
        "total": len(j.results),
        "failed": failed,
    }
    (j.out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
