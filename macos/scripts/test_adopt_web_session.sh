#!/bin/bash
# 验证 AppState.shouldAdoptWebSession：页面回传的过期会话（Core 重启后 hello_ok 名册变了，页面把整份旧会话原样存回来）不能覆盖原生刚轮换的刷新令牌。
# 不联网、不碰钥匙串。跑法：bash macos/scripts/test_adopt_web_session.sh；需要 python3 与 swiftc。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT=$(mktemp -d "${TMPDIR:-/tmp}/pam-test-adopt-web.XXXXXX")
trap 'rm -rf "$OUT"' EXIT
python3 -I - Sources/PamMac/AppState.swift "$OUT/main.swift" <<'PY'
import pathlib, sys
source = pathlib.Path(sys.argv[1]).read_text()
start = source.index('    nonisolated static func shouldAdoptWebSession(')
end = source.index('\n    }\n', start) + len('\n    }\n')
fn = source[start:end]
test = '''import Darwin
enum AppState {
''' + fn + '''}
var failed = 0
func check(_ name: String, _ got: Bool, _ want: Bool) { if got != want { print("FAIL \\(name): got \\(got) want \\(want)"); failed += 1 } }
// 原生还没有令牌（首次 / 退出登录后）：页面回传照收
check("no native token", AppState.shouldAdoptWebSession(savedAtMs: 1, hasNativeToken: false, nativeAppliedAtMs: 0), true)
// 不带 saved_at（配对流程 OwnMachineModel.adopt）：照收
check("no saved_at", AppState.shouldAdoptWebSession(savedAtMs: nil, hasNativeToken: true, nativeAppliedAtMs: 5_000), true)
// 页面自己刷新 / 登录后回传：saved_at 不早于原生最近一次拿令牌 → 收
check("web newer", AppState.shouldAdoptWebSession(savedAtMs: 6_000, hasNativeToken: true, nativeAppliedAtMs: 5_000), true)
check("web same ms", AppState.shouldAdoptWebSession(savedAtMs: 5_000, hasNativeToken: true, nativeAppliedAtMs: 5_000), true)
// 过期副本（原生 13:44 轮换后，页面 13:52 因名册变了把旧会话存回来）：不收
check("web stale", AppState.shouldAdoptWebSession(savedAtMs: 4_999, hasNativeToken: true, nativeAppliedAtMs: 5_000), false)
if failed > 0 { print("\\(failed) failed"); exit(1) }
print("ok")
'''
pathlib.Path(sys.argv[2]).write_text(test)
PY
CLT="$(xcode-select -p)"
ARGS=()
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 build_app.sh：遮掉 CLT 里重复的 modulemap（SwiftBridging 重复定义）
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
swiftc -O ${ARGS[@]+"${ARGS[@]}"} "$OUT/main.swift" -o "$OUT/t"
"$OUT/t"
