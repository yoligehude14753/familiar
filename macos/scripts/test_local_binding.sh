#!/bin/bash
# LocalBinding.swift 的回归测试：host_id 核对（任何一边空 / 形状不对都不拦）、本机核回退与启动的放行条件、退休标记（数据移进存档、不删、写 retired.json、二次退休不再移）、
# 退休目标挑选（只挑确实在答话且 host_id 对不上的）。
# 跑法：bash macos/scripts/test_local_binding.sh；需要 Command Line Tools 的 swiftc。编译产物在 $TMPDIR/pam-test-local-binding.XXXXXX（私有目录，跑完自动删）。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-local-binding.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
mkdir -p "$OUT/home"
export HOME="$OUT/home" CFFIXED_USER_HOME="$OUT/home" TMPDIR="$OUT/home/"
cat >"$OUT/main.swift" <<'MAIN'
import Foundation
var fails = 0
func eq<T: Equatable>(_ a: T, _ b: T, _ what: String) { if a != b { fails += 1; print("FAIL \(what)：\(a) != \(b)") } }
let A = "aaaaaaaaaaaaaaaa", B = "bbbbbbbbbbbbbbbb"
// 对不上才算不一致
eq(Binding.mismatch(bound: A, got: B), true, "不同 host_id")
eq(Binding.mismatch(bound: A, got: A.uppercased()), false, "大小写不敏感")
eq(Binding.mismatch(bound: "", got: B), false, "没绑定不拦")
eq(Binding.mismatch(bound: A, got: ""), false, "老 Core 没给 host_id 不拦")
eq(Binding.mismatch(bound: A, got: "short"), false, "形状不对当没有")
eq(Binding.valid("a1aaaaaaaaaaaaaa"), false, "base32 没有 1")
// 本机核回退
eq(Binding.allowsLocal(bound: "", localHostID: B, hasOtherEntries: true), false, "配了服务器、没绑定：不回退本机核")
eq(Binding.allowsLocal(bound: "", localHostID: B, hasOtherEntries: false), true, "没别的入口：可以用本机核")
eq(Binding.allowsLocal(bound: A, localHostID: A, hasOtherEntries: true), true, "绑的就是本机核")
eq(Binding.allowsLocal(bound: A, localHostID: B, hasOtherEntries: false), false, "绑的是别的：不接")
eq(Binding.allowsLocal(bound: A, localHostID: "", hasOtherEntries: false), false, "老本机核认不出：不接")
// 启动本机核
eq(Binding.allowsStartingLocal(bound: "", boundViaLoopback: false, hasOtherEntries: true), false, "配了服务器：不起")
eq(Binding.allowsStartingLocal(bound: "", boundViaLoopback: false, hasOtherEntries: false), true, "没别的入口：起")
eq(Binding.allowsStartingLocal(bound: A, boundViaLoopback: true, hasOtherEntries: true), true, "绑在本机核：起")
eq(Binding.allowsStartingLocal(bound: A, boundViaLoopback: false, hasOtherEntries: false), false, "绑在别处：不起")
// 退休标记
let fm = FileManager.default
let dir = fm.temporaryDirectory.appendingPathComponent("pam-retire-\(UUID().uuidString)")
try fm.createDirectory(at: dir, withIntermediateDirectories: true)
try "db".write(to: dir.appendingPathComponent("pam.db"), atomically: true, encoding: .utf8)
try fm.createDirectory(at: dir.appendingPathComponent("blobs"), withIntermediateDirectories: true)
try "log".write(to: dir.appendingPathComponent("pam-core.log"), atomically: true, encoding: .utf8)
eq(RetireMarker.exists(in: dir), false, "还没退休：没有标记")
let arch = try RetireMarker.retire(dir, to: B, now: Date(timeIntervalSince1970: 1_800_000_000))
eq(RetireMarker.exists(in: dir), true, "退休后：标记存在")
eq(fm.fileExists(atPath: arch.appendingPathComponent("pam.db").path), true, "数据移进存档")
eq(fm.fileExists(atPath: arch.appendingPathComponent("blobs").path), true, "目录也移进存档")
eq(fm.fileExists(atPath: dir.appendingPathComponent("pam.db").path), false, "原位置不留")
eq(fm.fileExists(atPath: dir.appendingPathComponent("pam-core.log").path), true, "日志留在原地")
let m = RetireMarker.read(dir)
eq(m?["to"] as? String, B, "标记里记着去了哪台")
eq(m?["v"] as? Int, 1, "标记版本")
eq((m?["moved"] as? [String])?.sorted(), ["blobs", "pam.db"], "移走了哪些")
// 二次退休不再移、不嵌套
let arch2 = try RetireMarker.retire(dir, to: A)
eq(arch2.path, arch.path, "已退休：存档不变")
eq(RetireMarker.read(dir)?["to"] as? String, A, "已退休：只更新去向")
// 退休目标
let solo = LocalCoreService(label: "s", dataDir: dir, port: 18820), ha = LocalCoreService(label: "h", dataDir: dir, port: 18810)
eq(LocalRetirePlan.targets(bound: A, answers: [(solo, B), (ha, nil)]), [solo], "只退休在答话且对不上的")
eq(LocalRetirePlan.targets(bound: A, answers: [(solo, A), (ha, "")]), [], "绑的就是它 / 认不出：不动")
try? fm.removeItem(at: dir)
print(fails == 0 ? "OK" : "FAILED \(fails)")
exit(fails == 0 ? 0 : 1)
MAIN
# 个别机器的 CLT 里 swift 目录下有两份 SwiftBridging 的 modulemap（编译报 redefinition of module 'SwiftBridging'）：和别的 test_*.sh 一样用 VFS 覆盖把多出来的那份换成空文件，不改系统文件
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
swiftc ${ARGS[@]+"${ARGS[@]}"} -O -o "$OUT/t" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/main.swift" Sources/PamMac/LocalBinding.swift Sources/PamMac/Variant.swift) "$OUT/main.swift"
"$OUT/t"

# ── 设备身份（P0-3 纠偏）：forgetCore 不换 node_id，只有显式 rotateNodeID 才换 ─────────────────────────
# 「重置本机设置」（AppState.resetThisMac → Store.forgetCore）的语义是「重置这台 Mac 自己的设置、不碰别的设备」：
# 重置后用口令 / 加入链接连回同一台 Familiar，Core 认的必须还是原来那台设备，否则 Core 侧新建设备行、旧的 perm.* 与配对全丢、
# 设备列表出现重复条目。换身份只允许两处：被移除后成功切到本机与 FirstOpenView 的 node_taken「用新设备标识重试」。
# 真跑 Store.swift（UserDefaults 落在本测试可执行的私有域，不碰正式包），再对调用点做静态核对。
mkdir -p "$OUT/nid"
cat >"$OUT/nid/main.swift" <<'NODEID'
import Foundation
var fails = 0
func eq<T: Equatable>(_ a: T, _ b: T, _ what: String) { if a != b { fails += 1; print("FAIL \(what)：\(a) != \(b)") } }
let d = UserDefaults.standard
let suite = "dev.yoli.pam.tests." + UUID().uuidString
FirstRun._testBundleID = suite
KeychainGate.loginKeychainProbe = { false }
LegacyKeychain.readOne = { _ in fatalError("禁止访问系统凭据") }
let shape = { (v: String) in v.range(of: "^mac-[0-9a-f]{8}$", options: .regularExpression) != nil }

// 一台连过 Familiar 的 Mac：有身份、绑着那台 Core（还是经本机回环绑的）
d.set("mac-aaaaaaaa", forKey: "node_id")
d.set("aaaaaaaaaaaaaaaa", forKey: "bound_host")
d.set(true, forKey: "bound_local")
d.set(AppVariant.current.soloURL, forKey: "core_url")
eq(ShellBinding.update(refresh: "test-refresh", secret: "test-device", replace: true) { binding in
    binding.boundHost = "aaaaaaaaaaaaaaaa"
    binding.boundLocal = true
    binding.coreURL = AppVariant.current.soloURL
    binding.nodeID = "mac-aaaaaaaa"
}, true, "建立真实绑定快照")
eq(Store.boundLocal && ShellBinding.current.ownsLocalCore, true, "重置前有明确本机授权")
eq(Store.nodeID, "mac-aaaaaaaa", "重置前用的是已存的身份")

// 重置本机设置：状态清掉、身份不动
Store.forgetCore()
eq(Store.nodeID, "mac-aaaaaaaa", "forgetCore 不换 node_id（重置后连回同一台还是同一台设备）")
eq(d.string(forKey: "node_id"), "mac-aaaaaaaa", "node_id 落盘值没被改写")
eq(Store.boundHost, "", "forgetCore 清掉绑定")
eq(Store.boundLocal, false, "forgetCore 清掉本机回环绑定")
eq(d.string(forKey: "core_url"), nil, "forgetCore 清掉会话地址")
eq(Store.customEntry, nil, "forgetCore 清掉自选入口")
eq(ShellBinding.current.base, nil, "清掉快照中的入口")
eq(ShellBinding.current.ownsLocalCore, false, "不再授权启动本机核")
let cleared = SecretSession.load(bundleID: suite)
eq(cleared.isEmpty && cleared.migrated, true, "令牌及设备凭据一起清掉，禁止回迁旧凭据")

// 只有显式轮换才换（被移除后成功切到本机 / node_taken 重试走这条）
let fresh = Store.rotateNodeID()
eq(fresh, Store.nodeID, "rotateNodeID 返回值和 nodeID 一致")
eq(fresh != "mac-aaaaaaaa", true, "rotateNodeID 换掉了旧值")
eq(shape(fresh), true, "新身份是 mac- 加 8 位十六进制")
eq(d.string(forKey: "node_id"), fresh, "新身份立刻落盘")
Store.forgetCore()
eq(Store.nodeID, fresh, "轮换之后再 forgetCore 仍不换")

// 还没有身份时第一次读：生成一个并落盘（这是初始化，不是轮换）
d.removeObject(forKey: "node_id")
let born = Store.nodeID
eq(shape(born), true, "没有身份时生成 mac-xxxxxxxx")
eq(d.string(forKey: "node_id"), born, "生成的身份立刻落盘")

print(fails == 0 ? "node_id OK" : "node_id FAILED \(fails)")
exit(fails == 0 ? 0 : 1)
NODEID
swiftc ${ARGS[@]+"${ARGS[@]}"} -O -module-name PamMac -o "$OUT/nid/pam-binding-$(basename "$OUT")" scripts/lib/stubs/StoreDeps.swift $(python3 -I scripts/lib/swift_deps.py --stub scripts/lib/stubs/StoreDeps.swift --stub "$OUT/nid/main.swift" Sources/PamMac/Store.swift) "$OUT/nid/main.swift"
"$OUT/nid/pam-binding-$(basename "$OUT")"

# 静态核对调用点：去掉行尾注释后，rotateNodeID 的调用只该有 AppState / FirstOpenView 两条，Store 里一条都不该有（定义除外）
sfails=0
sok() { printf '  ✓ %s\n' "$1"; }
sbad() { sfails=$((sfails + 1)); printf '  ✗ %s\n' "$1"; }
calls="$(awk '{ line = $0; sub(/\/\/.*/, "", line); print FILENAME"\t"FNR"\t"line }' \
  Sources/PamMac/Store.swift Sources/PamMac/AppState.swift Sources/PamMac/FirstOpenView.swift | grep 'rotateNodeID' | grep -v 'static func rotateNodeID' || true)"
[ "$(printf '%s\n' "$calls" | grep -c .)" = "2" ] && sok "rotateNodeID 的调用正好两处" || sbad "rotateNodeID 调用点数量不对：$(printf '%s\n' "$calls" | tr '\n' ' ')"
printf '%s\n' "$calls" | grep -q 'AppState.swift' && sok "AppState 里显式采用已提交的候选身份" || sbad "AppState 里没有显式轮换"
printf '%s\n' "$calls" | grep -q 'FirstOpenView.swift' && sok "FirstOpenView 里显式轮换（node_taken 重试按钮）" || sbad "FirstOpenView 里没有显式轮换"
printf '%s\n' "$calls" | grep -q 'Store.swift' && sbad "Store 里有额外的 rotateNodeID 调用（forgetCore / nodeID 不该轮换）" || sok "Store 里没有额外调用（forgetCore 不轮换）"

forget_body="$(sed -n '/static func forgetCore()/,/^    }$/p' Sources/PamMac/Store.swift)"
grep -q 'ShellBinding.reset(' <<<"$forget_body" || sbad "forgetCore 没有重置完整绑定"
grep -q 'rotateNodeID' <<<"$forget_body" && sbad "forgetCore 里还在调 rotateNodeID" || sok "forgetCore 函数体里没有 rotateNodeID"
reset_body="$(sed -n '/func resetThisMac()/,/^    }$/p' Sources/PamMac/AppState.swift)"
grep -q 'Store.forgetCore()' <<<"$reset_body" && sok "resetThisMac 走 forgetCore" || sbad "resetThisMac 没调 forgetCore（静态核对失效）"
grep -q 'rotateNodeID' <<<"$reset_body" && sbad "resetThisMac 里换了 node_id" || sok "resetThisMac 不换 node_id"
grep -q 'OwnMachineEntry.clear()' <<<"$reset_body" && sok "resetThisMac 清掉自有机器 / mac-solo 接管记录" || sbad "resetThisMac 没清 OwnMachineEntry"
grep -q 'Keychain.clearSessionNow()' <<<"$reset_body" && sok "resetThisMac 同步彻底清掉 refresh_token + device_secret" || sbad "resetThisMac 没清 device_secret"
grep -q 'wrongCore = false' <<<"$reset_body" && sok "resetThisMac 清掉 wrongCore" || sbad "resetThisMac 没清 wrongCore"
own_body="$(sed -n '/func adoptSoloCore(/,/^    }$/p' Sources/PamMac/AppState.swift)"
apply_body="$(sed -n '/private func apply(/,/^    }$/p' Sources/PamMac/AppState.swift)"
if grep -q 'wasRemoved ? Store.newNodeID() : Store.nodeID' <<<"$own_body" &&
   ! grep -q 'resetThisMac()' <<<"$own_body" &&
   awk '/guard ShellBinding.update/ {save=NR} /Store.rotateNodeID\(to: nodeID\)/ {rotate=NR} END {exit !(save && rotate > save)}' <<<"$apply_body"; then
  sok "被移除后本机身份仅在换机提交成功后轮换"
else
  sbad "本机换机必须保留原绑定并在提交后轮换候选身份"
fi

if [ "$sfails" -gt 0 ]; then echo "FAILED ${sfails}（设备身份静态核对）"; exit 1; fi
echo "全部通过（LocalBinding + 设备身份）"
