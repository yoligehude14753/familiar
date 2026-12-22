// 公网入口实测（macOS 原生层）：用真实的 CoreHTTP / CoreClient / Noise / Tunnel 代码，只连一条指定入口，走完
// 「一条加入链接换到会话（Noise 兑换 pairing_token）→ Noise 连上 → 发消息收到回复 → 上传附件 → 下载回来比对」。
// 由 scripts/smoke_public_entry.sh 编译运行：那一份把 Sources/PamMac 里除 App 入口（PamMacApp.swift）以外的全部源码
// 和这个文件一起编（不再手写文件清单 —— 清单每加一个依赖就漂移，以前就因此编不过）。
// 身份：-join <加入链接>（服务器上出现的那一条，1 天内有效、只能用一次）+ -node_id smoke-…
// （NSArgumentDomain，不写正式包的 UserDefaults）；令牌只在内存，不进钥匙串。
// 消息发到新开的旁聊（side:true），跑完打印 session_id，由 e2e/public_entry/approver.py delete-session 删掉。
import AppKit
import Foundation

func pl(_ f: [String: Any]) -> [String: Any] { f["payload"] as? [String: Any] ?? [:] }
func log(_ s: String) { print("[\(String(format: "%.1f", Date().timeIntervalSince(t0)))s] \(s)"); fflush(stdout) }
let t0 = Date()
let args = UserDefaults.standard
guard let joinArg = args.string(forKey: "join"), let join = FirstOpen.parseJoin(joinArg) else {
    print("用法：smoke -join <加入链接> -node_id smoke-xxx"); exit(2)
}
precondition(Store.nodeID.hasPrefix("smoke-"), "node_id 必须是 smoke- 开头")

@MainActor func run() async -> Bool {
    // 1. 加入：按链接里的名册逐条 Noise 兑换 pairing_token（公网入口不免登录，这台新机器手里没有令牌）
    var auth: AuthResult?, entry = args.string(forKey: "entry") ?? join.roster.first { $0.url.hasPrefix("https://") }?.url ?? join.roster[0].url
    for a in join.roster {
        do {
            let r = try CoreHTTP.parseAuth(await ClaimLogin.join(base: a.url, corePub: join.corePub, token: join.token,
                                                               nodeId: Store.nodeID, displayName: Store.displayName))
            auth = r; entry = a.url
            log("加入成功 via \(a.url)")
            break
        } catch { log("\(a.url) 加入失败：\(error)") }
    }
    guard let auth else { log("FAIL 加入"); return false }
    let http = RosterEntry.httpBases(entry)

    // 2. Noise 连上
    let cl = CoreClient(entry: RosterEntry(core_id: "smoke", url: entry, priority: 0), accessToken: auth.access, pin: NoiseXX.pin(fromB64url: auth.corePub))
    var events: [(String, [String: Any])] = []
    let ready: String? = await withCheckedContinuation { c in
        var done = false
        cl.onReady = { id in if !done { done = true; c.resume(returning: id) } }
        cl.onClose = { why in log("断开：\(why.text)"); if !done { done = true; c.resume(returning: nil) } }
        cl.onEvent = { n, f in events.append((n, f)) }
        cl.connect()
        Task { try? await Task.sleep(nanoseconds: 30_000_000_000); if !done { done = true; c.resume(returning: nil) } }
    }
    guard let core = ready else { log("FAIL 连接"); return false }
    log("PASS 连接：hello_ok core=\(core) 经 \(entry)\(auth.corePub.isEmpty ? "（明文 WS）" : "（Noise）")")
    let base = http[0]

    // 3. 先发一条纯文字（小帧）→ 等回复：中继上先确认 JSON 帧来回通
    func ask(_ items: [[String: Any]], side sid0: String?) async -> (String, String)? {
        var p: [String: Any] = ["items": items]
        if let sid0 { p["session_id"] = sid0 } else { p["side"] = true }
        let r = try? await cl.request("chat.stream", p)
        guard let sid = r?["session_id"] as? String else { log("chat.stream 失败：\(String(describing: r))"); return nil }
        if sid0 == nil { log("SESSION \(sid)") }
        let end = Date().addingTimeInterval(120); var reply = ""
        while Date() < end {
            try? await Task.sleep(nanoseconds: 500_000_000)
            let mine = events.filter { pl($0.1)["session_id"] as? String == sid }
            reply = mine.filter { $0.0 == "delta.text_append" }.compactMap { pl($0.1)["text"] as? String }.joined()
            if mine.contains(where: { $0.0 == "delta.turn_done" }) { events.removeAll { pl($0.1)["session_id"] as? String == sid }; break }
        }
        return reply.isEmpty ? nil : (sid, reply)
    }
    let tm = Date()
    guard let (sid, r1) = await ask([["type": "text", "text": "公网入口实测（\(entry)）：收到请只回「收到」两个字，不要调用工具。"]], side: nil) else { log("FAIL 消息"); cl.close(); return false }
    log("PASS 消息：回复「\(r1.prefix(60))」\(String(format: "%.1f", Date().timeIntervalSince(tm)))s")

    // 4. 上传附件（续传会话 POST /v1/uploads → PUT ?offset=，经 URLSession.shared → TunnelURLProtocol，Noise 连着时走隧道）
    var payload = Data("familiar smoke \(Store.nodeID) \(Date())\n".utf8)
    for _ in 0..<2048 { payload.append(contentsOf: (0..<256).map { _ in UInt8.random(in: 0...255) }) }  // 约 512 KB
    func call(_ path: String, _ method: String, _ body: Data, _ type: String) async -> (Data, Int)? {
        var r = URLRequest(url: URL(string: base + path)!, timeoutInterval: 120)
        r.httpMethod = method; r.setValue("Bearer \(auth.access)", forHTTPHeaderField: "Authorization"); r.setValue(type, forHTTPHeaderField: "Content-Type")
        guard let (d, resp) = try? await URLSession.shared.upload(for: r, from: body) else { return nil }
        return (d, (resp as? HTTPURLResponse)?.statusCode ?? 0)
    }
    let tu = Date(); log("开始上传")
    guard let bg = try? JSONSerialization.data(withJSONObject: ["name": "smoke.bin", "size": payload.count]),
          let (bd, bc) = await call("/v1/uploads", "POST", bg, "application/json"), bc == 200 || bc == 201,
          let uid = (try? JSONSerialization.jsonObject(with: bd) as? [String: Any])?["upload_id"] as? String,
          let (ud, uc) = await call("/v1/uploads/\(uid)?offset=0", "PUT", payload, "application/octet-stream"), uc == 200,
          let f = (try? JSONSerialization.jsonObject(with: ud) as? [String: Any])?["file"] as? [String: Any],
          let fid = f["file_id"] as? String, let furl = f["url"] as? String else { log("FAIL 上传"); cl.close(); return false }
    log("PASS 上传：\(fid) \(payload.count) B，\(String(format: "%.1f", Date().timeIntervalSince(tu)))s，隧道=\(Tunnel.current != nil)")

    // 5. 带附件再发一条（同一个旁聊）→ 等回复
    guard let (_, r2) = await ask([["type": "text", "text": "附件收到请只回「收到」。"], ["type": "file", "file_id": fid]], side: sid) else { log("FAIL 带附件的消息"); cl.close(); return false }
    log("PASS 带附件的消息：回复「\(r2.prefix(60))」")

    // 6. 下载回来比对
    var dn = URLRequest(url: URL(string: base + furl)!, timeoutInterval: 120)
    dn.setValue("Bearer \(auth.access)", forHTTPHeaderField: "Authorization")
    let td = Date()
    guard let (dd, dr) = try? await URLSession.shared.data(for: dn), (dr as? HTTPURLResponse)?.statusCode == 200 else { log("FAIL 下载"); cl.close(); return false }
    let same = dd == payload
    log("\(same ? "PASS" : "FAIL") 下载：\(dd.count) B，\(String(format: "%.1f", Date().timeIntervalSince(td)))s，逐字节\(same ? "一致" : "不一致")")
    cl.close()
    return same
}

URLProtocol.registerClass(TunnelURLProtocol.self)  // 同 PamMacApp：URLSession.shared 发往这台 Core 的数据请求走 Noise
Task { @MainActor in exit(await run() ? 0 : 1) }
RunLoop.main.run()
