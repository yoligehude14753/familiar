// 构建变体：本机核的 launchd label、数据目录、端口、OTA 渠道由 build_app.sh 按配置档（profiles/）写进 Info.plist（Pam* 键）；没写就是正式版（0.3.9.x）的值。
// 测试：macos/scripts/test_variant.sh
import Foundation

struct AppVariant: Equatable {
    let soloLabel: String
    let soloHome: String
    let soloPort: Int
    let otaChannel: String
    let supportDir: String
    /// 这份构建有没有团队功能（docs/design/nogroup-variant.md）：Info.plist PamGroup 由打包脚本按配置档写（PAM_GROUP=0 的包写 false）。
    /// 没写 = 有（与其它三端一致：认不出就当开着）。只有团队邀请（深链 host = invite）看它，配对（join）任何变体都照旧。
    let groupEnabled: Bool

    init(info: [String: Any]?) {
        func s(_ k: String, _ d: String) -> String { (info?[k] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? d }
        soloLabel = s("PamSoloLabel", "uk.yoliyoli.pam-solo")
        soloHome = s("PamSoloHome", ".pam-solo")
        soloPort = Int(s("PamSoloPort", "18820")) ?? 18820
        supportDir = s("PamSupportDir", "Familiar")
        otaChannel = s("PamOtaChannel", s("PamLocale", "zh") == "en" ? "en" : "zh")
        groupEnabled = AppVariant.flag(info?["PamGroup"])
    }

    /// bool 或 "0" / "false" 字符串都认（plutil -replace 两种写法都有人用）；认不出 = 开着
    static func flag(_ v: Any?) -> Bool {
        if let b = v as? Bool { return b }
        if let n = v as? NSNumber { return n.boolValue }
        if let s = v as? String { return !["0", "false", "no", "off"].contains(s.lowercased()) }
        return true
    }

    static let current = AppVariant(info: Bundle.main.infoDictionary)

    var tmpSuffix: String { supportDir == "Familiar" ? "" : "-" + supportDir }
    var soloURL: String { "http://127.0.0.1:\(soloPort)" }
    /// 只有正式版碰过旧 HA 本地核（uk.yoliyoli.pam-core、~/.pam-core、18810）；别的变体与它们完全隔离。
    /// 18810 的回落与启核已经彻底废弃（一台设备一台 Core）：这里只剩「退休 / 数据目录清理」还认得它（LocalBinding、Store）
    var usesLegacyCore: Bool { soloHome == ".pam-solo" }
    /// 地址兜底：所有变体都是本机核（18820）。旧 HA 本地核的 18810 不再当兜底（docs/design/one-core-per-user.md A4）
    var coreFallbackURL: String { soloURL }
}
