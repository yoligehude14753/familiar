#!/bin/bash
# ReadyView.swift 的回归测试：BrowserSelfCheck 在 ok / failed / unverified / 超时 / 404 / 非法 JSON / 未知 status 下的结果，以及三种状态的文案；
# 模型一行没好时的「让 Familiar 帮我配」（正在找 / 候选 / 原因）能出视图、文案对。
# 跑法：bash macos/scripts/test_ready_view.sh；需要 Command Line Tools 的 swiftc。编译产物在 $TMPDIR/pam-test-ready-view.XXXXXX（私有目录，跑完自动删）。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-ready-view.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
mkdir -p "$OUT"
# 依赖类型的最小替身：OwnMachineModel.swift 的冻结签名 + Views.swift 的配色 / 按钮 / 字号
cat >"$OUT/stubs.swift" <<'STUB'
import SwiftUI
enum BrowserStatus: String { case ok, failed, unverified }
struct BrowserCheck { let status: BrowserStatus; let reason: String }
struct OwnMachineError: Equatable { let code: String; let message: String }
struct DetectResult {}
struct ModelCheck { let name: String; let ok: Bool; let ms: Int?; let detail: String? }
struct ModelTestResult { let ok: Bool; let checks: [ModelCheck]; let error: String? }
enum EngineRunState: Equatable { case running, stopped, starting(auto: Bool), skipped, failed(String) }
enum OwnMachinePhase { case form, installing, engines, ready }
enum StepState: Equatable { case running, done, error(String) }
@MainActor protocol OwnMachineModeling: ObservableObject {
    var phase: OwnMachinePhase { get }; var step: Int { get }; var stepState: StepState { get }
    var error: OwnMachineError? { get }; var detect: DetectResult? { get }
    var engineStates: [String: EngineRunState] { get }; var browser: BrowserCheck? { get }
    func start(host: String, port: Int?, user: String?, password: String); func retry()
    func startEngine(key: String); func skipEngine(key: String)
    func testModel(key: String, model: String) async -> ModelTestResult; func finish()
    var modelReady: Bool? { get }; var shareAvailable: Bool { get }; func continueWithoutModel(); func setupModel()
    var enginePlan: EnginePlan? { get }; var engineInstall: EngineInstallState { get }; func installEngine()
    var modelLink: ModelLinkState { get }; var canAutoSetup: Bool { get }; func autoSetupModel(); func adoptEngine(_ c: EngineCandidate)
}
struct EngineCandidate: Equatable { let name: String; let host: String; let baseURL: String; let model: String }
enum ModelLinkState: Equatable {
    case idle, linking(String), choose([EngineCandidate]), failed(String)
    var isLinking: Bool { if case .linking = self { return true }; return false }
}
func L(_ key: String, _ args: CVarArg...) -> String { args.isEmpty ? key : String(format: key, arguments: args) }
struct EnginePlan: Equatable {}
enum EngineInstallState: Equatable { case idle, running(last: String), done(models: [String]), failed(String) }
enum StateColor { static let bgPrimary = Color.white, textPrimary = Color.black, textSecondary = Color.gray, fillSecondary = Color.gray }
struct StateButtonStyle: ButtonStyle { func makeBody(configuration: Configuration) -> some View { configuration.label } }
enum TypeToken { case pageTitle, section, cardTitle, body, caption }
extension View { func type(_ t: TypeToken) -> some View { self } }
final class Tunnel: @unchecked Sendable { nonisolated(unsafe) static var current: Tunnel?; let host: String; init(host: String) { self.host = host } }
STUB
cat >"$OUT/main.swift" <<'MAIN'
import Foundation
import SwiftUI
var fails = 0
func eq<T: Equatable>(_ a: T, _ b: T, _ what: String) { if a != b { fails += 1; print("FAIL \(what)：\(a) != \(b)") } else { print("ok  \(what)") } }

/// 打桩：按全局 stub 回 (状态码, body)；hang=true 时永不回复（测超时）
final class Stub: URLProtocol, @unchecked Sendable {
    nonisolated(unsafe) static var code = 200, body = Data(), hang = false
    nonisolated(unsafe) static var lastAuth: String?, lastURL: URL?
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        Stub.lastAuth = request.value(forHTTPHeaderField: "Authorization"); Stub.lastURL = request.url
        if Stub.hang { return }
        let r = HTTPURLResponse(url: request.url!, statusCode: Stub.code, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: r, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Stub.body)
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}
let cfg = URLSessionConfiguration.ephemeral; cfg.protocolClasses = [Stub.self]
let session = URLSession(configuration: cfg)
let base = URL(string: "https://core.example:8443/")!
let relay = URL(string: "https://relay.example/h/abcdefghijklmnop")!

func check(_ code: Int, _ body: String, hang: Bool = false, timeout: TimeInterval = 10, at: URL = base) async -> BrowserCheck {
    Stub.code = code; Stub.body = Data(body.utf8); Stub.hang = hang; Stub.lastURL = nil
    return await BrowserSelfCheck.run(base: at, accessToken: "tok", session: session, timeout: timeout)
}
func same(_ c: BrowserCheck, _ s: BrowserStatus, _ r: String, _ what: String) { eq("\(c.status.rawValue)|\(c.reason)", "\(s.rawValue)|\(r)", what) }

// 顶层 await：主线程不能拿信号量堵住，否则 MainActor.run 死锁
do {
    same(await check(200, #"{"status":"ok","reason":"","checked_ms":812}"#), .ok, "", "ok")
    eq(Stub.lastAuth, "Bearer tok", "带 Bearer")
    eq(Stub.lastURL?.absoluteString, "https://core.example:8443/v1/browser/selfcheck", "地址拼在 base 后")
    same(await check(200, #"{"status":"failed","reason":"Chromium 起不来","checked_ms":3}"#), .failed, "Chromium 起不来", "failed")
    same(await check(200, #"{"status":"unverified","reason":"未装 Docker"}"#), .unverified, "未装 Docker", "unverified")
    let t0 = Date()
    let to = await check(200, "", hang: true, timeout: 0.3)
    eq(to.status, .unverified, "超时 → unverified"); eq(Date().timeIntervalSince(t0) < 3, true, "超时按时返回")
    same(await check(404, #"{"detail":"Not Found"}"#), .unverified, "HTTP 404", "404 → unverified")
    same(await check(500, #"{"status":"ok"}"#), .unverified, "HTTP 500", "500 带 ok 也不算 ok")
    same(await check(200, "<html>"), .unverified, "返回内容无法解析", "非法 JSON")
    same(await check(200, #"{"status":"OK"}"#), .unverified, "未知状态 OK", "未知 status")
    same(await check(200, #"{"reason":"x"}"#), .unverified, "返回内容无法解析", "缺 status")
    // 中继地址：没有隧道 / 隧道连的是别的主机 → 不发请求，未验证；隧道连着这个中继 → 去掉 /h/<id> 走隧道
    Tunnel.current = nil
    same(await check(200, #"{"status":"ok"}"#, at: relay), .unverified, "经 Familiar 通道时要先建好加密连接", "中继无隧道 → unverified")
    eq(Stub.lastURL == nil, true, "中继无隧道不发请求")
    Tunnel.current = Tunnel(host: "other.example")
    same(await check(200, #"{"status":"ok"}"#, at: relay), .unverified, "经 Familiar 通道时要先建好加密连接", "隧道主机不符 → unverified")
    Tunnel.current = Tunnel(host: "relay.example")
    same(await check(200, #"{"status":"ok"}"#, at: relay), .ok, "", "中继经隧道 → ok")
    eq(Stub.lastURL?.absoluteString, "https://relay.example/v1/browser/selfcheck", "中继地址去掉 /h/<id>，路径以 /v1/ 开头")
    eq(Stub.lastURL?.path.hasPrefix("/v1/"), true, "满足 Tunnel.covers 的路径前缀")
    eq(BrowserSelfCheck.url(base: URL(string: "https://relay.example:444/h/abcdefghijklmnop/")!, tunnelHost: "relay.example:444")?.absoluteString,
       "https://relay.example:444/v1/browser/selfcheck", "带端口和尾斜杠的中继地址")
    Tunnel.current = nil
    // 文案纯函数
    eq(ReadyLine.browser(nil).text, "正在检查…", "nil 文案")
    eq(ReadyLine.browser(BrowserCheck(status: .ok, reason: "")).text, "✓", "ok 文案")
    eq(ReadyLine.browser(BrowserCheck(status: .failed, reason: "Chromium 起不来")).text, "✗ Chromium 起不来", "failed 文案")
    eq(ReadyLine.browser(BrowserCheck(status: .unverified, reason: "检查超时（10 秒）")).text, "未验证：检查超时（10 秒）", "unverified 文案")
    // 模型一行：测过模型进来 ✓；「先跳过」进来按 models.list.usable，读到前转圈，没有可用来源给入口
    eq(ReadyLine.model(true), .ok, "模型 ✓")
    eq(ReadyLine.model(nil), .checking, "模型正在读")
    eq(ReadyLine.model(false).text, "✗ 还没有", "模型还没有")
    eq(ReadyCopy.setupButton(share: true), "填 API key 或输入共享算力口令", "有共享算力：按钮带口令")
    eq(ReadyCopy.setupButton(share: false), "填 API key", "没共享算力：只填 key")
    eq(ReadyCopy.noModel(share: false).contains("口令"), false, "没共享算力不提口令")
    // 视图能用假 model 实例化，按钮调 finish（这里只验证编译和 finish 可调）
    await MainActor.run {
        final class Fake: OwnMachineModeling {
            var phase = OwnMachinePhase.ready, step = 5, stepState = StepState.done, error: OwnMachineError? = nil, detect: DetectResult? = nil
            var engineStates: [String: EngineRunState] = [:], browser: BrowserCheck? = nil, finished = 0
            func start(host: String, port: Int?, user: String?, password: String) {}; func retry() {}
            func startEngine(key: String) {}; func skipEngine(key: String) {}
            func testModel(key: String, model: String) async -> ModelTestResult { ModelTestResult(ok: true, checks: [], error: nil) }
            func finish() { finished += 1 }
            var modelReady: Bool? = false, shareAvailable = true, enginePlan: EnginePlan? = nil, engineInstall = EngineInstallState.idle, setups = 0
            func continueWithoutModel() {}; func setupModel() { setups += 1 }; func installEngine() {}
            var modelLink = ModelLinkState.idle, canAutoSetup = true, autos = 0, adopted: [EngineCandidate] = []
            func autoSetupModel() { autos += 1 }; func adoptEngine(_ c: EngineCandidate) { adopted.append(c) }
        }
        let m = Fake(); _ = ReadyView(model: m).body; m.finish(); eq(m.finished, 1, "假 model 注入")
        m.setupModel(); eq(m.setups, 1, "没模型时入口可调 setupModel")
        // 「让 Familiar 帮我配」的每种状态都能出视图：正在找 / 候选 / 原因
        let cand = EngineCandidate(name: "Ollama", host: "192.168.1.20", baseURL: "http://192.168.1.20:11434/v1", model: "qwen3:8b")
        for st in [ModelLinkState.linking(""), .linking("Ollama · qwen3:8b"), .choose([cand]), .failed("局域网里没找到引擎")] {
            m.modelLink = st; _ = ReadyView(model: m).body
        }
        m.autoSetupModel(); m.adoptEngine(cand); eq(m.autos, 1, "入口可调 autoSetupModel"); eq(m.adopted, [cand], "候选可调 adoptEngine")
        eq(ReadyCopy.candidateTitle(cand), "Ollama · 192.168.1.20", "候选标题：名字 · 主机")
        eq(ReadyCopy.candidateTitle(EngineCandidate(name: "", host: "10.0.0.9", baseURL: "http://10.0.0.9:8000/v1", model: "")), "10.0.0.9", "没名字只给主机")
        eq(ReadyCopy.linking("").contains("局域网"), true, "还在找的文案")
        eq(ReadyCopy.linking("Ollama · qwen3:8b"), "正在接上 Ollama · qwen3:8b…", "正在接上的文案")
    }
}
print(fails == 0 ? "全部通过" : "\(fails) 处失败"); exit(fails == 0 ? 0 : 1)
MAIN
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 build_app.sh：遮掉 CLT 里重复的 modulemap
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
swiftc -O ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/stubs.swift" --stub "$OUT/main.swift" Sources/PamMac/ReadyView.swift) "$OUT/stubs.swift" "$OUT/main.swift"
"$OUT/run"
