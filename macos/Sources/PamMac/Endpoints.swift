// 出厂地址（官方站点 / 官方连接服务 / 登记口令）：开源后别人要换成自己的，只改配置表（docs/config-table.md）里的变量，不在别处写域名。
// 唯一来源：数据目录 ~/.pam-solo/familiar.env（.env 写法，和本机服务、安装脚本是同一个文件）：写了就用，没写就用内置默认；没有环境变量、UserDefaults、Info.plist 那几层。
// 本机服务还没第一次启动、数据目录里还没有这个文件时，读 .app 里带的默认文件 Contents/Resources/Core/core/familiar.env（打包时 package_core.sh 由构建配置文件生成，
// 本机服务第一次启动会把它原样拷到数据目录，所以是同一份内容的两个位置，不是两层）。登记口令（PAM_RELAY_JOIN_TOKEN）默认是历史兼容口令：没写 = 它。
// 用法：Endpoints.relay / Endpoints.joinToken / Endpoints.siteURL("/install") / Endpoints.rebaseSite(url)。纯函数 pick / check / parse / read 带参数，测试直接调。
import Foundation

enum Endpoints {
    static let defaultSite = "https://familiar.yoliyoli.uk"
    static let defaultRelay = "https://relay.yoliyoli.uk"
    static let defaultJoinToken = "familiar-join-v1"

    /// 只收 https://域名（本机回环可用 http），不带账号、路径、查询；合格返回去尾斜杠的地址，否则 nil
    static func check(_ raw: String?) -> String? {
        var s = (raw ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        while s.hasSuffix("/") { s.removeLast() }
        guard !s.isEmpty, let u = URLComponents(string: s), let host = u.host, !host.isEmpty else { return nil }
        let loopback = host == "localhost" || host == "127.0.0.1" || host == "::1"
        guard u.scheme == "https" || (u.scheme == "http" && loopback) else { return nil }
        guard u.user == nil, u.password == nil, u.query == nil, u.fragment == nil, u.path.isEmpty else { return nil }
        return s
    }

    /// 选地址：familiar.env 里写的（合格的）；没写或不合格用内置默认，不崩
    static func pick(file: String?, default d: String) -> String { check(file) ?? d }

    /// 解析 .env 写法：`KEY=值`，`#` 开头是注释，可带 export 和引号
    static func parse(_ text: String) -> [String: String] {
        var out: [String: String] = [:]
        for raw in text.split(whereSeparator: \.isNewline) {
            var line = raw.trimmingCharacters(in: .whitespaces)
            if line.isEmpty || line.hasPrefix("#") { continue }
            if line.hasPrefix("export ") { line = String(line.dropFirst(7)) }
            guard let eq = line.firstIndex(of: "=") else { continue }
            let key = line[..<eq].trimmingCharacters(in: .whitespaces)
            guard let f = key.unicodeScalars.first, f == "_" || CharacterSet.letters.contains(f),
                  key.unicodeScalars.allSatisfy({ $0 == "_" || CharacterSet.alphanumerics.contains($0) }) else { continue }
            var v = line[line.index(after: eq)...].trimmingCharacters(in: .whitespaces)
            if v.count >= 2, let q = v.first, q == "\"" || q == "'", v.last == q { v = String(v.dropFirst().dropLast()) }
            out[key] = v
        }
        return out
    }

    /// 数据目录里的 familiar.env；没有就读 .app 里的默认文件；都没有 = 空（全用默认）
    static func read(home: URL, bundled: URL?) -> [String: String] {
        for f in [home.appendingPathComponent("familiar.env"), bundled].compactMap({ $0 }) {
            if let text = try? String(contentsOf: f, encoding: .utf8) { return parse(text) }
        }
        return [:]
    }

    /// 现在的 familiar.env 内容（数据目录同 LocalCore.dataURL）；文件很小，每次现读，用户改了下次就生效
    static var values: [String: String] {
        read(home: FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(AppVariant.current.soloHome),
             bundled: Bundle.main.resourceURL?.appendingPathComponent("Core/core/familiar.env"))
    }

    static var site: String { pick(file: values["PAM_SITE_URL"], default: defaultSite) }
    static func siteURL(_ path: String = "") -> String { site + path }
    static var relay: String { pick(file: values["PAM_RELAY_URL"], default: defaultRelay) }

    /// 中继 /join 的登记口令：familiar.env 里的 PAM_RELAY_JOIN_TOKEN；没写或写成空 = 历史兼容口令（旧中继、新中继都放行）
    static var joinToken: String { token(values["PAM_RELAY_JOIN_TOKEN"]) }
    static func token(_ raw: String?) -> String {
        let t = (raw ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        return t.isEmpty ? defaultJoinToken : t
    }

    /// 文案 / 链接里写着官方默认站点的：换了站点后开头换成它，其余路径原样
    static func rebaseSite(_ url: String, site s: String? = nil) -> String {
        let base = s ?? site
        return base != defaultSite && url.hasPrefix(defaultSite) ? base + url.dropFirst(defaultSite.count) : url
    }
    /// 整段文案里的官方站点地址（含只写了主机名的）换成注入的站点；没注入 = 原样
    static func rebaseText(_ s: String, site base: String? = nil) -> String {
        let b = base ?? site
        guard b != defaultSite, let oldHost = URL(string: defaultSite)?.host, let newHost = URL(string: b)?.host else { return s }
        return s.replacingOccurrences(of: defaultSite, with: b).replacingOccurrences(of: oldHost, with: newHost)
    }
    static func rebaseSite(_ url: URL) -> URL { URL(string: rebaseSite(url.absoluteString)) ?? url }
}
