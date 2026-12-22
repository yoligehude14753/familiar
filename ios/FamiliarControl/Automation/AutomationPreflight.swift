// 开会话之前把要调的私有方法整体查一遍签名（每次调之前 InProcess.m / RecoveredNative.m 还各自再查）。
// 表里的签名和那两个文件里 PKMatches / SRABI 比对的一致；判定在 FamiliarKit ABISignature。
import Foundation

enum AutomationPreflight {
    struct Method {
        var className: String
        var selector: String
        var classMethod = false
        var signature: ABISignature
    }

    static let point = "{CGPoint=dd}"
    static let bool: Set<String> = ["B", "c"]

    static let methods: [Method] = [
        Method(className: "XCTRunnerDaemonSession", selector: "sharedSessionPromiseAndImplicitlyInitiateSession:", classMethod: true,
               signature: ABISignature(returns: ["@"], arguments: [bool])),
        Method(className: "XCTRunnerDaemonSession", selector: "enableAutomationModeWithError:",
               signature: ABISignature(returns: bool, arguments: [["^@"]])),
        Method(className: "XCTRunnerDaemonSession", selector: "daemonProxy", signature: ABISignature("@", [])),
        Method(className: "XCPointerEventPath", selector: "initForTouchAtPoint:offset:", signature: ABISignature("@", [point, "d"])),
        Method(className: "XCPointerEventPath", selector: "moveToPoint:atOffset:", signature: ABISignature("v", [point, "d"])),
        Method(className: "XCPointerEventPath", selector: "liftUpAtOffset:", signature: ABISignature("v", ["d"])),
        Method(className: "XCPointerEventPath", selector: "initForTextInput", signature: ABISignature("@", [])),
        Method(className: "XCPointerEventPath", selector: "typeText:atOffset:typingSpeed:shouldRedact:",
               signature: ABISignature(returns: ["v"], arguments: [["@"], ["d"], ["Q", "q"], bool])),
        Method(className: "XCSynthesizedEventRecord", selector: "initWithName:", signature: ABISignature("@", ["@"])),
        Method(className: "XCSynthesizedEventRecord", selector: "addPointerEventPath:", signature: ABISignature("v", ["@"])),
        Method(className: "XCAXClient_iOS", selector: "requestSnapshotForElement:attributes:parameters:error:",
               signature: ABISignature("@", ["@", "@", "@", "^@"])),
    ]

    /// 库加载之后调。空：都对得上；否则每项「类 ±方法 期望 / 实际」。
    static func mismatches() -> [String] {
        methods.compactMap { m in
            let found = PKInProcess.encoding(ofClass: m.className, selector: m.selector, classMethod: m.classMethod)
            let verdict = m.signature.check(returnType: found?["return"] as? String, arguments: found?["arguments"] as? [String])
            let name = "\(m.className) \(m.classMethod ? "+" : "-")\(m.selector)"
            switch verdict {
            case .ok: return nil
            case .missing: return "\(name) 没有"
            case .mismatch(let expected, let actual): return "\(name) 期望 \(expected) 实际 \(actual)"
            }
        }
    }
}
