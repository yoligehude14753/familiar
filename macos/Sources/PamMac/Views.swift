// 主窗口加载包内页面。首启、连接、重试都在 Web 层，应用锁和版本提示留在原生。
// 原生不再放工具栏状态点和顶部提示条；设置也在 web 设置页（⌘, → #/settings），没有原生设置窗口（specs/macos-native.md §4.1、§4.4）。
import AppKit
import SwiftUI

struct RootView: View {
    @ObservedObject var state: AppState
    @ObservedObject private var lock = AppLock.shared
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        // 首启 / 重新加入 / 被移除都由包内 Web 首屏承担（WebView 加载 app://familiar/index.html → web 的 FirstOpen.tsx，
        // P14/P7）：原来的原生 FirstRunHost（FirstOpenView）已退役，这里不再有「没有 Core 就不建 WebView」的分叉。
        main
    }

    private var main: some View {
        ZStack {
            CoreWebView(state: state).accessibilityHidden(lock.locked)  // 应用锁锁着时读屏不进页面
            // 连着的远端 Core 比本机核旧：首屏浮一条提示（判定在 AppState.swift 的 ShellVersionHint，点「切到本机」换过去）。
            // 挂在标题栏（52 pt，WindowChrome.band）下面居中：不挡红绿灯和 web 顶栏，也不压底部的输入框
            if state.versionHint != nil, !lock.locked, !state.showsFirstOpen {
                VersionHintBanner(state: state)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
                    .transition(.opacity)
            }
            AppLockOverlay()
        }
        .ignoresSafeArea()  // 页面从窗口顶端画起，侧栏和顶栏在透明标题栏下面（WindowChrome）
        .animation(.easeInOut(duration: 0.15), value: state.versionHint)
        .onAppear {
            Shell.openWindowAction = openWindow
            Task { if let w = await Shell.waitMainWindow() { WindowChrome.apply(w); WindowFit.firstShow(w) } }
        }
    }
}

extension ShellVersionHint {
    /// 提示原文：「你现在连的是 <host>（<远端版本>），本机 <品牌> <本机版本> 已就绪。切到本机？」
    /// 品牌走 L.swift 的 productName，版本来自两边的 /v1/health —— 这里不写死任何品牌 / 版本字面量。
    /// 中英资源：Resources/*.lproj/Localizable.strings
    var text: String {
        L("你现在连的是 %1$@（%2$@），本机 %3$@ %4$@ 已就绪。切到本机？", host, remoteVersion, productName, localVersion)
    }
}

/// 远端 Core 比本机核旧时的提示条（状态在 AppState.versionHint）：一句说明 + 「切到本机」/「稍后」。
/// 判定和动作都在 AppState.swift，这里只显示、转按钮；浮在首屏顶部（标题栏下面），不挡 web 顶栏、侧栏开关和底部输入框。
struct VersionHintBanner: View {
    @ObservedObject var state: AppState

    var body: some View {
        if let hint = state.versionHint {
            HStack(alignment: .center, spacing: 12) {
                Text(verbatim: hint.text)
                    .type(.caption).foregroundStyle(StateColor.textPrimary)
                    .multilineTextAlignment(.leading).fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: 480, alignment: .leading)
                Button(L("切到本机")) { state.switchToLocalCore() }
                    .buttonStyle(StateButtonStyle())
                Button(L("稍后")) { state.dismissVersionHint() }
                    .buttonStyle(StateButtonStyle())
            }
            .padding(.horizontal, 16).padding(.vertical, 12)
            .background(StateColor.fillSecondary, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).strokeBorder(StateColor.textSecondary.opacity(0.18)))
            .padding(.top, WindowChrome.band + 8).padding(.horizontal, 24)
            .accessibilityElement(children: .contain)
        }
    }
}

/// 窗口、锁屏和原生安装页沿用 Web 的暖色，不受系统外观影响。
enum StateColor {
    static let bgPrimary = Color(hex: 0xFFFAF2)
    static let textPrimary = Color(hex: 0x49250F)
    static let textSecondary = Color(hex: 0x76573F)
    static let fillSecondary = Color(hex: 0xFBECD9)
    static let accent = Color(hex: 0xA6480B)
    static let honey = Color(hex: 0xF49224)
}

/// Secondary 按钮：高 36、左右 16、r-12、最小宽 96，body 600；按下 .97 / 150 ms（减弱动态时不缩放）
struct StateButtonStyle: ButtonStyle {
    @Environment(\.accessibilityReduceMotion) private var reduce
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: TypeToken.body.size, weight: .semibold)).foregroundStyle(StateColor.textPrimary)
            .lineLimit(1).padding(.horizontal, 16).frame(minWidth: 96, minHeight: 36)
            .background(StateColor.fillSecondary, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
            .contentShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
            .scaleEffect(configuration.isPressed && !reduce ? 0.97 : 1)
            .animation(.easeOut(duration: 0.15), value: configuration.isPressed)
    }
}

extension Color {
    init(hex: UInt32) { self.init(.sRGB, red: Double(hex >> 16 & 0xff) / 255, green: Double(hex >> 8 & 0xff) / 255, blue: Double(hex & 0xff) / 255) }
}

/// 原生自己画的界面（锁屏页）用的字号 token，数值同 web styles.css 的 --type-*（PR #22，pam-typo-brief 字号表）。web 改 token 时这里跟着改。
enum TypeToken {
    case pageTitle, section, cardTitle, body, caption
    var size: CGFloat { switch self { case .pageTitle: 22; case .section: 13; case .cardTitle: 15; case .body: 14; case .caption: 12 } }
    var lineHeight: CGFloat { switch self { case .pageTitle: 28; case .section: 18; case .cardTitle: 20; case .body: 21; case .caption: 16 } }
    var weight: Font.Weight { switch self { case .pageTitle, .section, .cardTitle: .semibold; case .body, .caption: .regular } }
}

extension View {
    /// 套用字号 token：字号、字重、行高（行距 = 行高 − 字体自然行高）
    func type(_ t: TypeToken) -> some View {
        let natural = NSFont.systemFont(ofSize: t.size).boundingRectForFont.height
        return font(.system(size: t.size, weight: t.weight)).lineSpacing(max(0, t.lineHeight - natural)).padding(.vertical, max(0, t.lineHeight - natural) / 2)
    }
}
