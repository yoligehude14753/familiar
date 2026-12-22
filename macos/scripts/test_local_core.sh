#!/bin/bash
# 隔离验证首装等待、身份、进度、重复请求与改选入口，使用真实首装任务和模拟健康回复。
# 运行 bash macos/scripts/test_local_core.sh，需要 macOS Command Line Tools，不访问真实安装或 launchd。
set -euo pipefail
cd "$(dirname "$0")/.."
out=$(mktemp -d "${TMPDIR:-/tmp}/pam-test-local-core.XXXXXX")
trap 'rm -rf "$out"' EXIT
src=Sources/PamMac
# 只取首装流程。外部进程、网络、文件和界面均由替身提供。
{
cat <<'SWIFT'
import Foundation
import Combine
struct Health { let coreID: String; let serving: Bool }
struct AuthResult { let hostID: String; let refresh: String }
enum Store { static var boundHost = "remote" }
enum Binding { static func mismatch(bound: String, got: String) -> Bool { bound != got } }
enum Keychain { static var clears = 0; static func clearSession() { clears += 1 } }
enum CoreError: LocalizedError {
    case bad(String)
    var errorDescription: String? { if case .bad(let text) = self { return text }; return nil }
}
func L(_ key: String, _ args: CVarArg...) -> String { String(format: key, arguments: args) }
enum CoreHTTP {
    static func parseAuth(_ s: [String: Any]) throws -> AuthResult {
        guard let token = s["refresh_token"] as? String else { throw CoreError.bad("invalid") }
        return AuthResult(hostID: "remote", refresh: token)
    }
    static var replies = [Health?]()
    static var calls = 0
    static func health(_ url: String, timeout: TimeInterval) async -> Health? {
        calls += 1
        return replies.isEmpty ? nil : replies.removeFirst()
    }
}
SWIFT
sed -n '/^@MainActor$/,/^}$/p' "$src/LocalCore.swift"
cat <<'SWIFT'
enum SoloCore {
    static let port = 18820, url = "http://127.0.0.1:18820"
    static let logURL = URL(fileURLWithPath: "/dev/null")
    static var installs = 0, failInstall = false
    static func install() throws { installs += 1; if failInstall { throw CoreError.bad("install failed") } }
    static func renewIfStale() async {}
    static func serviceRunning() -> Bool? { false }
    static func portAccepts() -> Bool { false }
    @MainActor static func noteReady(_ url: String) { SoloReadinessState.shared.set(.ready(url)) }
SWIFT
sed -n '/^    private static func waitReady(timeout:/,$p' "$src/LocalCore.swift"
cat <<'SWIFT'
@MainActor final class AppState {
    var firstRun = true, ownMachineSetup = false, adoptions = 0
    var removed = false, reverify = false, wrongCore = false, corePub = "old"
    var failures = 0, appliedAtMs = 100, refreshToken: String? = "initial"
    var backoff: Task<Void, Never>?
    var resets = 0, switches = 0
    func resetThisMac() { resets += 1; firstRun = true; reverify = false }
    func useOwnFamiliar() { switches += 1; firstRun = true; removed = false }
    func apply(_ auth: AuthResult, rebind: Bool) -> Bool {
        refreshToken = auth.refresh; removed = false; reverify = false; return true
    }
    func adoptSoloCore(url: String) { adoptions += 1; completeFirstRun() }
    func startConnection() {}
    var client: Client?
    struct Client { func close() {} }
    final class ShellModel { static let shared = ShellModel(); var coverNow = false, loading = false }
SWIFT
sed -n '/^    func adoptWebSession(/,/^    }$/p; /^    nonisolated static func shouldAdoptWebSession(/,/^    }$/p; /^    func completeFirstRun() {/,/^    }$/p; /^    @MainActor private var installingLocal:/,/^    }$/p' "$src/AppState.swift"
cat <<'SWIFT'
}
@main struct Tests {
    @MainActor static func main() async throws {
        let ready = Health(coreID: "mac-solo", serving: true)
        let pending = Health(coreID: "mac-solo", serving: false)
        let a = AppState()
        CoreHTTP.replies = [nil, nil, nil, nil, pending, ready]
        let first = Task { try await a.installLocalCore() }
        while a.localCoreProgress?["step"] as? String != "wait" { await Task.yield() }
        let second = Task { try await a.installLocalCore() }
        let u1 = try await first.value, u2 = try await second.value
        precondition(u1 == SoloCore.url && u2 == u1 && SoloCore.installs == 1 && a.adoptions == 1)
        precondition(!a.localCoreInstalling && a.localCoreProgress?["state"] as? String == "done")
        print("PASS delayed launch, shared install, one adoption, completed progress")
        for serving in [false, true] {
            let b = AppState()
            CoreHTTP.replies = [Health(coreID: "other-core", serving: serving), ready]
            do { _ = try await b.installLocalCore(); fatalError("accepted wrong core") }
            catch { precondition(error.localizedDescription.contains("other-core")) }
            precondition(b.adoptions == 0 && CoreHTTP.replies.count == 1 && b.localCoreProgress?["state"] as? String == "failed")
        }
        print("PASS foreign identity rejected immediately, both serving and pending")
        let c = AppState()
        CoreHTTP.replies = [nil, ready]
        let previousCalls = CoreHTTP.calls
        let waiting = Task { try await c.installLocalCore() }
        while CoreHTTP.calls == previousCalls { await Task.yield() }
        c.completeFirstRun()
        do { _ = try await waiting.value; fatalError("cancellation ignored") } catch is CancellationError {}
        precondition(!c.localCoreInstalling && c.localCoreProgress == nil && c.adoptions == 0)
        print("PASS switching away cancels pending adoption")
        for removed in [false, true] {
            let gate = AppState()
            gate.firstRun = false; gate.removed = removed; gate.reverify = !removed
            let before = Keychain.clears
            CoreHTTP.replies = [Health(coreID: "other-core", serving: true)]
            do { _ = try await gate.installLocalCore(); fatalError("foreign identity") }
            catch { precondition(error.localizedDescription.contains("other-core")) }
            precondition(gate.showsFirstOpen && gate.resets + gate.switches == 0)
            precondition(gate.corePub == "old" && Keychain.clears == before)
            CoreHTTP.replies = [ready]
            _ = try await gate.installLocalCore()
            precondition(!gate.showsFirstOpen && gate.adoptions == 1 && gate.corePub.isEmpty)
            precondition(gate.resets == (removed ? 0 : 1) && gate.switches == (removed ? 1 : 0))
            precondition(Keychain.clears == before + 1)
            let count = SoloCore.installs
            do { _ = try await gate.installLocalCore(); fatalError("installed outside entry screen") }
            catch is CancellationError {}
            precondition(SoloCore.installs == count)
        }
        print("PASS reverify and removed preserve old binding until verified success, reject normal page")
        let join = AppState()
        let calls = CoreHTTP.calls
        CoreHTTP.replies = [nil, ready]
        let installing = Task { try await join.installLocalCore() }
        while CoreHTTP.calls == calls { await Task.yield() }
        join.adoptWebSession(["refresh_token": "stale", "saved_at": 99])
        precondition(join.refreshToken == "initial" && join.localCoreInstalling)
        join.adoptWebSession(["refresh_token": "joined", "saved_at": 101])
        do { _ = try await installing.value; fatalError("local adoption after successful join") }
        catch is CancellationError {}
        precondition(join.refreshToken == "joined" && join.firstRun && join.adoptions == 0)
        print("PASS accepted session.save supersedes installation before firstopen.done")
        let d = AppState()
        SoloCore.failInstall = true
        do { _ = try await d.installLocalCore(); fatalError("ignored install failure") }
        catch { precondition(error.localizedDescription == "install failed") }
        precondition(d.localCoreProgress?["step"] as? String == "prepare" && d.adoptions == 0)
        SoloCore.failInstall = false
        CoreHTTP.replies = []
        do { _ = try await SoloCore.installAndWait(timeout: 2); fatalError("ignored timeout") }
        catch { precondition(error.localizedDescription.contains("服务已经不在跑")) }
        precondition(!SoloReadinessState.shared.isReady)
        print("PASS installer failure and deadline preserve error details")
    }
}
SWIFT
} >"$out/test.swift"
args=()
stale="$(xcode-select -p)/usr/include/swift/module.modulemap"
if [[ -f "$stale" && -f "$(dirname "$stale")/bridging.modulemap" ]]; then
    : >"$out/empty.modulemap"
    printf '{"version":0,"roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$stale" "$out/empty.modulemap" >"$out/vfs.yaml"
    args+=(-vfsoverlay "$out/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$out/vfs.yaml")
fi
swiftc -swift-version 5 -parse-as-library ${args[@]+"${args[@]}"} "$src/SoloIdentity.swift" "$src/InstallFailureText.swift" "$out/test.swift" -o "$out/run"
"$out/run"
