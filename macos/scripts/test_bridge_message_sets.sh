#!/bin/bash
# 桥消息清单对照（r2 S25-F2）：web 发给壳的每条消息都登记在 web/src/lib/bridge.ts 的 NATIVE_MESSAGES（唯一清单）。
# shellAccepts 在 Mac 壳上恒为真，web 不会因为 Mac 不认识而换路，所以 Mac 的 WebView.swift 必须对清单里的每条都有 case "…"；
# Mac 确实不需要的写进下面的显式名单并注明原因。Windows 那边由 web/test/windowsShell.test.ts 拿同一张清单对 bridge.ts，这里不重复。
# 跑法：bash macos/scripts/test_bridge_message_sets.sh（从任意目录；只用 python3，不编译）
set -euo pipefail
cd "$(dirname "$0")/../.."
python3 - <<'PY'
import re, pathlib, sys

src = pathlib.Path("web/src/lib/bridge.ts").read_text(encoding="utf-8")
block = re.search(r"export const NATIVE_MESSAGES = \{(.*?)\} as const", src, re.S)
if not block:
    print("FAIL 找不到 web/src/lib/bridge.ts 的 NATIVE_MESSAGES"); sys.exit(1)
web = set(re.findall(r"'([a-z0-9_.]+)'\s*:", block.group(1)))

swift = pathlib.Path("macos/Sources/PamMac/WebView.swift").read_text(encoding="utf-8")
mac = {m for group in re.findall(r'case\s+((?:"[a-z0-9_.]+"\s*,?\s*)+):', swift) for m in re.findall(r'"([a-z0-9_.]+)"', group)}

# Mac 壳不需要的：只在别的壳上有意义，Mac 收到回「未知消息」，调用方按失败走浏览器做法
MAC_SKIP = {
    "window.show": "Windows 托盘唤回窗口；Mac 由菜单栏 / Dock 管",
    "update.connected": "Windows 壳借页面重连查更新；Mac 由 Updater 自己定时",
    "firstopen.entry": "同上", "firstopen.show": "同上", "firstopen.done": "同上",
    "localcore.install": "Windows 本机核安装；Mac 走原生安装流程", "localcore.progress": "同上",
    "share.check": "share_check 能力只在 Windows 壳声明",
    "privacy.show": "privacy_notice 能力只在 iPhone 壳声明",
}

# 可选跳过：网页那边正在删的旧消息（口令登录 firstopen.login：Windows 壳已物理删除、Mac 分流页是原生 FirstOpenView）。
# 还在清单里就按「不需要」跳过；网页删掉之后也不再把这一行算成漂移，免得两端删除节奏不同就红。
MAC_SKIP_OPTIONAL = {
    "firstopen.login": "Windows 分流页；Mac 分流页是原生 FirstOpenView",
}

missing = sorted(web - mac - set(MAC_SKIP) - set(MAC_SKIP_OPTIONAL))
stale_skip = sorted(set(MAC_SKIP) - web)
print(f"NATIVE_MESSAGES {len(web)} 条，Mac 壳认 {len(mac)} 条，显式不需要 {len(MAC_SKIP)} 条（另有可选跳过 {len(set(MAC_SKIP_OPTIONAL) & web)} 条）")
for m in missing:
    print(f"FAIL Mac 壳不认 web 发的 {m}（WebView.swift 没有 case \"{m}\"）")
for m in stale_skip:
    print(f"FAIL 不需要名单里的 {m} 已不在 NATIVE_MESSAGES，删掉这一行")
ok = not missing and not stale_skip
print("全部通过" if ok else f"{len(missing) + len(stale_skip)} 处问题")
sys.exit(0 if ok else 1)
PY
