#!/bin/bash
# 断开原因枚举（DisconnectReason.swift）纯逻辑单测：哪些断开记成入口故障、哪些不记、hello 被拒才重拉名册；换了文案也不影响判断（不再有中文 contains / 等号）。不建 App、不联网。
# 跑法：bash macos/scripts/test_disconnect_reason.sh
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-disconnect-reason.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
mkdir -p "$OUT"
cat >"$OUT/main.swift" <<'MAIN'
import Foundation
var fails = 0
func eq<T: Equatable>(_ a: T, _ b: T, _ label: String) { if a == b { print("  ✓ \(label)") } else { print("  ✗ \(label)：\(a) ≠ \(b)"); fails += 1 } }
typealias R = DisconnectReason

let notFault: [R] = [.helloRejected(code: "unauthorized", message: "令牌过期"), .removed, .notPrimary, .pinMismatch, .wrongCore, .clientTooOld, .coreTooOld, .dataReplaced,
                     .closedByUs, .wake, .cloudRecovered, .localStandby, .localHybridReady]
for r in notFault { eq(r.isEntryFault, false, "不记入口故障：\(r)") }
for r in [R.heartbeatTimeout, .helloTimeout, .failure("发送失败：x"), .failure("The network connection was lost.")] { eq(r.isEntryFault, true, "记入口故障：\(r)") }

// 只有 hello 被拒才重拉名册；原话里写什么都不影响，别的原因即使文案里带「hello 被拒」也不重拉
eq(R.helloRejected(code: "", message: "").refreshesRoster, true, "hello 被拒：重拉名册")
eq(R.helloRejected(code: "x", message: "换了说法").refreshesRoster, true, "hello 被拒：原话换了也重拉")
eq(R.failure("hello 被拒：伪造").refreshesRoster, false, "别的失败文案里带这几个字不算")
eq(R.failure("hello 被拒：伪造").isEntryFault, true, "同上：照常记入口故障")
for r in [R.removed, .wrongCore, .heartbeatTimeout, .closedByUs] { eq(r.refreshesRoster, false, "不重拉名册：\(r)") }
// 令牌被拒（unauthorized / 401 / 4401）单独认出来：纯中继下要清令牌转重新加入，不能当入口故障重连
eq(R.helloRejected(code: "unauthorized", message: "").isUnauthorizedHello, true, "unauthorized 算令牌被拒")
eq(R.helloRejected(code: "4401", message: "").isUnauthorizedHello, true, "4401 算令牌被拒")
eq(R.helloRejected(code: " UNAUTHORIZED ", message: "").isUnauthorizedHello, true, "大小写 / 空白容忍")
eq(R.helloRejected(code: "device_removed", message: "").isUnauthorizedHello, false, "device_removed 不是令牌被拒")
eq(R.failure("unauthorized").isUnauthorizedHello, false, "普通 failure 不算 hello 被拒")

// 错误码参与分类，用户只看到本地化提示。
let rejected = R.helloRejected(code: "unauthorized", message: "令牌过期").text
eq(rejected, "请重新登录 Familiar。", "令牌被拒时提示重新登录")
eq(rejected.localizedCaseInsensitiveContains("unauthorized"), false, "不显示内部错误码")
eq(rejected.contains("令牌过期"), false, "不显示远端原话")
eq(R.heartbeatTimeout.text, "Agent Computer 长时间没有回应。", "心跳超时文案")
let failure = R.failure("abc").text
eq(failure, "连接已断开", "未知错误显示断开提示")
eq(failure.contains("abc"), false, "不显示原始错误")

// 存活检测判死给的是枚举（PingLiveness 不再返回中文串）：这里只测枚举相等，判死时序在 test_entry_health.sh
eq(PingLiveness.Action.dead(.wake) == .dead(.heartbeatTimeout), false, "dead(.wake) 不等于 dead(.heartbeatTimeout)")
print(fails == 0 ? "全部通过" : "\(fails) 处失败"); exit(fails == 0 ? 0 : 1)
MAIN
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
swiftc -O ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/main.swift" Sources/PamMac/DisconnectReason.swift Sources/PamMac/EntryHealth.swift) "$OUT/main.swift"
"$OUT/run"
