// 应用锁锁屏视图（specs/app-lock.md §3.5）：盖在主窗口 WKWebView 上；状态与验证在 AppLock.swift。字号用 TypeToken（同 web --type-*）。
// 照 Muse Android AppBiometricLockScreen（settings-re/muse-android.md §7）：Logo、「应用已锁定」、说明、「解锁」；Muse 的「退出」是退出账号，一期没有账号，不做。
import AppKit
import SwiftUI

/// 锁屏层：整窗不透明
struct AppLockOverlay: View {
    @ObservedObject var lock = AppLock.shared
    @Environment(\.accessibilityReduceMotion) private var reduce

    var body: some View {
        ZStack {
            if lock.locked {
                LockScreenView(lock: lock)
                    .transition(reduce ? .identity : .asymmetric(insertion: .identity, removal: .opacity))
            }
        }
        .animation(reduce ? nil : .easeOut(duration: 0.2), value: lock.locked)
    }
}

/// 版式和 Android 一致：居中限宽 760 的内容栏，栏内居左；Logo 用 Familiar 的 App 图标（代替 Muse 的 hatch_logo）
private struct LockScreenView: View {
    @ObservedObject var lock: AppLock

    private var hintText: String {
        switch lock.hint {
        case .tooMany: return L("尝试次数过多，请稍后再试。")
        case .failed: return L("验证没有通过，请再试一次。")
        case nil: return L("解锁即可继续使用 %@。", productName)
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 0) {
                Image(nsImage: NSApp.applicationIconImage).resizable().interpolation(.high)
                    .frame(width: 64, height: 64).accessibilityHidden(true)
                Text(verbatim: L("应用已锁定")).type(.pageTitle).foregroundStyle(StateColor.textPrimary).accessibilityAddTraits(.isHeader).padding(.top, 24)
                Text(verbatim: hintText).type(.caption).foregroundStyle(StateColor.textSecondary).padding(.top, 8)
                Button(L("解锁")) { lock.unlockTapped() }
                    .buttonStyle(.borderedProminent).controlSize(.large).keyboardShortcut(.defaultAction).padding(.top, 24)
            }
            .frame(maxWidth: 760, alignment: .leading)
            .frame(maxWidth: .infinity, alignment: .center)
            .padding(.horizontal, 24).padding(.top, 96)
            Spacer()
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(StateColor.bgPrimary)
        .contentShape(Rectangle())
        .accessibilityElement(children: .contain)
        .accessibilityLabel(Text(verbatim: L("应用已锁定")))
    }
}
