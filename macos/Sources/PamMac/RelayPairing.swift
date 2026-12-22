// 中继配对（own-machine「用自己的机器当 Core」一键配置）：App 申请一个接入码、长轮询等 Core 持码注册，再核验 host_id。
// 端点（proto/CONTRACT.md「中继」）：POST /join（请求头 X-Platform-Token）拿 {code, expires_in}；GET /wait?code= 长轮询，
//   返回 {status:"pending"}、{status:"ready",host_id,core_pub}；码过期 410 {status:"expired"}、码不存在 404 {status:"not_found"}。
// host_id 算法：base64url 解码 core_pub → sha256 前 10 字节 → base32（RFC 4648）→ 转小写。verifyHostId 就按它核验 /wait 回的 host_id。
// 编排层 OwnMachineInstaller.swift 调本文件的三个函数完成 Mac 端原流程；本机没装 Xcode 时用 scripts/test_relay_pairing.sh 跑（swiftc 编译）。
import CryptoKit
import Foundation

enum RelayPairingError: Error {
    case expired          // 码过期（/wait 410）
    case notFound         // 码不存在（/wait 404）
    case timeout          // 超过 timeout 仍 pending
    case network(Error)
    case badResponse      // JSON 缺字段 / 状态码非预期
}

enum RelayPairing {
    /// 申请一个接入码。请求头带 X-Platform-Token，返回 {code, expires_in}。
    static func relayJoin(base: URL, token: String) async throws -> (code: String, expiresIn: Int) {
        let url = base.appendingPathComponent("join")
        var req = URLRequest(url: url, timeoutInterval: 15)
        req.httpMethod = "POST"
        req.setValue(token, forHTTPHeaderField: "X-Platform-Token")
        let (status, obj) = try await fetch(req)
        guard status == 200, let obj else { throw RelayPairingError.badResponse }
        guard let c = obj["code"] as? String, !c.isEmpty,
              let e = obj["expires_in"] as? Int else {
            throw RelayPairingError.badResponse
        }
        return (c, e)
    }

    /// 长轮询等 Core 注册就绪。pending 就继续轮询直到超过 timeout；410 抛 .expired、404 抛 .notFound、超时抛 .timeout、网络错误抛 .network。
    static func relayWait(base: URL, code: String, timeout: TimeInterval) async throws -> (hostId: String, corePub: String) {
        var comps = URLComponents(url: base.appendingPathComponent("wait"), resolvingAgainstBaseURL: false)!
        comps.queryItems = [URLQueryItem(name: "code", value: code)]
        guard let url = comps.url else { throw RelayPairingError.badResponse }
        let deadline = Date().addingTimeInterval(timeout)
        while true {
            let remaining = deadline.timeIntervalSinceNow
            if remaining <= 0 { throw RelayPairingError.timeout }
            let status: Int, obj: [String: Any]?
            do {
                (status, obj) = try await fetch(URLRequest(url: url, timeoutInterval: min(remaining, 30)))
            } catch {
                // 单次请求超时且整体也到点了，按整体超时报；否则原样抛 .network。
                if deadline.timeIntervalSinceNow <= 0 { throw RelayPairingError.timeout }
                throw error
            }
            switch status {
            case 200:
                let s = obj?["status"] as? String
                if s == "ready" {
                    guard let h = obj?["host_id"] as? String, !h.isEmpty,
                          let p = obj?["core_pub"] as? String, !p.isEmpty else {
                        throw RelayPairingError.badResponse
                    }
                    return (h, p)
                }
                if s == "pending" { continue }  // 继续长轮询
                throw RelayPairingError.badResponse
            case 410:
                throw RelayPairingError.expired
            case 404:
                throw RelayPairingError.notFound
            default:
                throw RelayPairingError.badResponse
            }
        }
    }

    /// 发一次请求，返回状态码和 JSON 对象（解析失败为 nil）；URLSession 抛的错包成 .network。
    private static func fetch(_ req: URLRequest) async throws -> (Int, [String: Any]?) {
        let data: Data, resp: URLResponse
        do {
            (data, resp) = try await URLSession.shared.data(for: req)
        } catch {
            throw RelayPairingError.network(error)
        }
        return ((resp as? HTTPURLResponse)?.statusCode ?? 0, (try? JSONSerialization.jsonObject(with: data)) as? [String: Any])
    }

    /// 核验 host_id == lower(base32(sha256(base64url_decode(core_pub))[:10]))。
    static func verifyHostId(_ hostId: String, corePub: String) -> Bool {
        guard let pub = base64URLDecode(corePub) else { return false }
        let digest = SHA256.hash(data: pub)
        let first10 = digest.prefix(10)
        return base32(Data(first10)).lowercased() == hostId.lowercased()
    }

    /// base64url（无填充）解码为标准 base64 再解。
    private static func base64URLDecode(_ s: String) -> Data? {
        var b64 = s.replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
        while b64.count % 4 != 0 { b64.append("=") }
        return Data(base64Encoded: b64)
    }

    /// RFC 4648 base32（大写字母 + 2-7），无填充。10 字节恰好 16 字符。
    private static func base32(_ data: Data) -> String {
        let alphabet = Array("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")
        var bits = 0, value = 0, out = ""
        for byte in data {
            value = (value << 8) | Int(byte)
            bits += 8
            while bits >= 5 {
                out.append(alphabet[(value >> (bits - 5)) & 0x1F])
                bits -= 5
            }
        }
        if bits > 0 {
            out.append(alphabet[(value << (5 - bits)) & 0x1F])
        }
        return out
    }
}
