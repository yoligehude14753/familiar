// AutomationGate 的测试：认出脚本要操作的 App、执行前 / 执行中发现「在等系统授权框」。授权状态用假的读法，不发 AppleEvent、不弹框。
import Foundation

var failed = 0
func check(_ name: String, _ ok: Bool) {
    if !ok { failed += 1 }
    print((ok ? "  ok  " : "FAIL  ") + name)
}

final class Seen: @unchecked Sendable {
    private let lock = NSLock()
    private var apps: [String] = [], n = 0
    func add(_ a: String) { lock.lock(); apps.append(a); lock.unlock() }
    func tick() -> Int { lock.lock(); defer { lock.unlock() }; n += 1; return n }
    var all: [String] { lock.lock(); defer { lock.unlock() }; return apps }
}

// 认目标
check("shell：osascript -e 单引号", AutomationGate.targets(shell: "osascript -e 'tell application \"System Events\" to get name of every process'") == ["System Events"])
check("shell：双引号里转义的引号", AutomationGate.targets(shell: "osascript -e \"tell application \\\"System Events\\\" to keystroke \\\"a\\\"\"") == ["System Events"])
check("shell：没有 osascript 不查", AutomationGate.targets(shell: "echo 'tell application \"Finder\"'; ls").isEmpty)
check("shell：普通命令", AutomationGate.targets(shell: "ls -la ~/Downloads").isEmpty)
check("script：多个 App", AutomationGate.targets(script: "tell application \"Finder\" to activate\ntell app \"Safari\" to quit") == ["Finder", "Safari"])

// 谁在等
let states: [String: String] = ["Finder": "granted", "System Events": "not_determined", "Mail": "denied", "Notes": "unknown"]
let read: AutomationGate.StateFn = { states[$0] ?? "unknown" }
check("等的是没决定过的那个", AutomationGate.waiting(["Finder", "System Events"], state: read) == "System Events")
check("已允许 / 已拒绝 / 读不到都不算等", AutomationGate.waiting(["Finder", "Mail", "Notes"], state: read) == nil)

// 执行前
let asked = Seen()
let msg = AutomationGate.preflight(["Finder", "System Events"], state: read) { asked.add($0) }
check("执行前：回话写明 App 和「还没有执行」", msg?.contains("System Events") == true && msg?.contains("还没有执行") == true && msg?.contains("允许") == true)
check("执行前：把系统授权框弹出来", asked.all == ["System Events"])
check("执行前：都决定过就放行", AutomationGate.preflight(["Finder", "Mail"], state: read) { asked.add($0) } == nil && asked.all.count == 1)

// 执行中：目标一开始读不到（没在运行），脚本把它拉起来后变成在等 → 结束子进程
func run(_ apps: [String], state: @escaping AutomationGate.StateFn, cmd: String, hits: Seen) -> (String?, Double, Int32, String) {
    let p = Process(), out = Pipe()
    p.executableURL = URL(fileURLWithPath: "/bin/zsh")
    p.arguments = ["-c", cmd]
    p.standardOutput = out
    let w = AutomationGate.Watch(apps, every: 0.2, state: state) { hits.add($0) }
    let t0 = Date()
    try! p.run()
    w.start(p)
    p.waitUntilExit()
    w.stop()
    let text = String(decoding: out.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
    return (w.hit, Date().timeIntervalSince(t0), p.terminationStatus, text)
}

func alive(_ pid: Int32) -> Bool { kill(pid, 0) == 0 }

let hits = Seen(), calls = Seen()
let later: AutomationGate.StateFn = { _ in calls.tick() >= 3 ? "not_determined" : "unknown" }
let pidFile = NSTemporaryDirectory() + "pam-gate-child-\(getpid())"
let (hit, took, _, text) = run(["System Events"], state: later, cmd: "sleep 30 & echo $! > \(pidFile); wait; echo after", hits: hits)
check("执行中：认出在等授权", hit == "System Events" && hits.all == ["System Events"])
check("执行中：不等到超时（\(String(format: "%.1f", took)) s）", took < 5)
check("执行中：命令后面的部分没有接着跑", !text.contains("after"))
let child = Int32((try? String(contentsOfFile: pidFile, encoding: .utf8))?.trimmingCharacters(in: .whitespacesAndNewlines) ?? "") ?? 0
usleep(300_000)
check("执行中：子进程起的进程也结束了（pid \(child)）", child > 0 && !alive(child))
try? FileManager.default.removeItem(atPath: pidFile)

let quiet = Seen()
let (none, _, code, _) = run(["Finder"], state: { _ in "granted" }, cmd: "sleep 0.6; exit 3", hits: quiet)
check("已授权：不打断，退出码照旧", none == nil && code == 3 && quiet.all.isEmpty)
let (none2, _, code2, _) = run([], state: { _ in "not_determined" }, cmd: "sleep 0.5", hits: quiet)
check("命令里没点名 App：不盯", none2 == nil && code2 == 0)

print(failed == 0 ? "AutomationGate 全部通过" : "AutomationGate 有 \(failed) 项失败")
exit(failed == 0 ? 0 : 1)
