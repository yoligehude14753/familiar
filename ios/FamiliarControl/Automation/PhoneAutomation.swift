// 进程内自动化对外的接口（README.md）。数据结构在 ios/FamiliarKit/Sources/FamiliarKit/Control/ControlTypes.swift。
import CoreGraphics
import Foundation

protocol PhoneAutomation: AnyObject, Sendable {
    var backend: AutomationBackend { get }

    func status() async -> AutomationStatus
    func prepare() async -> AutomationStatus
    func close() async
    func setAutomationMode(_ on: Bool) async -> AutomationStatus
    func appInFront(_ inFront: Bool)
    func allowPasscodePromptAgain()
    var events: AsyncStream<AutomationStatus> { get }

    func tap(_ point: CGPoint, within frame: CGRect?) async -> ActionOutcome
    func longPress(_ point: CGPoint, seconds: Double, within frame: CGRect?) async -> ActionOutcome
    func swipe(from: CGPoint, to: CGPoint, seconds: Double, hold: Double, rest: Double) async -> ActionOutcome
    func pinch(center: CGPoint, from: Double, to: Double, seconds: Double) async -> ActionOutcome
    func touch(_ fingers: [[TouchSample]]) async -> ActionOutcome
    func type(_ text: String) async -> ActionOutcome
    func press(_ button: HardwareButton) async -> ActionOutcome
    func app(_ bundleID: String, _ operation: AppOperation) async -> ActionOutcome

    func readScreen(_ options: ReadOptions) async -> ScreenReading
    func screenshot() async -> Screenshot?
    func frontApp() async -> FrontApp?
    func resetNumbering()
}

extension PhoneAutomation {
    func tap(_ point: CGPoint) async -> ActionOutcome { await tap(point, within: nil) }
    func swipe(from: CGPoint, to: CGPoint, seconds: Double) async -> ActionOutcome { await swipe(from: from, to: to, seconds: seconds, hold: 0, rest: 0) }
    func readScreen() async -> ScreenReading { await readScreen(ReadOptions()) }
}

enum PhoneAutomationFactory {
    /// 按系统版本选实现。进程里只建一个（`ControlAutomation.shared`）。
    static func make() -> PhoneAutomation {
        let os = ProcessInfo.processInfo.operatingSystemVersion
        let version = "\(os.majorVersion).\(os.minorVersion)"
        let preferXCTest = UserDefaults.standard.bool(forKey: "control.automation.preferXCTest")
        switch BackendChoice.pick(osMajor: os.majorVersion, preferXCTest: preferXCTest) {
        case .xctest: return XCTestAutomation()
        case .nativeServices: return NativeServicesAutomation(osVersion: version, reason: .notImplemented("iOS \(version) 的原生服务这条路还没做"))
        case .unsupported: return NativeServicesAutomation(osVersion: version, reason: .unsupportedOS("iOS \(version) 不支持，要 iOS 18 及以上"))
        }
    }
}
