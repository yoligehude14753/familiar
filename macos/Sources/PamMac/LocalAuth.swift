// LocalAuth.swift
// 本机核（mac-solo，~/.pam-solo、18820）的「本机回环口令」：Core 每次起进程都把它写进
//   <数据目录>/core.json（0600，runtime/core_lock.py 的 CoreLock）的 token 字段，Core 侧认的请求头名是
//   core/src/pam/cli_local.py 的 HEADER = "X-Pam-Local"。
//
// 为什么壳要带它（B1 Mac，跨路契约第 1 条）：W01 把本机核的信任模型从「127.0.0.1 即可信」改成
//   「回环 + 本机口令」，认不出口令的请求一律 401。浏览器 / 别的本机进程读不到 0600 的 core.json，
//   所以只有壳（和同用户的 pam 命令行）能带对。健康检查成功不代表登录时已有口令。
//
// 只在「目标是本机回环、端口就是本机核端口」时才带：
//   * 口令是这台机器这次 Core 进程的，绝不能跟着请求跑到中继 / 公网入口 / 局域网上（那是另一台机器，
//     别处的 Core 也不认这个口令）；RosterEntry.kindOf / isLoopback 已经能判地址种类。
//   * core.json 不在或读不出口令时不带，首装等口令可读后再登录。
//
// 口径与 Windows（windows/src/local-core.ts 读 core.json 的 token）一致：文件名、字段名、头名三处都写死，
// 改一处就要三端一起改。
import Foundation

enum LocalAuth {

    /// Core 侧认的头名（core/src/pam/cli_local.py 的 HEADER，跨路契约第 1 条）
    static let header = "X-Pam-Local"
    /// 数据目录里的持有者信息文件名（runtime/core_lock.py 的 INFO_NAME）
    static let infoName = "core.json"

    /// core.json 的位置：本机核自己的数据目录（渠道包由 Info.plist 覆盖，见 SoloCore.dataURL）
    static var infoURL: URL { SoloCore.dataURL.appendingPathComponent(infoName) }

    /// 首次启动和重启都会原子替换 core.json。每次直接读小文件，避免复用空值或上一进程的口令。
    static func token() -> String? { readToken(infoURL) }

    /// 读 core.json 的 token：只认字符串、只认非空；文件不存在 / 不是合法 JSON 都是 nil（Core 没起）
    static func readToken(_ file: URL) -> String? {
        guard let data = try? Data(contentsOf: file),
              let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              let t = obj["token"] as? String, !t.isEmpty else { return nil }
        return t
    }

    /// 这个地址是不是「本机核」：本机回环 + 本机核端口（渠道包的 18820 等）。别的本机服务一律不带口令。
    static func isLocalCore(_ base: String) -> Bool {
        guard let c = URLComponents(string: base.trimmingCharacters(in: .whitespaces)),
              let scheme = c.scheme?.lowercased(), ["http", "https", "ws", "wss"].contains(scheme),
              let host = c.host?.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: "[]")),
              ["127.0.0.1", "localhost", "::1"].contains(host) else { return false }
        if let p = c.port { return p == SoloCore.port }
        return SoloCore.port == (scheme == "https" || scheme == "wss" ? 443 : 80)
    }

    /// 这条请求该带的头（不是本机核就返回空字典）
    static func headers(base: String) -> [String: String] {
        guard isLocalCore(base), let t = token() else { return [:] }
        return [header: t]
    }

    /// 给一条 HTTP 请求加本机口令（DTO 里所有通往本机核的请求都过这里）
    static func apply(_ req: inout URLRequest, base: String) {
        for (k, v) in headers(base: base) { req.setValue(v, forHTTPHeaderField: k) }
    }

    /// 同上，给 WebSocket 握手用
    static func apply(_ req: URLRequest, base: String) -> URLRequest {
        var r = req
        apply(&r, base: base)
        return r
    }
}
