// 已退役（P14 / P7）：macOS 的「首启 / 重新加入 / 被移除」不再有原生首屏。
//
// 以前这里是 SwiftUI 画的第二套首屏（另一个标题句、另一套按钮、另一套安装进度），与 Windows / Linux 的
// web/src/components/FirstOpen.tsx 各长各的：改一处漏两处，用户也看到「同一个 Familiar 三端三个样子」。
// 现在 WebView 在首启 / 重新加入 / 被移除时统一加载包内网页 `app://familiar/index.html`
// （AppSchemeHandler 从 Bundle 的 Core/web 供源），页面就是三端共用的那份 FirstOpen.tsx：
// P1 定稿文案、3 步本机安装进度、粘贴加入链接、ReconnectGate 全在 web 里。
//
// 这里只剩一件事留在原生：node_taken 的「换一个设备标识重试」。
// Core 拒绝 node_taken 时并没有消费配对令牌，换掉 node_id 后同一条加入链接还能用一次；页面经桥
// `firstopen.rotate` 调到这里（web 自己改 localStorage 的 node_id 对壳无效，桥里还有 deviceIdOwnedByShell 判据）。
// 换身份仍然只有这一处和 AppState.useOwnFamiliar 两处（macos/scripts/test_local_binding.sh 静态核对）。
import Foundation

enum FirstOpenView {
    /// 换一个设备标识（包内首屏 node_taken 脱困）：返回新的 node_id
    @discardableResult
    static func rotateDeviceID() -> String { Store.rotateNodeID() }
}
