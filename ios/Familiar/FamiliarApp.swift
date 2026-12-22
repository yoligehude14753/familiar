// iPhone 版 Familiar：连用户自己 Core 的窗口（网页界面 + 原生长连接），能力与 Android 对齐，去掉 iOS 做不到的（操作别的 App、读通知短信通话记录、后台常驻）。
// 前后台：回前台连上、进后台断开（AppModel）；应用锁按离开时长（AppLock）。链接：familiar://join#…（加入）、familiar://share?code=…（算力口令）。
// 原生能力模块（推送、照片、日历…）见 Node/README.md。
import SwiftUI

@main
struct FamiliarApp: App {
    @UIApplicationDelegateAdaptor(NodeAppDelegate.self) private var nodeDelegate
    @Environment(\.scenePhase) private var phase

    var body: some Scene {
        WindowGroup {
            RootView(model: AppModel.shared, lock: AppLock.shared)
                .onOpenURL(perform: open)
                .onAppear { Appearance.apply(Store.theme) }
        }
        .onChange(of: phase) { _, p in
            switch p {
            case .active:
                AppLock.shared.cameBack()
                AppModel.shared.foreground()
            case .background:
                AppLock.shared.left()
                if !NodeHost.shared.keepsLink { AppModel.shared.background() }
            default:
                break
            }
        }
    }

    private func open(_ url: URL) {
        let s = url.absoluteString
        if FirstOpen.parseJoin(s) != nil {
            AppModel.shared.openJoinLink(s)
        } else if let code = FirstOpen.code(fromLink: url) {
            AppModel.shared.rememberShareCode(FirstOpen.withSharer(code, FirstOpen.sharer(in: s)))
        }
    }
}
