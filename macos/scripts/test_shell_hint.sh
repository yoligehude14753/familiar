#!/bin/bash
# 版本提示的判定（ShellVersionHint，Sources/PamMac/AppState.swift 里 <shell-hint> … </shell-hint> 那一段）：
# 直接从源码里把这一段抽出来，配一个纯 Swift 的 main 用 swiftc 编成可执行文件跑断言——测的就是壳里跑的那份代码，
# 不是抄一份。只读判定，不连网、不碰 UserDefaults。
# 跑：bash macos/scripts/test_shell_hint.sh；需要：Command Line Tools 的 swiftc（不需要 Xcode）。
# 用例：远端更旧 → 给提示；版本相同 → 不给；本机核没起 → 不给；远端更新 → 不给。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-shell-hint.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
SRC="Sources/PamMac/AppState.swift"
python3 - "$SRC" >"$OUT/hint.swift" <<'PY'
import re, sys
src = open(sys.argv[1], encoding="utf-8").read()
m = re.search(r"// <shell-hint>\n(.*?)^// </shell-hint>\n", src, re.S | re.M)
if not m:
    sys.exit("AppState.swift 里找不到 // <shell-hint> … // </shell-hint> 标记（判定逻辑被挪走了？）")
sys.stdout.write("import Foundation\n\n" + m.group(1))
PY
cat >"$OUT/main.swift" <<'TEST'
import Foundation

var failed = 0
func check(_ name: String, _ ok: Bool) { print(ok ? "ok   \(name)" : "FAIL \(name)"); if !ok { failed += 1 } }

// 四个用例（真机现场：远端那台是 0.5.1.7，本机 127.0.0.1 上跑的是 0.6.1）
let older = ShellVersionHint.decide(remoteVersion: "0.5.1.7", localVersion: "0.6.1", localHealthy: true, host: "remote.example")
check("远端更旧 → 给提示（带 host / 两个版本）", older == ShellVersionHint(host: "remote.example", remoteVersion: "0.5.1.7", localVersion: "0.6.1"))
check("远端更旧 → 提示里没有写死的地址（host 就是传进来的那个）", older?.host == "remote.example" && older?.localBase == "" && older?.localHostID == "")
check("版本相同 → 不给", ShellVersionHint.decide(remoteVersion: "0.6.1", localVersion: "0.6.1", localHealthy: true, host: "remote.example") == nil)
check("本机核没起 → 不给（版本旧也不提示）", ShellVersionHint.decide(remoteVersion: "0.5.1.7", localVersion: "0.6.1", localHealthy: false, host: "remote.example") == nil)
check("远端更新 → 不给", ShellVersionHint.decide(remoteVersion: "0.7.2", localVersion: "0.6.1", localHealthy: true, host: "remote.example") == nil)

// 边角：版本认不出来 / 缺 host / 只有一边有版本，一律不提示（宁可不提示，也不比错）
check("远端没有版本字段 → 不给", ShellVersionHint.decide(remoteVersion: nil, localVersion: "0.6.1", localHealthy: true, host: "h") == nil)
check("本机核没有版本字段（旧 Core）→ 不给", ShellVersionHint.decide(remoteVersion: "0.5.1.7", localVersion: nil, localHealthy: true, host: "h") == nil)
check("版本不是数字 → 不给", ShellVersionHint.decide(remoteVersion: "dev", localVersion: "0.6.1", localHealthy: true, host: "h") == nil)
check("空字符串版本 → 不给", ShellVersionHint.decide(remoteVersion: "", localVersion: "0.6.1", localHealthy: true, host: "h") == nil)
check("没有 host → 不给", ShellVersionHint.decide(remoteVersion: "0.5.1.7", localVersion: "0.6.1", localHealthy: true, host: " ") == nil)
check("host 去首尾空白", ShellVersionHint.decide(remoteVersion: "0.5.1.7", localVersion: "0.6.1", localHealthy: true, host: " remote.example ")?.host == "remote.example")

// 版本比较本身：位数不同按缺位补 0 比；构建 / 预发布后缀不参与
check("0.5.1.7 < 0.6.1", ShellVersionHint.compare("0.5.1.7", "0.6.1") == -1)
check("0.6.1 == 0.6.1.0", ShellVersionHint.compare("0.6.1", "0.6.1.0") == 0)
check("0.6.1 < 0.10", ShellVersionHint.compare("0.6.1", "0.10") == -1)  // 按数字段比，不是字符串
check("0.6.1 == 0.6.1+462890", ShellVersionHint.compare("0.6.1", "0.6.1+462890") == 0)
// 预发布后缀参与比较（semver：同版本号 release > 任何预发布）。以前把 -beta.N 整段切掉、两个 beta 全当 0.6.1，
// 谁也看不出谁旧；ShellVersionHint 现在按 semver 比，所以这里是 <（旧断言停在「相等」）。
check("0.6.1-beta6 < 0.6.1（预发布比正式版旧）", ShellVersionHint.compare("0.6.1-beta6", "0.6.1") == -1)
check("0.6.1-beta.2 < 0.6.1-beta.10（预发布之间按标识符比）", ShellVersionHint.compare("0.6.1-beta.2", "0.6.1-beta.10") == -1)
check("v0.6.1 == 0.6.1", ShellVersionHint.compare("v0.6.1", "0.6.1") == 0)
check("认不出来 → nil", ShellVersionHint.compare("0.6.x", "0.6.1") == nil && ShellVersionHint.compare("", "0.6.1") == nil)

print(failed == 0 ? "ALL PASS" : "\(failed) FAILED")
exit(failed > 0 ? 1 : 0)
TEST
ARGS=()
. scripts/lib/clt_overlay.sh
clt_overlay "$OUT"
swiftc -O ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" "$OUT/hint.swift" "$OUT/main.swift"
"$OUT/run"
