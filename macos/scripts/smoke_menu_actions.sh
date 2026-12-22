#!/bin/bash
# 干什么：在正在运行的 Familiar（Mac）上逐个点原生菜单里转给页面的项，读 WebView 的地址 / 页面文字，判断动作在页面就绪后真的执行了（D1：页面不发 ready 时这些全卡在 pending）。
# 怎么跑：bash macos/scripts/smoke_menu_actions.sh [PamMac 的 pid] [截图目录]   不给 pid 取第一个 PamMac 进程；给截图目录就每步截一张。退出码 = 失败项数。
# 需要：Familiar 已登录、主窗口开着、侧边栏有 目标/产物；终端有辅助功能权限（System Events 点菜单）；Command Line Tools 的 swiftc（编一个读 AX 的小工具）。
set -uo pipefail
PID="${1:-$(pgrep -f 'MacOS/PamMac' | head -1)}"; SHOTS="${2:-}"
[ -n "$PID" ] || { echo "没找到 PamMac 进程"; exit 2; }
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-smoke-menu.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT; [ -n "$SHOTS" ] && mkdir -p "$SHOTS"

# AX 小工具：url = 网页区域的地址（含 hash）；text <字> = 网页里有没有这段文字
cat >"$OUT/ax.swift" <<'SWIFT'
import AppKit
import ApplicationServices
let a = CommandLine.arguments, app = AXUIElementCreateApplication(pid_t(a[1])!)
func attr(_ e: AXUIElement, _ k: String) -> AnyObject? { var v: AnyObject?; AXUIElementCopyAttributeValue(e, k as CFString, &v); return v }
func kids(_ e: AXUIElement) -> [AXUIElement] { (attr(e, kAXChildrenAttribute) as? [AXUIElement]) ?? [] }
func web(_ e: AXUIElement, _ d: Int) -> AXUIElement? {
  if (attr(e, kAXRoleAttribute) as? String) == "AXWebArea" { return e }
  if d > 12 { return nil }
  for c in kids(e) { if let r = web(c, d + 1) { return r } }
  return nil
}
func has(_ e: AXUIElement, _ t: String, _ d: Int) -> Bool {
  for k in [kAXValueAttribute, kAXTitleAttribute, kAXDescriptionAttribute] where (attr(e, k) as? String) == t { return true }
  return d < 40 && kids(e).contains { has($0, t, d + 1) }
}
guard let w = web(app, 0) else { print("none"); exit(0) }
if a[2] == "url" { print(attr(w, kAXURLAttribute).map { "\($0)" } ?? "none") } else { print(has(w, a[3], 0) ? "yes" : "no") }
SWIFT
ARGS=()
CLT="$(xcode-select -p)"; STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 build_app.sh：遮掉 CLT 里重复的 modulemap
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
[ "$OUT/ax" -nt "$0" ] || swiftc -O ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/ax" "$OUT/ax.swift" || exit 2
ax() { "$OUT/ax" "$PID" "$@"; }

se() { osascript -e "tell application \"System Events\" to tell (first process whose unix id is $PID)" -e "$1" -e "end tell" >/dev/null 2>&1; }
menu() { se "set frontmost to true"; sleep 0.3; se "click menu item \"$2\" of menu 1 of menu bar item \"$1\" of menu bar 1"; }
key() { se "set frontmost to true"; sleep 0.4; osascript -e "tell application \"System Events\" to keystroke \"$1\" using {command down}" >/dev/null; }
esc() { se "set frontmost to true"; osascript -e 'tell application "System Events" to key code 53' >/dev/null; }
FAILS=0; N=0
check() {  # check <名字> <期望 hash 前缀 | text:文字>
  sleep 1.2; N=$((N+1)); local got
  if [[ "$2" == text:* ]]; then got="文字「${2#text:}」:$(ax text "${2#text:}")"; [[ "$got" == *:yes ]]
  else got=$(ax url); [[ "$got" == *"$2"* ]]; fi
  if [ $? = 0 ]; then echo "ok   ${1}  ${got}"; else echo "FAIL $1  得到 ${got}，应含 ${2}"; FAILS=$((FAILS+1)); fi
  [ -n "$SHOTS" ] && screencapture -x "$SHOTS/$(printf %02d $N)-$1.png"
}
# 主菜单名按 zh 包；每步先跳到别的页，免得「本来就在那一页」误判通过
menu 显示 目标;     check 显示-目标 '#/goals'
menu Familiar 设置…;    check Familiar-设置 '#/settings'
menu 显示 主要聊天; check 显示-主要聊天 '#/chat'
key ,;              check 按键-⌘逗号 '#/settings'
menu 显示 产物;     check 显示-产物 '#/artifacts'
menu 文件 新旁聊;   check 文件-新旁聊 '#/chat?s=new'
key 4;              check 按键-⌘4 '#/goals'
menu 文件 搜索…;    check 文件-搜索 '#/search'
key 1;              check 按键-⌘1 '#/chat'
menu 帮助 快捷键;   check 帮助-快捷键 'text:显示本帮助'; esc
menu 显示 目标; sleep 1
se 'click menu bar item 1 of menu bar 2'; sleep 0.6; se 'click menu item "设置…" of menu 1 of menu bar item 1 of menu bar 2'
check 菜单栏-设置 '#/settings'
echo "菜单动作：$N 项，失败 $FAILS"
exit $FAILS
