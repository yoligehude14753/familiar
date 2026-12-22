#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""真机「发图片」端到端验收：点 + → 照片 → 选择器 → 选中 → 确认 → 附件条出现 → 发送 → Core 收到上传。

为什么要单独一条脚本：这条链路横跨「系统选择器 → App 的 ActivityResult → 附件条 → 续传上传」四段，
2026-12-11 在 K20 上碰到过「点了照片什么都没发生」，后来定位到是设备侧 DocumentsUI 的 provider 栈
坏了（外加一个会自动重装的第三方 App 抢前台）。所以要有可重放的验收，能区分：

  · 选择器没给结果（用户/脚本没选中）      → 判定「未选中」
  · 选择器给了 URI 但 App 没接住            → 判定「App 未挂上附件」（真 bug）
  · 附件挂上了但没上传 / 上传失败            → 看 Core 日志与附件条状态

用法：
  python3 tools/group/device_image_send.py --device 192.168.1.6:38569 --port 18840
  python3 tools/group/device_image_send.py --device 87be1e43 --port 18840 --core-log /tmp/gcore.log

产物：--out/journey_image.jsonl（每步结果）、shots/*.png、summary.json
退出码：0 全通；1 有失败；3 参数错。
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

# 选择器里「一张图」的判定：MIUI 图库给 content-desc「照片，2026年…」；AOSP 给文件名或「照片」
IMAGE_DESC = re.compile(r"(照片|图片|image|photo|\.jpg|\.png|\.webp)", re.I)


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class Flow:
    def __init__(self, a) -> None:
        self.a = a
        self.out = Path(os.path.expanduser(a.out))
        self.shots = self.out / "shots"
        self.shots.mkdir(parents=True, exist_ok=True)
        self.log = (self.out / "journey_image.jsonl").open("a", encoding="utf-8")
        self.results: list[dict] = []
        self.core_log = Path(os.path.expanduser(a.core_log)) if a.core_log else None

    # ---------- 基础 ----------
    def adb(self, *args: str, timeout: int = 30) -> tuple[int, str]:
        try:
            p = subprocess.run([ADB, "-s", self.a.device, *args], capture_output=True,
                               text=True, encoding="utf-8", timeout=timeout)
            return p.returncode, (p.stdout or "") + (p.stderr or "")
        except subprocess.TimeoutExpired:
            return 124, "timeout"

    def ui(self) -> tuple[str, list[dict]]:
        """dump 一次界面，返回 (原始 xml, [{text, desc, x, y, w, h}])。"""
        self.adb("shell", "uiautomator", "dump", "/sdcard/_img.xml", timeout=40)
        _, xml = self.adb("shell", "cat", "/sdcard/_img.xml", timeout=40)
        nodes = []
        for m in re.finditer(r"<node[^>]*>", xml):
            n = m.group(0)
            t = re.search(r'text="([^"]*)"', n)
            d = re.search(r'content-desc="([^"]*)"', n)
            b = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', n)
            if not b:
                continue
            x1, y1, x2, y2 = map(int, b.groups())
            nodes.append({"text": (t.group(1) if t else ""), "desc": (d.group(1) if d else ""),
                          "x": (x1 + x2) // 2, "y": (y1 + y2) // 2, "w": x2 - x1, "h": y2 - y1})
        return xml, nodes

    @staticmethod
    def pkg(xml: str) -> str:
        m = re.findall(r'package="([^"]+)"', xml)
        return m[0] if m else ""

    def tap(self, x: int, y: int, wait: float = 1.2) -> None:
        self.adb("shell", "input", "tap", str(x), str(y))
        time.sleep(wait)

    def shot(self, name: str) -> str:
        p = self.shots / f"{name}.png"
        self.adb("shell", "screencap", "-p", "/sdcard/_img.png", timeout=40)
        subprocess.run([ADB, "-s", self.a.device, "pull", "/sdcard/_img.png", str(p)],
                       capture_output=True, timeout=60)
        return str(p)

    def step(self, name: str, ok: bool, note: str, started: float) -> None:
        rec = {"ts": now(), "step": name, "ok": ok, "note": note,
               "ms": int((time.time() - started) * 1000)}
        if not ok:
            rec["shot"] = self.shot(f"FAIL_{name}")
        self.results.append(rec)
        self.log.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self.log.flush()
        print(f"[{rec['ts']}] {'OK ' if ok else 'ERR'} {name:<18} {rec['ms']}ms {note}", flush=True)

    def find(self, nodes: list[dict], *needles: str, image: bool = False) -> dict | None:
        for n in nodes:
            label = (n["text"] or n["desc"]).strip()
            if not label:
                continue
            if image:
                if IMAGE_DESC.search(label) and n["w"] > 60 and n["h"] > 60:
                    return n
                continue
            if any(k in label for k in needles):
                return n
        return None

    def uploads_in_core(self) -> int:
        if not self.core_log or not self.core_log.is_file():
            return -1
        try:
            txt = self.core_log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return -1
        return txt.count("/v1/uploads")

    # ---------- 步骤 ----------
    def run(self) -> int:
        t = time.time()
        self.adb("shell", "am", "force-stop", self.a.pkg)
        time.sleep(1)
        self.adb("shell", "am", "start", "-n", f"{self.a.pkg}/.MainActivity")
        time.sleep(6)
        xml, nodes = self.ui()
        ok = self.pkg(xml) == self.a.pkg
        self.step("open_app", ok, f"前台包={self.pkg(xml) or '?'}", t)
        if not ok:
            return 1

        # 1) 打开附件菜单
        t = time.time()
        attach = self.find(nodes, "添加附件")
        if attach is None:
            self.step("attach_menu", False, "找不到「添加附件」按钮（不在聊天页？）", t)
            return 1
        self.tap(attach["x"], attach["y"], 2)
        xml, nodes = self.ui()
        photo = self.find(nodes, "照片")
        self.step("attach_menu", photo is not None, "菜单里「照片」=有" if photo else "菜单里没有「照片」", t)
        if photo is None:
            return 1

        # 2) 进选择器（相册优先 / 也可能先弹「选择要使用的应用」）
        t = time.time()
        self.tap(photo["x"], photo["y"], 5)
        xml, nodes = self.ui()
        box = self.pkg(xml)
        chooser = "选择要使用的应用" in xml
        if chooser:
            only = self.find(nodes, "仅此一次")
            if only:
                self.tap(only["x"], only["y"], 4)
                xml, nodes = self.ui()
                box = self.pkg(xml)
            else:
                files = self.find(nodes, "文件管理")
                if files:
                    self.tap(files["x"], files["y"], 4)
                    xml, nodes = self.ui()
                    box = self.pkg(xml)
        self.step("picker_open", box not in ("", self.a.pkg), f"选择器包={box or '?'}（{ '走了系统选择应用器' if chooser else '直接进选择器'}）", t)
        if box in ("", self.a.pkg):
            return 1

        # 3) 选中一张图
        t = time.time()
        img = self.find(nodes, image=True)
        if img is None:
            # 有的选择器要点「照片」分栏才列图
            tab = self.find(nodes, "照片")
            if tab:
                self.tap(tab["x"], tab["y"], 3)
                xml, nodes = self.ui()
                img = self.find(nodes, image=True)
        self.step("pick_image", img is not None, f"候选={(img['text'] or img['desc'])[:24] if img else '没有可点的图'}", t)
        if img is None:
            return 1
        self.tap(img["x"], img["y"], 2)

        # 4) 确认（MIUI 图库右上「确定」；AOSP 单选点一下就直接返回）
        t = time.time()
        xml, nodes = self.ui()
        confirm = self.find(nodes, "确定", "完成", "OK", "Done")
        if confirm:
            self.tap(confirm["x"], confirm["y"], 6)
        else:
            time.sleep(5)
        xml, nodes = self.ui()
        back = self.pkg(xml) == self.a.pkg
        self.step("confirm", back, f"回到 App={back}（前台包={self.pkg(xml) or '?'}）", t)

        # 5) 附件条出现（这是「App 有没有接住 URI」的分界线）
        t = time.time()
        got = False
        for _ in range(12):
            xml, nodes = self.ui()
            labels = " ".join((n["text"] or "") + (n["desc"] or "") for n in nodes)
            if re.search(r"(正在读取|正在上传|已上传|KB|MB|\.jpg|\.png)", labels, re.I):
                got = True
                break
            time.sleep(1.5)
        self.step("attached", got, "附件条出现" if got else "App 没挂上附件（选择器给了结果但 App 没接住）", t)
        if not got:
            return 1

        # 6) 发送 + Core 收到上传
        t = time.time()
        send = self.find(nodes, "发送")
        if send:
            self.tap(send["x"], send["y"], 8)
        before = self.uploads_in_core()
        got_post = False
        for _ in range(30):
            if self.uploads_in_core() > max(before, 0):
                got_post = True
                break
            time.sleep(2)
        self.step("uploaded", got_post if before >= 0 else True,
                  f"Core /v1/uploads 命中 +{self.uploads_in_core() - max(before, 0)}"
                  if before >= 0 else "未给 --core-log，跳过 Core 侧核对", t)

        failed = [r["step"] for r in self.results if not r["ok"]]
        (self.out / "summary.json").write_text(json.dumps(
            {"finished_at": now(), "device": self.a.device, "failed": failed,
             "total": len(self.results)}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"failed": failed, "total": len(self.results)}, ensure_ascii=False))
        return 0 if not failed else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--device", default="192.168.1.6:38569")
    ap.add_argument("--pkg", default="dev.yoli.pam")
    ap.add_argument("--port", type=int, default=18840, help="只为对齐 journey 脚本的接口；本脚本不改 reverse")
    ap.add_argument("--core-log", default="", help="Core 的 stdout 日志路径，用来核对 /v1/uploads 命中")
    ap.add_argument("--out", default="~/Documents/group-image-check")
    a = ap.parse_args()
    return Flow(a).run()


if __name__ == "__main__":
    sys.exit(main())
