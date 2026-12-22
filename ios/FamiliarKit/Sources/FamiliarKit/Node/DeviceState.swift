// battery.get / network.state 的返回（同 Android DeviceCommands.battery / network，iOS 给不了的字段不给）。
import Foundation

enum DeviceState {
    static let clipMax = 100_000

    /// level：UIDevice.batteryLevel（0–1，读不到是 -1）
    static func battery(level: Float, charging: Bool, lowPower: Bool, at: Date, _ tz: TimeZone = .current) -> [String: Any] {
        let pct: Any = level < 0 ? NSNull() : Int((level * 100).rounded())
        return ["level": pct, "charging": charging, "power_save": lowPower, "timestamp_local": NodeTime.iso(at, tz)]
    }

    static func network(online: Bool, type: String, metered: Bool, wifi: Bool, cellular: Bool) -> [String: Any] {
        ["online": online, "type": online ? type : "none", "metered": online && metered, "wifi": online && wifi, "cellular": online && cellular]
    }
}
