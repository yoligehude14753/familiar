// 主窗口落点（bugs-0.3.9.2 N8）：系统恢复的窗口位置 / 大小可能超出当前屏幕的可见区域（换过显示器、默认 1200×800 比小屏的可见区还大），
// 超出的部分点不到，失焦后窗口还会从辅助功能窗口列表里消失。窗口第一次出现、屏幕参数变化（插拔显示器、改分辨率、Dock 变化）时检查：
// 整个窗口都在某块屏幕的可见区域内就不动；否则缩到放得下（不小于最小尺寸，除非屏幕本身更小）并在那块屏幕居中。
// 用法：AppDelegate 启动时 WindowFit.install()，RootView 出现时 firstShow（App 在后台启动、窗口没成为 main 时也收）；几何判断是纯函数 WindowFit.fitted，scripts/test_window_fit.sh 单测。
import AppKit

enum WindowFit {
    /// 窗口要调整到的位置；本来就整个在可见区域里（容差 1 pt）返回 nil
    static func fitted(_ frame: CGRect, visible: CGRect, minSize: CGSize) -> CGRect? {
        if visible.insetBy(dx: -1, dy: -1).contains(frame) { return nil }
        let w = min(max(min(frame.width, visible.width), minSize.width), visible.width)
        let h = min(max(min(frame.height, visible.height), minSize.height), visible.height)
        return CGRect(x: (visible.midX - w / 2).rounded(), y: (visible.midY - h / 2).rounded(), width: w, height: h)
    }

    /// 和窗口重叠最多的那块屏幕；一点都不重叠（整个在屏幕外）时用主屏
    static func bestVisible(for frame: CGRect, screens: [CGRect], main: CGRect) -> CGRect {
        let area = { (r: CGRect) -> CGFloat in let i = r.intersection(frame); return i.isNull ? 0 : i.width * i.height }
        return screens.max { area($0) < area($1) }.flatMap { area($0) > 0 ? $0 : nil } ?? main
    }

    @MainActor private static var seen = Set<ObjectIdentifier>()

    @MainActor static func apply(_ w: NSWindow) {
        guard w.isVisible, !w.isMiniaturized, !w.styleMask.contains(.fullScreen), let main = NSScreen.main?.visibleFrame else { return }
        let visible = bestVisible(for: w.frame, screens: NSScreen.screens.map(\.visibleFrame), main: main)
        guard let f = fitted(w.frame, visible: visible, minSize: w.minSize) else { return }
        NSLog("WindowFit: 主窗口 \(NSStringFromRect(w.frame)) 超出可见区域 \(NSStringFromRect(visible))，挪到 \(NSStringFromRect(f))")
        w.setFrame(f, display: true)
    }

    /// 每个窗口只在第一次出现时收一次：之后用户自己拖到半出屏不跟他抢
    @MainActor static func firstShow(_ w: NSWindow) {
        guard w === Shell.mainWindow, w.isVisible, seen.insert(ObjectIdentifier(w)).inserted else { return }
        apply(w)
    }

    @MainActor static func install() {
        let nc = NotificationCenter.default
        nc.addObserver(forName: NSWindow.didBecomeMainNotification, object: nil, queue: .main) { n in
            MainActor.assumeIsolated { if let w = n.object as? NSWindow { firstShow(w) } }
        }
        nc.addObserver(forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main) { _ in
            MainActor.assumeIsolated { if let w = Shell.mainWindow { apply(w) } }
        }
    }
}
