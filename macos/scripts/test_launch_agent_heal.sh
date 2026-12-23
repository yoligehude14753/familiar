#!/bin/bash
# 用途：FIX-MAC-AGENT 的回归测试——launchd 登录项（plist）指向已经不存在的路径时，不许把它留给 launchd。
#   用户实机现场：Familiar.app 换了位置（更新 / 从下载目录拖进 /Applications / 上一版留在别处），
#   plist 的 ProgramArguments / WorkingDirectory 还指着旧 .app →
#   「Service could not initialize: Unable to set current working directory … error 0x2」→ 退出 78（EX_CONFIG）→
#   KeepAlive 每 ThrottleInterval（默认 10 s）再来一次（runs=2276，看起来像「Familiar 反复请求钥匙串」）。
#   chdir 失败发生在 exec 之前，run-core / renew-core 一行都跑不到，所以只能在壳与 plist 语义上修。
# 覆盖：
#   A. Swift 判定（Sources/PamMac/LaunchAgent.swift）：absent / foreign / healthy / dead 四态，
#      只认「label 是我们的 + PAMManagedBy 是我们的」，数据文件参数不算启动路径，dead_paths 口径与 install_core.py 一致；
#   B. Swift 自愈（LaunchAgentRepair）：假 HOME + 桩 launchctl，坏 plist 必须被 bootout，并且要么按当前路径重写、
#      要么挪成 .dead-*；别人的 plist 一条都不碰（0 次 launchctl）；
#   C. install_core.py 的 plist 语义：KeepAlive={SuccessfulExit:false}、ThrottleInterval=60、PAM_UNDER_LAUNCHD=1；
#      write_plist_atomic 拒绝死路径（写 plist 的唯一出口）；
#   D. run_core.sh：launchd 拉起来的（PAM_UNDER_LAUNCHD=1）遇明显配置错误 exit 0（不再让 launchd 重试），
#      安装器（--prepare）/ 人跑的仍然非零退出；
#   E. 写 launchd plist 的真源只有两处（macos/scripts/install_core.py 与 core/scripts/lib/launchd_agent.sh），
#      壳只读 plist 不渲染 plist；
#   F. core/scripts/lib/launchd_agent.sh：路径不存在就不写、原子写、只动自家 label。
# 用法：bash macos/scripts/test_launch_agent_heal.sh（通过退出 0）
# 依赖：swiftc、python3、plutil、bash。不碰真 ~/Library/LaunchAgents、不调真 launchctl、不起任何 Core。
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$(cd .. && pwd)"
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-launch-agent.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { echo "ok $*"; }

# ── A/B：Swift 判定与自愈（只编 LaunchAgent.swift，launchctl 由测试自己注入）────────────
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
mkdir -p "$OUT/swift/Core/core/src/pam/data" "$OUT/swift-home"
cp "$ROOT/core/src/pam/data/pre_rename_identity.json" "$OUT/swift/Core/core/src/pam/data/"
cat >"$OUT/swift/main.swift" <<'MAIN'
import Foundation

var fails = 0
func eq<T: Equatable>(_ a: T, _ b: T, _ what: String) { if a != b { fails += 1; print("FAIL \(what)：\(a) != \(b)") } }
func good(_ what: String) { print("ok \(what)") }
func isForeign(_ o: LaunchAgentRepair.Outcome) -> Bool { if case .foreign = o { return true }; return false }
func isForeignVerdict(_ v: LaunchAgent.Verdict) -> Bool { if case .foreign = v { return true }; return false }

let fm = FileManager.default
let root = URL(fileURLWithPath: ProcessInfo.processInfo.environment["HEAL_T"]!)
let label = "uk.yoliyoli.pam-solo"
// 已经不存在的 .app（整条路径都没建）与还在的那份
let deadDir = root.appendingPathComponent("Gone.app/Contents/Resources/Core")
let halfDir = root.appendingPathComponent("Half.app/Contents/Resources/Core")
let coreDir = root.appendingPathComponent("Live.app/Contents/Resources/Core")
try! fm.createDirectory(at: halfDir, withIntermediateDirectories: true)   // 目录在、run-core 不在
try! fm.createDirectory(at: coreDir, withIntermediateDirectories: true)
let runCore = coreDir.appendingPathComponent("run-core")
fm.createFile(atPath: runCore.path, contents: Data("#!/bin/bash\n".utf8), attributes: nil)

func spec(_ name: String, label l: String = label, manager: String = "familiar-desktop",
          program: [String], wd: String, keepAlive: Any = ["SuccessfulExit": false], throttle: Int? = nil) -> URL {
    var d: [String: Any] = ["Label": l, "PAMManagedBy": manager, "ProgramArguments": program,
                            "WorkingDirectory": wd, "RunAtLoad": true, "KeepAlive": keepAlive]
    if let throttle { d["ThrottleInterval"] = throttle }
    let data = try! PropertyListSerialization.data(fromPropertyList: d, format: .xml, options: 0)
    let url = root.appendingPathComponent("\(name).plist")
    try! data.write(to: url)
    return url
}
func contents(_ dir: URL) -> [String] { ((try? fm.contentsOfDirectory(atPath: dir.path)) ?? []).sorted() }

// A1. 四态
eq(LaunchAgent.verdict(at: root.appendingPathComponent("none.plist"), label: label), .absent, "没有 plist → absent")
let healthy = spec("healthy", program: ["/bin/bash", runCore.path], wd: coreDir.path)
eq(LaunchAgent.verdict(at: healthy, label: label), .healthy, "路径都在 → healthy")
let deadRunCore = deadDir.appendingPathComponent("run-core").path
let dead = spec("dead", program: ["/bin/bash", deadRunCore], wd: deadDir.path)
eq(LaunchAgent.verdict(at: dead, label: label), .dead([deadRunCore, deadDir.path]),
   "指向已经不存在的 .app → dead（run-core 与 WorkingDirectory）")
eq(isForeignVerdict(LaunchAgent.verdict(at: spec("wrongmgr", manager: "someone-else", program: ["/bin/bash", runCore.path], wd: coreDir.path), label: label)),
   true, "PAMManagedBy 不是我们的 → foreign")
eq(isForeignVerdict(LaunchAgent.verdict(at: spec("wronglabel", label: "com.example.other", program: ["/bin/bash", runCore.path], wd: coreDir.path), label: label)),
   true, "label 不是我们的 → foreign")
good("A1 四态：absent / healthy / dead / foreign")

// A2. 改名前的旧包写的 PAMManagedBy 也算自家；数据文件参数不算启动路径（同 install_core.py 的 P1 口径）
guard let previousManager = LaunchAgent.legacyManagers.first else { fatalError("未读到随包历史管理者") }
eq(LaunchAgent.verdict(at: spec("legacy", manager: previousManager, program: ["/bin/bash", runCore.path], wd: coreDir.path), label: label),
   .healthy, "旧品牌 PAMManagedBy 也算自家")
eq(LaunchAgent.verdict(at: spec("datafile", program: ["/bin/bash", runCore.path, "--out", root.appendingPathComponent("not-created-yet.json").path],
                                wd: coreDir.path), label: label),
   .healthy, "还没创建的输出文件参数不算启动路径")
good("A2 旧品牌算自家、数据文件参数不算")

// A3. 重试节拍：KeepAlive 配死路径时这就是「每 10 秒一次、永不停止」的来源
eq(LaunchAgent.retryInterval(LaunchAgent.spec(at: healthy)!), 10, "没写 ThrottleInterval = launchd 默认 10 s")
let throttled = LaunchAgent.spec(at: spec("throttle", program: ["/bin/bash", runCore.path], wd: coreDir.path, throttle: 60))!
eq(LaunchAgent.retryInterval(throttled), 60, "写 60 就按 60 s 重试")
eq(throttled.keepAlive, true, "KeepAlive 字典 = 会自己再起")
good("A3 KeepAlive 与重试节拍")

// A4. dead_paths 口径与 install_core.py 逐份对齐（两份实现各写一遍，口径不许漂）
let half = spec("half", program: ["/bin/bash", halfDir.appendingPathComponent("run-core").path], wd: halfDir.path)
eq(LaunchAgent.verdict(at: half, label: label), .dead([halfDir.appendingPathComponent("run-core").path]),
   "目录在、run-core 不在 → 只报 run-core")
var report = ""
for (name, url) in [("healthy", healthy), ("dead", dead), ("half", half)] {
    report += "\(name)\t\(LaunchAgent.deadPaths(LaunchAgent.spec(at: url)!).sorted().joined(separator: ","))\n"
}
try! report.write(to: root.appendingPathComponent("swift-dead.txt"), atomically: true, encoding: .utf8)
good("A4 dead_paths 清单已写出（与 install_core.py 对账）")

// B. 自愈：桩 launchctl + 可注入的「按当前 App 重写 plist」
final class Calls { var log: [String] = [] }
func stub(_ calls: Calls) -> (String, [String]) -> Bool {
    return { verb, args in calls.log.append(verb + " " + args.joined(separator: " ")); return true }
}
let deadPaths = [deadRunCore, deadDir.path]

// B1. Core 没就绪（这一版 .app 里没有可用的 run-core）→ bootout + 挪走，绝不留一条指向死路径的登记
do {
    let calls = Calls()
    let url = spec("drop", program: ["/bin/bash", deadRunCore], wd: deadDir.path)
    let r = LaunchAgentRepair.run(label: label, plist: url, domain: "gui/501", coreReady: false,
                                  launchctl: stub(calls), rewrite: { false })
    eq(r.outcome, .dropped(deadPaths), "Core 没就绪 → dropped")
    eq(r.bootedOut, true, "先 bootout（停掉 10 s 一次的重试）")
    eq(calls.log, ["bootout gui/501/\(label)"], "只 bootout 一次，不 bootstrap")
    eq(fm.fileExists(atPath: url.path), false, "原路径不许留着 plist")
    eq(contents(root).contains { $0.hasPrefix("drop.plist.dead-") }, true, "坏 plist 挪成 .dead-<时间戳>（留证据、能回滚）")
    good("B1 Core 没就绪：bootout + 挪走，不留 KeepAlive 指向死路径的登记")
}

// B2. Core 就绪 + installer 按当前路径重写成功 → rewritten，plist 指向的路径都在，没有 .dead-*
do {
    let calls = Calls()
    let url = spec("rewrite", program: ["/bin/bash", deadRunCore], wd: deadDir.path)
    let r = LaunchAgentRepair.run(label: label, plist: url, domain: "gui/501", coreReady: true, launchctl: stub(calls), rewrite: {
        var d: [String: Any] = ["Label": label, "PAMManagedBy": "familiar-desktop", "ProgramArguments": ["/bin/bash", runCore.path],
                                "WorkingDirectory": coreDir.path, "RunAtLoad": true,
                                "KeepAlive": ["SuccessfulExit": false], "ThrottleInterval": 60]
        try! PropertyListSerialization.data(fromPropertyList: d, format: .xml, options: 0).write(to: url)
        d["checked"] = true
        return true
    })
    eq(r.outcome, .rewritten(deadPaths), "Core 就绪 → rewritten")
    eq(LaunchAgent.verdict(at: url, label: label), .healthy, "重写后指向的路径都在")
    eq(contents(root).contains { $0.hasPrefix("rewrite.plist.dead-") }, false, "重写成功就不留 .dead-*")
    good("B2 Core 就绪：按当前 App 的 Core 路径重写并重新登记")
}

// B3. installer 没成（缺件 / 非 0 退出）→ 照样不许留死登记：挪走
do {
    let calls = Calls()
    let url = spec("norewrite", program: ["/bin/bash", deadRunCore], wd: deadDir.path)
    let r = LaunchAgentRepair.run(label: label, plist: url, domain: "gui/501", coreReady: true, launchctl: stub(calls), rewrite: { false })
    eq(r.outcome, .dropped(deadPaths), "installer 没成 → dropped")
    eq(fm.fileExists(atPath: url.path), false, "原路径不许留着 plist")
    // 自愈之后：修过的那几份要么已经不在了，要么指向的路径都在 —— 绝不许留一条 KeepAlive 指着死路径的登记
    for name in ["drop.plist", "rewrite.plist", "norewrite.plist"] {
        let u = root.appendingPathComponent(name)
        if fm.fileExists(atPath: u.path) { eq(LaunchAgent.verdict(at: u, label: label), .healthy, "\(name) 要么被挪走，要么指向存在的路径") }
    }
    good("B3 installer 没成：只 bootout + 挪走，不留死登记")
}

// B4. 别人的 plist（PAMManagedBy 不是我们的）一条都不碰：0 次 launchctl、文件原样
do {
    let calls = Calls()
    let url = spec("foreign", manager: "someone-else", program: ["/bin/bash", deadRunCore], wd: deadDir.path)
    let before = try! Data(contentsOf: url)
    let r = LaunchAgentRepair.run(label: label, plist: url, domain: "gui/501", coreReady: true, launchctl: stub(calls), rewrite: { true })
    eq(isForeign(r.outcome), true, "别人的 plist → foreign")
    eq(calls.log, [], "别人的 plist：一个 launchctl 动作都不做")
    eq((try! Data(contentsOf: url)) == before, true, "别人的 plist 文件原样")
    good("B4 别人的 plist：一条都不碰")
}

// B5. 健康的 plist：什么都不做
do {
    let calls = Calls()
    let r = LaunchAgentRepair.run(label: label, plist: healthy, domain: "gui/501", coreReady: true, launchctl: stub(calls), rewrite: { true })
    eq(r.outcome, .healthy, "健康 → healthy")
    eq(calls.log, [], "健康：不调 launchctl")
    good("B5 健康的 plist：什么都不做")
}

// B6. W6：plist 缺失（absent）时只有「调用方明确允许 + bound_local=true + 数据目录存在 + 无 RetireMarker + Core 就绪」
// 才补写一次；首次打开（bound_local=false）/ 已切去远端（有 retired.json）/ 数据目录不在 / Core 没就绪都绝不私自重写。
do {
    let dataDir = root.appendingPathComponent("solo-data")
    try! fm.createDirectory(at: dataDir, withIntermediateDirectories: true)
    let retiredDir = root.appendingPathComponent("retired-data")
    try! fm.createDirectory(at: retiredDir, withIntermediateDirectories: true)
    try! Data(#"{"v":1,"to":"aaaaaaaaaaaaaaaa"}"#.utf8).write(to: retiredDir.appendingPathComponent(RetireMarker.name))
    let absent = LaunchAgent.verdict(at: root.appendingPathComponent("missing.plist"), label: label)
    eq(absent, .absent, "缺 plist → absent")
    eq(RetireMarker.exists(in: dataDir), false, "正常数据目录没有退休标记")
    eq(RetireMarker.exists(in: retiredDir), true, "有 retired.json → 退休标记存在")

    // 正例：boundLocal=true + 数据目录存在 + 无 RetireMarker + coreReady=true + plist 缺失 → 触发重写 plist 一次
    var rewrites = 0
    let did = MissingAgentHeal.repair(
        allow: true, boundLocal: true,
        dataExists: fm.fileExists(atPath: dataDir.path), retired: RetireMarker.exists(in: dataDir),
        coreReady: true, verdict: absent, rewrite: {
            rewrites += 1
            return true
        })
    eq(did, true, "W6 正例：满足全部条件 → 重写 plist")
    eq(rewrites, 1, "W6 正例：只调用一次 rewrite")

    // 反例：任意一条不满足都绝不调用 rewrite
    let cases: [(String, Bool, Bool, Bool, Bool, Bool, LaunchAgent.Verdict)] = [
        ("调用方没明确允许", false, true, true, false, true, absent),
        ("boundLocal=false（未绑定本机核）", true, false, true, false, true, absent),
        ("数据目录不存在", true, true, false, false, true, absent),
        ("存在 RetireMarker（已切去远端）", true, true, true, true, true, absent),
        ("Core 未就绪", true, true, true, false, false, absent),
        ("plist 不是 absent", true, true, true, false, true, LaunchAgent.Verdict.healthy),
    ]
    for (what, allow, bound, data, retired, ready, verdict) in cases {
        var calls = 0
        let did = MissingAgentHeal.repair(allow: allow, boundLocal: bound, dataExists: data, retired: retired,
                                          coreReady: ready, verdict: verdict, rewrite: {
            calls += 1
            return true
        })
        eq(did, false, "W6 反例不重写：\(what)")
        eq(calls, 0, "W6 反例 0 次 rewrite：\(what)")
    }
    // 真实文件系统口径：有 retired.json 的数据目录（已切去远端）被拦住
    var retiredCalls = 0
    let retiredBlocked = MissingAgentHeal.repair(
        allow: true, boundLocal: true,
        dataExists: fm.fileExists(atPath: retiredDir.path), retired: RetireMarker.exists(in: retiredDir),
        coreReady: true, verdict: absent, rewrite: {
            retiredCalls += 1
            return true
        })
    eq(retiredBlocked, false, "真实 RetireMarker 文件：不重写")
    eq(retiredCalls, 0, "真实 RetireMarker 文件：0 次 rewrite")
    // 首次打开（boundLocal=false）即使目录在、Core 就绪、plist 缺失，也不替用户写 plist
    var firstOpenCalls = 0
    let firstOpen = MissingAgentHeal.repair(
        allow: true, boundLocal: false,
        dataExists: fm.fileExists(atPath: dataDir.path), retired: RetireMarker.exists(in: dataDir),
        coreReady: true, verdict: absent, rewrite: {
            firstOpenCalls += 1
            return true
        })
    eq(firstOpen, false, "首次打开（boundLocal=false）：不重写")
    eq(firstOpenCalls, 0, "首次打开：0 次 rewrite")
    good("B6 W6 缺失 plist：仅明确允许 + 已绑定本机核 + 数据目录在 + 无退休标记 + Core 就绪时重写一次，其余一律不写")
}

print(fails == 0 ? "OK" : "FAILED \(fails)")
exit(fails == 0 ? 0 : 1)
MAIN
swiftc ${ARGS[@]+"${ARGS[@]}"} -O -o "$OUT/swift/run" \
  $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/swift/main.swift" Sources/PamMac/LaunchAgent.swift Sources/PamMac/LocalBinding.swift) "$OUT/swift/main.swift"
HEAL_T="$OUT/swift-home" "$OUT/swift/run" | sed 's/^/  /' || fail "Swift 判定 / 自愈"
ok "A/B LaunchAgent.swift 判定与自愈"

# A4 对账：Swift 认的死路径必须和 install_core.py 一模一样（两份实现，口径不许漂）
python3 - "$ROOT/macos/scripts/install_core.py" "$OUT/swift-home" <<'PY' || exit 1
import importlib.util, plistlib, sys
from pathlib import Path
path, home = sys.argv[1], Path(sys.argv[2])
spec = importlib.util.spec_from_file_location("install_core", path)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
bad, names = [], []
for line in (home / "swift-dead.txt").read_text(encoding="utf-8").splitlines():
    name, dead = line.split("\t")
    names.append(name)
    want = sorted(p for p in dead.split(",") if p)
    got = sorted(m.dead_paths(plistlib.loads((home / f"{name}.plist").read_bytes())))
    if got != want:
        bad.append(f"{name}：install_core.py={got} LaunchAgent.swift={want}")
print("FAIL dead_paths 口径不一致：" + "；".join(bad) if bad else "ok A4 dead_paths 口径与 install_core.py 一致（" + "、".join(names) + "）")
sys.exit(1 if bad else 0)
PY

# ── C：install_core.py 写 plist 的语义（写之前校验 / 写盘口拦死路径 / KeepAlive 语义）────
CORE="$OUT/app/Contents/Resources/Core"; mkdir -p "$CORE" "$OUT/home/Library/LaunchAgents" "$OUT/bin"
cp "$ROOT/macos/scripts/install_core.py" "$CORE/install_core.py"
printf '#!/bin/bash\n[[ "${1:-}" != --prepare ]] || exit 0\n' > "$CORE/run-core"; chmod +x "$CORE/run-core"
cat > "$OUT/bin/launchctl" <<EOF
#!/bin/bash
echo "\$*" >> "$OUT/launchctl.log"
exit 0
EOF
chmod +x "$OUT/bin/launchctl"
PLIST="$OUT/home/Library/LaunchAgents/uk.yoliyoli.pam-solo.plist"
PAM_LAUNCHCTL="$OUT/bin/launchctl" PAM_PLUTIL=/usr/bin/plutil PATH="$OUT/bin:$PATH" \
  python3 -I "$CORE/install_core.py" --runtime "$CORE" --standalone --user-home "$OUT/home" \
  --data-home "$OUT/home/.pam-solo" --label uk.yoliyoli.pam-solo --port 18820 --locale zh --apply > "$OUT/install.json" 2>&1 \
  || fail "install_core.py --apply: $(tail -3 "$OUT/install.json")"
python3 - "$PLIST" <<'PY' || exit 1
import os, plistlib, sys
p = plistlib.load(open(sys.argv[1], "rb"))
bad = []
if p.get("KeepAlive") != {"SuccessfulExit": False}: bad.append(f'KeepAlive={p.get("KeepAlive")!r}（只该在失败退出时重启）')
if p.get("ThrottleInterval") != 60: bad.append(f'ThrottleInterval={p.get("ThrottleInterval")!r}（该是 60，别再 10 s 一次）')
if p.get("RunAtLoad") is not True: bad.append("RunAtLoad 该是 true")
if p.get("ExitTimeOut") != 20: bad.append(f'ExitTimeOut={p.get("ExitTimeOut")!r}')
if p["EnvironmentVariables"].get("PAM_UNDER_LAUNCHD") != "1": bad.append("EnvironmentVariables 缺 PAM_UNDER_LAUNCHD=1（run-core 据此不反复重试）")
if not p.get("WorkingDirectory") or not os.path.isdir(p["WorkingDirectory"]): bad.append("WorkingDirectory 不指向真实目录")
print("FAIL " + "；".join(bad) if bad else "ok C1 plist 语义：KeepAlive={SuccessfulExit:false} + ThrottleInterval=60 + PAM_UNDER_LAUNCHD=1")
sys.exit(1 if bad else 0)
PY
python3 - "$CORE/install_core.py" "$OUT" <<'PY' || exit 1
import importlib.util, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("install_core", sys.argv[1])
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
out = Path(sys.argv[2])
bad = []
dead = {"Label": "uk.yoliyoli.pam-solo", "PAMManagedBy": "familiar-desktop",
        "ProgramArguments": ["/bin/bash", str(out / "Gone.app/Contents/Resources/Core/run-core")],
        "WorkingDirectory": str(out / "Gone.app/Contents/Resources/Core"), "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False}}
try:
    m.write_plist_atomic(out / "refused.plist", dead)
    bad.append("write_plist_atomic 没拒绝指向死路径的 plist")
except ValueError as e:
    if "不存在路径" not in str(e): bad.append(f"拒绝理由不对：{e}")
if (out / "refused.plist").exists(): bad.append("被拒的 plist 不该落盘")
missing = m.runtime_ready(out / "Gone.app/Contents/Resources/Core")
if len(missing) != 2: bad.append(f"runtime_ready 该报出目录与 run-core 两样：{missing}")
if m.runtime_ready(out / "app/Contents/Resources/Core"): bad.append("完整的 runtime 不该报缺")
print("FAIL " + "；".join(bad) if bad else "ok C2 写前校验：死路径的 plist 写不出去（唯一出口拦住了）")
sys.exit(1 if bad else 0)
PY

# ── D：run_core.sh —— 明显配置错误时 launchd 拉起来的不许再重试 ───────────────────────
RC="$OUT/rc"; mkdir -p "$RC/core" "$OUT/rhome"
cp "$ROOT/macos/scripts/run_core.sh" "$RC/run-core"
echo 'version = 1' > "$RC/core/uv.lock"     # 故意不放 bin/uv：明显配置错误
if ! PAM_UNDER_LAUNCHD=1 HOME="$OUT/rhome" PAM_HOME="$OUT/rhome/.pam-solo" PAM_STANDALONE=1 \
     bash "$RC/run-core" serve 2>"$OUT/rc.err"; then
  fail "launchd 拉起来的 run-core 遇配置错误要 exit 0（别再让 launchd 每 60 s 重来一次）：$(cat "$OUT/rc.err")"
fi
grep -q "包里没有 uv" "$OUT/rc.err" || fail "配置错误的原因要写进日志：$(cat "$OUT/rc.err")"
if (HOME="$OUT/rhome" PAM_HOME="$OUT/rhome/.pam-solo" PAM_STANDALONE=1 bash "$RC/run-core" serve) 2>"$OUT/rc.err"; then
  fail "人跑的 run-core 还是要非零退出"
fi
if (HOME="$OUT/rhome" PAM_HOME="$OUT/rhome/.pam-solo" PAM_STANDALONE=1 PAM_UNDER_LAUNCHD=1 \
    bash "$RC/run-core" --prepare) 2>"$OUT/rc.err"; then
  fail "--prepare 是安装器跑的，必须仍然非零退出（install() 的 check=True 靠它）"
fi
rm -rf "$RC/core"   # Core 目录整个没了（.app 被移动 / 删掉）
if ! PAM_UNDER_LAUNCHD=1 HOME="$OUT/rhome" PAM_HOME="$OUT/rhome/.pam-solo" PAM_STANDALONE=1 \
     bash "$RC/run-core" serve 2>"$OUT/rc.err"; then
  fail "Core 目录不在也要 exit 0（launchd 拉起来的）"
fi
grep -q "Core 目录不在了" "$OUT/rc.err" || fail "Core 目录不在要说清：$(cat "$OUT/rc.err")"
ok "D run_core.sh：launchd 拉起来的配置错误 exit 0，安装器 / 人跑的照旧非零"

# ── F：core/scripts/lib/launchd_agent.sh —— 写 plist 的唯一 bash 原语 ──────────────────
LIBL="$OUT/lib"; mkdir -p "$LIBL/launch" "$LIBL/bin" "$LIBL/exists-dir"
printf 'x\n' > "$LIBL/exists-dir/strata"
cat > "$LIBL/bin/launchctl" <<EOF
#!/bin/bash
echo "\$*" >> "$LIBL/launchctl.log"
exit 0
EOF
chmod +x "$LIBL/bin/launchctl"
# shellcheck source=../core/scripts/lib/launchd_agent.sh
. "$ROOT/core/scripts/lib/launchd_agent.sh"
export PAM_LAUNCHCTL="$LIBL/bin/launchctl" PAM_PLUTIL=/usr/bin/plutil
body='<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>Label</key><string>uk.yoliyoli.pam-engine</string></dict></plist>'
launchd_write_plist "$LIBL/launch/a.plist" uk.yoliyoli.pam-engine "$body" "$LIBL/exists-dir/strata" "$LIBL/exists-dir" \
  || fail "路径都在时该写得下去"
[[ -f "$LIBL/launch/a.plist" ]] || fail "plist 没写出来"
[[ -z "$(ls -1 "$LIBL"/launch/.*.tmp 2>/dev/null || true)" ]] || fail "临时文件不许留在 LaunchAgents 里：$(ls -1a "$LIBL/launch")"
[[ "$(launchd_plist_label "$LIBL/launch/a.plist")" == uk.yoliyoli.pam-engine ]] || fail "写出来的 plist 该有我们的 label"
# 路径不存在：不写，并且自家旧 plist 先 bootout 再挪成 .dead-*
if launchd_write_plist "$LIBL/launch/a.plist" uk.yoliyoli.pam-engine "$body" "$LIBL/exists-dir/nope"; then
  fail "路径不在时必须拒绝写"
fi
[[ -f "$LIBL/launch/a.plist" ]] && fail "指向死路径的自家 plist 不许留着：$(ls -1 "$LIBL/launch")"
ls -1 "$LIBL"/launch/a.plist.dead-* >/dev/null 2>&1 || fail "坏 plist 该挪成 .dead-*（留证据）：$(ls -1 "$LIBL/launch")"
grep -q "^bootout gui/$(id -u)/uk.yoliyoli.pam-engine$" "$LIBL/launchctl.log" || fail "该先 bootout：$(cat "$LIBL/launchctl.log")"
# 别人的 label：不动
printf '%s' "$body" | sed 's/uk.yoliyoli.pam-engine/com.example.other/' > "$LIBL/launch/b.plist"
: > "$LIBL/launchctl.log"
if launchd_write_plist "$LIBL/launch/b.plist" uk.yoliyoli.pam-engine "$body" "$LIBL/nope"; then fail "路径不在必须拒绝"; fi
[[ -f "$LIBL/launch/b.plist" ]] || fail "别人的 plist 一条都不许动"
[[ ! -s "$LIBL/launchctl.log" ]] || fail "别人的 plist 不许 bootout：$(cat "$LIBL/launchctl.log")"
# 正文不是合法 plist：原文件不动
printf 'not a plist' > "$LIBL/launch/c.plist"
if launchd_write_plist "$LIBL/launch/c.plist" uk.yoliyoli.pam-engine "不是 plist" "$LIBL/exists-dir"; then
  fail "非法 plist 必须拒绝"
fi
[[ "$(cat "$LIBL/launch/c.plist")" == "not a plist" ]] || fail "校验不过时原文件不许动"
ok "F launchd_agent.sh：路径不在不写、原子写、只动自家 label、校验不过不动原文件"

# ── E：写 launchd plist 的真源只有两处（静态断言）───────────────────────────────────
hits="$(cd "$ROOT" && grep -rl "Library/LaunchAgents" core/scripts macos/scripts --include=*.sh --include=*.py | grep -v "/test_" | sort | tr '\n' ' ')"
want="core/scripts/install_engine.sh macos/scripts/install_core.py macos/scripts/renew_core.sh "
[[ "$hits" == "$want" ]] || fail "碰 ~/Library/LaunchAgents 的脚本变了（新增写入点要一起想清楚）：$hits"
if (cd "$ROOT" && grep -rnE '(printf|echo)[^|]*>[^|]*\$(MAC_PLIST|PLIST)' core/scripts macos/scripts --include=*.sh --include=*.py | grep -v "/test_"); then
  fail "有脚本在直接往 plist 里写：上面这些都得改成 launchd_write_plist / write_plist_atomic"
fi
(cd "$ROOT" && grep -q 'launchd_write_plist "\$MAC_PLIST"' core/scripts/install_engine.sh) || fail "install_engine.sh 该走 launchd_write_plist"
(cd "$ROOT" && grep -q 'write_plist_atomic(target, plist)' macos/scripts/install_core.py) || fail "install_core.py 该走 write_plist_atomic"
if (cd "$ROOT" && grep -rn "PropertyListSerialization.data" macos/Sources/PamMac); then
  fail "壳里只看 plist，不渲染 plist（写 plist 的真源在 installer）"
fi
ok "E 写 plist 的真源只有两处（install_core.py / launchd_agent.sh），壳只读不写"

# ── G：壳侧自愈接线（LocalCore.swift）：mac-solo 也算曾绑定本机核；install-core 有明确超时与日志；renewIfStale 不再因缺 plist 静默跳过 ──
LC="Sources/PamMac/LocalCore.swift"
grep -q 'OwnMachineEntry.load()?.hostId == OwnMachineEntry.soloHostID' "$LC" || fail "W6 / renewIfStale 没把 mac-solo 接管当成本机核绑定"
grep -q 'static let installerTimeout: TimeInterval = 90' "$LC" && grep -q 'kill(pid, SIGKILL)' "$LC" \
  && grep -q 'install-core 超过 %d 秒没有结束' "$LC" && grep -q 'install-core 结束 status=%d 耗时=%.1fs' "$LC" \
  || fail "install-core 自愈子进程缺明确超时 / 日志"
grep -q 'if !installed, boundLocal, fm.fileExists(atPath: dataURL.path)' "$LC" \
  && grep -q 'await renewIfStale(fromEnsureRunning: true)' "$LC" \
  || fail "renewIfStale 没在 boundLocal + 数据目录在但 plist 缺失时先自愈 / 没和 ensureRunning 串行"
ok "G LocalCore：mac-solo 绑定自愈 + install-core 90s 超时与日志 + renewIfStale 缺失 plist 先自愈"
echo "PASS test_launch_agent_heal.sh"
