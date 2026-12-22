import Foundation

/// 进程内自动化（ios-ctl-core）的唯一实例：ios-ctl-node 从这里拿 `PhoneAutomation`。接口见同目录 README.md。
enum ControlAutomation {
    static let shared: PhoneAutomation = PhoneAutomationFactory.make()
}
