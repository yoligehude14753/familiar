// iOS 27 起的那条路（远程无障碍 + HID 通道）还没做；系统版本太低时也用它回「不支持」。接口和 XCTestAutomation 一样，
// 所有调用都回 unavailable / not_sent，不加载任何私有库。
import CoreGraphics
import Foundation

final class NativeServicesAutomation: PhoneAutomation, @unchecked Sendable {
    let backend = AutomationBackend.nativeServices
    private let current: AutomationStatus
    private let code: String

    init(osVersion: String, reason: AutomationUnavailable) {
        current = AutomationStatus(backend: .nativeServices, state: .unavailable(reason), screenLocked: nil, automationMode: false,
                                   developerImageMounted: false, osVersion: osVersion)
        if case .unsupportedOS = reason { code = "unsupported_os" } else { code = "not_implemented" }
    }

    func status() async -> AutomationStatus { current }
    func prepare() async -> AutomationStatus { current }
    func close() async {}
    func setAutomationMode(_ on: Bool) async -> AutomationStatus { current }
    func appInFront(_ inFront: Bool) {}
    func allowPasscodePromptAgain() {}
    var events: AsyncStream<AutomationStatus> { AsyncStream { $0.yield(current); $0.finish() } }

    private var refused: ActionOutcome { .notSent(code, "iOS \(current.osVersion)") }
    func tap(_ point: CGPoint, within frame: CGRect?) async -> ActionOutcome { refused }
    func longPress(_ point: CGPoint, seconds: Double, within frame: CGRect?) async -> ActionOutcome { refused }
    func swipe(from: CGPoint, to: CGPoint, seconds: Double, hold: Double, rest: Double) async -> ActionOutcome { refused }
    func pinch(center: CGPoint, from: Double, to: Double, seconds: Double) async -> ActionOutcome { refused }
    func touch(_ fingers: [[TouchSample]]) async -> ActionOutcome { refused }
    func type(_ text: String) async -> ActionOutcome { refused }
    func press(_ button: HardwareButton) async -> ActionOutcome { refused }
    func app(_ bundleID: String, _ operation: AppOperation) async -> ActionOutcome { refused }

    func readScreen(_ options: ReadOptions) async -> ScreenReading {
        ScreenReading(front: nil, screenSize: .zero, notes: ["\(code): iOS \(current.osVersion)"])
    }
    func screenshot() async -> Screenshot? { nil }
    func frontApp() async -> FrontApp? { nil }
    func resetNumbering() {}
}
