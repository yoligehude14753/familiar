#!/usr/bin/env python3
"""升级保持授权：装前快照 → adb install -r → 装后对比 → 缺项自动补 / 报告。

只管治理版包（默认 dev.yoli.pam.gov）；日常包 dev.yoli.pam 必须显式 --allow-daily 才放行（默认拒绝）。
原则：只补“装前有、装后没了”的项（不替用户新开从未授予的权限）；补不回来的（无线调试配对钥匙、Keystore 数据）只报告。

用法：
  ops/phone_grants.py snapshot OUT.json [-s SERIAL] [--pkg PKG]
  ops/phone_grants.py compare BEFORE.json AFTER.json          # 退出码 0=无丢失 1=有丢失
  ops/phone_grants.py grant [-s SERIAL] [--pkg PKG]           # 按 GRANT_CATALOG 首次授予（悬浮窗/MIUI 后台弹出界面/后台运行），记账本
  ops/phone_grants.py revoke [-s SERIAL] [--pkg PKG]          # 按账本把授予过的 appops 还原成授予前的值
  ops/phone_grants.py install APK [-s SERIAL] [--pkg PKG] [--no-repair]   # 装前快照→亮屏→install -r→等待→亮屏→对比→补→复检
adb 路径取 $ADB，默认 PATH 里的 adb，再退到 ~/Library/Android/sdk/platform-tools/adb。
install 退出码：0=无丢失 1=仍有缺项 2=install 失败 3=设备不在线 4=亮屏(KEYCODE_WAKEUP)失败。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time

DAILY_PKG = "dev.yoli.pam"
GOV_PKG = "dev.yoli.pam.gov"
LISTENER = "dev.yoli.pam.channels.collect.ChannelListenerService"
A11Y = "dev.yoli.pam.accessibility.PamAccessibilityService"
PREFS_OF_INTEREST = ("builtin_shell.xml", "pam_secure.xml", "pam_plain.xml", "builtin_helper.xml")


# 首次授予清单（只针对治理版包，shell 身份能设的 appops）。装前有、装后丢的走 diff/repair；这里管“从未授过 → 按清单授”。
# 只对 `appops get` 里真的列出的操作动手（ROM 没有这个操作就报“不支持”，不硬写）；每次授予前后值与时间记入账本，可用 revoke 回收。
GRANT_CATALOG = [
    {"op": "10021", "mode": "allow", "why": "MIUI「后台弹出界面」(BACKGROUND_START_ACTIVITY)：Familiar 拉起携程等目标 App 时不再弹「想要打开 XX」确认框"},
    {"op": "RUN_IN_BACKGROUND", "mode": "allow", "why": "后台运行不被省电策略限制"},
    {"op": "RUN_ANY_IN_BACKGROUND", "mode": "allow", "why": "后台运行不被省电策略限制"},
    {"op": "START_FOREGROUND", "mode": "allow", "why": "前台服务常驻"},
]
LEDGER = os.path.expanduser(os.environ.get("PAM_GRANT_LEDGER", "~/.pam/adb-grants-ledger.jsonl"))
# 悬浮窗(SYSTEM_ALERT_WINDOW)不在清单：app 的 AndroidManifest 没声明该权限、代码也没有用悬浮窗（真机实测 appops/pm grant 都被静默忽略，读回仍 default）。
# 协助后切回靠的是 10021（后台弹出界面）。若将来要用悬浮窗，先在 manifest 声明，再把它加回这里（core/tests/test_phone_grants.py 会核对）。
# 只读报告、不写的 MIUI 私有操作（含义随版本不同，不盲写）：
REPORT_ONLY_OPS = ["SYSTEM_ALERT_WINDOW", "10004", "10008", "10017", "10018", "10020", "10022", "10033", "10037", "10045"]
# 经 shell 设不了、必须人工的项（原因 + 最小人工步骤），随报告打印
MANUAL_ONLY = [
    {"item": "自启动(MIUI Autostart)", "why": "由安全中心私有数据库管理，appops/shell 不可写（不同 HyperOS 版本不一）", "step": "设置 › 应用 › 应用管理 › Familiar 治理版 › 自启动 打开（一次；覆盖安装不丢）"},
    {"item": "锁屏显示 / 通知使用权首次开启", "why": "通知使用权受「受限制的设置」保护，首次必须用户在系统页确认；无障碍同理（本包已有 WRITE_SECURE_SETTINGS 后可由助手写回，但首次授予仍需用户）", "step": "设置 › 通知使用权 / 无障碍 打开 Familiar 治理版（一次）"},
    {"item": "无线调试配对", "why": "配对码只在系统页显示，只有用户或无障碍读屏能拿到", "step": "开发者选项 › 无线调试 › 配对码，填进 Familiar 治理版（一次；钥匙在 noBackupFilesDir，覆盖安装保留）"},
]


# ---------- 纯函数：解析 / 对比 / 补救计划（有单测） ----------

def plan_grants(current: dict[str, str], catalog: list[dict] | None = None) -> tuple[list[dict], list[dict]]:
    """返回 (要授予的, ROM 不支持的)。已经是目标值的跳过；current 里没有该操作 = 不支持"""
    todo, unsupported = [], []
    for c in catalog or GRANT_CATALOG:
        cur = current.get(c["op"])
        if cur is None:
            unsupported.append(c)
        elif cur != c["mode"]:
            todo.append({**c, "prev": cur})
    return todo, unsupported

def parse_list_has(raw: str | None, component: str) -> bool:
    """settings 里冒号分隔的组件列表是否含 component（兼容 pkg/.Cls 与 pkg/pkg.Cls 两种写法）"""
    pkg, _, cls = component.partition("/")
    for item in (raw or "").strip().split(":"):
        item = item.strip()
        if not item or item == "null":
            continue
        ipkg, _, icls = item.partition("/")
        if ipkg != pkg:
            continue
        full = icls if not icls.startswith(".") else ipkg + icls
        if full == cls or icls == cls:
            return True
    return False


def parse_granted(dumpsys_package: str) -> list[str]:
    return sorted(set(re.findall(r"(\S+): granted=true", dumpsys_package)))


def parse_appops(raw: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in raw.splitlines():
        m = re.match(r"\s*(?:MIUIOP\((\d+)\)|([A-Z_0-9]+)): (\w+)", line)  # MIUI 的私有操作显示为 MIUIOP(10021)
        if m and not line.startswith("Uid mode"):
            out[m.group(1) or m.group(2)] = m.group(3)
    return out


def parse_signature(dumpsys_package: str) -> str:
    m = re.search(r"signatures=PackageSignatures\{[^}]*?\[([0-9a-f,\s]+)\]", dumpsys_package)
    if m:
        return m.group(1).strip()
    m = re.search(r"signing certificates?[^\n]*\n?[^\n]*?([0-9a-f]{8,})", dumpsys_package, re.I)
    return m.group(1) if m else ""


def parse_version(dumpsys_package: str) -> str:
    m = re.search(r"versionCode=(\d+)", dumpsys_package)
    return m.group(1) if m else ""


def diff(before: dict, after: dict) -> list[dict]:
    """装前有、装后丢了的项。返回 [{item, kind, detail, fix}]；fix 为 None 表示只能报告"""
    lost: list[dict] = []

    def add(item, detail, fix):
        lost.append({"item": item, "detail": detail, "fix": fix})

    if before.get("signature") and after.get("signature") and before["signature"] != after["signature"]:
        add("signature", "签名变了（覆盖安装不该成功；授权与 Keystore 都不可信）", None)
    if before.get("listener_enabled") and not after.get("listener_enabled"):
        add("notification_listener", "enabled_notification_listeners 丢了本包", "allow_listener")
    if before.get("a11y_enabled") and not after.get("a11y_enabled"):
        add("accessibility", "enabled_accessibility_services 丢了本包", "a11y")
    if before.get("battery_whitelist") and not after.get("battery_whitelist"):
        add("battery_whitelist", "不在 deviceidle 白名单", "battery")
    for p in sorted(set(before.get("granted", [])) - set(after.get("granted", []))):
        add("perm:" + p, "权限被撤", "grant:" + p)
    for op, mode in sorted(before.get("appops", {}).items()):
        if mode in ("allow", "foreground") and after.get("appops", {}).get(op) != mode:
            add("appop:" + op, f"{mode} → {after.get('appops', {}).get(op)}", f"appop:{op}:{mode}")
    for f in sorted(set(before.get("prefs", [])) - set(after.get("prefs", []))):
        add("prefs:" + f, "应用私有状态文件没了（配对标记/登录态）", None)
    if before.get("paired") and not after.get("paired"):
        add("helper_paired_flag", "builtin_shell 的 paired 标记丢了", None)
    if before.get("adb_key") and not after.get("adb_key"):
        add("adb_key", "无线调试配对钥匙没了（只能用户重新配对）", None)
    return lost


def repair_commands(pkg: str, lost: list[dict]) -> list[list[str]]:
    """补救用的 adb shell 命令（argv 列表）。只含 fix 非空的项"""
    cmds: list[list[str]] = []
    for it in lost:
        fix = it.get("fix")
        if not fix:
            continue
        if fix == "allow_listener":
            cmds.append(["cmd", "notification", "allow_listener", f"{pkg}/{LISTENER}"])
        elif fix == "a11y":
            cmds.append(["@a11y", pkg])  # 需要先读当前列表，由执行层展开
        elif fix == "battery":
            cmds.append(["dumpsys", "deviceidle", "whitelist", "+" + pkg])
        elif fix.startswith("grant:"):
            cmds.append(["pm", "grant", pkg, fix[6:]])
        elif fix.startswith("appop:"):
            _, op, mode = fix.split(":")
            cmds.append(["appops", "set", pkg, op, mode])
    return cmds


def a11y_new_value(current: str | None, pkg: str) -> str:
    comp = f"{pkg}/{A11Y}"
    items = [i for i in (current or "").strip().split(":") if i and i != "null"]
    if not parse_list_has(current, comp):
        items.append(comp)
    return ":".join(items)


def guard_pkg(pkg: str, allow_daily: bool) -> None:
    if pkg == DAILY_PKG and not allow_daily:
        raise SystemExit(f"拒绝：{DAILY_PKG} 是日常包，默认不碰（确需处理加 --allow-daily）")


# ---------- adb 执行层 ----------

def adb_bin() -> str:
    if os.environ.get("ADB"):
        return os.environ["ADB"]
    return shutil.which("adb") or os.path.expanduser("~/Library/Android/sdk/platform-tools/adb")


class Phone:
    def __init__(self, serial: str | None, pkg: str):
        self.serial, self.pkg = serial, pkg

    def run(self, *args: str, timeout: int = 30) -> str:
        cmd = [adb_bin()] + (["-s", self.serial] if self.serial else []) + list(args)
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired:
            return ""
        return (r.stdout or "") + (r.stderr if r.returncode else "")

    # 下面两个是 run / sh 的「带退出码」平行版本，旧方法原语义（超时吞成空串、成功时不拼 stderr）一个字没改：
    # 既有调用方（snapshot / install / repair / grant_catalog 等）继续用 run / sh，判成败要靠 rc 的地方（wake）
    # 才用这两个。超时不再吞成空串——把 124 和一句说明交回去，让调用方看见「这次没拿到结果」。
    def run_rc(self, *args: str, timeout: int = 30) -> tuple[int, str]:
        cmd = [adb_bin()] + (["-s", self.serial] if self.serial else []) + list(args)
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired:
            return 124, f"timeout after {timeout}s: adb {' '.join(args)}"
        return r.returncode, (r.stdout or "") + (r.stderr or "")

    def sh_rc(self, line: str, timeout: int = 30) -> tuple[int, str]:
        return self.run_rc("shell", line, timeout=timeout)

    def sh(self, line: str, timeout: int = 30) -> str:
        return self.run("shell", line, timeout=timeout)

    def online(self) -> bool:
        return self.run("get-state", timeout=8).strip() == "device"

    def wait_online(self, total_s: int = 600, step_s: int = 5) -> bool:
        end = time.time() + total_s
        while time.time() < end:
            if self.online():
                return True
            time.sleep(min(step_s, 90))
        return False

    def snapshot(self) -> dict:
        pkg = self.pkg
        dp = self.sh(f"dumpsys package {pkg}", 60)
        ops = parse_appops(self.sh(f"appops get {pkg}"))
        prefs_list = self.sh(f"run-as {pkg} ls shared_prefs no_backup/adb 2>&1")
        prefs = sorted(f for f in prefs_list.split() if f in PREFS_OF_INTEREST)
        shell_xml = self.sh(f"run-as {pkg} cat shared_prefs/builtin_shell.xml 2>&1")
        return {
            "pkg": pkg,
            "version": parse_version(dp),
            "signature": parse_signature(dp),
            "granted": parse_granted(dp),
            "appops": ops,
            "listener_enabled": parse_list_has(self.sh("settings get secure enabled_notification_listeners"), f"{pkg}/{LISTENER}"),
            "listener_live": f"{pkg}/{LISTENER}" in self.sh("dumpsys notification | grep -A25 'Live notification listeners ('"),
            "a11y_enabled": parse_list_has(self.sh("settings get secure enabled_accessibility_services"), f"{pkg}/{A11Y}"),
            "battery_whitelist": bool(re.search(rf"(^|,){re.escape(pkg)},", self.sh("dumpsys deviceidle whitelist"), re.M)),
            "prefs": prefs,
            "paired": 'name="paired" value="true"' in shell_xml,
            "adb_key": "adbkey.bin" in prefs_list,
            "taken_at": time.strftime("%F %T"),
        }

    def grant_catalog(self, catalog: list[dict] | None = None) -> dict:
        """按清单首次授予；写账本；返回 {granted, failed, unsupported, already}"""
        cur = parse_appops(self.sh(f"appops get {self.pkg}"))
        todo, unsupported = plan_grants(cur, catalog)
        res = {"report_only": {o: cur.get(o) for o in REPORT_ONLY_OPS if o in cur}, "granted": [], "failed": [], "unsupported": [c["op"] for c in unsupported],
               "already": [c["op"] for c in (catalog or GRANT_CATALOG) if cur.get(c["op"]) == c["mode"]]}
        for t in todo:
            self.sh(f"appops set {self.pkg} {t['op']} {t['mode']}")
            now = parse_appops(self.sh(f"appops get {self.pkg}")).get(t["op"])
            rec = {"ts": time.strftime("%F %T"), "pkg": self.pkg, "serial": self.serial, "op": t["op"], "prev": t["prev"], "set": t["mode"], "now": now, "why": t["why"]}
            ledger_append(rec)
            (res["granted"] if now == t["mode"] else res["failed"]).append(rec)
        return res

    def revoke_from_ledger(self) -> list[str]:
        out = []
        for rec in reversed(ledger_read(self.pkg)):
            if rec["now"] == rec["set"]:
                self.sh(f"appops set {self.pkg} {rec['op']} {rec['prev']}")
                out.append(f"{rec['op']}: {rec['set']} → {rec['prev']}")
        return out

    def repair(self, lost: list[dict]) -> list[str]:
        log = []
        for argv in repair_commands(self.pkg, lost):
            if argv[0] == "@a11y":
                cur = self.sh("settings get secure enabled_accessibility_services").strip()
                self.sh(f"settings put secure enabled_accessibility_services '{a11y_new_value(cur, self.pkg)}'")
                self.sh("settings put secure accessibility_enabled 1")
                log.append("a11y: 写回列表")
            else:
                out = self.sh(" ".join(argv)).strip()
                log.append(" ".join(argv) + (f" -> {out}" if out else ""))
        return log


def ledger_append(rec: dict) -> None:
    os.makedirs(os.path.dirname(LEDGER), exist_ok=True)
    with open(LEDGER, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def ledger_read(pkg: str) -> list[dict]:
    if not os.path.exists(LEDGER):
        return []
    return [r for r in (json.loads(line) for line in open(LEDGER, encoding="utf-8") if line.strip()) if r.get("pkg") == pkg]


# ---------- 亮屏（BUG-19：熄屏时装机确认框 / 权限弹窗会被拦掉或超时） ----------
# 只发 KEYCODE_WAKEUP：幂等（已亮屏时无副作用），不动锁屏密码、不发手势、不调 dismiss-keyguard。
WAKEUP_LINE = "input keyevent KEYCODE_WAKEUP"
# 锁屏态只看不写：dumpsys window policy 给 mShowingLockscreen/mDreamingLockscreen，
# dumpsys window 给 KeyguardController 的 isStatusBarKeyguard（Android 10 之后才有；老 ROM 两条 grep 可能都为空）。
LOCKSCREEN_LINE = ("dumpsys window policy | grep -E 'mShowingLockscreen|mDreamingLockscreen'; "
                   "dumpsys window | grep -E 'isStatusBarKeyguard'")
# 亮屏成败看两处：退出码（Phone.sh_rc）与输出词表。只看词表会漏判两种真实失败——
# ① adb 超时：Phone.run 把 TimeoutExpired 吞成空串，于是「没输出」被当成成功；
# ② input 服务挂了：rc=1 但文案是 "Failure calling service input: Broken pipe (32)"，旧词表里没有 fail*。
# 成功路径不受影响：KEYCODE_WAKEUP 成功时 rc=0 且 input 一个字都不输出，两条判据都不触发。
# 词表只做补强：rc≠0 已经判了失败，文案用来把原因打进 stderr；rc=0 时命中词表（如 Exception/error）照样算失败。
WAKEUP_ERR = re.compile(
    r"(?i)\b(error|exception|failure|fail|failed|unable|cannot|can't|not found|no devices|offline|killed"
    r"|broken pipe|dead object|timed out|timeout)\b"
)
LOCKSCREEN_ON = re.compile(r"(?:mShowingLockscreen|mDreamingLockscreen|isStatusBarKeyguard)=true")
WAKEUP_FAIL_RC = 4  # 和既有的 2（install 失败）/ 3（设备不在线）分开：亮屏失败 = 根本没进安装


def wake(ph: "Phone", phase: str) -> bool:
    """发一次 KEYCODE_WAKEUP。rc≠0 或输出命中错误词就打印到 stderr 并返回 False，由调用方决定中断还是继续——不吞。

    走 sh_rc（带退出码）：超时 = 失败（Phone.run 会把 TimeoutExpired 吞成空串，那种「静默成功」正是 BUG-19 想拦的）。
    """
    rc, out = ph.sh_rc(WAKEUP_LINE, timeout=15)
    out = out.strip()
    if rc != 0:
        print(f"亮屏失败（{phase}）: adb shell 退出码 {rc}" + (f"：{out}" if out else ""), file=sys.stderr)
        return False
    if out and WAKEUP_ERR.search(out):
        print(f"亮屏失败（{phase}）: {out}", file=sys.stderr)
        return False
    return True


def lockscreen_hint(ph: "Phone") -> bool:
    """设备在锁屏：只打印提示让人去解，不尝试绕过（不改密码、不发手势、不 dismiss keyguard）。"""
    if LOCKSCREEN_ON.search(ph.sh(LOCKSCREEN_LINE)):
        print("提示：设备处于锁屏，安装确认可能被拦，请手动解锁")
        return True
    return False


def print_grants(res: dict) -> None:
    print(f"首次授予：成功 {len(res['granted'])}，失败 {len(res['failed'])}，ROM 不支持 {res['unsupported']}，本来就是目标值 {res['already']}")
    print(f"  只读(不写)：{res.get('report_only')}")
    for r in res["failed"]:
        print(f"  失败: {r['op']} 设成 {r['set']} 后读回 {r['now']}（ROM 拒绝 shell 写入？）")
    for m in MANUAL_ONLY:
        print(f"  需人工: {m['item']} — {m['why']}；最小步骤：{m['step']}")


def cmd_install(args) -> int:
    ph = Phone(args.serial, args.pkg)
    if not ph.wait_online(args.wait):
        print("设备一直不在线（等待超时），未安装；断联不算失败，稍后重跑", file=sys.stderr)
        return 3
    before = ph.snapshot()
    # BUG-19：装前亮屏（熄屏时 install -r 的厂商确认框会被拦掉，或静默超时）
    if not wake(ph, "安装前"):
        print("未安装：亮屏失败，install -r 会因熄屏被系统确认框拦掉；看一眼设备再重跑", file=sys.stderr)
        return WAKEUP_FAIL_RC
    lockscreen_hint(ph)
    out = ph.run("install", "-r", args.apk, timeout=300)
    print("install:", out.strip())
    if "Success" not in out:
        # 安装期 USB 常掉线：等回来重试一次
        if ph.wait_online(args.wait) and "Success" not in (out := ph.run("install", "-r", args.apk, timeout=300)):
            print("install 失败:", out.strip(), file=sys.stderr)
            return 2
    time.sleep(8)  # 让系统重绑监听 / 应用自愈先跑
    ph.wait_online(args.wait)
    # BUG-19：安装完成后、授权补救/复检之前再亮一次（权限弹窗同样在熄屏下被拦或超时）。
    # 此时包已经装上了：不中断补救与报告（否则把能补的项白丢），这次失败只进退出码 + 喊到 stderr。
    wake_after = wake(ph, "安装后授权补救前")
    lockscreen_hint(ph)
    after = ph.snapshot()
    lost = diff(before, after)
    actions: list[str] = []
    if lost and not args.no_repair:
        actions = ph.repair(lost)
        time.sleep(5)
        after2 = ph.snapshot()
        still = diff(before, after2)
    else:
        after2, still = after, lost
    grants = ph.grant_catalog()
    print_grants(grants)
    report = {"before": before, "after": after, "lost_first": lost, "repair": actions, "lost_final": still, "after_repair": after2, "first_grants": grants}
    path = args.report or f"/tmp/phone_grants_{int(time.time())}.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print(f"丢失(装后即时) {len(lost)} 项，补救 {len(actions)} 条，最终仍缺 {len(still)} 项；报告 {path}")
    for it in still:
        print("  仍缺:", it["item"], "-", it["detail"])
    rc = 1 if still else 0
    if not wake_after:
        print("注意：安装后亮屏失败，授权补救/复检可能被系统弹窗挡掉，「仍缺」不可全信", file=sys.stderr)
        rc = rc or WAKEUP_FAIL_RC
    return rc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("snapshot", "install", "grant", "revoke"):
        p = sub.add_parser(name)
        if name in ("snapshot", "install"):
            p.add_argument("target")
        p.add_argument("-s", "--serial", default=os.environ.get("PAM_PHONE_SERIAL"))
        p.add_argument("--pkg", default=GOV_PKG)
        p.add_argument("--allow-daily", action="store_true")
        if name == "install":
            p.add_argument("--no-repair", action="store_true")
            p.add_argument("--wait", type=int, default=600)
            p.add_argument("--report")
    c = sub.add_parser("compare")
    c.add_argument("before")
    c.add_argument("after")
    a = ap.parse_args(argv)
    if a.cmd == "compare":
        lost = diff(json.load(open(a.before, encoding="utf-8")), json.load(open(a.after, encoding="utf-8")))
        for it in lost:
            print("丢失:", it["item"], "-", it["detail"], "（可自动补）" if it["fix"] else "（只能报告）")
        print(f"共 {len(lost)} 项丢失")
        return 1 if lost else 0
    guard_pkg(a.pkg, a.allow_daily)
    if a.cmd == "grant":
        res = Phone(a.serial, a.pkg).grant_catalog()
        print_grants(res)
        return 1 if res["failed"] else 0
    if a.cmd == "revoke":
        for line in Phone(a.serial, a.pkg).revoke_from_ledger():
            print("已回收", line)
        return 0
    if a.cmd == "snapshot":
        a.apk = None
        json.dump(Phone(a.serial, a.pkg).snapshot(), open(a.target, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        return 0
    a.apk = a.target
    return cmd_install(a)


if __name__ == "__main__":
    sys.exit(main())
