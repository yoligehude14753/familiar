#!/bin/bash
# 隔离验证首装、改选入口与换机交接，使用真实的安装任务、会话应用和绑定更新逻辑。
# 运行 bash macos/scripts/test_local_core.sh，需要 macOS Command Line Tools，不访问真实安装或 launchd。
set -euo pipefail
cd "$(dirname "$0")/.."
out=$(mktemp -d "${TMPDIR:-/tmp}/pam-test-local-core.XXXXXX")
trap 'rm -rf "$out"' EXIT
mkdir -p "$out/home"
export HOME="$out/home" CFFIXED_USER_HOME="$out/home" TMPDIR="$out/home/"
src=Sources/PamMac
# 只取首装流程。真实 LocalAuth 读写临时目录，外部进程、网络和界面由替身提供。
{
cat <<'SWIFT'
import Foundation
import Combine
import CryptoKit
struct Health { let coreID: String; let serving: Bool }
SWIFT
sed -n '/^struct RosterEntry:/,/^}$/p; /^struct CoreTopology {/,/^}$/p' "$src/DesktopCore.swift"
sed -n '/^struct AuthResult {/,/^}$/p; /^enum CoreError:/,/^}$/p' "$src/CoreClient.swift"
sed -n '/^struct AdoptedMachine:/,/^}$/p; /^enum OwnMachineEntry {/p; /^    static func accepts(/,/^    }$/p; /^    static let soloHostID/p' "$src/OwnMachineEntry.swift"
echo '}'
sed -n '/^enum Binding {/,/^}$/p' "$src/LocalBinding.swift"
echo 'enum RelayPairing {'
sed -n '/^    static func verifyHostId(/,/^}$/p' "$src/RelayPairing.swift"
sed -n '/^struct ShellBinding:/,/^    var nodeID:/p; /^    static func usable(/,/^    }$/p; /^    private static let lock =/,/^    static var current:/p; /^    static func update(/,/^    }$/p' "$src/ShellBinding.swift"
cat <<'SWIFT'
}
let remote = "https://a.example.org", oldHost = "aaaaaaaaaaaaaaaa", localHost = "bbbbbbbbbbbbbbbb"
enum Store {
    typealias CustomEntry = ShellBinding.CustomEntry
    static var nodeID = "old-node"
    static func newNodeID() -> String { "new-node" }
    static func rotateNodeID(to id: String) { nodeID = id }
    static var boundHost: String { ShellBinding.current.boundHost }
    static var boundLocal: Bool { ShellBinding.current.boundLocal }
    static var corePub: String { ShellBinding.current.corePub }
    static let localURL = SoloCore.url, customID = "custom", firstOpenPending = false
    static let bootstrap = [String](), roster = [RosterEntry]()
}
enum SecretSession {
    static var saved = Data(), token: String?
    static func commitBinding(_ data: Data, refresh: String?, secret: String?, replace: Bool) -> Bool {
        CoreHTTP.steps.append("save")
        guard CoreHTTP.failure != "save" else { return false }
        saved = data; token = refresh
        return true
    }
}
enum Keychain { static func flush() {} }
struct KeepAwake { static let shared = KeepAwake(); func start() {} }
func L(_ key: String, _ args: CVarArg...) -> String { String(format: key, arguments: args) }
enum CoreHTTP {
SWIFT
sed -n '/^    static func parseAuth(/,/^    }$/p' "$src/CoreClient.swift"
cat <<'SWIFT'
    static var failure = "", steps = [String](), candidate = ""
    static func login(_ url: String, nodeID: String, bound: String) async throws -> AuthResult {
        precondition(url == SoloCore.url && bound != oldHost && Store.nodeID == "old-node")
        precondition(LocalAuth.headers(base: url)["X-Pam-Local"] == "ready-token")
        steps.append("login")
        candidate = nodeID
        if failure == "login" { throw CoreError.bad("login") }
        return AuthResult(access: "local-access", refresh: "local-refresh", expiresIn: 900,
                          roster: [], ownerID: "owner", corePub: "local-pub", hostID: localHost)
    }
    static func verifyLocalSession(_ auth: AuthResult, url: String, nodeID: String) async throws {
        precondition(nodeID == candidate && Store.nodeID == "old-node" && auth.access == "local-access")
        steps.append("hello")
        if failure == "hello" { throw CoreError.wrongCore("foreign") }
        if failure == "timeout" { throw URLError(.timedOut) }
        if failure == "cancel" { withUnsafeCurrentTask { $0?.cancel() } } // 模拟取消后才到的成功回包
    }
    static var replies = [Health?]()
    static var calls = 0
    static var publishTokenOnCall: Int?
    static func health(_ url: String, timeout: TimeInterval) async -> Health? {
        calls += 1
        _ = LocalAuth.headers(base: url)
        if calls == publishTokenOnCall {
            try! Data(#"{"token":"ready-token"}"#.utf8).write(to: SoloCore.coreInfoURL, options: .atomic)
        }
        return replies.isEmpty ? nil : replies.removeFirst()
    }
}
SWIFT
sed -n '/^@MainActor$/,/^}$/p' "$src/LocalCore.swift"
cat <<'SWIFT'
enum SoloCore {
    static let port = 18820, url = "http://127.0.0.1:18820"
    static let dataURL = URL(fileURLWithPath: ProcessInfo.processInfo.environment["HOME"]!)
    static var coreInfoURL: URL { LocalAuth.infoURL }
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
    var firstRun = true, ownMachineSetup = false, choosingHost = false
    var removed = false, reverify = false, wrongCore = false, corePub = "old"
    var appliedAtMs = 100, refreshToken: String? = "initial", accessToken: String? = "old-access"
    var refreshTask: Task<Void, Never>?, activeURL: String? = remote, loginBase: String?, loginIssue: String?
    var entryInvite = false, firstOpenNotice: String?, httpRefreshUnreachable = false
    var ownerID = "", expiresIn = 0, sessionVersion = 0, adoptions = 0, requeued = false
    init() {
        Store.nodeID = "old-node"
        precondition(ShellBinding.update(refresh: "initial", replace: true) {
            $0 = ShellBinding(boundHost: oldHost, corePub: "old", coreURL: remote, nodeID: Store.nodeID)
        })
        CoreHTTP.steps = []
    }
    func normalized(_ roster: [RosterEntry], from source: String, switching: Bool) -> [RosterEntry] { roster }
    func refresh() async -> Bool { fatalError("unexpected refresh") }
    func retireStrayLocalCores() { fatalError("unexpected retirement") }
    func requeueShareCode() { requeued = true }
    func closePreviousConnection() { CoreHTTP.steps.append("close") }
    func startConnection() {
        CoreHTTP.steps.append("start")
        if Store.boundLocal && activeURL == SoloCore.url { adoptions += 1 }
    }
    var client: Client?
    struct Client { func close() {}; func updateAccessToken(_ token: String) {} }
SWIFT
sed -n '/^    private func apply(/,/^    }$/p; /^    func adoptSoloCore(/,/^    }$/p; /^    func adoptWebSession(/,/^    }$/p; /^    nonisolated static func shouldAdoptWebSession(/,/^    }$/p; /^    func completeFirstRun() {/,/^    }$/p; /^    @MainActor private var installingLocal:/,/^    }$/p' "$src/AppState.swift"
cat <<'SWIFT'
}
@main struct Tests {
    @MainActor static func main() async throws {
        let file = SoloCore.coreInfoURL
        precondition(LocalAuth.token() == nil)
        try Data(#"{"token":"first"}"#.utf8).write(to: file, options: .atomic)
        let created = LocalAuth.token()
        try Data(#"{"token":"other"}"#.utf8).write(to: file, options: .atomic)
        let rotated = LocalAuth.token()
        guard created == "first", rotated == "other" else {
            print("FAIL immediate token on creation: \(created == "first"), rotation: \(rotated == "other")")
            exit(1)
        }
        precondition(LocalAuth.headers(base: remote).isEmpty)
        try FileManager.default.removeItem(at: file)
        precondition(LocalAuth.token() == nil)
        print("PASS immediate token creation, same-length rotation and removal")
        let ready = Health(coreID: "mac-solo", serving: true)
        let pending = Health(coreID: "mac-solo", serving: false)
        let a = AppState()
        CoreHTTP.replies = [nil, nil, nil, nil, pending, ready, ready]
        CoreHTTP.publishTokenOnCall = CoreHTTP.replies.count
        let first = Task { try await a.installLocalCore() }
        while a.localCoreProgress?["step"] as? String != "wait" { await Task.yield() }
        let second = Task { try await a.installLocalCore() }
        let u1 = try await first.value, u2 = try await second.value
        precondition(CoreHTTP.replies.isEmpty, "serving without a token must not start login")
        precondition(u1 == SoloCore.url && u2 == u1 && SoloCore.installs == 1 && a.adoptions == 1)
        precondition(!a.localCoreInstalling && a.localCoreProgress?["state"] as? String == "done")
        print("PASS delayed launch, shared install, one adoption, completed progress")
        for serving in [false, true] {
            let b = AppState()
            CoreHTTP.replies = [Health(coreID: "other-core", serving: serving), ready]
            do { _ = try await b.installLocalCore(); fatalError("accepted wrong core") }
            catch { precondition(error.localizedDescription == "请先退出这台 Mac 上另一个正在运行的 Familiar，再重试。") }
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
            CoreHTTP.replies = [Health(coreID: "other-core", serving: true)]
            do { _ = try await gate.installLocalCore(); fatalError("foreign identity") }
            catch { precondition(error.localizedDescription == "请先退出这台 Mac 上另一个正在运行的 Familiar，再重试。") }
            precondition(gate.showsFirstOpen && CoreHTTP.steps.isEmpty)
            precondition(gate.corePub == "old" && gate.adoptions == 0)
            let original = ShellBinding.current, saved = SecretSession.saved
            for failure in ["login", "hello", "timeout", "cancel", "save"] {
                CoreHTTP.steps = []
                CoreHTTP.failure = failure
                CoreHTTP.replies = [ready]
                do { _ = try await gate.installLocalCore(); fatalError("accepted \(failure)") }
                catch CoreError.bad(let reason) {
                    precondition((failure == "login" && reason == "login") || (failure == "save" && reason == "无法保存登录信息"))
                } catch CoreError.wrongCore { precondition(failure == "hello") }
                catch is CancellationError { precondition(failure == "cancel") }
                catch let e as URLError { precondition(failure == "timeout" && e.code == .timedOut) }
                let expected = failure == "login" ? ["login"] : failure == "save" ? ["login", "hello", "save"] : ["login", "hello"]
                precondition(CoreHTTP.steps == expected && !gate.localCoreInstalling)
                precondition(gate.localCoreProgress?["state"] as? String == (failure == "cancel" ? nil : "failed"))
                precondition(gate.removed == removed && gate.reverify == !removed && !gate.requeued)
                precondition(gate.activeURL == remote && gate.accessToken == "old-access" && gate.refreshToken == "initial")
                precondition(Store.nodeID == "old-node" && ShellBinding.current == original)
                precondition(SecretSession.saved == saved && SecretSession.token == "initial")
            }
            CoreHTTP.failure = ""
            CoreHTTP.steps = []
            CoreHTTP.replies = [ready]
            _ = try await gate.installLocalCore()
            precondition(!gate.showsFirstOpen && gate.adoptions == 1)
            precondition(CoreHTTP.steps == ["login", "hello", "save", "close", "start"])
            precondition(Store.nodeID == (removed ? "new-node" : "old-node") && gate.requeued == removed)
            let committed = try JSONDecoder().decode(ShellBinding.self, from: SecretSession.saved)
            precondition(committed.nodeID == Store.nodeID && committed.boundLocal && committed.boundHost == localHost)
            precondition(committed.adopted?.hostId == SoloIdentity.nodeID && committed.adopted?.lastOkURL == SoloCore.url)
            precondition(gate.activeURL == SoloCore.url && gate.refreshToken == "local-refresh" && SecretSession.token == gate.refreshToken)
            let count = SoloCore.installs
            do { _ = try await gate.installLocalCore(); fatalError("installed outside entry screen") }
            catch is CancellationError {}
            precondition(SoloCore.installs == count)
        }
        print("PASS login, hello, timeout, cancellation and write failures preserve A; success commits before closing A")
        let hint = AppState()
        hint.firstRun = false
        do { try await hint.adoptSoloCore(url: SoloCore.url, host: "cccccccccccccccc"); fatalError("accepted mismatched hint") }
        catch CoreError.wrongCore {}
        precondition(CoreHTTP.steps == ["login"] && hint.activeURL == remote && Store.boundHost == oldHost)
        print("PASS stale version hint rejected before handshake or save")
        let join = AppState()
        let calls = CoreHTTP.calls
        CoreHTTP.replies = [nil, ready]
        let installing = Task { try await join.installLocalCore() }
        while CoreHTTP.calls == calls { await Task.yield() }
        var session: [String: Any] = ["access_token": "joined-access", "base": remote, "host_id": oldHost,
                                      "refresh_token": "stale", "saved_at": 99]
        precondition(!join.adoptWebSession(session))
        precondition(join.refreshToken == "initial" && join.localCoreInstalling)
        session["refresh_token"] = "joined"; session["saved_at"] = 101
        precondition(join.adoptWebSession(session))
        do { _ = try await installing.value; fatalError("local adoption after successful join") }
        catch is CancellationError {}
        precondition(join.refreshToken == "joined" && join.firstRun && join.adoptions == 0)
        print("PASS accepted session.save supersedes installation before firstopen.done")
        let d = AppState()
        SoloCore.failInstall = true
        do { _ = try await d.installLocalCore(); fatalError("ignored install failure") }
        catch {
            guard case CoreError.bad("install failed") = error else { throw error }
            let message = error.localizedDescription
            precondition(!message.contains("install failed"))
            precondition(message == "请求未完成，请重试。")
            precondition(d.localCoreProgress?["error"] as? String == message)
            precondition(d.localCoreProgress?["line"] as? String == message)
        }
        precondition(d.localCoreProgress?["step"] as? String == "prepare" && d.adoptions == 0)
        SoloCore.failInstall = false
        CoreHTTP.replies = []
        do { _ = try await SoloCore.installAndWait(timeout: 2); fatalError("ignored timeout") }
        catch { precondition(error.localizedDescription == "这台 Mac 上的 Familiar 已停止运行，请重新启动。") }
        precondition(!SoloReadinessState.shared.isReady)
        print("PASS installer diagnostics stay out of user messages and the deadline shows the localized reason")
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
swiftc -swift-version 5 -parse-as-library ${args[@]+"${args[@]}"} "$src/LocalAuth.swift" "$src/SoloIdentity.swift" "$src/InstallFailureText.swift" "$out/test.swift" -o "$out/run"
"$out/run"
