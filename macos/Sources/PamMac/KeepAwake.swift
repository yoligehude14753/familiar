// 「保持这台电脑常开」：这台 Mac 在跑本机核（「在这台 Mac 上运行」装好的 launchd 服务，LocalCore.swift SoloCore）时不让系统空闲睡眠，屏幕照常熄灭。
// 持有者是本机核自己（run_core.sh 的 keep_awake：caffeinate -i -w <Core pid>，跟着 Core 走）：退出 Familiar、Core 照跑就照样不睡，Core 停了才交还。
// App 这边只管开关：默认开、不问（最多一次同意）；设置 › 设备 关掉时在数据目录写 keep-awake-off，Core 那边 ≤5 秒停；打开删掉，≤5 秒重起。
// 只连别人的服务器、纯客户端没有本机核，开关不显示、也没有持有者。合盖、电池电量低这类系统强制睡眠拦不住，设置里提示接电源。
// 开机：本机核由 launchd（RunAtLoad + KeepAlive）自己起，不用打开 App；App 第一次发现这台在跑本机核时登记一次登录项（SMAppService.mainApp），
// 登录时被拉起只进菜单栏、不弹主窗口（launchedAsLoginItem），之后以用户在 系统设置 › 通用 › 登录项 里的选择为准，不再改。
import AppKit
import Foundation
import ServiceManagement

enum KeepAwakePolicy {
    /// 本机核装着、用户没关
    static func wanted(hosting: Bool, off: Bool) -> Bool { hosting && !off }
    static func offFile(home: URL) -> URL { home.appendingPathComponent("keep-awake-off") }
}

@MainActor
final class KeepAwake {
    static let shared = KeepAwake()
    static let loginItemKey = "keep_awake_login_item_set"

    var hosting: Bool { SoloCore.installed }
    private var offURL: URL { KeepAwakePolicy.offFile(home: SoloCore.dataURL) }
    var off: Bool { FileManager.default.fileExists(atPath: offURL.path) }

    /// App 启动、装好本机核时调：在当主机就登记一次登录项
    func start() { if hosting { registerLoginItemOnce() } }

    /// keep_awake.get → {hosting, on}
    func snapshot() -> [String: Any] { ["hosting": hosting, "on": KeepAwakePolicy.wanted(hosting: hosting, off: off)] }

    /// keep_awake.set {on} → {ok, hosting, on}：写 / 删标记，持有者（本机核那边）≤5 秒跟上
    func set(_ on: Bool) -> [String: Any] {
        var ok = true
        do {
            if on { if off { try FileManager.default.removeItem(at: offURL) } }
            else { try Data("1".utf8).write(to: offURL) }
        } catch {
            NSLog("keep-awake: could not save the switch: \(error.localizedDescription)")
            ok = false
        }
        var s = snapshot()
        s["ok"] = ok
        return s
    }

    /// login_item.get → {hosting, on}：设置 › 设备「开机自启」；on 以系统里登录项的实际状态为准（含用户在 系统设置 › 登录项 里关掉的）
    func loginItemSnapshot() -> [String: Any] { ["hosting": hosting, "on": hosting && SMAppService.mainApp.status == .enabled] }

    /// login_item.set {on} → {ok, hosting, on}：登记 / 移除登录项；标记置「已登记过」，之后不会被 registerLoginItemOnce 静默登记回来
    func setLoginItem(_ on: Bool) -> [String: Any] {
        var ok = hosting
        if hosting {
            UserDefaults.standard.set(true, forKey: Self.loginItemKey)
            do {
                if on { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() }
            } catch {
                NSLog("keep-awake: could not change the login item: \(error.localizedDescription)")
                ok = false
            }
        }
        var s = loginItemSnapshot()
        s["ok"] = ok
        return s
    }

    private func registerLoginItemOnce() {
        let d = UserDefaults.standard
        guard !d.bool(forKey: Self.loginItemKey) else { return }
        d.set(true, forKey: Self.loginItemKey)
        do { try SMAppService.mainApp.register() } catch { NSLog("keep-awake: login item not registered: \(error.localizedDescription)") }
    }

    /// 这次是不是被登录项拉起的（要在 applicationWillFinishLaunching 里读：之后 currentAppleEvent 就换了）
    static func launchedAsLoginItem() -> Bool {
        guard let e = NSAppleEventManager.shared().currentAppleEvent, e.eventID == AEEventID(kAEOpenApplication) else { return false }
        return e.paramDescriptor(forKeyword: AEKeyword(keyAEPropData))?.enumCodeValue == OSType(keyAELaunchedAsLogInItem)
    }
}