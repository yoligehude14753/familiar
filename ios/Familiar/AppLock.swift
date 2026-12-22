// 应用锁（specs/app-lock.md，同 macOS AppLock）：LocalAuthentication .deviceOwnerAuthentication（面容 ID / 触控 ID / iPhone 密码），App 不碰密码。
// 设置在 Store.appLockEnabled / appLockAfter（0 / 60 / 300 / 900 秒，默认 900）。冷启动必锁；进后台记时刻，回前台超时才锁；「立即」进后台就锁。
// 锁屏盖在网页上（RootView），下面的页面照常运行。系统弹验证框时场景会短暂变 inactive，不当作离开。
// 桥（WebContainer）：app_lock.get → {enabled, after_s, available, biometry: face_id/touch_id/none}；app_lock.set {enabled?, after_s?} → {ok, reason?}；app_lock.verify → {ok}。
import LocalAuthentication
import SwiftUI

@MainActor
final class AppLock: ObservableObject {
    static let shared = AppLock()
    @Published private(set) var locked: Bool
    @Published private(set) var authenticating = false
    private var leftAt: Date?

    private init() { locked = Store.appLockEnabled }

    var biometry: String {
        let c = LAContext()
        _ = c.canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, error: nil)
        switch c.biometryType {
        case .faceID: return "face_id"
        case .touchID: return "touch_id"
        default: return "none"
        }
    }

    /// 设了锁屏密码就能用（没有生物识别也能用密码）
    var available: Bool { LAContext().canEvaluatePolicy(.deviceOwnerAuthentication, error: nil) }

    func snapshot() -> [String: Any] {
        ["enabled": Store.appLockEnabled, "after_s": Store.appLockAfter, "available": available, "biometry": biometry]
    }

    func left() {
        leftAt = Date()
        if Store.appLockEnabled && Store.appLockAfter == 0 { locked = true }
    }

    func cameBack() {
        guard let l = leftAt else { return }
        leftAt = nil
        if AppLockPolicy.shouldLock(enabled: Store.appLockEnabled, afterS: Store.appLockAfter, leftAt: l, now: Date()) { locked = true }
    }

    func unlock() async {
        guard locked, !authenticating else { return }
        if await authenticate() { locked = false }
    }

    func authenticate(_ reason: String = "解锁 Familiar") async -> Bool {
        guard !authenticating else { return false }
        authenticating = true
        defer { authenticating = false }
        let c = LAContext()
        guard c.canEvaluatePolicy(.deviceOwnerAuthentication, error: nil) else { return false }
        return (try? await c.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason)) ?? false
    }

    func set(enabled want: Bool?, afterS s: Int?) async -> [String: Any] {
        if let s { Store.appLockAfter = s }
        guard let want, want != Store.appLockEnabled else { return ["ok": true] }
        guard available else { return ["ok": false, "reason": "not_available"] }
        guard await authenticate("修改应用锁设置") else { return ["ok": false, "reason": "cancelled"] }
        Store.appLockEnabled = want
        return ["ok": true]
    }
}

struct AppLockOverlay: View {
    @ObservedObject var lock: AppLock
    var body: some View {
        VStack(spacing: 16) {
            Image(systemName: "lock.fill").font(.system(size: 40)).foregroundStyle(.secondary)
            Text("应用已锁定").font(.title2.bold())
            Text("验证身份后继续使用 Familiar。").font(.subheadline).foregroundStyle(.secondary)
            Button("解锁") { Task { await lock.unlock() } }
                .buttonStyle(.borderedProminent)
                .disabled(lock.authenticating)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color(uiColor: .systemBackground))
        .task { await lock.unlock() }
    }
}
