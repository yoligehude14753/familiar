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
    "share.check": "share_check 能力只在 Windows 壳声明",
    "privacy.show": "privacy_notice 能力只在 iPhone 壳声明",
}

# 这两条权限确认只在调用点显式判断 shellCan 后才发送。Mac 若声明该能力，也要有原生处理器。
exec_src = pathlib.Path("web/src/lib/execMode.ts").read_text(encoding="utf-8")
builtin = re.search(r"const MAC_BUILTIN[^=]*=\s*\[([^]]*)\]", src)
if builtin and "exec_mode_confirmation" not in builtin.group(1) and "exec_mode_confirmation" not in swift:
    for name in ("exec_mode.confirmation.get", "exec_mode.confirmation.save"):
        if re.search(r"if \(shellCan\('exec_mode_confirmation'\)\) \{\s*const r = await nativeCall[^\n]*type: '" + re.escape(name) + "'", exec_src):
            MAC_SKIP[name] = "Mac 未声明该能力，Web 按主机和账号记录确认"

missing = sorted(web - mac - set(MAC_SKIP))
stale_skip = sorted(set(MAC_SKIP) - web)
# W5-T3 统一传输桥 / OwnMachine React 桥的 Mac 端必须认的消息（即使 web 侧的清单还没合并过来也提前拦住）
T3_REQUIRED = {
    "transport.start", "transport.stop", "transport.status", "transport.rpc", "transport.cancel",
    "transport.http.open", "transport.http.chunk", "transport.http.end", "transport.http.ack", "transport.http.cancel",
    "transport.binary", "transport.ws.open", "transport.ws.send", "transport.ws.close",
    "transport.auth.login", "transport.auth.device", "transport.auth.refresh", "transport.auth.join", "transport.auth.cancel",
    "session.save", "session.clear",
    "node.projects.get", "node.projects.add", "node.projects.remove",
    "ownmachine.ssh.status", "ownmachine.ssh.start", "ownmachine.ssh.cancel", "ownmachine.ssh.retry",
    "ownmachine.ssh.trust_host_key", "ownmachine.ssh.engine_plan", "ownmachine.ssh.engine_install",
    "ownmachine.ssh.engine_cancel", "ownmachine.ssh.engine_start", "ownmachine.ssh.engine_skip",
    "ownmachine.ssh.model_test", "ownmachine.ssh.finish", "ownmachine.ssh.forget_pending",
    "permissions.blocked_apps.add", "permissions.blocked_apps.remove", "ownmachine.open",
}
missing_t3 = sorted(T3_REQUIRED - mac)
print(f"NATIVE_MESSAGES {len(web)} 条，Mac 壳认 {len(mac)} 条，显式不需要 {len(MAC_SKIP)} 条")
for m in missing:
    print(f"FAIL Mac 壳不认 web 发的 {m}（WebView.swift 没有 case \"{m}\"）")
for m in stale_skip:
    print(f"FAIL 不需要名单里的 {m} 已不在 NATIVE_MESSAGES，删掉这一行")
for m in missing_t3:
    print(f"FAIL W5-T3 必须支持的消息 {m} 在 WebView.swift 没有 case")
ok = not missing and not stale_skip and not missing_t3
print("全部通过" if ok else f"{len(missing) + len(stale_skip) + len(missing_t3)} 处问题")
sys.exit(0 if ok else 1)
PY
