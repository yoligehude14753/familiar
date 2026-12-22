// 本机存储：设置和名册在 UserDefaults，刷新令牌在钥匙串（只在这台设备、首次解锁后可读，不随备份迁移）。
// 新装的 App 里没有任何服务器地址：名册只来自加入链接或用户填的入口地址。
import Foundation
import Security
#if canImport(UIKit)
import UIKit
#endif

enum Store {
    private static let d = UserDefaults.standard

    /// 这台 iPhone 的节点 id：ios- + 8 位随机，装好后不变（卸载重装会换，Core 当新设备）
    static var nodeID: String {
        if let v = d.string(forKey: "node_id"), !v.isEmpty { return v }
        let v = "ios-" + String(UUID().uuidString.lowercased().replacingOccurrences(of: "-", with: "").prefix(8))
        d.set(v, forKey: "node_id")
        return v
    }

    /// 设备页里显示的名字：iOS 16 起 UIDevice.name 只给「iPhone」，够用
    @MainActor static var displayName: String {
        #if canImport(UIKit)
        UIDevice.current.name
        #else
        Host.current().localizedName ?? "iPhone"
        #endif
    }

    @MainActor static var device: DeviceIdentity { DeviceIdentity(nodeID: nodeID, displayName: displayName) }

    static var roster: [RosterEntry] {
        get { (d.data(forKey: "roster")).flatMap { try? JSONDecoder().decode([RosterEntry].self, from: $0) } ?? [] }
        set { d.set(try? JSONEncoder().encode(newValue), forKey: "roster") }
    }

    /// Core 的 Noise 静态公钥（b64url）：长连接钉住它
    static var corePub: String? {
        get { d.string(forKey: "core_pub") }
        set { d.set(newValue, forKey: "core_pub") }
    }

    static var ownerID: String {
        get { d.string(forKey: "owner_id") ?? "" }
        set { d.set(newValue, forKey: "owner_id") }
    }

    static var lastSeq: Int {
        get { d.integer(forKey: "last_seq") }
        set { d.set(newValue, forKey: "last_seq") }
    }

    /// 上次连上的入口：下次启动先试它
    static var lastGood: String? {
        get { d.string(forKey: "last_good") }
        set { d.set(newValue, forKey: "last_good") }
    }

    /// 在设备页被移除了：等用户点「重新连接」或重新加入
    static var removed: Bool {
        get { d.bool(forKey: "removed") }
        set { d.set(newValue, forKey: "removed") }
    }

    static var theme: String {
        get { d.string(forKey: "theme") ?? "system" }
        set { d.set(newValue, forKey: "theme") }
    }

    /// 页面的自选入口（entry.custom.set），原样 JSON
    static var customEntry: [String: Any]? {
        get { d.data(forKey: "custom_entry").flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] } }
        set { d.set(newValue.flatMap { try? JSONSerialization.data(withJSONObject: $0) }, forKey: "custom_entry") }
    }

    static var tabOrder: [String]? {
        get { d.stringArray(forKey: "tab_order") }
        set { d.set(newValue, forKey: "tab_order") }
    }

    static var pendingShareCode: String? {
        get { d.string(forKey: "pending_share_code") }
        set { d.set(newValue, forKey: "pending_share_code") }
    }

    static var handledShareCodes: [String] {
        get { d.stringArray(forKey: "handled_share_codes") ?? [] }
        set { d.set(newValue, forKey: "handled_share_codes") }
    }

    static var appLockEnabled: Bool {
        get { d.bool(forKey: "app_lock.enabled") }
        set { d.set(newValue, forKey: "app_lock.enabled") }
    }

    static var appLockAfter: Int {
        get { AppLockPolicy.normalized(d.object(forKey: "app_lock.after_s") as? Int) }
        set { d.set(AppLockPolicy.normalized(newValue), forKey: "app_lock.after_s") }
    }

    /// 换一台 Core（新的加入链接 / 入口地址）：清掉旧 Core 的东西，node_id 和本机设置留着
    static func forgetCore() {
        for k in ["roster", "core_pub", "owner_id", "last_seq", "last_good", "removed", "custom_entry"] { d.removeObject(forKey: k) }
        Keychain.set(nil)
    }
}

enum Keychain {
    private static let service = "dev.yoli.pam.ios.refresh"
    private static var query: [String: Any] {
        [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service, kSecAttrAccount as String: "refresh_token"]
    }

    static func get() -> String? {
        var q = query
        q[kSecReturnData as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var out: CFTypeRef?
        guard SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess, let d = out as? Data else { return nil }
        return String(data: d, encoding: .utf8)
    }

    static func set(_ v: String?) {
        SecItemDelete(query as CFDictionary)
        guard let v else { return }
        var q = query
        q[kSecValueData as String] = Data(v.utf8)
        q[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        SecItemAdd(q as CFDictionary, nil)
    }
}
