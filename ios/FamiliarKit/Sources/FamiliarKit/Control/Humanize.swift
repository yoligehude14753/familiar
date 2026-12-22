// Adapted from Poki <https://github.com/JosssphZhou/poki> @ 291a904c42930b7b6a5efd3e92235ce97ca07349:
// native/ios/PokiCore/Sources/PokiCore/Humanize.swift.
// Copyright (c) 2026 Joseph Zhou and contributors. Licensed under AGPL-3.0-only; see THIRD_PARTY_NOTICES.md.
// Familiar 的改动：采样点是 TouchSample、范围是 CGRect；去掉转成 W3C pointer actions 的那段（我们直接交给
// XCPointerEventPath）和读环境变量（开关和种子由调用方给）。参数和分布一个没改。
import CoreGraphics
import Foundation

/// 照真人的手势和打字节奏发：一下点按住 50–140 ms、落点偏一两个点、抬起前稍微漂一下；滑动按最小加加速度曲线
/// （Flash & Hogan 1985）加减速、带一点侧弧；打字按词分段、快慢不均。固定 50 ms 不动的点按、匀速直线的拖动、
/// 固定每秒 120 字的输入，有些 App 会当成脚本（弹验证、静默拒绝、踢下线）。
///
/// 时长不变：点按多约 25 ms，拖动开始前多 15–40 ms 接触；甩出去的照样在抬起时有速度、列表会滑行；
/// 停稳的拖动最后手指完全不动。打字是唯一的代价：短的按快手的速度（每秒约 20 字加词间停顿）。
struct Humanize {
    typealias Sample = TouchSample

    private(set) var enabled: Bool
    private var state: UInt64

    init(enabled: Bool = true, seed: UInt64? = nil) {
        self.enabled = enabled
        state = seed ?? (UInt64(DispatchTime.now().uptimeNanoseconds) ^ (UInt64(ProcessInfo.processInfo.processIdentifier) << 32))
    }

    // MARK: 取样（SplitMix64）

    private mutating func next() -> UInt64 {
        state &+= 0x9E37_79B9_7F4A_7C15
        var z = state
        z = (z ^ (z >> 30)) &* 0xBF58_476D_1CE4_E5B9
        z = (z ^ (z >> 27)) &* 0x94D0_49BB_1331_11EB
        return z ^ (z >> 31)
    }

    mutating func uniform() -> Double { Double(next() >> 11) * (1.0 / 9_007_199_254_740_992.0) }
    mutating func uniform(_ a: Double, _ b: Double) -> Double { a + (b - a) * uniform() }
    mutating func normal() -> Double {
        let u1 = max(uniform(), 1e-12), u2 = uniform()
        return (-2 * log(u1)).squareRoot() * cos(2 * .pi * u2)
    }
    mutating func lognormal(median: Double, sigma: Double, min lo: Double, max hi: Double) -> Double {
        min(hi, max(lo, median * exp(sigma * normal())))
    }
    mutating func scatter(_ sigma: Double, limit: Double) -> Double { min(limit, max(-limit, normal() * sigma)) }

    // MARK: 曲线

    /// 最小加加速度：s=0 时 0，s=1 时 1，两头都静止
    static func minimumJerk(_ s: Double) -> Double {
        let s = min(1, max(0, s))
        return s * s * s * (10 - 15 * s + 6 * s * s)
    }

    /// 甩：最小加加速度曲线的前 62% 拉伸到终点，抬起时还在加速（平均速度的 1.4 倍），列表会滑行
    static func flick(_ s: Double) -> Double {
        let cut = 0.62
        return minimumJerk(cut * min(1, max(0, s))) / minimumJerk(cut)
    }

    // MARK: 动作

    mutating func tap(at p: CGPoint, within frame: CGRect? = nil) -> [Sample] {
        guard enabled else { return [Sample(x: p.x, y: p.y, t: 0), Sample(x: p.x, y: p.y, t: 0.05)] }
        let contact = contactPoint(p, within: frame)
        let press = lognormal(median: 0.075, sigma: 0.3, min: 0.05, max: 0.14)
        let (dx, dy) = drift(0.2, 0.9)
        return [Sample(x: contact.x, y: contact.y, t: 0), Sample(x: contact.x, y: contact.y, t: press * uniform(0.3, 0.7)),
                Sample(x: contact.x + dx, y: contact.y + dy, t: press)]
    }

    mutating func longPress(at p: CGPoint, seconds: Double, within frame: CGRect? = nil) -> [Sample] {
        guard enabled else { return [Sample(x: p.x, y: p.y, t: 0), Sample(x: p.x, y: p.y, t: seconds)] }
        let contact = contactPoint(p, within: frame)
        let (dx, dy) = drift(0.2, 0.8)
        return [Sample(x: contact.x, y: contact.y, t: 0), Sample(x: contact.x + dx * 0.5, y: contact.y + dy * 0.5, t: seconds * 0.5),
                Sample(x: contact.x + dx, y: contact.y + dy, t: seconds)]
    }

    /// 从一点拖到另一点：先按住 `hold` 秒，移动 `seconds` 秒，停稳后再按住 `rest` 秒（0 = 甩出去让列表滑行）。
    mutating func drag(from: CGPoint, to: CGPoint, seconds: Double, hold: Double = 0, rest: Double = 0) -> [Sample] {
        let seconds = max(0.05, seconds)
        guard enabled else {
            var out = [Sample(x: from.x, y: from.y, t: 0)]
            if hold > 0 { out.append(Sample(x: from.x, y: from.y, t: hold)) }
            out.append(Sample(x: to.x, y: to.y, t: hold + seconds))
            if rest > 0 { out.append(Sample(x: to.x, y: to.y, t: hold + seconds + rest)) }
            return out
        }
        let start = (x: from.x + scatter(1, limit: 2), y: from.y + scatter(1, limit: 2))
        let endScatter = rest > 0 ? 0.5 : 1.5
        let end = (x: to.x + scatter(endScatter, limit: 4), y: to.y + scatter(endScatter, limit: 4))
        let dx = end.x - start.x, dy = end.y - start.y
        let distance = max(1, hypot(dx, dy))
        let (nx, ny) = (-dy / distance, dx / distance)
        let arc = min(6, distance * uniform(0.004, 0.015)) * (uniform() < 0.5 ? -1 : 1)
        let dwell = hold + uniform(0.015, 0.04)
        var out = [Sample(x: start.x, y: start.y, t: 0)]
        if hold > 0 { out.append(Sample(x: start.x, y: start.y, t: hold * uniform(0.9, 1))) }
        out.append(Sample(x: start.x, y: start.y, t: dwell))
        let steps = max(6, Int((seconds * 60).rounded()))
        var t = 0.0, noise = 0.0
        for i in 1...steps {
            let dt = (seconds / Double(steps)) * uniform(0.75, 1.25)
            t = i == steps ? seconds : min(seconds - 0.004 * Double(steps - i), t + dt)
            let s = t / seconds
            let p = rest > 0 ? Self.minimumJerk(s) : Self.flick(s)
            noise = noise * 0.7 + scatter(0.25, limit: 0.6)
            let side = arc * sin(.pi * s) + noise
            out.append(Sample(x: start.x + dx * p + nx * side, y: start.y + dy * p + ny * side, t: dwell + t))
        }
        if rest > 0, let last = out.last {
            out.append(Sample(x: last.x, y: last.y, t: dwell + seconds + rest))
        }
        return out
    }

    /// 双指捏合：两指在 `p` 两侧，各自从离它 `a` 点移到 `b` 点
    mutating func pinch(at p: CGPoint, from a: Double, to b: Double, seconds: Double) -> [[Sample]] {
        let angle = enabled ? uniform(-0.25, 0.25) : 0
        return [-1.0, 1.0].map { sign in
            let from = CGPoint(x: p.x + sign * a * cos(angle), y: p.y + sign * a * sin(angle))
            let to = CGPoint(x: p.x + sign * b * cos(angle), y: p.y + sign * b * sin(angle))
            return drag(from: from, to: to, seconds: seconds, rest: enabled ? 0.03 : 0)
        }
    }

    struct Burst: Equatable { var text: String; var frequency: Int; var gapBefore: Double }

    /// 按词分段：每个词连同后面的空格一段、各自的速度，词间停一下。40 字以内每秒 12–40 字（中位 22）、
    /// 段间 40–220 ms；更长的每秒 40–80 字、段间 20–60 ms。没有空格的（中文）2–4 字一段。
    /// `frequency` 是每秒几个字（XCTest 的 typingSpeed）。关掉时整段一次、每秒 120 字。
    mutating func typing(_ text: String) -> [Burst] {
        guard enabled else { return [Burst(text: text, frequency: 120, gapBefore: 0)] }
        let short = text.count <= 40
        var bursts: [String] = [], current = ""
        for ch in text {
            current.append(ch)
            let breaks = ch == " " || ch == "\n" || (!short && current.count >= 12)
                || (current.count >= (short ? 2 : 4) && !(ch.isLetter && ch.isASCII) && !ch.isNumber && !ch.isPunctuation && !ch.isWhitespace && uniform() < 0.5)
            if breaks { bursts.append(current); current = "" }
        }
        if !current.isEmpty { bursts.append(current) }
        return bursts.enumerated().map { i, burst in
            let frequency = short ? lognormal(median: 22, sigma: 0.25, min: 12, max: 40) : lognormal(median: 55, sigma: 0.2, min: 40, max: 80)
            let gap = i == 0 ? 0 : short ? lognormal(median: 0.09, sigma: 0.4, min: 0.04, max: 0.22) : uniform(0.02, 0.06)
            return Burst(text: burst, frequency: Int(frequency.rounded()), gapBefore: gap)
        }
    }

    /// 合成最多 `count` 段：相邻的并起来，用第一段的停顿、平均速度
    static func merged(_ plan: [Burst], into count: Int) -> [Burst] {
        guard count > 0, plan.count > count else { return plan }
        let size = Int((Double(plan.count) / Double(count)).rounded(.up))
        return stride(from: 0, to: plan.count, by: size).map { start in
            let group = plan[start..<min(plan.count, start + size)]
            return Burst(text: group.map(\.text).joined(), frequency: group.map(\.frequency).reduce(0, +) / group.count, gapBefore: group.first?.gapBefore ?? 0)
        }
    }

    static func seconds(of plan: [Burst]) -> Double {
        plan.reduce(0) { $0 + $1.gapBefore + Double($1.text.count) / Double(max(1, $1.frequency)) }
    }

    static func seconds(of fingers: [[Sample]]) -> Double { fingers.compactMap { $0.last?.t }.max() ?? 0 }

    // MARK: 内部

    /// 偏 0.8 点（最多 2 点）；给了元素范围就留在它中间一半里。点本来就不在中间一半（挑了被挡住元素露出来的那块）时，只偏 1 点以内。
    private mutating func contactPoint(_ p: CGPoint, within frame: CGRect?) -> (x: Double, y: Double) {
        var x = p.x + scatter(0.8, limit: 2), y = p.y + scatter(0.8, limit: 2)
        if let f = frame, f.width >= 4, f.height >= 4 {
            let inset = CGRect(x: f.minX + f.width / 4, y: f.minY + f.height / 4, width: f.width / 2, height: f.height / 2)
            if inset.contains(p) {
                x = min(inset.maxX, max(inset.minX, x))
                y = min(inset.maxY, max(inset.minY, y))
            } else {
                x = min(p.x + 1, max(p.x - 1, x))
                y = min(p.y + 1, max(p.y - 1, y))
            }
        }
        return (x, y)
    }

    private mutating func drift(_ lo: Double, _ hi: Double) -> (Double, Double) {
        let angle = uniform() * 2 * .pi, r = uniform(lo, hi)
        return (r * cos(angle), r * sin(angle))
    }
}
