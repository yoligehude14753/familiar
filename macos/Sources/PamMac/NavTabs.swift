// 显示菜单 ⌘1–9 选项卡名（页面 shell.nav 上报的侧边栏顺序和名称）的本机缓存：UserDefaults "shell.nav.tabs"。
// 启动先用上次上报的列表；从没上报过（首次安装）= 未知，菜单不列选项卡，不先显示可能与侧栏不符的默认 5 项。
// 只依赖 Foundation：scripts/test_nav_tabs.sh 单独编译它跑 Tests/PamMacTests/NavTabsTests.swift。
import Foundation

enum NavTabs {
    static let defaultsKey = "shell.nav.tabs"

    /// 去掉空名；非字符串数组或全空 = nil（不可用）
    static func clean(_ v: Any?) -> [String]? {
        guard let a = v as? [String] else { return nil }
        let t = a.filter { !$0.isEmpty }
        return t.isEmpty ? nil : t
    }

    /// 上次缓存的列表；nil = 未知
    static func load(from d: UserDefaults = .standard) -> [String]? { clean(d.object(forKey: defaultsKey)) }

    /// 页面上报：合法才写缓存，返回清洗后的列表；非法/空不覆盖已有缓存
    @discardableResult
    static func store(_ v: Any?, to d: UserDefaults = .standard) -> [String]? {
        guard let t = clean(v) else { return nil }
        d.set(t, forKey: defaultsKey)
        return t
    }
}
