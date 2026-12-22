// 中继配对（RelayPairing.swift）的本机回归测试：固定向量核验 host_id + URLProtocol 打桩覆盖 /join、/wait 的正常/pending×2/410/404/超时。
// 跑法：bash macos/scripts/test_relay_pairing.sh（和 RelayPairing.swift 一起 swiftc 编译）。不打网络，全靠 StubURLProtocol 拦截 URLSession.shared。
import Foundation

// 固定向量（Python 生成：随机 32 字节 → base64url 当 core_pub；host_id = lower(base32(sha256(decode(core_pub))[:10]))）
let VEC_PUB   = "zqOqeI4lEwdVTy7QbmtdlMcDMuyMdd89llU9Z69FJzk"
let VEC_HOST  = "s5btkxlaaoyv2r4v"
let NEG_PUB   = "XhCGYgPoRDwPgeGgPhHJkn5hzFq9_-ywBpDTK1IHXYA"
let NEG_HOST  = "un6apmm3z27goksj"

// ── URLProtocol 打桩 ──────────────────────────────────────────────────────
// handler 返回 (statusCode, body)；按 request 的 path/method 分发。设一次跑一个用例，跑完清掉。
final class StubURLProtocol: URLProtocol, @unchecked Sendable {
    nonisolated(unsafe) static var handler: ((URLRequest) -> (Int, Data))?

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        let (status, body) = (StubURLProtocol.handler ?? { _ in (500, Data()) })(request)
        let resp = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: "HTTP/1.1",
                                   headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: resp, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: body)
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}

private func json(_ d: [String: Any]) -> Data { (try? JSONSerialization.data(withJSONObject: d)) ?? Data() }

@main
struct Main {
    @MainActor static var fails = 0
    @MainActor static func check(_ name: String, _ ok: Bool, _ note: String = "") {
        if !ok { fails += 1 }
        print(ok ? "ok  " : "FAIL", name, note)
    }

    @MainActor static func main() async {
        URLProtocol.registerClass(StubURLProtocol.self)
        defer { URLProtocol.unregisterClass(StubURLProtocol.self); StubURLProtocol.handler = nil }

        // 1. verifyHostId 固定向量
        check("verifyHostId 正向量", RelayPairing.verifyHostId(VEC_HOST, corePub: VEC_PUB))
        check("verifyHostId 反例（host_id 与 core_pub 不匹配）",
              !RelayPairing.verifyHostId(NEG_HOST, corePub: VEC_PUB))
        check("verifyHostId 第二组自洽", RelayPairing.verifyHostId(NEG_HOST, corePub: NEG_PUB))
        check("verifyHostId 反例（core_pub 不匹配）",
              !RelayPairing.verifyHostId(VEC_HOST, corePub: NEG_PUB))
        check("verifyHostId 坏 host_id", !RelayPairing.verifyHostId("!!!garbage!!!", corePub: VEC_PUB))
        check("verifyHostId 坏 core_pub（非 base64url）",
              !RelayPairing.verifyHostId(VEC_HOST, corePub: "!!!not-base64!!!"))

        // 2. relayJoin 正常拿码
        do {
            StubURLProtocol.handler = { req in
                if req.url?.path == "/join" && req.httpMethod == "POST"
                    && req.value(forHTTPHeaderField: "X-Platform-Token") == "test-join-key" {
                    return (200, json(["code": "J-a756d2a5", "expires_in": 600]))
                }
                return (404, Data())
            }
            let r = try await RelayPairing.relayJoin(base: URL(string: "https://relay.test")!,
                                                     token: "test-join-key")
            check("relayJoin 拿到码", r.code == "J-a756d2a5" && r.expiresIn == 600, "code=\(r.code) exp=\(r.expiresIn)")
        } catch {
            check("relayJoin 拿到码", false, "抛 \(error)")
        }

        // 3. relayWait pending 两次后 ready
        do {
            let n = NonAtomicCounter()
            StubURLProtocol.handler = { req in
                guard req.url?.path == "/wait" && req.httpMethod == "GET" else { return (404, Data()) }
                let c = n.inc()
                if c < 3 { return (200, json(["status": "pending"])) }
                return (200, json(["status": "ready", "host_id": VEC_HOST, "core_pub": VEC_PUB]))
            }
            let r = try await RelayPairing.relayWait(base: URL(string: "https://relay.test")!,
                                                     code: "J-a756d2a5", timeout: 5)
            let ok = r.hostId == VEC_HOST && r.corePub == VEC_PUB
            check("relayWait pending×2 后 ready", ok, "host=\(r.hostId) pub=\(r.corePub)")
            // 顺带核验返回的 host_id 与 core_pub 对得上
            check("relayWait 返回值 host_id 自洽", RelayPairing.verifyHostId(r.hostId, corePub: r.corePub))
        } catch {
            check("relayWait pending×2 后 ready", false, "抛 \(error)")
        }

        // 4. relayWait 410 expired
        StubURLProtocol.handler = { _ in (410, json(["status": "expired"])) }
        do {
            _ = try await RelayPairing.relayWait(base: URL(string: "https://relay.test")!,
                                                 code: "J-x", timeout: 5)
            check("relayWait 410 抛 .expired", false, "没抛")
        } catch RelayPairingError.expired {
            check("relayWait 410 抛 .expired", true)
        } catch {
            check("relayWait 410 抛 .expired", false, "抛 \(error)")
        }

        // 5. relayWait 404 notFound
        StubURLProtocol.handler = { _ in (404, json(["status": "not_found"])) }
        do {
            _ = try await RelayPairing.relayWait(base: URL(string: "https://relay.test")!,
                                                 code: "J-x", timeout: 5)
            check("relayWait 404 抛 .notFound", false, "没抛")
        } catch RelayPairingError.notFound {
            check("relayWait 404 抛 .notFound", true)
        } catch {
            check("relayWait 404 抛 .notFound", false, "抛 \(error)")
        }

        // 6. relayWait 超时（一直 pending，整体超时 0.2s）
        StubURLProtocol.handler = { req in
            guard req.url?.path == "/wait" else { return (404, Data()) }
            return (200, json(["status": "pending"]))
        }
        do {
            _ = try await RelayPairing.relayWait(base: URL(string: "https://relay.test")!,
                                                 code: "J-x", timeout: 0.2)
            check("relayWait 超时抛 .timeout", false, "没抛")
        } catch RelayPairingError.timeout {
            check("relayWait 超时抛 .timeout", true)
        } catch {
            check("relayWait 超时抛 .timeout", false, "抛 \(error)")
        }

        print(fails == 0 ? "RelayPairing 全部通过" : "RelayPairing 失败 \(fails) 项")
        if fails > 0 { exit(1) }
    }
}

/// 简单非原子计数器（测试里 pending×2 用例串行调用，无并发）。
final class NonAtomicCounter {
    private var n = 0
    func inc() -> Int { n += 1; return n }
}
