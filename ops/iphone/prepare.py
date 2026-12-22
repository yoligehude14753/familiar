#!/usr/bin/env python3
"""Mac 上一键准备 iPhone 操控版（手机用数据线连着）：读 UDID → 配对（手机上点「信任」）→ 开发者模式 → 装包 →
生成配对文件并放进 Familiar 操控的「文稿」→ 列出手机上还要亲手做的事。

默认只打印要做什么（能读到的设备和 UDID 照样列出来，不配对、不改手机）；加 --apply 才执行。
由 ops/iphone/prepare.sh 调（它准备好装着 pymobiledevice3 的 venv）。用的都是开源工具，不要 Xcode。
做法参照 Poki 桌面端（desktop/core/src/device/container.rs：电脑上配对，把配对文件经 house_arrest 放进 App）。
Poki 用 VendContainer（只有开发签名的包允许）；这里用 VendDocuments，要求操控版 Info.plist 开 UIFileSharingEnabled，
Ad Hoc 包也能用；App 打开时从「文稿」收下再删掉原件（LinkVault.importFromDocuments）。

退出码：0 做完；1 用法不对；2 某一步失败；3 还有要人在手机上做的事（做完再跑一次）。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import plistlib
import re
import sys
import tempfile
import urllib.request
from pathlib import Path

BUNDLE_ID = "dev.yoli.pam.ios.control"
MIN_IOS = (17, 4)
DL_MANIFEST = "https://familiar.yoliyoli.uk/_site/dl.json"
OUT_DIR = Path.home() / "Library/Application Support/FamiliarIPhone"
REMOTE_NAME = "/Documents/pairing.mobiledevicepairing"

APPLY = False


def say(text: str = "") -> None:
    print(text, flush=True)


def plan(step: str) -> None:
    say(("  执行：" if APPLY else "  将会：") + step)


def version_tuple(v: str) -> tuple[int, int]:
    parts = (v.split(".") + ["0", "0"])[:2]
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        return 0, 0


def print_plan() -> None:
    say("准备 iPhone 操控版（默认只打印；加 --apply 才执行）")
    say("  1. 找到用数据线连着的 iPhone，读出 UDID（给开发者账号注册设备用）")
    say("  2. 配对：手机上会弹「要信任此电脑吗」，点「信任」并输入锁屏密码")
    say("  3. 检查系统版本（至少 iOS 17.4）和开发者模式；没开就让「设置」里出现开发者模式开关")
    say("  4. 允许这台 Mac 的配对在网络上使用（Familiar 操控在手机上连自己时要用）")
    say("  5. 安装 Familiar 操控（--ipa 指定，默认从下载页取）；如果是开发描述文件签的，顺手信任开发者")
    say(f"  6. 生成配对文件（存在 {OUT_DIR}/<UDID>.mobiledevicepairing，只有你能读），放进 Familiar 操控的「文稿」")
    say("  7. 列出手机上还要你亲手做的事")
    say()


def load_pmd():
    try:
        import pymobiledevice3  # noqa: F401
        return True
    except ImportError:
        return False


async def list_usb_devices() -> list[str]:
    from pymobiledevice3.usbmux import list_devices
    devices = await list_devices()
    seen: list[str] = []
    for d in devices:
        if d.is_usb and d.serial not in seen:
            seen.append(d.serial)
    return seen


def fetch_ipa(spec: str | None) -> Path | None:
    if spec and not re.match(r"^https?://", spec):
        p = Path(spec).expanduser()
        if not p.is_file():
            raise SystemExit(f"找不到安装包：{p}")
        return p
    url = spec
    if not url:
        try:
            with urllib.request.urlopen(DL_MANIFEST, timeout=20) as r:
                manifest = json.load(r)
            url = ((manifest.get("ios") or {}).get("control") or {}).get("url")
        except Exception as e:  # noqa: BLE001
            say(f"  读不到下载页清单（{e}）")
        if not url:
            say("  下载页上还没有操控版的安装包：用 --ipa 指定 .ipa 文件或链接；这次跳过安装。")
            return None
    plan(f"下载安装包 {url}")
    if not APPLY:
        return None
    fd, tmp = tempfile.mkstemp(suffix=".ipa")
    os.close(fd)
    urllib.request.urlretrieve(url, tmp)
    return Path(tmp)


def profile_of(ipa: Path) -> dict | None:
    """安装包里的描述文件（embedded.mobileprovision 是签过名的 plist，取中间的 XML）。"""
    import zipfile
    with zipfile.ZipFile(ipa) as z:
        name = next((n for n in z.namelist() if re.match(r"Payload/[^/]+\.app/embedded\.mobileprovision$", n)), None)
        if not name:
            return None
        raw = z.read(name)
    start, end = raw.find(b"<?xml"), raw.find(b"</plist>")
    if start < 0 or end < 0:
        return None
    return plistlib.loads(raw[start:end + len(b"</plist>")])


async def run(args) -> int:
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.services.amfi import AmfiService
    from pymobiledevice3.services.house_arrest import HouseArrestService
    from pymobiledevice3.services.installation_proxy import InstallationProxyService

    udids = await list_usb_devices()
    if not udids:
        say("没找到用数据线连着的 iPhone。插上线、解锁手机后再跑一次。")
        return 2
    if args.udid:
        if args.udid not in udids:
            say(f"{args.udid} 没连着。连着的：{', '.join(udids)}")
            return 1
        udid = args.udid
    elif len(udids) > 1:
        say("连着好几台 iPhone，用 --udid 选一台：")
        for u in udids:
            say(f"  {u}")
        return 1
    else:
        udid = udids[0]
    say(f"UDID：{udid}（开发者账号里注册设备用这个）")
    if not APPLY:
        print_plan()
        say("没执行任何改动。确认后加 --apply 再跑一次。")
        return 0

    say("配对：手机上弹出「要信任此电脑吗」时点「信任」，再输入锁屏密码。")
    lockdown = await create_using_usbmux(serial=udid, autopair=True, pair_timeout=180)
    pending: list[str] = []
    try:
        values = lockdown.all_values
        ios = values.get("ProductVersion", "")
        say(f"已配对：{values.get('DeviceName', 'iPhone')}，{values.get('ProductType', '')}，iOS {ios}")
        if version_tuple(ios) < MIN_IOS:
            say(f"这台手机是 iOS {ios}，操控版至少要 iOS 17.4。先在 设置 › 通用 › 软件更新 升级。")
            return 2

        if not await lockdown.get_developer_mode_status():
            plan("让「设置」里出现开发者模式开关")
            try:
                await AmfiService(lockdown).reveal_developer_mode_option_in_ui()
            except Exception as e:  # noqa: BLE001
                say(f"  没能让开关出现（{e}），在手机上照下面的路径找。")
            pending.append("打开开发者模式：设置 › 隐私与安全性 › 开发者模式，打开后手机重启，重启后在提示里点「打开」并输入锁屏密码")

        plan("允许这台 Mac 的配对在网络上使用")
        await lockdown.set_enable_wifi_connections(True)

        record = dict(lockdown.pair_record or {})
        if not record:
            say("没拿到配对记录。拔掉数据线重插，再跑一次。")
            return 2
        record.setdefault("UDID", udid)
        if not record.get("WiFiMACAddress") and values.get("WiFiAddress"):
            record["WiFiMACAddress"] = values["WiFiAddress"]
        missing = [k for k in ("DeviceCertificate", "HostPrivateKey", "HostCertificate", "RootPrivateKey", "RootCertificate",
                               "SystemBUID", "HostID", "WiFiMACAddress") if not record.get(k)]
        if missing:
            say(f"配对记录缺 {', '.join(missing)}，Familiar 操控用不了。拔掉数据线重插，再跑一次。")
            return 2
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        os.chmod(OUT_DIR, 0o700)
        pairing_path = OUT_DIR / f"{udid}.mobiledevicepairing"
        data = plistlib.dumps(record, fmt=plistlib.FMT_XML)
        fd = os.open(pairing_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        say(f"配对文件已存：{pairing_path}（内容不打印）")

        if not args.skip_install:
            ipa = fetch_ipa(args.ipa)
            if ipa:
                plan(f"安装 {ipa.name}")
                async with InstallationProxyService(lockdown=lockdown) as installer:
                    await installer.install_from_local(ipa)
                profile = profile_of(ipa)
                if profile and profile.get("Entitlements", {}).get("get-task-allow"):
                    plan("信任开发者（开发描述文件签的包）")
                    try:
                        await AmfiService(lockdown).trust_app_signer(profile["UUID"])
                    except Exception as e:  # noqa: BLE001
                        say(f"  没能自动信任（{e}）")
                        pending.append("信任开发者：设置 › 通用 › VPN 与设备管理，点开发者，点「信任」")

        plan("把配对文件放进 Familiar 操控的「文稿」")
        try:
            afc = await HouseArrestService.create(lockdown, BUNDLE_ID, documents_only=True)
            async with afc:
                await afc.set_file_contents(REMOTE_NAME, data)
            say("  已放好；打开 Familiar 操控时会自己收下。")
        except Exception as e:  # noqa: BLE001
            say(f"  没放进去（{e}）。")
            say(f"  改用隔空投送：把 {pairing_path} 发到这台 iPhone，选「Familiar 操控」打开。")
            pending.append("把配对文件隔空投送到手机，用 Familiar 操控打开")
    finally:
        await lockdown.close()

    pending += [
        "打开 设置 › 开发者 › 启用 UI 自动化（开发者模式打开以后才有「开发者」这一项）",
        "打开 Familiar 操控，按引导点「打开本机连接」，系统问要不要添加 VPN 配置时选「允许」",
        "以后手机每次重启：打开 Familiar 操控时要联网一次，第一次让它操作时输一次锁屏密码",
    ]
    say()
    say("手机上还要你做：")
    for i, p in enumerate(pending, 1):
        say(f"  {i}. {p}")
    return 3 if any(p.startswith(("打开开发者模式", "信任开发者", "把配对文件")) for p in pending) else 0


def main() -> int:
    global APPLY
    ap = argparse.ArgumentParser(description="准备 iPhone 操控版（默认只打印，--apply 才执行）")
    ap.add_argument("--apply", action="store_true", help="真的执行（配对、装包、放配对文件）")
    ap.add_argument("--udid", help="连着好几台时选一台")
    ap.add_argument("--ipa", help="操控版安装包：本地 .ipa 路径或链接；不给就从下载页取")
    ap.add_argument("--skip-install", action="store_true", help="不装包（已经装好了，只要配对文件）")
    ap.add_argument("--list", action="store_true", help="只列出连着的 iPhone 和 UDID")
    args = ap.parse_args()
    APPLY = args.apply
    if not load_pmd():
        print_plan()
        say("这台 Mac 还没有 pymobiledevice3：ops/iphone/prepare.sh --apply 会先装好再执行。")
        return 0 if not APPLY else 2
    if args.list:
        udids = asyncio.run(list_usb_devices())
        for u in udids:
            say(u)
        if not udids:
            say("没找到用数据线连着的 iPhone。")
        return 0
    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
