#!/bin/bash
# FirstRunView.swift 单元测试：真实 FirstRunView.swift + 最小替身（模型类型 / 子视图 / 配色 / 字号）和测试 main 一起用 swiftc 编成可执行文件跑。
# 跑：bash macos/scripts/test_first_run_view.sh；需要：Command Line Tools 的 swiftc（不需要 Xcode）。
# 测：「服务器」一格的每种写法和非法输入、~/.ssh/config 别名、start 参数（没写的端口 / 用户不传，非别名默认 root，密码可空）、phase → 子视图路由（纯函数 + body 类型）。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-first-run-view.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
cat >"$OUT/stubs.swift" <<'STUB'
// 替身：签名同 OwnMachineModel.swift / InstallProgressParser.swift / Views.swift，只放 FirstRunView 用到的部分
import SwiftUI
struct DetectResult: Equatable {}
enum StepState: Equatable { case running, done, error(String) }
enum EngineRunState: Equatable { case running, stopped, starting(auto: Bool), skipped, failed(String) }
struct OwnMachineError: Equatable { let code: String; let message: String }
struct ModelCheck: Equatable { let name: String; let ok: Bool; let ms: Int?; let detail: String? }
struct ModelTestResult: Equatable { let ok: Bool; let checks: [ModelCheck]; let error: String? }
enum BrowserStatus: String { case ok, failed, unverified }
struct BrowserCheck: Equatable { let status: BrowserStatus; let reason: String }
enum OwnMachinePhase: Equatable { case form, installing, engines, ready }
@MainActor
protocol OwnMachineModeling: ObservableObject {
    var phase: OwnMachinePhase { get }
    var step: Int { get }
    var stepState: StepState { get }
    var error: OwnMachineError? { get }
    var detect: DetectResult? { get }
    var engineStates: [String: EngineRunState] { get }
    var browser: BrowserCheck? { get }
    func start(host: String, port: Int?, user: String?, password: String)
    func retry()
    func startEngine(key: String)
    func skipEngine(key: String)
    func testModel(key: String, model: String) async -> ModelTestResult
    func finish()
    var pending: OwnMachinePending? { get }
    func forgetPending()
}
struct OwnMachinePending: Equatable { let host: String; let port: Int?; let user: String?; let step: Int; var serverText: String { host } }
struct InstallProgressView<M: OwnMachineModeling>: View { @ObservedObject var model: M; var body: some View { EmptyView() } }
struct EnginesView<M: OwnMachineModeling>: View { @ObservedObject var model: M; var body: some View { EmptyView() } }
struct ReadyView<M: OwnMachineModeling>: View { @ObservedObject var model: M; var body: some View { EmptyView() } }
enum StateColor { static let bgPrimary = Color.white, textPrimary = Color.black, textSecondary = Color.gray, fillSecondary = Color.gray }
struct StateButtonStyle: ButtonStyle { func makeBody(configuration: Configuration) -> some View { configuration.label } }
enum TypeToken { case pageTitle, section, cardTitle, body, caption }
extension View { func type(_ t: TypeToken) -> some View { self } }
STUB
cat >"$OUT/main.swift" <<'TEST'
import SwiftUI

@MainActor final class FakeModel: OwnMachineModeling {
    @Published var phase: OwnMachinePhase = .form
    var step = 0; var stepState: StepState = .running; var error: OwnMachineError?; var detect: DetectResult?
    var engineStates: [String: EngineRunState] = [:]; var browser: BrowserCheck?
    var starts: [[String]] = []
    func start(host: String, port: Int?, user: String?, password: String) { starts.append([host, port.map(String.init) ?? "-", user ?? "-", password]) }
    func retry() {}; func startEngine(key: String) {}; func skipEngine(key: String) {}
    func testModel(key: String, model: String) async -> ModelTestResult { ModelTestResult(ok: true, checks: [], error: nil) }
    func finish() {}
    var pending: OwnMachinePending?
    func forgetPending() { pending = nil }
}

var failed = 0
func check(_ name: String, _ ok: Bool) { print(ok ? "ok   \(name)" : "FAIL \(name)"); if !ok { failed += 1 } }

MainActor.assumeIsolated {
    typealias V = FirstRunView<FakeModel>
    // T-324：上次装到一半停下，表单上说停在哪一步、要填密码接着装
    check("续装提示写出停在哪一步", V.resumeText(OwnMachinePending(host: "h", port: nil, user: "root", step: 3)).contains("安装并启动") && V.resumeText(OwnMachinePending(host: "h", port: nil, user: nil, step: 99)).contains("检测模型引擎"))
    do { let m = FakeModel(); m.pending = OwnMachinePending(host: "h", port: nil, user: "root", step: 2); _ = V(model: m).body }
    // 「服务器」一格：每种写法解析出 主机 / 端口 / 用户；没写的是 nil
    func t(_ s: String) -> [String]? { V.parseTarget(s).map { [$0.host, $0.port.map(String.init) ?? "-", $0.user ?? "-"] } }
    check("ssh user@host -p 2222", t("ssh ubuntu@10.0.0.5 -p 2222") == ["10.0.0.5", "2222", "ubuntu"])
    check("ssh -p 2222 user@host", t("ssh -p 2222 ubuntu@10.0.0.5") == ["10.0.0.5", "2222", "ubuntu"])
    check("ssh -p2222 user@host", t("ssh -p2222 ubuntu@box.example") == ["box.example", "2222", "ubuntu"])
    check("user@host:2222", t("ubuntu@box.example:2222") == ["box.example", "2222", "ubuntu"])
    check("user@host", t("root@203.0.113.10") == ["203.0.113.10", "-", "root"])
    check("host", t("203.0.113.10") == ["203.0.113.10", "-", "-"])
    check("host:2222", t("box.example:2222") == ["box.example", "2222", "-"])
    check("别名 ssh mybox / mybox", t("ssh mybox") == ["mybox", "-", "-"] && t("mybox") == ["mybox", "-", "-"])
    check("首尾空白、多个空格", t("  ssh   root@h  ") == ["h", "-", "root"])
    check("IPv6：裸写整段当主机，[v6]:端口", t("root@::1") == ["::1", "-", "root"] && t("[2001:db8::1]:2222") == ["2001:db8::1", "2222", "-"])
    check("-p 和 :端口 都写了以 -p 为准", t("ssh -p 2222 h:22") == ["h", "2222", "-"])
    // 非法输入
    check("空 / 只有空白 / 只有 ssh", t("") == nil && t("   ") == nil && t("ssh") == nil)
    check("端口越界 / 不是数字", t("h:0") == nil && t("h:70000") == nil && t("h:abc") == nil && t("ssh h -p 99999") == nil && t("ssh h -p") == nil && t("h:") == nil)
    check("主机带空格", t("my host") == nil && t("root@my host") == nil)
    check("只有 user@", t("root@") == nil && t("ssh root@") == nil)
    check("只有 @host / 用户名不像样", t("@h") == nil && t("a b@h") == nil && t("ssh://root@h") == nil)
    check("以 - 开头的主机 / 别的 ssh 选项不认", t("-oProxyCommand=x") == nil && t("ssh -i key root@h") == nil && t("root@-h") == nil)
    check("主机里有别的字符", t("h/x") == nil && t("h;rm") == nil && t("root@h'") == nil)

    // 按钮禁用条件：只看「服务器」一格，密码可不填
    check("空 → 禁用", !V.canSubmit(server: "") && !V.canSubmit(server: "   "))
    check("只有 user@ → 禁用", !V.canSubmit(server: "root@"))
    check("端口越界 → 禁用", !V.canSubmit(server: "h:70000"))
    check("认得出来 → 可用（不要求密码）", V.canSubmit(server: "1.2.3.4") && V.canSubmit(server: "ssh mybox"))

    // ~/.ssh/config 里配过的主机
    let cfg = "# 注释\nHost mybox gpu-*\n  HostName 10.0.0.5\n  User ubuntu\nHost *\n  AddKeysToAgent yes\nhost=Lab !bad\nMatch host x\n"
    let hosts = V.sshConfigHosts(cfg)
    check("Host 行的名字（不含单独的 * 和 ! 项）", hosts == ["mybox", "gpu-*", "Lab"])
    check("别名 / 通配 / 不分大小写", V.isConfigured("mybox", in: hosts) && V.isConfigured("gpu-01", in: hosts) && V.isConfigured("lab", in: hosts))
    check("没配过的不算（Host * 不算配过）", !V.isConfigured("1.2.3.4", in: hosts) && !V.isConfigured("mybox2", in: hosts) && !V.isConfigured("h", in: []))

    // 点按钮 → model.start 参数
    let m = FakeModel()
    check("只填地址提交", V.submit(m, server: " 1.2.3.4 ", password: "", sshHosts: hosts))
    check("没写用户、不是别名 → root；端口不传；密码可空", m.starts.last == ["1.2.3.4", "-", "root", ""])
    V.submit(m, server: "ssh mybox", password: "", sshHosts: hosts)
    check("别名：用户、端口都不传，交给 ssh", m.starts.last == ["mybox", "-", "-", ""])
    V.submit(m, server: "admin@mybox", password: "", sshHosts: hosts)
    check("别名但写了用户：用写的", m.starts.last == ["mybox", "-", "admin", ""])
    V.submit(m, server: "ssh ubuntu@h -p 2222", password: " p w ", sshHosts: [])
    check("自定义端口和用户名，密码原样", m.starts.last == ["h", "2222", "ubuntu", " p w "])
    let n = m.starts.count
    check("空地址不调用", !V.submit(m, server: "", password: "x", sshHosts: []))
    check("非法地址不调用", !V.submit(m, server: "root@", password: "x", sshHosts: []))
    check("不合法时 start 次数不变", m.starts.count == n)
    check("默认用户常量", V.defaultUser == "root")

    // phase 路由
    check("route form", V.route(phase: .form) == .form)
    check("route installing", V.route(phase: .installing) == .installing)
    check("route engines", V.route(phase: .engines) == .engines)
    check("route ready", V.route(phase: .ready) == .ready)

    // body 渲染：沿 _ConditionalContent 的 storage（enum trueContent / falseContent）往下走到实际分支，看分支值的类型
    func branch(_ v: Any) -> String {
        let t = String(describing: type(of: v))
        guard t.hasPrefix("_ConditionalContent"), let storage = Mirror(reflecting: v).children.first?.value,
              let payload = Mirror(reflecting: storage).children.first?.value else { return t }
        return branch(payload)
    }
    @MainActor func rendered(_ p: OwnMachinePhase) -> String { let fm = FakeModel(); fm.phase = p; return branch(FirstRunView(model: fm).body) }
    check("body installing → InstallProgressView", rendered(.installing).hasPrefix("InstallProgressView<"))
    check("body engines → EnginesView", rendered(.engines).hasPrefix("EnginesView<"))
    check("body ready → ReadyView", rendered(.ready).hasPrefix("ReadyView<"))
    let f = rendered(.form)
    // 「复制给 AI 助手，让它帮我装好」那段话（AgentPrompt.swift + 生成的 AgentPromptText.swift）：一句话 + 链接 + 精简步骤，和 site/agent-prompt/*.md 一字不差
    for (kind, en) in [(AgentPrompt.Kind.server, false), (.server, true), (.join, false), (.join, true)] {
        let src = (try? String(contentsOfFile: "../site/agent-prompt/\(kind.rawValue).\(en ? "en" : "zh").md", encoding: .utf8)) ?? ""
        let parts = src.components(separatedBy: "\n---\n").map { $0.trimmingCharacters(in: CharacterSet(charactersIn: "\n")) }
        let url = AgentPrompt.docURL(kind, english: en)
        check("AI 助手：\(kind.rawValue) \(en ? "en" : "zh") 和来源一致",
              parts.count == 3 && AgentPrompt.text(kind, english: en) == parts[0] + "\n\n" + parts[2].replacingOccurrences(of: "{url}", with: url))
    }
    check("AI 助手：英文指向 .en.md", AgentPrompt.text(.server, english: true).contains("https://familiar.yoliyoli.uk/download/ai-server.en.md "))
    check("AI 助手：口令放在开头那句，空白不算", AgentPrompt.text(.join, english: false, have: " FAMILIAR-7KQ2-M9XD-4HTP-R3WB ").hasPrefix("请帮我在这台电脑上装好 Familiar，并用我手里的这个连上：FAMILIAR-7KQ2-M9XD-4HTP-R3WB\n")
          && AgentPrompt.text(.join, english: false, have: "  ") == AgentPrompt.text(.join, english: false))
    check("body form → 表单（不是子视图）", !f.hasPrefix("InstallProgressView") && !f.hasPrefix("EnginesView") && !f.hasPrefix("ReadyView") && f.contains("VStack"))
}

print(failed == 0 ? "ALL PASS" : "\(failed) FAILED")
exit(failed > 0 ? 1 : 0)
TEST
# CLT 残留 modulemap 与 bridging.modulemap 重复定义 SwiftBridging：同 test_page_state.sh 用 vfsoverlay 遮掉
ARGS=()
CLT="$(xcode-select -p)"; STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}\n' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
swiftc -O "${ARGS[@]}" -o "$OUT/run" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/stubs.swift" --stub "$OUT/main.swift" Sources/PamMac/FirstRunView.swift Sources/PamMac/AgentPrompt.swift Sources/PamMac/AgentPromptText.swift) "$OUT/stubs.swift" "$OUT/main.swift"
"$OUT/run"
