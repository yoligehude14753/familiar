// 整页连接状态的判定与文案（onboarding-empty §8、chat-status S10、macos-native §8.5）：由 LoadingCover 展示。
// 纯逻辑（只依赖 Foundation + L.swift），scripts/test_page_state.sh 直接把本文件和 L.swift 编进测试可执行文件跑单测。
// 规则：一轮连接从第一次尝试起算（连核心、加载页面算同一轮，换阶段不重新计时）；15 s 仍没成功或连续 3 次失败 →
// 判为「连不上」并保持（latched），直到页面加载成功或用户点「立即重试」/ 恢复联网才回到「正在连接…」重新计时。没联网时一律显示离线。
import Foundation

enum PagePhase: Equatable { case busy, unreachable, offline }

struct ConnectAttempt: Equatable {
    static let timeout: TimeInterval = 15
    static let maxFails = 3
    /// 「正在连接…」每轮至少显示 3 s：连续 3 次失败来得再快，也要满 3 s 才换成「连不上」（点了「立即重试」能看到在连）
    static let minBusy: TimeInterval = 3

    private(set) var startedAt: Date?
    private(set) var fails = 0
    private(set) var stuck = false

    /// 开始一轮（已在一轮里就不变）；返回是否新开了一轮（调用方据此起 3 s / 15 s 计时）
    @discardableResult
    mutating func begin(at now: Date) -> Bool {
        guard startedAt == nil else { return false }
        startedAt = now
        return true
    }

    /// 一次加载失败（换入口）；连续 3 次且本轮已满 3 s 即判「连不上」（不满 3 s 时由 3 s 那次 tick 升级）
    mutating func fail(at now: Date) {
        begin(at: now)
        fails += 1
        tick(at: now)
    }

    /// 计时到点检查：本轮满 15 s，或已连续失败 3 次且满 3 s，就判「连不上」
    mutating func tick(at now: Date) {
        guard let s = startedAt else { return }
        let t = now.timeIntervalSince(s)
        if t >= Self.timeout || (fails >= Self.maxFails && t >= Self.minBusy) { stuck = true }
    }

    mutating func succeed() { self = ConnectAttempt() }

    /// 用户点「立即重试」/ 恢复联网：回到连接中，重新计 15 s
    mutating func retry(at now: Date) {
        self = ConnectAttempt()
        startedAt = now
    }

    func phase(online: Bool) -> PagePhase {
        if !online { return .offline }
        return stuck ? .unreachable : .busy
    }
}

/// 整页状态显示什么
struct PageStateContent: Equatable {
    /// connect = 还没有会话（连核心）；pageLoad = 有会话、页面加载中（LoadingCover）；pageFailed = 所有入口都没加载出来（兜底页）
    enum Flow { case connect, pageLoad, pageFailed }

    var title: String
    var button: String?
    var busy: Bool    // mili 待机 + 三点
    var polite: Bool  // 读屏 medium；false = high

    /// 只看 phase 决定是哪一态，flow 只决定「连不上」的措辞（连核心 = 连不上，加载页面 = 打不开）；品牌名一律 appTitle（zh Familiar / en Familiar Global）
    static func make(phase: PagePhase, flow: Flow) -> PageStateContent {
        switch phase {
        case .offline:
            return .init(title: L("你现在没有联网，联网后会自动重新连接。", appTitle), button: nil, busy: false, polite: true)
        case .busy:
            return .init(title: L("正在连接…"), button: nil, busy: true, polite: true)
        case .unreachable:
            let t = flow == .connect ? L("暂时连不上 %@，正在重试。", appTitle) : L("暂时打不开 %@，正在重试。", appTitle)
            return .init(title: t, button: L("立即重试"), busy: false, polite: false)
        }
    }
}

/// 读屏播报去重：遮罩和兜底页共用一份，只在显示的状态文字真的变了时播；兜底页重载、遮罩重新出现但文字没变时不再播
struct Announcer: Equatable {
    private(set) var last: String?
    /// 返回这次要不要播
    mutating func shouldAnnounce(_ title: String) -> Bool {
        guard title != last else { return false }
        last = title
        return true
    }
    /// 页面加载成功（屏幕上已不是状态页）：下次出现状态页时重新播
    mutating func reset() { last = nil }
}
