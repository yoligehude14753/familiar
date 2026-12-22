#!/bin/bash
# ConsentOnce.swift 的本机回归测试：档位第三次迁移（ask 清掉、deny / allow 保留、幂等、迁移后再选 ask 生效）和系统授权引导每种只做一次。
# 跑法：bash macos/scripts/test_consent_once.sh；需要 Command Line Tools 的 swiftc。
# 只用临时 UserDefaults suite（pam-test-consent-once-<pid>，跑完连 plist 一起删掉），不碰 dev.yoli.pam.mac 的真实偏好。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-consent-once.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT  # 下面 SUITE 就绪后会把 trap 换成带清 plist 的版本（同样清 ${OUT}）
mkdir -p "$OUT"
cat >"$OUT/main.swift" <<'MAIN'
import Foundation
var fails = 0
func check(_ name: String, _ ok: Bool, _ note: String = "") { if !ok { fails += 1 }; print(ok ? "ok  " : "FAIL", name, note) }

let suite = CommandLine.arguments[1]
let d = UserDefaults(suiteName: suite)!
let caps = ["computer_control", "system_run", "files_read", "files_write", "clipboard_read", "clipboard_write", "location"]
/// 同 Store.policy：没设过的默认始终允许
func policy(_ cap: String) -> String { d.string(forKey: "perm." + cap) ?? "allow" }

// 升级前：v2 迁移留下的状态
d.set(true, forKey: "perm.migrated.v2")
d.set("ask", forKey: "perm.computer_control")
d.set("ask", forKey: "perm.files_write")
d.set("deny", forKey: "perm.system_run")
d.set("allow", forKey: "perm.files_read")
d.set(["/Users/x/Private"], forKey: "perm.blocked_folders")
d.set(true, forKey: "perm.screen_requested")

ConsentOnce.clearAskPolicies(d, capabilities: caps)
check("ask 被清掉，回到「没设过」的默认档", d.object(forKey: "perm.computer_control") == nil && d.object(forKey: "perm.files_write") == nil
      && policy("computer_control") == "allow" && policy("files_write") == "allow")
check("deny 保留", policy("system_run") == "deny")
check("allow 保留", d.string(forKey: "perm.files_read") == "allow")
check("没设过的仍是默认", d.object(forKey: "perm.location") == nil && policy("location") == "allow")
check("别的 perm.* 键不动", d.stringArray(forKey: "perm.blocked_folders") == ["/Users/x/Private"] && d.bool(forKey: "perm.screen_requested") && d.bool(forKey: "perm.migrated.v2"))
check("写了迁移标记", d.bool(forKey: ConsentOnce.migratedKey))

// 迁移后用户再手动选「每次询问」：照常生效，再跑迁移也不清
d.set("ask", forKey: "perm.computer_control")
ConsentOnce.clearAskPolicies(d, capabilities: caps)
ConsentOnce.clearAskPolicies(d, capabilities: caps)
check("迁移后再选 ask 生效、不被再清", policy("computer_control") == "ask")
check("幂等：重复跑结果不变", policy("system_run") == "deny" && policy("files_read") == "allow" && policy("files_write") == "allow")

// 全新安装：没有任何档位，迁移只写标记
let fresh = suite + "-fresh"
let f = UserDefaults(suiteName: fresh)!
ConsentOnce.clearAskPolicies(f, capabilities: caps)
check("全新安装只写标记", f.bool(forKey: ConsentOnce.migratedKey) && caps.allSatisfy { f.object(forKey: "perm." + $0) == nil })

// 系统授权引导：每种只一次，各种之间互不影响，写进偏好（重启后还在）
check("没引导过", !ConsentOnce.guided(d, "screen"))
ConsentOnce.markGuided(d, "screen")
check("引导过一次后记住", ConsentOnce.guided(d, "screen") && d.bool(forKey: "perm.guided.screen"))
check("别的授权各算各的", !ConsentOnce.guided(d, "accessibility") && !ConsentOnce.guided(d, "files") && !ConsentOnce.guided(d, "automation") && !ConsentOnce.guided(d, "location"))
check("引导标记不被档位迁移清掉", { ConsentOnce.clearAskPolicies(d, capabilities: caps); return ConsentOnce.guided(d, "screen") }())

d.removePersistentDomain(forName: suite); f.removePersistentDomain(forName: fresh)  // exit 不走 defer，这里显式清
d.synchronize(); f.synchronize()
print(fails == 0 ? "全部通过" : "有 \(fails) 处失败")
exit(fails == 0 ? 0 : 1)
MAIN
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 build_app.sh：遮掉 CLT 里重复的 modulemap
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
swiftc ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/main.swift" Sources/PamMac/ConsentOnce.swift) "$OUT/main.swift"
SUITE="pam-test-consent-once-$$"
trap 'rm -f "$HOME/Library/Preferences/$SUITE.plist" "$HOME/Library/Preferences/$SUITE-fresh.plist"; rm -rf "$OUT"' EXIT  # removePersistentDomain 会留一个空 plist
"$OUT/run" "$SUITE"

# 接线检查：迁移必须排在 v2 之后、改档前也先迁；缺授权引导只许经 guide（一次性标记），不再有按时间重弹的逻辑
grep -q 'migratePermsV2()' Sources/PamMac/Store.swift && grep -A1 'migratePermsV2()$' Sources/PamMac/Store.swift | grep -q 'ConsentOnce.clearAskPolicies' \
  || { echo "FAIL Store.migratePerms 没有在 v2 之后接 v3 迁移"; exit 1; }
grep -A1 'static func setPolicy' Sources/PamMac/Store.swift | grep -q 'migratePerms()' || { echo "FAIL setPolicy 没有先跑迁移"; exit 1; }
grep -q 'ConsentOnce.guided(d, k.rawValue)' Sources/PamMac/SystemAccess.swift || { echo "FAIL SystemAccess.guide 没用一次性标记"; exit 1; }
! grep -n 'lastGuide' Sources/PamMac/*.swift || { echo "FAIL 还留着按时间重弹的 lastGuide"; exit 1; }
echo "ok   接线检查"
