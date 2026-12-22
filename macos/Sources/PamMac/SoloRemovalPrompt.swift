// 「移除这台 Mac 上的 Familiar」的确认框和结果框（逻辑在 SoloRemoval.swift，状态在 AppState.removeLocalService）。
// 入口：菜单栏菜单、主菜单（应用菜单里「设置…」下面）；只在这台 Mac 装过本机服务时出现。文案走 Localizable.strings，用词按 docs/design/glossary.md（「通道」不是「中继」）。
import AppKit

@MainActor
enum SoloRemovalPrompt {
    private static var running = false

    static func confirmAndRun(_ state: AppState) {
        guard !running else { return }
        running = true
        let a = NSAlert()
        a.messageText = L("移除这台 Mac 上的 Familiar？")
        a.informativeText = L("会停掉后台服务，删除这台 Mac 上 Familiar 的数据，并解除它在通道上的登记。删除后无法恢复。")
        a.alertStyle = .warning
        a.addButton(withTitle: L("移除"))
        a.addButton(withTitle: L("取消"))
        Task { @MainActor in
            defer { running = false }
            guard await AppLock.shared.present(a, on: Shell.mainWindow) == .alertFirstButtonReturn else { return }
            let outcome = await state.removeLocalService()
            await show(outcome)
        }
    }

    private static func show(_ o: SoloRemoval.Outcome) async {
        let a = NSAlert()
        a.addButton(withTitle: L("知道了"))
        switch o {
        case .removed(let channelKept):
            a.messageText = L("已移除")
            let done = L("这台 Mac 上的 Familiar 已停掉，数据已删除。把 Familiar 拖进废纸篓就卸载干净了。")
            a.informativeText = channelKept ? done + "\n" + L("通道上的登记没能解除。") : done
        case .notConnected:
            a.alertStyle = .warning
            a.messageText = L("没能移除")
            a.informativeText = L("现在没连上这台 Mac 上的 Familiar，等它连上后再试。")
        case .notThisMac:
            a.alertStyle = .warning
            a.messageText = L("没能移除")
            a.informativeText = L("现在连的不是这台 Mac 上的 Familiar，没有删除任何东西。")
        case .failed:
            a.alertStyle = .warning
            a.messageText = L("没能移除")
            a.informativeText = L("出了点问题，稍后再试一次。")
        }
        _ = await AppLock.shared.present(a, on: Shell.mainWindow)
    }
}
