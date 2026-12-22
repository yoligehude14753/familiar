#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""随机唤醒长稳测试（soak）：对一台 Android 设备做 N 小时的随机唤醒 / 随机操作 / 健康巡检。

设计目的：验证「设备长时间待机后被随机唤醒」这条真实用户路径上不会出现
  ① 唤不醒（黑屏 / 锁屏卡死）② 应用崩溃或 ANR ③ 进程被系统杀掉后起不来
  ④ 与 Core 的连接断掉后再也连不上（表现为界面停在「连不上」）

用法：
  python3 wake_soak.py --hours 10 --device 192.168.1.6:37037 --pkg dev.yoli.pam --out ~/Documents/group-soak
  python3 wake_soak.py --minutes 3 --device ...            # 短跑自测
  python3 wake_soak.py --hours 10 --dry-run                # 只打印计划，不发 adb 命令

产物（--out 目录）：
  soak.jsonl     每轮一行事件（cycle/awake/action/health/app_pid/anr/crash/crash_real/crash_dup/…）
  soak.csv       汇总表（时间、间隔、唤醒耗时、动作、PSS、电量温度、是否异常）
  summary.md     结束时的汇总（轮次、失败明细、最慢唤醒、崩溃/ANR 计数）
  shots/         异常时的截图与 uiautomator 快照
  soak.log       stdout 全量日志（nohup 用）

崩溃口径（FIX-08）：
  logcat -d -t 600 是一个滑动窗口，同一段 FATAL 会在后面每一轮里被重新读到，老实现每轮都算一次崩溃
  （实测 330 轮记了 10 次「崩溃」，而 app_pid 只在 cycle 20 变过一次 → 实际 0 次真崩）。现在：
    ① 按「FATAL 首行 + 紧随的异常行 + 该段日志里的进程号」生成签名，同一签名只计一次（进程重启后 pid 变 = 新签名）；
    ② 命中时把本轮的 app_pid 与上一轮比：pid 没变 → note 记 crash_dup（重复命中，不计崩溃、不算失败轮）；
       pid 变了（或上一轮没有 pid、进程已经不在）→ note 记 crash_real（真崩，计崩溃、算失败轮并重拉）。
  jsonl / csv 的既有字段语义不变，crash 仍是「本轮命中 FATAL」的原始标记；新增 crash_real / crash_dup /
  crash_sig 三个字段承载去重后的口径，老文件（没有这三列）照样能读（见 tools/group/soak_summary.py）。

游标持久化与 app_pid 口径（FIX-09）：
  FIX-08 的签名集合只在**进程内存**里：脚本一重启（长稳跑几天，中途升级/重连都要重启），集合清空，
  `logcat -d -t 600` 的滑动窗口里那段老 FATAL 会被重新读成「新崩溃」，10 小时跑 3 次重启就多记 3 次。
  现在：
    ① 启动时从同一个 `soak.jsonl` 回放签名（`crash_sig_full`，没有就退回 `crash_sig`）与上一轮的
       `app_pid`，游标跨重启连续；回放了 N 行就写进 summary（`resumed_rows`），不装作是新 run。
    ② `app_pid` 返回 `(pid, 可信)`：`pidof` 返回 1 且输出干净 = 「进程确实不在」（可信）；adb 层
       error/offline/timeout/127 = 查不到（不可信），此时**不更新** last_pid，也不据此判崩溃。
    ③ 新命中的 FATAL 按下面的判定表归类（`crash_real` 只在能证明「换了进程实例/进程消失」时 +1）：
         pid 与 last_pid 都非空：pid ≠ last_pid → 真崩；pid == last_pid → 重复命中
         pid 非空、last_pid 空  → 真崩（上一轮进程不在，本轮起来就崩）
         pid 空、last_pid 非空  → 真崩（进程因崩消失）
         两侧都空 / pid 不可信  → 重复命中 + 计 `crash_unattributed`（不可归因，不当新崩溃）
    ④ 签名集合按 `--crash-sig-cap`（默认 5000）保留最近若干条，长稳不会吃内存。
    ⑤ 签名里的上下文自 FIX-09 起不再截断（截断版会把「只在尾部不同」的两段崩溃并成一条）；
       老 jsonl 里的签名是截断版，升级后第一次复现可能多计一次，之后继续按新格式去重。

退出码：0 正常跑完；2 设备连续不可用超过 --max-fail（默认 5）次；3 参数错误。
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import random
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ADB = os.path.expanduser("~/Library/Android/sdk/platform-tools/adb")
CRASH_PAT = re.compile(r"(FATAL EXCEPTION|ANR in |Process: .* has died|java\.lang\.\w+Exception)")
ANR_PAT = re.compile(r"(ANR in |Application Not Responding)")
# 崩溃签名：FATAL 首行 + 该段日志里的进程号（AndroidRuntime 打的是「Process: <pkg>, PID: <n>」）。
# 只取首行原文不够：同一类崩溃在重启后会重复出现，靠 pid 才能区分「同一段日志被重复读到」和「又崩了一次」。
PROC_PID_PAT = re.compile(r"Process:\s*(?P<name>[^,\s]+)[,\s]+PID:\s*(?P<pid>\d+)")

# 落盘字段：前 14 列是老 csv 的顺序（老文件按老表头续写，不能插列把行写歪）
BASE_FIELDS = ("ts", "cycle", "gap_s", "wake_ms", "awake", "action", "app_pid",
               "pss_mb", "battery_pct", "temp_c", "anr", "crash", "ok", "note")
# FIX-08 新增（只加字段，不改老字段语义）：去重后的崩溃口径
EXTRA_FIELDS = ("crash_real", "crash_dup", "crash_sig")
# 只进 jsonl、不进 csv：`crash_sig_full` 是未截断的签名（回放游标必须逐字一致），
# `crash_unattributed` 是「命中 FATAL 但拿不到可信 pid」的条数。csv 表头保持不变，
# tools/group/soak_summary.py 的 jsonl↔csv 逐字段校验（只遍历 FIELDS）照旧通过。
JSONL_ONLY_FIELDS = ("crash_sig_full", "crash_unattributed")
CSV_FIELDS = BASE_FIELDS + EXTRA_FIELDS

# 默认动作只保留「不会触发不可逆流程」的：随机点击会把产品里的安装/下载/支付流程点出来
# （2026-12-10 实测：tap_center 点出了 remote-ai APK 下载与 USB 安装提示）。rotate 也要显式打开。
ACTIONS = ["wake_only", "open_app", "swipe_up", "home", "recents", "screenshot", "tap_nav"]
UNSAFE_ACTIONS = ["tap_center", "rotate"]

# 系统层已知阻塞弹窗：出现就点掉，否则后面所有点击都打在弹窗上（这本身就是「设备是否还可用」的一部分）
BLOCKERS = [
    ("文件可能有害", "取消"),
    ("USB安装提示", "拒绝"),
    ("是否继续", "拒绝"),
    ("允许安装", "取消"),
]


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def run(cmd: list[str], timeout: int = 25) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "timeout"
    except FileNotFoundError:
        return 127, "adb not found"


class Soak:
    def __init__(self, a: argparse.Namespace) -> None:
        self.a = a
        self.dev = a.device
        self.out = Path(os.path.expanduser(a.out))
        self.shots = self.out / "shots"
        self.shots.mkdir(parents=True, exist_ok=True)
        self.jsonl_path = self.out / "soak.jsonl"
        self.jsonl = self.jsonl_path.open("a", encoding="utf-8")
        self.csv_path = self.out / "soak.csv"
        new = not self.csv_path.exists()
        self.csv = self.csv_path.open("a", newline="", encoding="utf-8")
        self.w = csv.writer(self.csv)
        self.csv_fields = list(CSV_FIELDS)
        if new:
            self.w.writerow(self.csv_fields)
        else:
            # 接着已有文件的老表头写：老 run 的 csv 只有 14 列时按 14 列续写（新字段只进 jsonl），
            # 否则同一张表里行长不一致，soak_summary.py 的 jsonl↔csv 逐字段校验会当场炸。
            with self.csv_path.open("r", newline="", encoding="utf-8") as f:
                old_header = next(csv.reader(f), [])
            if old_header:
                self.csv_fields = old_header
        # fail_cycles / fail_kinds 只用于汇总去重计数（内存态，不落盘、不改 jsonl/csv 字段）
        self.stats = {"cycles": 0, "fails": 0, "wake_ms": [], "anr": 0, "crash": 0,
                      "crash_real": 0, "crash_dup": 0, "crash_unattributed": 0,
                      "pid_query_failed": 0,
                      "reconnects": 0, "actions": {},
                      "fail_cycles": set(), "fail_kinds": {}}
        # 崩溃去重：已计入过的事件签名（同一段 FATAL 只计一次），以及上一轮的 app_pid（判 crash_real / crash_dup）
        self.crash_sigs: set[str] = set()
        self.last_pid = ""
        self.pid_trusted = False
        # FIX-09：签名集合与 app_pid 从既有 soak.jsonl 回放（跨重启连续，不重复计数）
        self.resumed_rows = self._replay_cursor()
        self.consecutive_fail = 0
        self.deadline = time.time() + (a.hours * 3600 if a.hours else a.minutes * 60)

    # ---------- adb 基础 ----------
    def adb(self, *args: str, timeout: int = 25) -> tuple[int, str]:
        return run([ADB, "-s", self.dev, *args], timeout=timeout)

    def ensure_device(self) -> bool:
        rc, out = run([ADB, "-s", self.dev, "get-state"], timeout=12)
        if rc == 0 and "device" in out:
            self.ensure_reverse()
            return True
        # 掉线：先尝试重连（无线调试端口可能变了，用 mdns 重新发现）
        self.stats["reconnects"] += 1
        run([ADB, "reconnect", "offline"], timeout=10)
        rc, out = run([ADB, "-s", self.dev, "get-state"], timeout=12)
        if rc == 0 and "device" in out:
            return True
        rc, out = run([ADB, "mdns", "services"], timeout=12)
        m = re.search(r"(_adb-tls-connect\._tcp)\s+(\S+)", out)
        if m:
            self.dev = m.group(2)
            run([ADB, "connect", self.dev], timeout=12)
            rc, out = run([ADB, "-s", self.dev, "get-state"], timeout=12)
            return rc == 0 and "device" in out
        return False

    def ensure_reverse(self) -> None:
        """无线调试断过之后 reverse 会丢：这台 Mac 与手机不在同一可互通的二层网络里，
        应用是靠 `adb reverse` 把 127.0.0.1:18820 打到 Mac 的 Core 上的（见 README）。每轮确保一次，代价一次 adb 调用。"""
        run([ADB, "-s", self.dev, "reverse", f"tcp:{self.a.port}", f"tcp:{self.a.port}"], timeout=15)

    def awake_state(self) -> str:
        _, out = self.adb("shell", "dumpsys", "power")
        m = re.search(r"mWakefulness=(\w+)", out)
        return m.group(1) if m else "unknown"

    def wake(self) -> tuple[bool, int]:
        t0 = time.time()
        self.adb("shell", "input", "keyevent", "KEYCODE_WAKEUP")
        self.adb("shell", "wm", "dismiss-keyguard")
        for _ in range(12):  # 最多等 6s
            if self.awake_state() == "Awake":
                return True, int((time.time() - t0) * 1000)
            time.sleep(0.5)
        return self.awake_state() == "Awake", int((time.time() - t0) * 1000)

    def app_pid(self) -> tuple[str, bool]:
        """返回 (pid, 可信)。`pidof` 的 1 是「包没在跑」这个**结论**，不是查询失败：
        adb 层报错（error/offline/超时/找不到 adb）才算查不到，此时调用方不得据此判崩溃。"""
        rc, out = self.adb("shell", f"pidof {self.a.pkg}")
        text = out.strip()
        if rc in (124, 125, 126, 127):
            return "", False
        if re.search(r"adb: |error:|device offline|no devices|not found", out, re.I):
            return "", False
        if rc != 0 and not text:
            return "", True  # pidof 退出码 1：进程确实不在
        return (text.splitlines()[0].strip() if text else ""), True

    def open_app(self) -> str:
        # monkey 走 launcher intent，包名不带 activity 也能起；失败时退回 am start 的 LAUNCHER 解析
        rc, out = self.adb("shell", "monkey", "-p", self.a.pkg, "-c",
                           "android.intent.category.LAUNCHER", "1", timeout=25)
        if rc != 0 or "No activities found" in out:
            self.adb("shell", "cmd", "package", "resolve-activity", "--brief",
                     "-c", "android.intent.category.LAUNCHER", self.a.pkg)
        return self.app_pid()[0]

    def dismiss_blockers(self) -> bool:
        """点掉系统级阻塞弹窗（下载/安装确认）。返回是否点过。"""
        self.adb("shell", "uiautomator", "dump", "/sdcard/_soak_ui.xml", timeout=30)
        _, out = self.adb("shell", "cat", "/sdcard/_soak_ui.xml", timeout=30)
        for marker, btn in BLOCKERS:
            if marker not in out:
                continue
            for node in re.findall(r"<node[^>]*>", out):
                m = re.search(r'text="([^"]*)"', node)
                b = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', node)
                if m and b and m.group(1).startswith(btn):
                    x1, y1, x2, y2 = map(int, b.groups())
                    self.adb("shell", "input", "tap", str((x1 + x2) // 2), str((y1 + y2) // 2))
                    time.sleep(0.8)
                    return True
        return False

    def ui_state(self) -> tuple[str, bool]:
        """返回 (落地页文本摘要, 是否卡在连接态)。每 20 轮做一次，用来抓「唤醒后连不上」。"""
        self.adb("shell", "uiautomator", "dump", "/sdcard/_soak_ui.xml", timeout=30)
        _, out = self.adb("shell", "cat", "/sdcard/_soak_ui.xml", timeout=30)
        texts = re.findall(r'text="([^"]+)"', out)
        flat = " | ".join(texts[:12])
        stuck = any(k in out for k in ("正在连接", "网络慢，正在重试", "连不上"))
        return flat[:160], stuck

    def pss_battery(self) -> tuple[str, str, str]:
        _, mem = self.adb("shell", "dumpsys", "meminfo", self.a.pkg, timeout=25)
        m = re.search(r"TOTAL PSS:\s+(\d+)", mem) or re.search(r"TOTAL\s+(\d+)", mem)
        pss = f"{int(m.group(1)) // 1024}" if m else ""
        _, bat = self.adb("shell", "dumpsys", "battery", timeout=20)
        pct = re.search(r"level:\s*(\d+)", bat)
        temp = re.search(r"temperature:\s*(\d+)", bat)
        return pss, (pct.group(1) if pct else ""), (f"{int(temp.group(1)) / 10:.1f}" if temp else "")

    def scan_log(self, pid: str = "", since_lines: int = 600) -> tuple[bool, list[tuple[str, str]]]:
        """只认「和被测包有关」的 ANR / 崩溃，返回 (anr, 本轮新出现的崩溃命中 [(签名, FATAL 首行)])。

        去重（FIX-08）：`logcat -d -t N` 是滑动窗口，同一段 FATAL 会在后面每一轮里被重新读到。签名取
        「FATAL 首行原文（含 threadtime 前缀）+ 紧随的 Process/异常行 + 该段日志里的进程号」：
          · 同一段日志被重复读到 → 原文逐字相同 → 签名一样 → 只计一次；
          · 进程重启后崩了同类问题 / 同进程崩了另一类异常 → 前缀、pid 或异常行不同 → 新事件，
            真崩还是重复命中由调用方按本轮的 app_pid 与上一轮比对判定。
        按行找 FATAL（老实现用 `\\n(?=\\S*FATAL EXCEPTION)` 切段，threadtime 有时间戳前缀时永远切不开，
        整个窗口成了一段 —— 这正是「同一段 FATAL 每轮都算一次」的根因）。
        段落里拿不到进程号时退回用调用方给的当前 app_pid 当盐：pid 不变 → 同一段，pid 变 → 新事件。
        """
        _, out = self.adb("shell", "logcat", "-d", "-t", str(since_lines), timeout=30)
        anr = bool(re.search(r"ANR in " + re.escape(self.a.pkg), out))
        lines = out.split("\n")
        fresh: list[tuple[str, str]] = []
        for i, line in enumerate(lines):
            if "FATAL EXCEPTION" not in line:
                continue
            window = "\n".join(lines[i:i + 12])  # FATAL 头 + Process: <pkg>, PID: <n> + 异常行
            if self.a.pkg not in window:
                continue  # 别的应用的崩溃
            m = PROC_PID_PAT.search(window)
            salt = m.group("pid") if m else (pid or "")
            # 签名用**未截断**的上下文：detail 只用于展示（crash_sig 截到 160 字），
            # 若拿截断后的 detail 拼签名，同一个进程里两段只在尾部不同的 FATAL 会被并成一条
            # （实测：异常信息在 160 字之外时，第二次崩溃会被当成「重复命中」整条丢掉）。
            raw_detail = " / ".join(x.strip() for x in lines[i + 1:i + 4] if x.strip())
            sig = f"{line.strip()}|{raw_detail}|{salt}"
            if sig in self.crash_sigs:  # 同一段日志：滑动窗口里又被读到一次
                continue
            self.crash_sigs.add(sig)
            fresh.append((sig, line.strip()))
        return anr, fresh

    def snapshot(self, tag: str) -> None:
        ts = datetime.now().strftime("%H%M%S")
        self.adb("shell", "screencap", "-p", "/sdcard/_soak.png", timeout=30)
        run([ADB, "-s", self.dev, "pull", "/sdcard/_soak.png", str(self.shots / f"{ts}_{tag}.png")], timeout=40)
        _, ui = self.adb("shell", "uiautomator", "dump", "/sdcard/_soak_ui.xml", timeout=30)
        run([ADB, "-s", self.dev, "pull", "/sdcard/_soak_ui.xml", str(self.shots / f"{ts}_{tag}.ui.xml")], timeout=40)

    # ---------- 单轮 ----------
    def _replay_cursor(self) -> int:
        """从既有 soak.jsonl（同一个 --out）回放崩溃签名与上一轮 app_pid，返回回放的行数。

        为什么必须回放：`logcat -d -t N` 是滑动窗口，同一段 FATAL 会一直在窗口里。签名集合只在内存时，
        进程一重启就清空 → 老日志被当成新崩溃（FIX-08 修掉了「同一进程内每轮重读」，没修掉「重启后重读」）。
        签名按 `crash_sig_full`（未截断）回放；老文件没有这一列就退回 `crash_sig`（截断到 160 字）。
        """
        rows = 0
        last_pid = ""
        last_pid_trusted = False
        try:
            with self.jsonl_path.open(encoding="utf-8") as handle:
                for line in handle:
                    text = line.strip()
                    if not text:
                        continue
                    try:
                        rec = json.loads(text)
                    except ValueError:
                        continue  # 半行/坏行：跳过，回放不是校验器
                    if not isinstance(rec, dict):
                        continue
                    rows += 1
                    sig = rec.get("crash_sig_full") or rec.get("crash_sig") or ""
                    if isinstance(sig, str) and sig:
                        self.crash_sigs.add(sig)
                    pid = rec.get("app_pid")
                    if isinstance(pid, str):
                        last_pid = pid.strip()
                        last_pid_trusted = True
        except OSError:
            return 0
        # 签名集合只留最近 N 条（长稳跑几天，集合不能无限涨）
        cap = max(0, int(getattr(self.a, "crash_sig_cap", 5000) or 0))
        if cap and len(self.crash_sigs) > cap:
            self.crash_sigs = set(list(self.crash_sigs)[-cap:])
        self.last_pid = last_pid
        self.pid_trusted = last_pid_trusted
        if rows:
            print(f"[resume] 从 {self.jsonl_path} 回放 {rows} 行："
                  f"签名 {len(self.crash_sigs)} 个、上一轮 app_pid={last_pid or '（无）'}",
                  flush=True)
        return rows

    def _judge_crashes(self, pid: str, pid_ok: bool, fresh: list[tuple[str, str]]) -> tuple[int, int, int]:
        """把「本轮新命中的 FATAL」归类成 (真崩, 重复命中, 不可归因)。判定表见模块 docstring 的 FIX-09 ③。"""
        if not fresh:
            return 0, 0, 0
        real = dup = unattributed = 0
        for _sig, _head in fresh:
            if not pid_ok:
                unattributed += 1          # pid 查不到：既不敢算真崩，也不装作重复命中
            elif pid and self.last_pid:
                if pid != self.last_pid:
                    real += 1              # 换了进程实例还崩 → 真崩
                else:
                    dup += 1               # 同一个进程实例，窗口里的同段日志
            elif pid and not self.last_pid:
                real += 1                  # 上一轮进程不在，本轮起来就崩
            elif not pid and self.last_pid:
                real += 1                  # 进程消失了：崩掉后没起来
            else:
                unattributed += 1          # 两侧都没有 pid：无法归因
        return real, dup, unattributed

    def cycle(self, n: int, gap: float) -> None:
        rec = {"ts": now(), "cycle": n, "gap_s": round(gap, 1), "action": "", "ok": True, "note": ""}
        if not self.ensure_device():
            self.stats["fails"] += 1
            rec.update(ok=False, note="device_unavailable")
            self._emit(rec)
            return
        awake, wake_ms = self.wake()
        rec.update(awake=awake, wake_ms=wake_ms)
        self.stats["wake_ms"].append(wake_ms)
        if not awake:
            self.stats["fails"] += 1
            self.snapshot("nowake")
            rec.update(ok=False, note="wake_failed")
            self._emit(rec)
            return

        self.dismiss_blockers()
        pool = list(ACTIONS) + (list(UNSAFE_ACTIONS) if self.a.allow_unsafe else [])
        action = random.choice(pool)
        self.stats["actions"][action] = self.stats["actions"].get(action, 0) + 1
        rec["action"] = action
        if action == "open_app":
            rec["app_pid"] = self.open_app()
        elif action == "swipe_up":
            self.adb("shell", "input", "swipe", "540", "1900", "540", "700", "250")
        elif action == "tap_nav":
            # 只点底栏区域（导航），不点内容区：内容区可能触发下载/安装/支付
            self.adb("shell", "input", "tap", str(random.choice([405, 675, 945])), "2219")
        elif action == "home":
            self.adb("shell", "input", "keyevent", "KEYCODE_HOME")
        elif action == "recents":
            self.adb("shell", "input", "keyevent", "KEYCODE_APP_SWITCH")
        elif action == "rotate":
            self.adb("shell", "settings", "put", "system", "accelerometer_rotation", "1")
            self.adb("shell", "settings", "put", "system", "user_rotation", str(random.choice([0, 1])))
            time.sleep(1.2)
            # 复位：自测发现不复位会把设备留在横屏，之后所有点击坐标与截图尺寸都错位
            self.adb("shell", "settings", "put", "system", "accelerometer_rotation", "0")
            self.adb("shell", "settings", "put", "system", "user_rotation", "0")
        elif action == "screenshot":
            self.snapshot("cycle")
        time.sleep(0.6)

        if n % self.a.ui_every == 0:
            flat, stuck = self.ui_state()
            rec["ui"] = flat
            if stuck:
                # 用 '+' 追加而不是覆盖：后面若又命中 anr/crash，两个原因都要留下来
                prev = [x for x in str(rec.get("note") or "").split("+") if x]
                rec.update(ok=False, note="+".join(prev + ["stuck_connecting"]))
                self.snapshot("stuck")
                self.stats["fails"] += 1

        pid, pid_ok = self.app_pid()
        if not pid_ok:
            self.stats["pid_query_failed"] += 1
        anr, fresh_crash = self.scan_log(pid)
        pss, pct, temp = self.pss_battery()
        # 崩溃口径：先按签名去重（滑动窗口回读 → 同一签名只算一次），再按 FIX-09 的判定表归类。
        crash = bool(fresh_crash)          # 老口径原样保留：本轮有没有命中 FATAL
        crash_real, crash_dup, crash_unattributed = self._judge_crashes(pid, pid_ok, fresh_crash)
        self.stats["anr"] += int(anr)
        self.stats["crash"] += int(crash)
        self.stats["crash_real"] += crash_real
        self.stats["crash_dup"] += crash_dup
        self.stats["crash_unattributed"] += crash_unattributed
        rec.update(app_pid=pid, pss_mb=pss, battery_pct=pct, temp_c=temp, anr=anr, crash=crash,
                   crash_real=crash_real, crash_dup=crash_dup,
                   crash_unattributed=crash_unattributed,
                   crash_sig=(fresh_crash[0][0][:160] if fresh_crash else ""),
                   crash_sig_full=(fresh_crash[0][0] if fresh_crash else ""))
        # pid 不可信时不更新游标：查不到 ≠ 进程换了实例（否则下一次真崩会被误判成 crash_dup）
        if pid_ok:
            self.last_pid = pid
            self.pid_trusted = True
        if anr or crash_real:
            # 同上：追加原因，别把 stuck_connecting 覆盖掉（否则汇总里原因分类会丢）
            reasons = [x for x in str(rec.get("note") or "").split("+") if x]
            reasons += (["anr"] if anr else []) + (["crash_real"] if crash_real else []) \
                + (["crash_dup"] if crash_dup else [])
            rec.update(ok=False, note="+".join(reasons))
            self.consecutive_fail += 1
            self.stats["fails"] += 1
            self.snapshot("anr" if anr else "crash_real")
            # 出事就重拉一次，看能不能自愈（这条本身就是被测行为）
            if not self.open_app():
                rec["note"] += "+relaunch_failed"
        elif crash_dup or crash_unattributed:
            # 同一段 FATAL 在滑动窗口里被重复读到（或 pid 拿不到、无法归因）：留痕，
            # 但不计崩溃、不算失败轮（原来的假崩溃就是从这类重读里来的）
            reasons = [x for x in str(rec.get("note") or "").split("+") if x]
            reasons += (["crash_dup"] if crash_dup else [])
            reasons += (["crash_unattributed"] if crash_unattributed else [])
            rec.update(note="+".join(reasons))
            self.consecutive_fail = 0
        else:
            self.consecutive_fail = 0
        self._emit(rec)

    def _emit(self, rec: dict) -> None:
        self.stats["cycles"] += 1
        # 失败去重计数：run 级 stats["fails"] 会在「同一轮同时命中 stuck+anr」时被加两次，
        # 这里按 cycle 记一次，汇总用去重后的数字（不写进 jsonl/csv）
        if not rec.get("ok", True):
            self.stats.setdefault("fail_cycles", set()).add(rec.get("cycle"))
            kinds = [x for x in str(rec.get("note") or "").split("+") if x] or ["unspecified"]
            fk = self.stats.setdefault("fail_kinds", {})
            for k in kinds:
                fk[k] = fk.get(k, 0) + 1
        self.jsonl.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self.jsonl.flush()
        self.w.writerow([rec.get(k, "") for k in self.csv_fields])
        self.csv.flush()
        flag = "ok " if rec.get("ok") else "ERR"
        print(f"[{rec['ts']}] #{rec['cycle']:>4} {flag} gap={rec['gap_s']:>5}s "
              f"wake={rec.get('wake_ms', '-'):>5}ms act={rec.get('action', '-'):<10} "
              f"pid={rec.get('app_pid', '-'):<7} pss={rec.get('pss_mb', '-')}MB "
              f"{rec.get('note', '')}", flush=True)

    def summary(self) -> str:
        # 只取真正是数字的样本：某轮拿不到 wake_ms 时（未来若让 wake() 返回 None）不能让 sorted() 炸
        n_bad = sum(1 for v in self.stats["wake_ms"] if not isinstance(v, (int, float)))
        wm = sorted(v for v in self.stats["wake_ms"] if isinstance(v, (int, float)))
        n = len(wm)
        if n:
            def nearest_rank(p: float) -> int:
                """最近秩分位：秩 = ceil(p*n)（1 基），对称于 numpy 的 'inverted_cdf'。"""
                rank = max(1, min(n, math.ceil(p * n)))
                return int(wm[rank - 1])

            p50 = int(wm[n // 2])          # 上中位：偶数样本取第 n/2+1 个
            p95 = nearest_rank(0.95)
            wm_line = (f"- 唤醒耗时（n={n}{f'，另有 {n_bad} 个非数值样本已跳过' if n_bad else ''}）："
                       f"中位(上中位) **{p50} ms**，P95 **{p95} ms**（nearest-rank, ceil(0.95n)），"
                       f"最慢 **{int(wm[-1])} ms**，最快 {int(wm[0])} ms")
        else:
            wm_line = f"- 唤醒耗时：无有效样本（{n_bad} 个非数值），不出中位/P95，避免报 0 ms 误导"
        fails = len(self.stats.get("fail_cycles") or []) or self.stats["fails"]
        kinds = self.stats.get("fail_kinds") or {}
        lines = [
            "# 随机唤醒长稳测试汇总", "",
            f"- 设备：`{self.dev}` 包名：`{self.a.pkg}`",
            f"- 起止：{self.a.started_at} → {now()}",
            f"- 轮次：**{self.stats['cycles']}**，失败：**{fails}**（去重到 cycle），"
            f"重连：{self.stats['reconnects']}（仅内存态，进程退出后不可回溯），"
            f"ANR：{self.stats['anr']}，崩溃（真崩 `crash_real`）：{self.stats['crash_real']}，"
            f"崩溃重复命中（`crash_dup`，同一段 FATAL 被滑动窗口重复读到，不计入崩溃）：{self.stats['crash_dup']}"
            f"（命中 FATAL 的轮数，老口径：{self.stats['crash']}）",
            f"- 崩溃游标：从既有 soak.jsonl 回放 **{self.resumed_rows}** 行（跨重启不重复计数）；"
            f"不可归因命中（`crash_unattributed`，拿不到可信 app_pid）：{self.stats['crash_unattributed']}；"
            f"pid 查询失败：{self.stats['pid_query_failed']} 轮",
            wm_line,
            f"- 失败原因分类：{json.dumps(kinds, ensure_ascii=False) if kinds else '无'}",
            f"- 动作分布：{json.dumps(self.stats['actions'], ensure_ascii=False)}",
            f"- 产物：`{self.out}`（soak.jsonl / soak.csv / shots/）",
            "- 说明：PSS / 电量 / 温度区间、失败轮次明细、jsonl↔csv 交叉校验不在本函数内（内存 stats 没留这些），"
            "用 `tools/group/soak_summary.py --data <out> --out <dir>` 从落盘文件独立生成。",
        ]
        text = "\n".join(lines) + "\n"
        try:
            (self.out / "summary.md").write_text(text, encoding="utf-8")
        except OSError as exc:  # 目录只读/满盘时也别把 10 小时的结果吞掉
            print(f"warning: 写 {self.out / 'summary.md'} 失败：{exc}", file=sys.stderr)
        return text


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--device", default="192.168.1.6:37037")
    ap.add_argument("--pkg", default="dev.yoli.pam")
    ap.add_argument("--port", type=int, default=18820)
    ap.add_argument("--hours", type=float, default=0)
    ap.add_argument("--minutes", type=float, default=0)
    ap.add_argument("--out", default="~/Documents/group-soak")
    ap.add_argument("--min-gap", type=float, default=25.0)
    ap.add_argument("--max-gap", type=float, default=180.0)
    ap.add_argument("--max-fail", type=int, default=5)
    ap.add_argument("--allow-unsafe", action="store_true",
                    help="允许 tap_center/rotate 这类会触发不可逆流程的动作（默认关）")
    ap.add_argument("--ui-every", dest="ui_every", type=int, default=20,
                    help="每 N 轮做一次 UI 落地页检查（默认 20）")
    ap.add_argument("--crash-sig-cap", dest="crash_sig_cap", type=int, default=5000,
                    help="崩溃签名游标最多保留多少条（默认 5000，长稳不涨内存）")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if not a.hours and not a.minutes:
        print("need --hours or --minutes", file=sys.stderr)
        return 3
    a.started_at = now()
    if a.dry_run:
        total = a.hours * 3600 + a.minutes * 60
        print(f"device={a.device} pkg={a.pkg} duration={total / 3600:.2f}h "
              f"gap={a.min_gap}~{a.max_gap}s out={a.out}")
        return 0
    s = Soak(a)
    print(f"soak start: {a.started_at} device={s.dev} pkg={a.pkg} "
          f"until={datetime.fromtimestamp(s.deadline).isoformat(timespec='seconds')}", flush=True)
    n = 0
    while time.time() < s.deadline:
        n += 1
        gap = random.uniform(a.min_gap, a.max_gap)
        s.cycle(n, gap)
        if s.consecutive_fail >= a.max_fail:
            print(f"give up after {a.max_fail} consecutive failures", flush=True)
            print(s.summary())
            return 2
        remain = s.deadline - time.time()
        time.sleep(max(1.0, min(gap, remain)))
    print(s.summary(), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
