// 原生界面：主窗口只有 WKWebView（没有登录页，启动即自动登录）。连接状态、本地核切换提示都在 web 层（ConnBar、头像状态行），
// 原生不再放工具栏状态点和顶部提示条；设置也在 web 设置页（⌘, → #/settings），没有原生设置窗口（specs/macos-native.md §4.1、§4.4）。
// 调试用的地址覆盖等仍可用 defaults write dev.yoli.pam.mac <key> 改（Store.swift）。
import AppKit
import SwiftUI

struct RootView: View {
    @ObservedObject var state: AppState
    @ObservedObject private var lock = AppLock.shared
    @ObservedObject private var shell = ShellModel.shared
    @Environment(\.openWindow) private var openWindow
    @Environment(\.accessibilityReduceMotion) private var reduce
    @State private var showCover = false  // 加载超过 300 ms 宽限才盖遮罩，连得快就什么都不显示
    @State private var mainScale: CGFloat = 1  // 遮罩退出、真正进入 web 主界面时 .98→1；退到兜底页时不缩放（兜底页自己只淡入）

    var body: some View {
        // 首启 / 重新加入 / 被移除都由包内 Web 首屏承担（WebView 加载 app://familiar/index.html → web 的 FirstOpen.tsx，
        // P14/P7）：原来的原生 FirstRunHost（FirstOpenView）已退役，这里不再有「没有 Core 就不建 WebView」的分叉。
        if state.ownMachineSetup {
            ZStack { OwnMachineSetupHost(); AppLockOverlay() }
        } else {
            main
        }
    }

    private var main: some View {
        ZStack {
            CoreWebView(state: state).accessibilityHidden(lock.locked || shell.loading)  // 应用锁锁着时读屏不进页面
                .scaleEffect(mainScale)
            if showCover {
                LoadingCover()
                    .transition(reduce ? .opacity : .asymmetric(insertion: .opacity.combined(with: .scale(scale: 0.95)),
                                                                removal: .opacity.animation(.timingCurve(0.4, 0, 1, 1, duration: 0.3))))
            }
            // 连着的远端 Core 比本机核旧：首屏浮一条提示（判定在 AppState.swift 的 ShellVersionHint，点「切到本机」换过去）。
            // 挂在标题栏（52 pt，WindowChrome.band）下面居中：不挡红绿灯和 web 顶栏，也不压底部的输入框
            if state.versionHint != nil, !lock.locked, !showCover {
                VersionHintBanner(state: state)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
                    .transition(.opacity)
            }
            AppLockOverlay()
        }
        .ignoresSafeArea()  // 页面从窗口顶端画起，侧栏和顶栏在透明标题栏下面（WindowChrome）
        .animation(.timingCurve(0, 0, 0.2, 1, duration: 0.3), value: showCover)
        .animation(.easeInOut(duration: 0.15), value: state.versionHint)
        .onChange(of: showCover) { _, v in
            shell.coverShown = v
            guard !v, !shell.fallback, !reduce else { return }
            // 遮罩淡出、底下是 web 主界面：主界面从 .98 同步放大到 1（先无动画置 .98，下一拍再带动画回 1）
            var t = Transaction(); t.disablesAnimations = true
            withTransaction(t) { mainScale = 0.98 }
            DispatchQueue.main.async { withAnimation(.timingCurve(0, 0, 0.2, 1, duration: 0.3)) { mainScale = 1 } }
        }
        .task(id: shell.loading) {
            if shell.loading {
                // 点「立即重试」时不等宽限，马上盖上「正在连接…」，点了就有反馈
                if !shell.coverNow { try? await Task.sleep(nanoseconds: 300_000_000) }
                shell.coverNow = false
                if !Task.isCancelled { showCover = shell.loading }
            } else { showCover = false }
        }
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

/// 设置里「帮我装到服务器」：同首次流程的 FirstRunView，表单页可以返回到主界面；装到一半不给返回（同 FirstOpenView）
private struct OwnMachineSetupHost: View {
    @StateObject private var model = OwnMachineModel()
    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if model.phase == .form {
                Button(L("返回")) { AppState.shared.cancelOwnMachineSetup() }
                    .buttonStyle(.plain).foregroundStyle(StateColor.textSecondary).type(.body)
                    .keyboardShortcut(.cancelAction)
                    .padding(.horizontal, 24).padding(.top, 16)
            }
            FirstRunView(model: model)
        }
        .background(StateColor.bgPrimary)
    }
}

/// 前端加载中的整页遮罩（onboarding-empty §6/§8、chat-status S10、macos-native §8.5）：整页居中，形象 108 → 16 → 标题 card-title → 按钮。
/// 状态和文案由 PageState.swift 判定：连接中 = mili 待机 + 三点、无按钮；本轮 15 s 仍没加载出来或连续 3 次失败
/// → 「暂时打不开 {appTitle}，正在重试。」+「立即重试」并保持到加载成功，形象静帧；点「立即重试」回到连接中重新计 15 s；没联网 → 离线文案、无按钮。
struct LoadingCover: View {
    @ObservedObject private var shell = ShellModel.shared
    @Environment(\.accessibilityReduceMotion) private var reduce

    var phase: PagePhase { shell.attempt.phase(online: shell.online) }
    var content: PageStateContent { .make(phase: phase, flow: .pageLoad) }

    var body: some View {
        // crossfade：换 identity 的是 ZStack 里的子视图，动画挂在不换 identity 的 ZStack 上，旧内容的移除也在同一个 150 ms 事务里
        ZStack {
            stateContent(content).id(phase).transition(.opacity)
        }
        .animation(.easeInOut(duration: 0.15), value: phase)
        .frame(maxWidth: 320)
        .padding(.horizontal, 24)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .center)
        .background(StateColor.bgPrimary)
        .contentShape(Rectangle())
        .onAppear { Shell.announce(content) }
        .onChange(of: content) { _, c in Shell.announce(c) }
    }

    private func stateContent(_ c: PageStateContent) -> some View {
        VStack(alignment: .center, spacing: 0) {
            MiliLoadingArt(live: c.busy).frame(width: 85, height: 108).accessibilityHidden(true)
            if c.busy { PulseDots().padding(.top, 8).accessibilityHidden(true) }
            Text(verbatim: c.title).type(.cardTitle).foregroundStyle(StateColor.textPrimary)
                .multilineTextAlignment(.center).fixedSize(horizontal: false, vertical: true)
                .padding(.top, 16)
                .accessibilityAddTraits(.isHeader)
            if let b = c.button {
                Button(b) { NotificationCenter.default.post(name: CoreWebView.Coordinator.retryNote, object: nil) }
                    .buttonStyle(StateButtonStyle()).padding(.top, 16)
                // 连不上时可以换地址或重置本机设置
                Button(L("换个地址")) { NotificationCenter.default.post(name: CoreWebView.Coordinator.exitNote, object: "firstopen") }
                    .buttonStyle(StateButtonStyle()).padding(.top, 8)
                Button(L("重置这台 Mac 上的设置")) { NotificationCenter.default.post(name: CoreWebView.Coordinator.exitNote, object: "reset") }
                    .buttonStyle(StateButtonStyle()).padding(.top, 8)
            }
        }
    }
}

/// 加载、锁屏和原生安装页沿用 Web 的暖色，不受系统外观影响。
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

/// 首屏还未连接 Core，直接使用安装包里的 mili 待机图集和原始帧时长。
private struct MiliLoadingArt: View {
    let live: Bool
    @Environment(\.accessibilityReduceMotion) private var reduce
    @State private var frame = 0
    private static let delays: [UInt64] = [650, 250, 85, 110, 370]
    private static let frames: [CGImage] = {
        guard let url = AppSchemeHandler.root?.appendingPathComponent("mili/00-white/00-idle.webp"),
              let image = NSImage(contentsOf: url)?.cgImage(forProposedRect: nil, context: nil, hints: nil) else { return [] }
        let width = image.width / delays.count
        return delays.indices.compactMap { index in
            image.cropping(to: CGRect(x: index * width, y: 0, width: width, height: image.height))
        }
    }()

    var body: some View {
        let animated = live && !reduce && Self.frames.count == Self.delays.count
        Group {
            if let still = Self.frames.first {
                Image(decorative: animated ? Self.frames[frame] : still, scale: 1)
                    .resizable().interpolation(.high).scaledToFit()
            } else {
                Image(nsImage: NSApp.applicationIconImage).resizable().interpolation(.high).scaledToFit()
            }
        }
        .task(id: animated) {
            frame = 0
            guard animated else { return }
            while !Task.isCancelled {
                do { try await Task.sleep(nanoseconds: Self.delays[frame] * 1_000_000) } catch { return }
                frame = (frame + 1) % Self.delays.count
            }
        }
    }
}

/// 三点脉冲（照 Muse hatch-dot-pulse）：3 个 6 pt 圆点，opacity .3→1→.3，周期 1.2 s，依次错开 .15 s；减弱动态时静止 .6
struct PulseDots: View {
    @Environment(\.accessibilityReduceMotion) private var reduce
    var body: some View {
        if reduce { dots { _ in 0.6 } }
        else {
            TimelineView(.animation) { tl in
                let t = tl.date.timeIntervalSinceReferenceDate
                dots { i in
                    let p = (t - Double(i) * 0.15).truncatingRemainder(dividingBy: 1.2) / 1.2
                    let q = p < 0 ? p + 1 : p
                    return 0.3 + 0.7 * (q < 0.5 ? q * 2 : (1 - q) * 2)
                }
            }
        }
    }
    private func dots(_ alpha: @escaping (Int) -> Double) -> some View {
        HStack(spacing: 6) { ForEach(0..<3, id: \.self) { i in Circle().fill(StateColor.honey).frame(width: 6, height: 6).opacity(alpha(i)) } }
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
