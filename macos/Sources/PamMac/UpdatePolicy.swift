// 更新什么时候查、什么时候自动装、「稍后」管多久（Updater.swift 用，docs/design/ota-sync.md）。纯逻辑，不碰 AppKit：
// macos/scripts/test_update_policy.sh 只编这一个文件测。
import Foundation

enum UpdatePolicy {
    /// 定时再查一次兜底（主要靠连上 Core：发版会重启 Core，重连就是信号）
    static let checkEvery: TimeInterval = 30 * 60
    /// 连上 Core 等自动触发的检查：这么久之内只查一次（同一次重连可能连着报几回）
    static let autoGap: TimeInterval = 60
    /// 下好后至少等这么久才在你不在时自动装：刚发的一版若被撤回（线上回滚），装之前再查一次清单就不会装上；
    /// 也避开发版工具自己替换应用的那段时间（发版验收、部署后验证都在这之内做完）
    static let autoInstallAfter: TimeInterval = 60 * 60
    /// 你至少这么久没碰键盘鼠标，才算「没在用」：正在打字、正在说话时不装
    static let idleBeforeInstall: TimeInterval = 5 * 60
    /// 点了「稍后」至少这么久不再问：窗口一天切回来几十次，每次都弹就成打扰了
    static let snoozeAtLeast: TimeInterval = 30 * 60

    enum Next: String { case noVersion = "no_version", unreachable, latest, ready, download }
    /// 更新判定（契约 OTA「更新判定」，三端同一条规则，用例 proto/vectors/ota-decide.json）：
    /// manifest = nil 是清单读不到；ready = nil 是手上没有下好的包；current ≤ 0 是本机 build 读不到（不升级）。
    /// 清单读得到时它是唯一真相：手上的包只有正好是清单这一版、或比清单旧（新的核过之前先留着）才保留
    static func decide(manifest: Int?, current: Int, ready: Int?) -> (next: Next, keepReady: Bool) {
        if current <= 0 { return (.noVersion, true) }
        guard let m = manifest else { return (ready != nil ? .ready : .unreachable, true) }
        if !isUpgrade(remote: m, local: current) { return (.latest, false) }   // 相等 / 更小（降级）都不算更新
        if ready == m { return (.ready, true) }
        return (.download, ready.map { $0 < m } ?? true)
    }

    /// E7：远端 build 必须**严格大于**本机才算更新。相等 = 已是最新（否则装完还是同号，一查又是「有新版本」= 无限更新循环）；
    /// 更小 = 有人在推降级包（清单被换 / 镜像串了），一律不认。本机 build 读不到（≤0）也绝不升级。
    static func isUpgrade(remote: Int, local: Int) -> Bool { local > 0 && remote > local }

    /// E7：更新清单 / 安装包的传输方式只认 https，以及**回环 / 局域网 / tailscale** 的 http
    /// （家里那台 Familiar 就是 http://192.168.x.x:18820，掐掉就等于不能更新）。公网明文 http 一律不认：
    /// 中途谁都能把 zip 换成自己的包，而清单里的 sha256 也是同一份明文里拿的。
    ///
    /// 这个判定和 RosterEntry.kindOf 同口径，但**故意不引用它**：这个文件是纯逻辑，只编它一个就能测
    /// （macos/scripts/test_update_policy.sh），多一层依赖就编不动了。
    static func transportAllowed(_ raw: String) -> Bool {
        guard let c = URLComponents(string: raw.trimmingCharacters(in: .whitespaces)),
              let scheme = c.scheme?.lowercased() else { return false }
        if scheme == "https" { return true }
        guard scheme == "http" else { return false }
        return isLocalOrLANHost(c.host ?? "")
    }

    /// 回环 / 私网 / 链路本地 / CGNAT（tailscale 100.64.0.0/10）/ mDNS / IPv6 ULA。
    /// 认不出的一律 false（宁可这条路不用，也不把明文公网当成本机）。
    static func isLocalOrLANHost(_ raw: String) -> Bool {
        let host = raw.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: "[]"))
        guard !host.isEmpty else { return false }
        if host == "localhost" || host == "::1" || host.hasSuffix(".local") || host.hasSuffix(".lan") { return true }
        let p = host.split(separator: ".", omittingEmptySubsequences: false).map { Int($0) }
        if p.count == 4, let a = p[0], let b = p[1], p[2] != nil, p[3] != nil {
            if a == 127 || a == 10 { return true }
            if a == 172, (16..<32).contains(b) { return true }
            if a == 192, b == 168 { return true }
            if a == 169, b == 254 { return true }
            if a == 100, (64..<128).contains(b) { return true }
            return false
        }
        if host.contains(":") { return host.hasPrefix("fc") || host.hasPrefix("fd") || host.hasPrefix("fe80") }
        return false
    }

    static func autoThrottled(now: TimeInterval, last: TimeInterval) -> Bool {
        now - last >= 0 && now - last < autoGap
    }

    /// 现在能不能不问你、直接装：Familiar 不在前台、你有一阵没碰电脑、下好够久了、装得进去（不是从下载位置直接打开、文件夹写得进）
    static func autoInstall(active: Bool, idle: TimeInterval, readyFor: TimeInterval, blocked: Bool) -> Bool {
        !active && !blocked && idle >= idleBeforeInstall && readyFor >= autoInstallAfter
    }

    /// 不能自动装时什么时候发系统通知「新版本准备好了」：装不进去（要你挪一下 App）马上发；装得进去但你一直在用别的程序，等到了自动装的时间再发。每个版本一条
    static func notify(active: Bool, readyFor: TimeInterval, blocked: Bool, build: Int, notifiedBuild: Int) -> Bool {
        !active && build != notifiedBuild && (blocked || readyFor >= autoInstallAfter)
    }

    /// 回到前台时要不要再弹「有新版本」：没问过这一版、或点过「稍后」够久且之后离开过
    static func ask(build: Int, snoozedBuild: Int, snoozedFor: TimeInterval, leftSince: Bool) -> Bool {
        build != snoozedBuild || (leftSince && snoozedFor >= snoozeAtLeast)
    }

    /// 清单回的 404 明确写着「这个安装不提供更新服务」（Core 的 no_update_service）时给出原因码（no_channel / dev_build / disabled）。
    /// 这不是检查失败：关于页照它说「不提供自动更新」，不给重试（settings-structure §6.3）；连不上、公开站点没有这一渠道才是检查失败。
    static func noServiceReason(code: Int, body: Data) -> String? {
        guard code == 404,
              let data = try? JSONSerialization.jsonObject(with: body),
              let doc = data as? [String: Any],
              let e = doc["error"] as? [String: Any], e["code"] as? String == "no_update_service"
        else { return nil }
        return e["reason"] as? String ?? ""
    }
}
