// 地理围栏（同 Android LocationCommands / GeofenceStore / GeofenceReceiver）：geofence.set 的参数校验、本机存的围栏表、给模型看的一条、进出事件。
// 系统区域监测（ios/Familiar/Node/LocationNode.swift）每个 App 最多 20 个区域，所以上限是 20（Android 100）。
// 事件进 geofences 数据源：{id, label, event: enter|exit, timestamp_local, latitude, longitude}，和 Android 同形。
import Foundation

struct Fence: Equatable {
    var id: String
    var label: String
    var latitude: Double
    var longitude: Double
    var radius: Double = 150
    var trigger = "enter"
    var persistent = false
    var notificationLabel: String?
    var address: String?
    var resolvedAddress: String?
    var createdAt: Date

    static let max = 20

    /// 给模型看的一条（同 Android GeofenceStore.view）
    func view(_ tz: TimeZone = .current) -> [String: Any] {
        ["id": id, "label": label, "latitude": latitude, "longitude": longitude, "radius_meters": radius, "trigger": trigger, "persistent": persistent,
         "notification_label": notificationLabel ?? NSNull(), "address": address ?? NSNull(), "resolved_address": resolvedAddress ?? NSNull(),
         "created_at_local": NodeTime.iso(createdAt, tz)]
    }

    /// 这次进 / 出要不要算（按 trigger）
    func fires(entering: Bool) -> Bool { trigger == "both" || (trigger == "enter") == entering }

    /// geofences 数据源的一条
    func event(entering: Bool, at: Date, _ tz: TimeZone = .current) -> [String: Any] {
        ["id": id, "label": label, "event": entering ? "enter" : "exit", "timestamp_local": NodeTime.iso(at, tz), "latitude": latitude, "longitude": longitude]
    }

    /// 通知（同 Android nd_location_fence_*）
    func notice(entering: Bool) -> (title: String, body: String) {
        (notificationLabel ?? label, entering ? "你已到达「\(label)」附近" : "你已离开「\(label)」附近")
    }

    var json: [String: Any] {
        var o: [String: Any] = ["id": id, "label": label, "latitude": latitude, "longitude": longitude, "radius": radius, "trigger": trigger,
                                "persistent": persistent, "created_at": createdAt.timeIntervalSince1970]
        if let v = notificationLabel { o["notification_label"] = v }
        if let v = address { o["address"] = v }
        if let v = resolvedAddress { o["resolved_address"] = v }
        return o
    }

    init(id: String, label: String, latitude: Double, longitude: Double, radius: Double = 150, trigger: String = "enter", persistent: Bool = false,
         notificationLabel: String? = nil, address: String? = nil, resolvedAddress: String? = nil, createdAt: Date) {
        self.id = id; self.label = label; self.latitude = latitude; self.longitude = longitude; self.radius = radius; self.trigger = trigger
        self.persistent = persistent; self.notificationLabel = notificationLabel; self.address = address; self.resolvedAddress = resolvedAddress
        self.createdAt = createdAt
    }

    init?(json o: [String: Any]) {
        guard let id = o["id"] as? String, let lat = o["latitude"] as? Double, let lon = o["longitude"] as? Double else { return nil }
        self.init(id: id, label: o["label"] as? String ?? "", latitude: lat, longitude: lon, radius: o["radius"] as? Double ?? 150,
                  trigger: o["trigger"] as? String ?? "enter", persistent: o["persistent"] as? Bool ?? false,
                  notificationLabel: o["notification_label"] as? String, address: o["address"] as? String, resolvedAddress: o["resolved_address"] as? String,
                  createdAt: Date(timeIntervalSince1970: o["created_at"] as? Double ?? 0))
    }
}

/// geofence.set 的参数（校验同 Android LocationCommands.set）
struct FenceRequest: Equatable {
    var label: String
    var address: String?
    var latitude: Double?
    var longitude: Double?
    var radius: Double
    var trigger: String
    var persistent: Bool
    var notificationLabel: String?

    static func parse(_ p: [String: Any]) throws -> FenceRequest {
        guard let label = PimArgs.trimmed(p, "label") else { throw PimArgs.bad("缺少 label") }
        let address = PimArgs.trimmed(p, "address")
        let lat = num(p["latitude"]), lon = num(p["longitude"])
        if (lat == nil) != (lon == nil) { throw PimArgs.bad("latitude 和 longitude 要一起给") }
        if lat == nil && address == nil { throw PimArgs.bad("需要 latitude + longitude，或 address") }
        if let v = lat, !(-90...90).contains(v) { throw PimArgs.bad("latitude 要在 -90 到 90 之间") }
        if let v = lon, !(-180...180).contains(v) { throw PimArgs.bad("longitude 要在 -180 到 180 之间") }
        let radius = num(p["radius_meters"]) ?? 150
        if radius <= 0 || radius > 100_000 { throw PimArgs.bad("radius_meters 要在 1 到 100000 之间") }
        var trigger = PimArgs.trimmed(p, "trigger")?.lowercased() ?? "enter"
        if trigger == "enter_exit" || trigger == "enter_and_exit" { trigger = "both" }
        guard ["enter", "exit", "both"].contains(trigger) else { throw PimArgs.bad("trigger 只能是 enter、exit 或 both") }
        return FenceRequest(label: label, address: address, latitude: lat, longitude: lon, radius: radius, trigger: trigger,
                            persistent: PimArgs.bool(p, "persistent") ?? false, notificationLabel: PimArgs.trimmed(p, "notification_label"))
    }

    static func num(_ v: Any?) -> Double? {
        if v is Bool { return nil }
        if let n = v as? NSNumber { return n.doubleValue }
        return (v as? String).flatMap { Double($0.trimmingCharacters(in: .whitespaces)) }
    }

    /// 给模型的提醒（同 Android 的 warning）
    static func warnings(always: Bool, enabled: Bool, insideNow: Bool, trigger: String, radius: Double) -> String? {
        var w: [String] = []
        if !always { w.append("没有「始终」定位：Familiar 不在前台时围栏可能不触发。可以让用户到 iPhone 的「设置 › Familiar › 位置」改成「始终」。") }
        if !enabled { w.append("iPhone 的定位服务关着，打开之前围栏不会触发。") }
        if insideNow && trigger != "exit" { w.append("设置时 iPhone 已在围栏范围内，这次的进入不算；离开再回来才会提醒。") }
        if radius < 100 { w.append("半径小于 100 米，定位误差可能导致漏报。") }
        return w.isEmpty ? nil : w.joined(separator: " ")
    }
}

/// 本机存的围栏表（一个 JSON 文件，权限 0600）
final class FenceStore {
    let url: URL
    private(set) var all: [Fence]

    init(url: URL) {
        self.url = url
        let arr = (try? Data(contentsOf: url)).flatMap { try? JSONSerialization.jsonObject(with: $0) as? [[String: Any]] } ?? []
        all = arr.compactMap(Fence.init(json:))
    }

    func get(_ id: String) -> Fence? { all.first { $0.id == id } }
    func add(_ f: Fence) { all.append(f); save() }

    @discardableResult
    func remove(_ id: String) -> Fence? {
        guard let i = all.firstIndex(where: { $0.id == id }) else { return nil }
        let f = all.remove(at: i)
        save()
        return f
    }

    static func newID(_ now: Date) -> String { "gf_" + String(Int(now.timeIntervalSince1970 * 1000), radix: 36) + String(Int.random(in: 1000...9999)) }

    private func save() {
        guard let d = try? JSONSerialization.data(withJSONObject: all.map(\.json)) else { return }
        try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? d.write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
    }
}

extension LocationFix {
    /// location.get 的返回（同 Android LocationCommands.locationJson + age_seconds / stale）
    func command(now: Date, stale: Bool, _ tz: TimeZone = .current) -> [String: Any] {
        ["latitude": latitude, "longitude": longitude, "accuracy_m": accuracy, "provider": "ios", "timestamp_local": NodeTime.iso(at, tz),
         "age_seconds": max(0, Int(now.timeIntervalSince(at))), "stale": stale]
    }
}
