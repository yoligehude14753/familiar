#!/bin/bash
# SslipDns.swift 的测试：主机名→IP 的规则（和 Android SslipDns.kt 一致）、CONNECT 请求行解析；真实源码 + 测试 main 用 swiftc 编成可执行文件跑。
# 跑法：bash macos/scripts/test_sslip_host.sh                      离线单测
#       bash macos/scripts/test_sslip_host.sh https://familiar.1-2-3-4.sslip.io:8443   另加实连：经本地 CONNECT 代理 GET /v1/health + 开 /v1/noise WebSocket
# 需要 Command Line Tools 的 swiftc。编译产物在 $TMPDIR/pam-test-sslip-host.XXXXXX（私有目录，跑完自动删）。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-sslip-host.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
cat >"$OUT/main.swift" <<'TEST'
import Foundation
var fails = 0
func eq<T: Equatable>(_ a: T, _ b: T, _ what: String) { if a != b { fails += 1; print("FAIL \(what)：\(a) != \(b)") } else { print("ok   \(what)") } }

// 主机名 → IP
eq(SslipHost.ip("familiar.203-0-113-7.sslip.io"), "203.0.113.7", "带子域")
eq(SslipHost.ip("203-0-113-7.sslip.io"), "203.0.113.7", "不带子域")
eq(SslipHost.ip("a.b.10-0-0-1.sslip.io"), "10.0.0.1", "多级子域")
eq(SslipHost.ip("FAMILIAR.1-2-3-4.SSLIP.IO"), "1.2.3.4", "大小写不敏感")
eq(SslipHost.ip("x.001-002-003-004.sslip.io"), "1.2.3.4", "前导零")
eq(SslipHost.ip("familiar.256-1-1-1.sslip.io"), nil, "某段 > 255 交给系统 DNS")
eq(SslipHost.ip("familiar.1-2-3.sslip.io"), nil, "只有三段")
eq(SslipHost.ip("familiar.1-2-3-4-5.sslip.io"), nil, "五段")
eq(SslipHost.ip("familiar.1-2-3-x.sslip.io"), nil, "非数字")
eq(SslipHost.ip("familiar.1-2-3-4.sslip.io.evil.com"), nil, "后缀不对")
eq(SslipHost.ip("familiar.yoliyoli.uk"), nil, "普通域名")
eq(SslipHost.ip("sslip.io"), nil, "裸 sslip.io")
eq(SslipHost.ip("1.2.3.4"), nil, "纯 IP")
eq(SslipHost.isSslip(URL(string: "https://familiar.203-0-113-7.sslip.io:8443/v1/health")!), true, "URL 判断")
eq(SslipHost.isSslip(URL(string: "https://familiar.example.com/v1/health")!), false, "URL 判断：普通域名")

// CONNECT 请求行
eq(SslipHost.parseConnect("CONNECT familiar.1-2-3-4.sslip.io:8443 HTTP/1.1")?.host, "familiar.1-2-3-4.sslip.io", "CONNECT 主机")
eq(SslipHost.parseConnect("CONNECT familiar.1-2-3-4.sslip.io:8443 HTTP/1.1")?.port, 8443, "CONNECT 端口")
eq(SslipHost.parseConnect("CONNECT example.com HTTP/1.1")?.port, 443, "没写端口默认 443")
eq(SslipHost.parseConnect("GET / HTTP/1.1") == nil, true, "非 CONNECT")
eq(SslipHost.parseConnect("CONNECT :8443 HTTP/1.1") == nil, true, "空主机")

let fallback = SslipHost.makeSession(proxyPort: nil)
eq(fallback === URLSession.shared, false, "代理启动失败仍使用独立 session")
eq(fallback.delegate === SslipURLProtocol.relay, true, "无代理仍回传 URLProtocol 响应")
fallback.invalidateAndCancel()

// 实连（可选）
if CommandLine.arguments.count > 1, let base = URL(string: CommandLine.arguments[1]) {
    print("代理端口：\(SslipProxy.shared.port.map(String.init) ?? "没起来")")
    let sem = DispatchSemaphore(value: 0)
    var req = URLRequest(url: base.appendingPathComponent("v1/health"), timeoutInterval: 15)
    req.setValue("", forHTTPHeaderField: "X-Pam-Test")
    SslipHost.session.dataTask(with: req) { d, r, e in
        let code = (r as? HTTPURLResponse)?.statusCode ?? 0
        eq(code, 200, "实连 GET /v1/health（\(e.map { "\($0)" } ?? String(decoding: (d ?? Data()).prefix(120), as: UTF8.self))）")
        sem.signal()
    }.resume()
    _ = sem.wait(timeout: .now() + 20)
    URLProtocol.registerClass(SslipURLProtocol.self)  // 同 PamMacApp：URLSession.shared 上的拦截
    URLSession.shared.dataTask(with: URLRequest(url: base.appendingPathComponent("v1/health"), timeoutInterval: 15)) { d, r, e in
        eq((r as? HTTPURLResponse)?.statusCode ?? 0, 200, "实连 URLSession.shared + SslipURLProtocol（\(e.map { "\($0)" } ?? "\(d?.count ?? 0) 字节")）")
        sem.signal()
    }.resume()
    _ = sem.wait(timeout: .now() + 20)
    var ws = base.absoluteString
    ws = ws.replacingOccurrences(of: "https://", with: "wss://") + "/v1/noise"
    let t = SslipHost.webSocketTask(URL(string: ws)!)
    t.resume()
    t.send(.data(Data(repeating: 0, count: 32))) { e in  // 乱发一帧 Noise msg1：只看握手/升级是否成功，Core 回什么都算连上
        if let e { fails += 1; print("FAIL 实连 WebSocket 升级：\(e)") } else { print("ok   实连 WebSocket 升级") }
        t.cancel(with: .normalClosure, reason: nil); sem.signal()
    }
    _ = sem.wait(timeout: .now() + 20)
}
print(fails == 0 ? "全部通过" : "\(fails) 处失败"); exit(fails == 0 ? 0 : 1)
TEST
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 build_app.sh：遮掉 CLT 里重复的 modulemap
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
swiftc -O -swift-version 5 ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/main.swift" Sources/PamMac/SslipDns.swift) "$OUT/main.swift"
"$OUT/run" "$@"
