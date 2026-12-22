#!/bin/bash
# 公网入口实测（macOS 原生层）：把真实的 CoreClient / ClaimLogin / FirstOpen / Noise / Tunnel / Store / DesktopCore 和
# smoke_public_entry.swift 编成可执行文件，只连一条入口跑完 用一条加入链接换会话 → 连接 → 上传 → 发消息收回复 → 下载比对。
# 不起 App、不碰正式包的 UserDefaults / 钥匙串。
# 跑：PAM_BOOTSTRAP="url1,url2,…" bash macos/scripts/smoke_public_entry.sh <加入链接> <smoke-节点名>
#   加入链接在服务器上出现（1 天内有效、只能用一次）；PAM_BOOTSTRAP = 这台 Core 的出厂入口（同 Info.plist PamBootstrap）
#   跑完 core/.venv/bin/python e2e/public_entry/approver.py delete-session <打印的 SESSION> 与同时 cleanup <节点名>。
set -euo pipefail
cd "$(dirname "$0")/.."
JOIN="${1:?加入链接}"; NODE="${2:?smoke- 节点名}"
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-smoke-public.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
ARGS=(); CLT="$(xcode-select -p)"; STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}\n' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
cp scripts/smoke_public_entry.swift "$OUT/main.swift"
S=Sources/PamMac
# 文件清单不手写：整包源码除 App 入口（PamMacApp.swift 的 @main）全编进来，加依赖不会再把清单落下来编不过
swiftc -swift-version 5 -target arm64-apple-macosx14.0 "${ARGS[@]}" -module-name PamMac -o "$OUT/smoke" \
  $(ls $S/*.swift | grep -v '/PamMacApp.swift$') "$OUT/main.swift"
"$OUT/smoke" -join "$JOIN" -node_id "$NODE" -display_name "公网实测 $NODE" -bootstrap "${PAM_BOOTSTRAP:-}"
