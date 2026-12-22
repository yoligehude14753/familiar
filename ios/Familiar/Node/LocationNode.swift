// 位置（docs/design/ios-node.md §2–3）：主动上报只用「显著位置变化」（约 500 米以上的移动，App 被杀也会被系统叫醒），不开持续定位、不开后台定位模式。
// 叫醒时值得报（LocationFix.worth）就排进队列，借 NodeWake 连一下发出去。
// 命令同 Android LocationCommands：location.get 取一次当前位置（15 秒拿不到新的就给系统缓存的、标 stale）；geofence.set / remove / list 用系统区域监测
// （每个 App 最多 20 个，App 被杀也会被叫醒），进出时发本地通知、事件进 geofences 数据源（同 Android GeofenceReceiver），不持久的触发一次就删。
import CoreLocation
import UIKit
import UserNotifications

@MainActor
final class LocationNode: NSObject, NodeCapability, CLLocationManagerDelegate {
    static let shared = LocationNode()

    private let manager = CLLocationManager()
    private let lastKey = "node.location.last"
    private var waiting: [UUID: CheckedContinuation<CLLocation?, Never>] = [:]
    lazy var fences = FenceStore(url: DataSync.shared.dir.appendingPathComponent("geofences.json"))

    var commands: [[String: Any]] {
        [
            NodeCmd.make("location.get", "取 iPhone 当前位置。返回 latitude / longitude（WGS84 十进制度）、accuracy_m（精度半径，米）、timestamp_local（定位时刻）、age_seconds（距现在多少秒）、stale。stale=true 表示这次没拿到新定位，返回的是系统缓存的最近一次位置，向用户报位置时要说明是多久以前的。不要为了跟踪用户反复调用；需要持续位置用主动上报的 location 数据源。定位服务关着回 location_disabled。",
                         timeout: 30_000),
            NodeCmd.make("geofence.set", "在 iPhone 上设一个地理围栏：用户进入或离开某地点时，iPhone 弹一条本地通知，并通过 geofences 数据源上报这次事件（event=enter/exit）。位置二选一：给 latitude + longitude，或只给 address（iPhone 用系统地理编码解析，结果见 resolved_address，请向用户确认解析出的地点）。radius_meters 默认 150，建议不小于 100。trigger：enter（默认）/ exit / both。persistent 默认 false：触发一次后自动删除；要每次都提醒设 true。notification_label 是通知标题，不填用 label。iPhone 最多同时 \(Fence.max) 个围栏。返回 id。结果里有 warning 时要转告用户。",
                         required: [("label", "string", "围栏名称，给用户看的，如「家」「公司」")],
                         optional: [("address", "string", "地址或地名；不给经纬度时必填"), ("latitude", "number", "纬度，-90 到 90"), ("longitude", "number", "经度，-180 到 180"),
                                    ("radius_meters", "number", "半径，米，默认 150"), ("trigger", "string", "enter / exit / both，默认 enter"),
                                    ("persistent", "boolean", "true = 一直保留、每次都触发；默认触发一次后删除"), ("notification_label", "string", "通知标题，默认用 label")],
                         timeout: 60_000),
            NodeCmd.make("geofence.remove", "删除一个地理围栏。id 来自 geofence.set 的返回或 geofence.list。返回 removed 和剩余个数 count。",
                         required: [("id", "string", "围栏 id")]),
            NodeCmd.make("geofence.list", "列出 iPhone 上已设置的全部地理围栏：id、label、latitude、longitude、radius_meters、trigger、persistent、notification_label、address、created_at_local；count 是个数。background_location=false 表示没给「始终」定位，围栏可能不触发；location_enabled=false 表示定位服务关着。"),
        ]
    }

    func invoke(_ command: String, params: [String: Any]) async throws -> [String: Any] {
        switch command {
        case "location.get": return try await locate()
        case "geofence.set": return try await setFence(params)
        case "geofence.remove": return try removeFence(params)
        case "geofence.list":
            return ["count": fences.all.count, "geofences": fences.all.map { $0.view() }, "background_location": manager.authorizationStatus == .authorizedAlways,
                    "location_enabled": CLLocationManager.locationServicesEnabled()]
        default: throw NodeError.unsupported(command)
        }
    }

    var granted: Bool? {
        switch manager.authorizationStatus {
        case .notDetermined: return nil
        case .authorizedAlways, .authorizedWhenInUse: return true
        default: return false
        }
    }

    var permissions: [String: String] {
        switch manager.authorizationStatus {
        case .authorizedAlways: return ["location": "granted", "location_background": "granted"]
        case .authorizedWhenInUse: return ["location": "granted", "location_background": "denied"]
        case .notDetermined: return ["location": "not_determined"]
        case .restricted: return ["location": "restricted"]
        default: return ["location": "denied"]
        }
    }

    func setup() {
        manager.delegate = self
        start()
        restoreFences()
    }

    private func start() {
        guard CLLocationManager.significantLocationChangeMonitoringAvailable(), granted == true else { return }
        manager.startMonitoringSignificantLocationChanges()
    }

    /// 先要「使用 App 时」，系统之后会再问一次「始终」（显著位置变化要「始终」才能在后台叫醒）
    func requestAccess() {
        switch manager.authorizationStatus {
        case .notDetermined: manager.requestWhenInUseAuthorization()
        case .authorizedWhenInUse: manager.requestAlwaysAuthorization()
        default: break
        }
    }

    /// 命令要用位置：没问过且在前台就问一次、等用户点完（最多 30 秒）
    private func need() async throws {
        if granted == nil, NodeCmd.appActive {
            requestAccess()
            for _ in 0..<60 where granted == nil { try? await Task.sleep(nanoseconds: 500_000_000) }
        }
        guard granted == true else { throw NodeCmd.denied("位置") }
        guard CLLocationManager.locationServicesEnabled() else {
            throw NodeError(code: "location_disabled", message: "iPhone 的定位服务关着，请让用户在「设置 › 隐私与安全性 › 定位服务」里打开")
        }
    }

    nonisolated func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        Task { @MainActor in
            if self.manager.authorizationStatus == .authorizedWhenInUse, UserDefaults.standard.bool(forKey: "node.location.askAlways") == false {
                UserDefaults.standard.set(true, forKey: "node.location.askAlways")
                self.manager.requestAlwaysAuthorization()
            }
            self.start()
            self.restoreFences()
            DataSync.shared.permissionsChanged()
        }
    }

    nonisolated func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        guard let l = locations.last else { return }
        let fix = LocationFix(latitude: l.coordinate.latitude, longitude: l.coordinate.longitude, accuracy: l.horizontalAccuracy, at: l.timestamp)
        Task { @MainActor in
            self.resumeWaiting(l)
            await self.got(fix)
        }
    }

    nonisolated func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {
        NSLog("定位出错：\(error.localizedDescription)")
        Task { @MainActor in self.resumeWaiting(nil) }
    }

    private var last: LocationFix? {
        get {
            guard let a = UserDefaults.standard.array(forKey: lastKey) as? [Double], a.count == 4 else { return nil }
            return LocationFix(latitude: a[0], longitude: a[1], accuracy: a[2], at: Date(timeIntervalSince1970: a[3]))
        }
        set {
            guard let f = newValue else { UserDefaults.standard.removeObject(forKey: lastKey); return }
            UserDefaults.standard.set([f.latitude, f.longitude, f.accuracy, f.at.timeIntervalSince1970], forKey: lastKey)
        }
    }

    private func got(_ fix: LocationFix) async {
        guard LocationFix.worth(fix, last: last) else { return }
        last = fix
        DataSync.shared.enqueue("location", [fix.item()])
        let bg = UIApplication.shared.beginBackgroundTask(withName: "location")
        defer { UIApplication.shared.endBackgroundTask(bg) }
        _ = try? await NodeWake.shared.with(timeout: 20) { link in await DataSync.shared.flush(link) }
    }

    // MARK: location.get

    private func resumeWaiting(_ l: CLLocation?) {
        let w = waiting
        waiting = [:]
        for c in w.values { c.resume(returning: l) }
    }

    private func fresh(timeout: TimeInterval) async -> CLLocation? {
        let id = UUID()
        return await withCheckedContinuation { c in
            waiting[id] = c
            manager.requestLocation()
            Task { @MainActor [weak self] in
                try? await Task.sleep(nanoseconds: UInt64(timeout * 1_000_000_000))
                self?.waiting.removeValue(forKey: id)?.resume(returning: nil)
            }
        }
    }

    private func locate() async throws -> [String: Any] {
        try await need()
        let f = await fresh(timeout: 15)
        guard let l = f ?? manager.location else {
            throw NodeError(code: "unavailable", message: "暂时拿不到位置（室内或刚开机时常见），可以稍后再试")
        }
        let fix = LocationFix(latitude: l.coordinate.latitude, longitude: l.coordinate.longitude, accuracy: l.horizontalAccuracy, at: l.timestamp)
        return fix.command(now: Date(), stale: f == nil)
    }

    // MARK: 地理围栏

    private func setFence(_ p: [String: Any]) async throws -> [String: Any] {
        let req = try FenceRequest.parse(p)
        guard CLLocationManager.isMonitoringAvailable(for: CLCircularRegion.self) else {
            throw NodeError(code: "unavailable", message: "这台 iPhone 不支持地理围栏")
        }
        guard fences.all.count < Fence.max else {
            throw NodeError(code: "limit_reached", message: "iPhone 上已有 \(Fence.max) 个围栏（系统上限），先用 geofence.list 找出不用的再 geofence.remove")
        }
        try await need()
        var lat = req.latitude, lon = req.longitude, resolved: String?
        if lat == nil, let addr = req.address {
            let marks = try? await CLGeocoder().geocodeAddressString(addr)
            guard let m = marks?.first, let loc = m.location else {
                throw NodeError(code: "not_found", message: "没能把地址「\(addr)」解析成坐标（可能没网或地址太模糊），请换个更具体的地址，或直接给经纬度")
            }
            lat = loc.coordinate.latitude
            lon = loc.coordinate.longitude
            resolved = [m.name, m.thoroughfare, m.locality, m.administrativeArea, m.country].compactMap { $0 }.reduce(into: [String]()) { a, s in
                if !a.contains(s) { a.append(s) }
            }.joined(separator: " ")
        }
        guard let la = lat, let lo = lon else { throw PimArgs.bad("缺少 latitude / longitude") }
        let now = Date()
        let fence = Fence(id: FenceStore.newID(now), label: req.label, latitude: la, longitude: lo, radius: min(req.radius, manager.maximumRegionMonitoringDistance),
                          trigger: req.trigger, persistent: req.persistent, notificationLabel: req.notificationLabel, address: req.address,
                          resolvedAddress: resolved.flatMap { $0.isEmpty ? nil : $0 }, createdAt: now)
        fences.add(fence)
        monitor(fence)
        if manager.authorizationStatus == .authorizedWhenInUse { manager.requestAlwaysAuthorization() }
        let inside = manager.location.map { l -> Bool in
            now.timeIntervalSince(l.timestamp) < 15 * 60 && l.distance(from: CLLocation(latitude: la, longitude: lo)) <= fence.radius
        } ?? false
        let always = manager.authorizationStatus == .authorizedAlways
        var out = fence.view()
        out["background_location"] = always
        out["location_enabled"] = CLLocationManager.locationServicesEnabled()
        out["warning"] = FenceRequest.warnings(always: always, enabled: CLLocationManager.locationServicesEnabled(), insideNow: inside,
                                               trigger: fence.trigger, radius: fence.radius) ?? NSNull()
        return out
    }

    private func removeFence(_ p: [String: Any]) throws -> [String: Any] {
        guard let id = PimArgs.trimmed(p, "id") else { throw PimArgs.bad("缺少 id") }
        guard let f = fences.remove(id) else {
            throw NodeError(code: "not_found", message: "没有 id 为 \(id) 的围栏（可能已触发一次后自动删除），可以先调 geofence.list 看现有的")
        }
        unmonitor(id)
        return ["removed": true, "id": id, "label": f.label, "count": fences.all.count]
    }

    private func monitor(_ f: Fence) {
        let r = CLCircularRegion(center: CLLocationCoordinate2D(latitude: f.latitude, longitude: f.longitude), radius: f.radius, identifier: f.id)
        r.notifyOnEntry = f.trigger != "exit"
        r.notifyOnExit = f.trigger != "enter"
        manager.startMonitoring(for: r)
    }

    private func unmonitor(_ id: String) {
        for r in manager.monitoredRegions where r.identifier == id { manager.stopMonitoring(for: r) }
    }

    /// 本机表和系统登记对齐：表里有的挂上，系统里多出来的（已删的）摘掉
    private func restoreFences() {
        guard granted == true else { return }
        let ids = Set(fences.all.map(\.id))
        for r in manager.monitoredRegions where !ids.contains(r.identifier) { manager.stopMonitoring(for: r) }
        let have = Set(manager.monitoredRegions.map(\.identifier))
        for f in fences.all where !have.contains(f.id) { monitor(f) }
    }

    nonisolated func locationManager(_ manager: CLLocationManager, didEnterRegion region: CLRegion) {
        let id = region.identifier
        Task { @MainActor in await self.crossed(id, entering: true) }
    }

    nonisolated func locationManager(_ manager: CLLocationManager, didExitRegion region: CLRegion) {
        let id = region.identifier
        Task { @MainActor in await self.crossed(id, entering: false) }
    }

    nonisolated func locationManager(_ manager: CLLocationManager, monitoringDidFailFor region: CLRegion?, withError error: Error) {
        NSLog("围栏 \(region?.identifier ?? "") 登记失败：\(error.localizedDescription)")
    }

    private func crossed(_ id: String, entering: Bool) async {
        guard let f = fences.get(id) else { unmonitor(id); return }
        guard f.fires(entering: entering) else { return }
        let n = f.notice(entering: entering)
        let c = UNMutableNotificationContent()
        c.title = n.title
        c.body = n.body
        try? await UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: "geofence:\(id):\(Date().timeIntervalSince1970)", content: c, trigger: nil))
        DataSync.shared.enqueue("geofences", [f.event(entering: entering, at: Date())])
        if !f.persistent {
            fences.remove(id)
            unmonitor(id)
        }
        let bg = UIApplication.shared.beginBackgroundTask(withName: "geofence")
        defer { UIApplication.shared.endBackgroundTask(bg) }
        _ = try? await NodeWake.shared.with(timeout: 20) { link in await DataSync.shared.flush(link) }
    }
}
