#!/bin/bash
# InstallProgressView.swift 单元测试：真实的 InstallProgressView.swift + 最小替身（OwnMachineModel 共享类型、StateColor/StateButtonStyle/TypeToken）用 swiftc 编成可执行文件跑。
# 跑：bash macos/scripts/test_install_progress.sh；需要：Command Line Tools 的 swiftc。
# 覆盖：安装失败的分类原因 + 详情（InstallFailureText）、每步都有预计用时、每个错误 code 的文案、未知 code 回落 message、假进度单调且 ≤0.9、done 时为 1、换步骤时计时归零；并实例化一次视图确认泛型约束能编过。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-install-progress.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
mkdir -p "$OUT"
cat >"$OUT/stubs.swift" <<'STUB'
import SwiftUI
// —— 共享类型替身（签名同 OwnMachineModel.swift / InstallProgressParser.swift）——
struct DetectEngine: Codable, Equatable { let kind: String; let base_url: String; let models: [String]; let state: String; let start_cmd: String?; let model_hint: String?; let auto_start: Bool?; let auto_start_reason: String? }
struct DetectGPU { let index: Int; let name: String; let mem_total_mb: Int?; let mem_free_mb: Int? }
struct DetectResources { let gpus: [DetectGPU]; let mem_available_gb: Double? }
struct DetectResult { let engines: [DetectEngine]; let has_nvidia: Bool; let gpu_info: String?; let os: String; let cpu_cores: Int; let mem_gb: Int; let disk_free_gb: Int; let resources: DetectResources? }
enum EngineRunState: Equatable { case running, stopped, starting(auto: Bool), skipped, failed(String) }
struct OwnMachineError: Equatable { let code: String; let message: String }
struct ModelCheck { let name: String; let ok: Bool; let ms: Int?; let detail: String? }
struct ModelTestResult { let ok: Bool; let checks: [ModelCheck]; let error: String? }
enum BrowserStatus: String { case ok, failed, unverified }
struct BrowserCheck { let status: BrowserStatus; let reason: String }
enum OwnMachinePhase { case form, installing, engines, ready }
enum StepState: Equatable { case running, done, error(String) }
@MainActor protocol OwnMachineModeling: ObservableObject {
    var phase: OwnMachinePhase { get }
    var step: Int { get }
    var stepState: StepState { get }
    var error: OwnMachineError? { get }
    var detect: DetectResult? { get }
    var engineStates: [String: EngineRunState] { get }
    var browser: BrowserCheck? { get }
    func start(host: String, port: Int?, user: String?, password: String)
    func retry()
    func trustNewHostKey()
    func backToForm()
    func startEngine(key: String)
    func skipEngine(key: String)
    func testModel(key: String, model: String) async -> ModelTestResult
    func finish()
    var reconnecting: Bool { get }
}
extension OwnMachineModeling { var reconnecting: Bool { false } }
// —— Views.swift 里的样式替身 ——
enum StateColor { static let bgPrimary = Color.white; static let textPrimary = Color.black; static let textSecondary = Color.gray; static let fillSecondary = Color.gray }
struct StateButtonStyle: ButtonStyle { func makeBody(configuration: Configuration) -> some View { configuration.label } }
enum TypeToken { case pageTitle, section, cardTitle, body, caption; var size: CGFloat { 14 } }
extension View { func type(_ t: TypeToken) -> some View { font(.system(size: t.size)) } }
STUB
cat >"$OUT/main.swift" <<'TEST'
import SwiftUI

var failed = 0
func check(_ name: String, _ ok: Bool) { print(ok ? "ok   \(name)" : "FAIL \(name)"); if !ok { failed += 1 } }

@MainActor final class FakeModel: OwnMachineModeling {
    @Published var phase = OwnMachinePhase.installing
    @Published var step = 2
    @Published var stepState = StepState.running
    @Published var error: OwnMachineError? = nil
    @Published var detect: DetectResult? = nil
    @Published var engineStates: [String: EngineRunState] = [:]
    @Published var browser: BrowserCheck? = nil
    var retries = 0
    func start(host: String, port: Int?, user: String?, password: String) {}
    func retry() { retries += 1 }
    var trusted = 0, backs = 0
    func trustNewHostKey() { trusted += 1 }
    func backToForm() { backs += 1 }
    func startEngine(key: String) {}
    func skipEngine(key: String) {}
    func testModel(key: String, model: String) async -> ModelTestResult { ModelTestResult(ok: true, checks: [], error: nil) }
    func finish() {}
}
typealias V = InstallProgressView<FakeModel>

// 文案映射
let expect: [(String, String)] = [
    ("hostUnreachable", "连不上服务器，检查地址和端口"),
    ("authFailed", "用户名或密码不对"),
    ("hostFingerprintMismatch", "服务器身份变了，可能被冒充，已停止"),
    ("permissionDenied", "这个用户没有 sudo 权限，或 sudo 密码不对"),
    ("pairingExpired", "加入码过期了，点重试重新开始"),
    ("claimFailed", "首次登录没通过，点重试重新开始"),
]
for (code, text) in expect { check("文案 \(code)", V.errorText(code: code, message: "raw") == text) }
check("commandFailed 回落 message", V.errorText(code: "commandFailed", message: "apt 失败: exit 100") == "apt 失败: exit 100")
check("engineStartFailed 回落 message", V.errorText(code: "engineStartFailed", message: "vllm 起不来") == "vllm 起不来")
check("未知 code 回落 message", V.errorText(code: "whatever", message: "原文") == "原文")

// 安装失败的分类原因 + 详情（InstallFailureText.swift，同 web installFail.ts；冒烟 74 F5：页面不能直接露英文原始报错）
let uv = "error: Failed to initialize cache at `/Users/a/.pam-solo/runtime/uv-cache`: Operation not permitted (os error 1)"
check("英文原文不在主行", !V.errorText(code: "commandFailed", message: uv).contains("Operation not permitted") && V.errorText(code: "commandFailed", message: uv).contains("没装成"))
check("英文原文放详情", V.errorDetail(code: "commandFailed", message: uv) == uv)
check("固定文案的错误没有详情", V.errorDetail(code: "authFailed", message: "raw") == nil)
check("中文说明原样、无详情", InstallFailureText.parts("这台机器没有 curl，先装上 curl 再运行") == ("这台机器没有 curl，先装上 curl 再运行", nil))
check("无原因", InstallFailureText.parts(nil) == ("安装失败，请重试", nil))
check("英文：通用一句 + 详情", { let p = InstallFailureText.parts("weird failure"); return p.line.contains("没装成") && p.detail == "weird failure" }())

// 假进度
check("0 s 为 0", V.fakeProgress(elapsed: 0, done: false) == 0)
check("负数按 0", V.fakeProgress(elapsed: -1, done: false) == 0)
check("0.6 s 到 30%", abs(V.fakeProgress(elapsed: 0.6, done: false) - 0.3) < 1e-9)
var prev = -1.0, mono = true, cap = true
for i in 0...20000 {
    let p = V.fakeProgress(elapsed: Double(i) * 0.05, done: false)
    if p < prev { mono = false }; if p > 0.9 { cap = false }; prev = p
}
check("单调不减", mono)
check("始终 ≤ 0.9", cap)
check("越来越慢：0.6→5 s 的增量 > 5→10 s 的增量", V.fakeProgress(elapsed: 5, done: false) - 0.3 > V.fakeProgress(elapsed: 10, done: false) - V.fakeProgress(elapsed: 5, done: false))
check("很久之后接近 90%", V.fakeProgress(elapsed: 3600, done: false) > 0.89)
check("1 小时仍 ≤ 0.9", V.fakeProgress(elapsed: 3600, done: false) <= 0.9)
for t in [0.0, 0.3, 5, 1000] { check("done 为 1 (t=\(t))", V.fakeProgress(elapsed: t, done: true) == 1) }
let t0 = Date(timeIntervalSince1970: 1000)
check("同一步骤按实际耗时", V.elapsed(now: t0.addingTimeInterval(7), start: t0, startedStep: 2, step: 2) == 7)
check("step 刚变、计时未重置时按 0（不闪旧进度）", V.elapsed(now: t0.addingTimeInterval(30), start: t0, startedStep: 2, step: 3) == 0)
check("时钟回拨按 0", V.elapsed(now: t0.addingTimeInterval(-5), start: t0, startedStep: 2, step: 2) == 0)
check("固定 6 步", V.steps == ["连接服务器", "检查系统", "下载 Familiar", "安装并启动", "连上 Familiar 通道", "检测模型引擎"])
check("每步都有预计用时", V.estimates.count == V.steps.count && V.estimates.allSatisfy { !$0.isEmpty })

// 视图能用假 model 构造
MainActor.assumeIsolated {
    let m = FakeModel(); m.error = OwnMachineError(code: "authFailed", message: "x")
    let v = V(model: m); _ = v.body
    m.retry(); check("假 model 注入 + retry 可调", m.retries == 1)
    m.error = OwnMachineError(code: "hostFingerprintMismatch", message: "x"); _ = V(model: m).body
    check("指纹变了的说明写出两种可能", V.fingerprintExplain.contains("重装") && V.fingerprintExplain.contains("冒充"))
    check("中继身份对不上同一句短说明", V.errorText(code: "hostIdMismatch", message: "raw") == "服务器身份变了，可能被冒充，已停止")
}

print(failed == 0 ? "ALL PASS" : "\(failed) FAILED")
exit(failed > 0 ? 1 : 0)
TEST
# 同 test_page_state.sh：遮掉 CLT 里重复定义 SwiftBridging 的残留 modulemap
ARGS=()
CLT="$(xcode-select -p)"; STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}\n' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
swiftc -O "${ARGS[@]}" -o "$OUT/run" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/stubs.swift" --stub "$OUT/main.swift" Sources/PamMac/InstallProgressView.swift Sources/PamMac/InstallFailureText.swift Sources/PamMac/L.swift) "$OUT/stubs.swift" "$OUT/main.swift"
"$OUT/run"
