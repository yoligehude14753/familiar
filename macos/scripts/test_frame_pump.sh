#!/bin/bash
# FramePump.swift 的回归测试：主线程被占住时，Core 发来的协议级 PING 照样马上有 PONG（不被判成「没响应」），占住期间到的帧事后按到达顺序交给主线程。
# 对照组用改之前的写法（主线程处理完一帧才挂下一次 receive）：同样的条件下 PONG 要等主线程空出来，证明这个用例测得出这个毛病。
# 做法：进程内起一个本机 WebSocket 服务（Network.framework），连上后先发一帧、把主线程占住 3 秒、期间再发两帧和两个 PING，量 PONG 多久回来。
# 跑法：bash macos/scripts/test_frame_pump.sh；需要 Command Line Tools 的 swiftc。编译产物在 $TMPDIR/pam-test-frame-pump.XXXXXX（私有目录，跑完自动删）。约 10 秒。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-frame-pump.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
mkdir -p "$OUT"
cat >"$OUT/main.swift" <<'MAIN'
import Foundation
import Network

let serverQ = DispatchQueue(label: "server")
var fails = 0
func check(_ ok: Bool, _ what: String) { print((ok ? "ok   " : "FAIL ") + what); if !ok { fails += 1 } }

/// 本机 WebSocket 服务：每条连接按剧本发帧和 PING，记下 PONG 回来花了多久
final class Server {
    let listener: NWListener
    var pong: [String: [TimeInterval]] = [:]   // 连接名 -> 每个 PING 到它的 PONG 的秒数
    private var conns: [NWConnection] = []
    private var n = 0

    init() throws {
        let ws = NWProtocolWebSocket.Options()
        ws.autoReplyPing = false
        let params = NWParameters.tcp
        params.defaultProtocolStack.applicationProtocols.insert(ws, at: 0)
        listener = try NWListener(using: params, on: .any)
        listener.newConnectionHandler = { [unowned self] c in
            self.n += 1
            let name = self.n == 1 ? "pump" : "old"
            self.conns.append(c)
            c.stateUpdateHandler = { st in if case .ready = st { self.script(c, name) } }
            c.start(queue: serverQ)
            self.read(c, name)
        }
        listener.start(queue: serverQ)
    }

    private var pingAt: [String: Date] = [:]

    private func read(_ c: NWConnection, _ name: String) {  // PONG 作为一条消息读到（opcode = pong，内容是 PING 带的那个字）
        c.receiveMessage { data, ctx, _, err in
            if let m = ctx?.protocolMetadata(definition: NWProtocolWebSocket.definition) as? NWProtocolWebSocket.Metadata, m.opcode == .pong,
               let tag = data.flatMap({ String(data: $0, encoding: .utf8) }), let t0 = self.pingAt[name + tag] {
                self.pong[name, default: []].append(Date().timeIntervalSince(t0))
            }
            if err == nil { self.read(c, name) }
        }
    }

    private func ping(_ c: NWConnection, _ name: String, _ tag: String) {
        pingAt[name + tag] = Date()
        c.send(content: tag.data(using: .utf8), contentContext: .init(identifier: "p", metadata: [NWProtocolWebSocket.Metadata(opcode: .ping)]), completion: .idempotent)
    }

    private func text(_ c: NWConnection, _ s: String) {
        let meta = NWProtocolWebSocket.Metadata(opcode: .text)
        c.send(content: s.data(using: .utf8), contentContext: .init(identifier: "t", metadata: [meta]), completion: .idempotent)
    }

    /// 0.3 s 发「1」；主线程 0.5–3.5 s 被占；1.0 s 发「2」；1.5 s、2.5 s 各发一个 PING；2.0 s 发「3」。
    /// 发两个 PING：没挂 receive 时 URLSession 在交出上一帧之后还会再读一次连接，第一个 PING 可能碰巧被答上，第二个才看得出有没有人在读
    private func script(_ c: NWConnection, _ name: String) {
        serverQ.asyncAfter(deadline: .now() + 0.3) { self.text(c, "1") }
        serverQ.asyncAfter(deadline: .now() + 1.0) { self.text(c, "2") }
        serverQ.asyncAfter(deadline: .now() + 1.5) { self.ping(c, name, "a") }
        serverQ.asyncAfter(deadline: .now() + 2.0) { self.text(c, "3") }
        serverQ.asyncAfter(deadline: .now() + 2.5) { self.ping(c, name, "b") }
    }
}

func show(_ rtts: [TimeInterval]) -> String { rtts.isEmpty ? "没回" : rtts.map { String(format: "%.2f s", $0) }.joined(separator: "、") }

func str(_ m: URLSessionWebSocketTask.Message) -> String {
    switch m { case .string(let s): return s; case .data(let d): return String(data: d, encoding: .utf8) ?? ""; @unknown default: return "" }
}

/// 改之前的写法：主线程处理完一帧才挂下一次 receive
func oldLoop(_ t: URLSessionWebSocketTask, _ got: @escaping (String) -> Void) {
    t.receive { r in
        DispatchQueue.main.async {
            guard case .success(let m) = r else { return }
            got(str(m))
            oldLoop(t, got)
        }
    }
}

func run(_ port: UInt16, old: Bool, done: @escaping ([String], [Bool]) -> Void) {
    let t = URLSession(configuration: .ephemeral).webSocketTask(with: URL(string: "ws://127.0.0.1:\(port)/")!)
    var got: [String] = [], onMain: [Bool] = []
    let take: (String) -> Void = { s in got.append(s); onMain.append(Thread.isMainThread) }
    t.resume()
    if old { oldLoop(t, take) } else {
        let frames = FramePump.frames(t)
        Task { @MainActor in for await f in frames { if case .success(let m) = f { take(str(m)) } } }
    }
    DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { Thread.sleep(forTimeInterval: 3) }  // 主线程被占住
    DispatchQueue.main.asyncAfter(deadline: .now() + 4.2) { t.cancel(with: .goingAway, reason: nil); done(got, onMain) }
}

let server = try Server()
serverQ.asyncAfter(deadline: .now() + 0.2) {
    guard let port = server.listener.port?.rawValue else { print("FAIL 本机服务没起来"); exit(1) }
    DispatchQueue.main.async {
        run(port, old: false) { got, onMain in
            let p = serverQ.sync { server.pong["pump"] ?? [] }
            check(p.count == 2 && p.max()! < 0.5, "主线程被占住时两个 PING 都马上有 PONG（\(show(p))）")
            check(got == ["1", "2", "3"], "占住期间到的帧事后按到达顺序处理（\(got)）")
            check(onMain.allSatisfy { $0 }, "帧在主线程上处理")
            run(port, old: true) { _, _ in
                let q = serverQ.sync { server.pong["old"] ?? [] }
                check(q.count < 2 || q.max()! > 0.5, "对照：改之前的写法 PONG 要等主线程空出来（\(show(q))）")
                print(fails == 0 ? "全部通过" : "\(fails) 处失败"); exit(fails == 0 ? 0 : 1)
            }
        }
    }
}
RunLoop.main.run()  // 不用 dispatchMain()：它会让主线程退出，主队列改由别的线程跑
MAIN
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 build_app.sh：遮掉 CLT 里重复的 modulemap
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
swiftc -O ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/main.swift" Sources/PamMac/FramePump.swift) "$OUT/main.swift"
"$OUT/run"
