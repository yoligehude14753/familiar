// 设备杂项命令（同 Android DeviceCommands）：battery.get、network.state、clipboard.get / clipboard.set、notify。都不要额外授权。
// iOS 读不到的字段不给（电池温度、接的是哪种电源）；剪贴板只在 Familiar 在前台时读，后台回 foreground_required（同 Android 的码），
// 读别的 App 复制的内容时系统会弹「允许粘贴」，用户点了不允许回 denied。
import Network
import UIKit
import UserNotifications

@MainActor
final class DeviceNode: NodeCapability {
    static let shared = DeviceNode()

    var commands: [[String: Any]] {
        [
            NodeCmd.make("battery.get", "读 iPhone 电量。结果：level 电量百分比（0-100，读不到时为 null）、charging 是否在充电（充满也算）、power_save 是否开了低电量模式、timestamp_local 读取时刻。iPhone 不提供电池温度和电源类型。不需要参数。",
                         timeout: 10_000),
            NodeCmd.make("network.state", "读 iPhone 当前网络。结果：online 系统认为有没有可用的网络、type 当前网络类型 wifi / cellular / ethernet / other / none、wifi / cellular 是否用着该通道、metered 是否计费或省流量网络（蜂窝、个人热点、低数据模式；大文件传输前看这个）。不需要参数。",
                         timeout: 10_000),
            NodeCmd.make("clipboard.get", "读 iPhone 剪贴板里的文字。只有 Familiar 在前台时能读：不在前台回 foreground_required，请用户打开 Familiar 后再试，不要反复重试；iPhone 会弹「允许粘贴」，用户点了不允许回 denied。结果：text（没有内容时为空字符串）、has_clip 是否有文字。剪贴板可能有密码等敏感内容，只在用户要求时读，不要原样复述给第三方。",
                         timeout: 30_000),
            NodeCmd.make("clipboard.set", "把文字写进 iPhone 剪贴板，用户随后可以在任意 App 里粘贴。会覆盖用户原来复制的内容。结果：ok、length 写入字数。",
                         required: [("text", "string", "要写进剪贴板的文字，最多 100000 字")], timeout: 10_000),
            NodeCmd.make("notify", "在 iPhone 上弹一条本地通知（点开进入 Familiar）。结果：posted 是否发出；用户关了 Familiar 的通知时 posted=false，用户看不到，不要重复发。",
                         required: [("title", "string", "通知标题")], optional: [("body", "string", "通知正文")], timeout: 10_000),
        ]
    }

    func invoke(_ command: String, params: [String: Any]) async throws -> [String: Any] {
        switch command {
        case "battery.get": return battery()
        case "network.state": return await network()
        case "clipboard.get": return try clipboardGet()
        case "clipboard.set": return try clipboardSet(params)
        case "notify": return try await notify(params)
        default: throw NodeError.unsupported(command)
        }
    }

    private func battery() -> [String: Any] {
        let d = UIDevice.current
        d.isBatteryMonitoringEnabled = true
        return DeviceState.battery(level: d.batteryLevel, charging: [.charging, .full].contains(d.batteryState),
                                   lowPower: ProcessInfo.processInfo.isLowPowerModeEnabled, at: Date())
    }

    private func network() async -> [String: Any] {
        let m = NWPathMonitor()
        let path: NWPath = await withCheckedContinuation { c in
            m.pathUpdateHandler = { [weak m] p in
                m?.pathUpdateHandler = nil  // 只要第一次（串行队列上，之后不会再进来）
                c.resume(returning: p)
            }
            m.start(queue: DispatchQueue(label: "pam.network.state"))
        }
        m.cancel()
        let type: String = path.status != .satisfied ? "none" : path.usesInterfaceType(.wifi) ? "wifi"
            : path.usesInterfaceType(.cellular) ? "cellular" : path.usesInterfaceType(.wiredEthernet) ? "ethernet" : "other"
        return DeviceState.network(online: path.status == .satisfied, type: type, metered: path.isExpensive || path.isConstrained,
                                   wifi: path.usesInterfaceType(.wifi), cellular: path.usesInterfaceType(.cellular))
    }

    private func foreground() throws {
        guard NodeCmd.appActive else {
            throw NodeError(code: "foreground_required", message: "iPhone 只允许 Familiar 在前台时用剪贴板：请用户先打开 Familiar，再试一次。")
        }
    }

    private func clipboardGet() throws -> [String: Any] {
        try foreground()
        let pb = UIPasteboard.general
        guard pb.hasStrings else { return ["text": "", "has_clip": false] }
        guard let s = pb.string else { throw NodeError(code: "denied", message: "你在 iPhone 上没有允许 Familiar 读取剪贴板。") }
        return ["text": s, "has_clip": true]
    }

    private func clipboardSet(_ p: [String: Any]) throws -> [String: Any] {
        guard let text = PimArgs.str(p, "text") else { throw PimArgs.bad("缺少 text") }
        guard text.count <= DeviceState.clipMax else { throw PimArgs.bad("text 太长（\(text.count) 字），最多 \(DeviceState.clipMax) 字") }
        try foreground()
        UIPasteboard.general.string = text
        return ["ok": true, "length": text.count]
    }

    private func notify(_ p: [String: Any]) async throws -> [String: Any] {
        guard let title = PimArgs.trimmed(p, "title") else { throw PimArgs.bad("缺少 title") }
        let center = UNUserNotificationCenter.current()
        let s = await center.notificationSettings().authorizationStatus
        guard [.authorized, .provisional, .ephemeral].contains(s) else { return ["posted": false] }
        let c = UNMutableNotificationContent()
        c.title = title
        c.body = PimArgs.str(p, "body") ?? ""
        try await center.add(UNNotificationRequest(identifier: "notify:" + UUID().uuidString, content: c, trigger: nil))
        return ["posted": true]
    }
}
