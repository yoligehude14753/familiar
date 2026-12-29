#!/bin/bash
# TailnetProbe.swift 的回归测试：tailnet（100.64/10）主机识别、应否拦截（只拦明文 http 的 tailnet 字面 IP）、
# HTTP/1.1 请求拼装（GET/POST/头/体）、响应解析（Content-Length / chunked / 连接关闭结束）。
# 可选实连验证（从本机对 tailnet 上的 /v1/health 发请求，验证 Lead 的 ATS 拦截被绕开）：
#   bash macos/scripts/test_tailnet_probe.sh http://100.118.107.41:18810/v1/health
# 跑法：bash macos/scripts/test_tailnet_probe.sh；需要 Command Line Tools 的 swiftc。编译产物在 $TMPDIR/pam-test-tailnet-probe.XXXXXX（私有目录，跑完自动删）。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-tailnet-probe.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
cat >"$OUT/main.swift" <<'MAIN'
import Foundation
import Network
var fails = 0
func eq<T: Equatable>(_ a: T, _ b: T, _ what: String) { if a == b { print("ok   \(what)") } else { print("FAIL \(what)：\(a) != \(b)"); fails += 1 } }

// tailnet IPv4：100.64.0.0/10
eq(TailnetProbe.isTailnetHost("100.64.0.1"), true, "100.64.0.1 是 tailnet")
eq(TailnetProbe.isTailnetHost("100.118.107.41"), true, "100.118.107.41 是 tailnet")
eq(TailnetProbe.isTailnetHost("100.127.255.254"), true, "100.127.255.254 是 tailnet")
eq(TailnetProbe.isTailnetHost("100.63.255.255"), false, "100.63.* 不是 tailnet")
eq(TailnetProbe.isTailnetHost("100.128.0.1"), false, "100.128.* 不是 tailnet")
eq(TailnetProbe.isTailnetHost("192.168.1.2"), false, "私网不是 tailnet")
eq(TailnetProbe.isTailnetHost("127.0.0.1"), false, "回环不是 tailnet")
eq(TailnetProbe.isTailnetHost("familiar.example.com"), false, "域名不是 tailnet")
eq(TailnetProbe.isTailnetHost("100.64.0.256"), false, "非法第四段")
eq(TailnetProbe.isTailnetHost("100.64.1"), false, "段数不足")

// 拦截范围：只拦明文 http 的 tailnet 字面 IP
func req(_ s: String, method: String = "GET") -> URLRequest {
    var r = URLRequest(url: URL(string: s)!, timeoutInterval: 3)
    r.httpMethod = method
    return r
}
eq(TailnetProbe.canIntercept(req("http://100.118.107.41:18810/v1/health")), true, "http tailnet 健康探测：拦")
eq(TailnetProbe.canIntercept(req("http://100.118.107.41:18810/v1/auth/refresh", method: "POST")), true, "http tailnet 其他接口：拦（同样受 ATS 限制）")
eq(TailnetProbe.canIntercept(req("https://familiar.example.com/v1/health")), false, "https：不拦")
eq(TailnetProbe.canIntercept(req("http://192.168.199.118:18810/v1/health")), false, "私网 http：不拦（ATS 放行）")
eq(TailnetProbe.canIntercept(req("http://familiar.example.com/v1/health")), false, "公网域名 http：不拦")

// 请求拼装：GET 与 POST 带 JSON body
var health = req("http://100.118.107.41:18810/v1/health")
health.setValue("application/json", forHTTPHeaderField: "Accept")
let gs = String(decoding: TailnetProbe.requestBytes(health), as: UTF8.self)
eq(gs.hasPrefix("GET /v1/health HTTP/1.1\r\n"), true, "GET 请求行")
eq(gs.contains("Host: 100.118.107.41:18810\r\n"), true, "Host 带头端口")
eq(gs.contains("Connection: close\r\n"), true, "Connection: close")
eq(gs.hasSuffix("\r\n\r\n"), true, "头结束空行")
var auth = req("http://100.118.107.41:18810/v1/auth/refresh?x=1", method: "POST")
auth.setValue("application/json", forHTTPHeaderField: "Content-Type")
let body = Data("{\"refresh_token\":\"r\"}".utf8)
let rs = String(decoding: TailnetProbe.requestBytes(auth, body: body), as: UTF8.self)
eq(rs.hasPrefix("POST /v1/auth/refresh?x=1 HTTP/1.1\r\n"), true, "POST 请求行带查询串")
eq(rs.contains("Content-Type: application/json\r\n"), true, "保留业务头")
eq(rs.contains("Content-Length: \(body.count)\r\n"), true, "带 Content-Length")
eq(rs.hasSuffix("\r\n\r\n" + "{\"refresh_token\":\"r\"}"), true, "body 原样跟在头后")
eq(TailnetProbe.requestBytes(health) == TailnetProbe.requestBytes(health), true, "确定性")

// 响应解析
let full = Data("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 11\r\n\r\n{\"ok\":true}".utf8)
let pr = TailnetProbe.parseResponse(full)
eq(pr?.status, 200, "状态码 200")
eq(pr?.headers["content-type"], "application/json", "头字段小写")
eq(String(data: pr?.body ?? Data(), encoding: .utf8), "{\"ok\":true}", "Content-Length body")
eq(TailnetProbe.parseResponse(Data("HTTP/1.1 200 OK\r\nContent-Length: 11\r\n\r\n{\"ok\":".utf8)) == nil, true, "body 没收齐：继续等")
eq(TailnetProbe.parseResponse(Data("HTTP/1.1 200".utf8)) == nil, true, "头没收齐：继续等")
let chunked = Data("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n".utf8)
eq(String(data: TailnetProbe.parseResponse(chunked)?.body ?? Data(), encoding: .utf8), "hello world", "chunked 解码")
eq(TailnetProbe.parseResponse(Data("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nhel".utf8)) == nil, true, "chunked 不完整：继续等")
let closeDelimited = Data("HTTP/1.1 201 Created\r\nX-A: 1\r\n\r\nbody".utf8)
eq(TailnetProbe.parseResponse(closeDelimited) == nil, true, "无长度响应：等连接关闭")
eq(String(data: TailnetProbe.parseResponse(closeDelimited, complete: true)?.body ?? Data(), encoding: .utf8), "body", "连接关闭后用剩余 body")

// 可选实连：只在本机带 Info.plist（NSAllowsLocalNetworking=true，同 App）的进程里跑，验证 ATS 拦截被绕开
if CommandLine.arguments.count > 1, let u = URL(string: CommandLine.arguments[1]) {
    URLProtocol.registerClass(TailnetHTTPProtocol.self)
    let sem = DispatchSemaphore(value: 0)
    URLSession.shared.dataTask(with: req(u.absoluteString)) { d, r, e in
        let code = (r as? HTTPURLResponse)?.statusCode ?? 0
        eq(code, 200, "实连 GET \(u.path)（\(e.map { "\($0)" } ?? "\(d?.count ?? 0) 字节")）")
        sem.signal()
    }.resume()
    if sem.wait(timeout: .now() + 8) == .timedOut {
        print("FAIL 实连 GET \(u.path)：8 秒内没有响应（连接卡死）")
        fails += 1
    }
}
print(fails == 0 ? "全部通过" : "\(fails) 处失败"); exit(fails == 0 ? 0 : 1)
MAIN
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
# 嵌一份与 App 相同的 ATS 策略（NSAllowsLocalNetworking=true）：这样实连测试才能证明协议绕开了 ATS
cat >"$OUT/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>dev.yoli.pam.tailnet-probe-test</string>
<key>CFBundleExecutable</key><string>run</string>
<key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict></plist>
PLIST
swiftc -O -swift-version 5 ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" \
  -Xlinker -sectcreate -Xlinker __TEXT -Xlinker __info_plist -Xlinker "$OUT/Info.plist" \
  $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/main.swift" Sources/PamMac/TailnetProbe.swift) "$OUT/main.swift"
"$OUT/run" "$@"
