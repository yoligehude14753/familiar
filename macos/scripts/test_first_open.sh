#!/bin/bash
# 首次分流页纯逻辑（FirstOpen.swift）单测：入口地址 / 链接解析、口令识别与规范化、已处理口令清单，
# 加入链接的并发探路（并发 GET /v1/health 选入口：LAN 优先、LAN 不可达秒切、全不通逐条诊断），
# 以及握手失败后的顺延规则（rankedLines 的顺序 + retryableHandshake：首选线路 too_many → 顺延次优那条再试一次）。
# 不建 App、不联网（探针和握手结果都是假的）。
# 跑法：bash macos/scripts/test_first_open.sh
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-first-open.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
mkdir -p "$OUT"
cat >"$OUT/main.swift" <<'MAIN'
import Foundation
var fails = 0
func eq<T: Equatable>(_ a: T, _ b: T, _ label: String) { if a == b { print("  ✓ \(label)") } else { print("  ✗ \(label)：\(a) ≠ \(b)"); fails += 1 } }
typealias F = FirstOpen

eq(F.parseEntry("http://192.168.1.8:18810/"), F.Entry(url: "http://192.168.1.8:18810", hostId: nil, corePub: nil), "局域网地址，去末尾斜杠")
eq(F.parseEntry("  familiar.example.com "), F.Entry(url: "http://familiar.example.com", hostId: nil, corePub: nil), "没写协议按 http")
eq(F.parseEntry("https://relay.example/h/abcdefghijklmnop"), F.Entry(url: "https://relay.example/h/abcdefghijklmnop", hostId: "abcdefghijklmnop", corePub: nil), "中继链接带出 host_id")
eq(F.parseEntry("https://relay.example/h/abcdefghijklmnop?core_pub=AbC_-123"), F.Entry(url: "https://relay.example/h/abcdefghijklmnop", hostId: "abcdefghijklmnop", corePub: "AbC_-123"), "query 里的 core_pub")
eq(F.parseEntry("https://familiar.example/#core_pub=K1"), F.Entry(url: "https://familiar.example", hostId: nil, corePub: "K1"), "fragment 里的 core_pub，fragment 不进地址")
eq(F.parseEntry("HTTPS://Familiar.Example:8443"), F.Entry(url: "https://Familiar.Example:8443", hostId: nil, corePub: nil), "协议小写")
eq(F.parseEntry(""), nil, "空")
eq(F.parseEntry("ftp://x"), nil, "非 http(s)")
eq(F.parseEntry("http://"), nil, "没有主机名")
eq(F.parseEntry("not a url at all"), nil, "带空格的不是地址")
eq(F.parseEntry("FAMILIAR-7KQ2-X9M3-4N8P-A2BQ"), nil, "共享口令不能误当服务器域名")
eq(F.parseEntry("https://familiar.yoliyoli.uk/s#FAMILIAR-7KQ2-X9M3-4N8P-A2BQ"), nil, "共享链接不能误当服务器入口")
// 中继入口（host_id != nil）不托管 HTTP、也不免登录：无会话时必须留在首屏，不能直接 completeFirstRun 进连接遮罩
eq(F.relayEntryNeedsSession(hostId: nil, hasSession: false, hasRefreshToken: false, hasCorePub: false), false, "普通局域网入口不需要会话")
eq(F.relayEntryNeedsSession(hostId: "abcdefghijklmnop", hasSession: false, hasRefreshToken: false, hasCorePub: false), true, "中继入口 + 无会话无令牌：拦住并回首屏")
eq(F.relayEntryNeedsSession(hostId: "abcdefghijklmnop", hasSession: false, hasRefreshToken: true, hasCorePub: false), true, "中继入口 + 刷新令牌但没 Noise 公钥：同样拦")
eq(F.relayEntryNeedsSession(hostId: "abcdefghijklmnop", hasSession: false, hasRefreshToken: true, hasCorePub: true), false, "中继入口 + 刷新令牌 + 公钥：可走 Noise 换会话")
eq(F.relayEntryNeedsSession(hostId: "abcdefghijklmnop", hasSession: true, hasRefreshToken: false, hasCorePub: false), false, "已有会话：中继入口可继续")

// 框下那句话只有一套判断（FirstOpen.entryHint，没有 share 参数、也没有「朋友分享的算力」子页那套 joinLink 分支）
eq(F.entryHint("随便写点什么 不是口令"), .link, "认不出的文字要提示")
eq(F.entryHint("FAMILIAR-7KQ2-X9M3-4N8P-A2BQ"), nil, "正确口令不提示")
eq(F.entryHint("FAMILIAR-FAKE-TEST-0000"), .code, "没写全的口令按口令提示（冒烟 B2）")
eq(F.entryHint("familiar://join#bad"), .link, "坏加入链接要提示")
eq(F.entryHint("familiar-gov://join#bad"), .link, "治理版 scheme 的坏链接同样要提示（scheme 由变体决定）")
eq(F.code(fromLink: URL(string: "familiar-gov://share?code=FAMILIAR-7KQ2-X9M3-4N8P-A2BQ")!), "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ", "治理版 familiar-gov:// 口令链接")
eq(F.code(fromLink: URL(string: "http://familiar.yoliyoli.uk/s#FAMILIAR-7KQ2-X9M3-4N8P-A2BQ")!), nil, "明文 http 不认")
eq(F.entryHint("   "), nil, "空着不提示")
eq(F.entryHint("http://192.168.1.8:18810"), nil, "地址不提示")
eq(F.looksLikeBrokenCode("FAMILIAR-FAKE-TEST-0000"), true, "没写全的口令认得出来")
eq(F.looksLikeBrokenCode("FAMILIAR-7KQ2-X9M3-4N8P-A2BQ"), false, "完整口令不算")
eq(F.looksLikeBrokenCode("familiar.example.com"), false, "域名不算")
eq(F.looksLikeBrokenCode("FAMILIAR-box.local:8080"), false, "带 . : 的地址不算")

eq(F.shareCode(in: "我把 Familiar 算力分享给你了。复制这段话再打开 Familiar：familiar-7kq2 x9m3 4n8p a2bq"), "familiar-7kq2 x9m3 4n8p a2bq", "找到口令原文")
eq(F.normalizeCode("familiar-7kq2 x9m3 4n8p a2bq"), "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ", "规范形")
eq(F.normalizeCode("FAMILIAR-OIL2-ABCD-EFGH-JKMN"), "FAMILIAR-0112-ABCD-EFGH-JKMN", "O→0、I/L→1")
eq(F.pendingCode(fromClipboard: "随便一段文字"), nil, "没有口令不记")
eq(F.pendingCode(fromClipboard: "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ 更多字"), "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ", "剪贴板里有就记规范形")
eq(F.pendingCode(fromClipboard: nil), nil, "剪贴板空")
// 「接受算力分享」同一个口令只问一次（0.3.8 反复弹：剪贴板里留着同一个口令，每次启动都重新记成待兑换）
let handled = F.handledCodes([], adding: "familiar-7kq2 x9m3 4n8p a2bq")
eq(handled, ["FAMILIAR-7KQ2-X9M3-4N8P-A2BQ"], "已处理清单记规范形")
eq(F.pendingCode(fromClipboard: "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ 更多字", handled: handled), nil, "处理过的口令还在剪贴板里：不再记")
eq(F.pendingCode(fromClipboard: "familiar 7kq2-x9m3-4n8p-a2bq", handled: handled), nil, "写法不同也认得是同一个")
eq(F.pendingCode(fromClipboard: "FAMILIAR-ABCD-EFGH-JKMN-PQRS", handled: handled), "FAMILIAR-ABCD-EFGH-JKMN-PQRS", "别的口令照常记")
eq(F.handledCodes(handled, adding: "FAMILIAR-ABCD-EFGH-JKMN-PQRS"), ["FAMILIAR-ABCD-EFGH-JKMN-PQRS", "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ"], "最新的在前")
eq(F.handledCodes(["FAMILIAR-ABCD-EFGH-JKMN-PQRS", "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ"], adding: "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ"), ["FAMILIAR-7KQ2-X9M3-4N8P-A2BQ", "FAMILIAR-ABCD-EFGH-JKMN-PQRS"], "重复的挪到最前，不多一条")
eq(F.handledCodes(handled, adding: nil), handled, "没带口令原样返回")
eq(F.handledCodes(handled, adding: "不是口令"), handled, "不是口令原样返回")
eq(F.handledCodes((0..<50).map { "X\($0)" }, adding: "FAMILIAR-ABCD-EFGH-JKMN-PQRS").count, 50, "最多 50 条")
eq(F.handledCodes((0..<50).map { "X\($0)" }, adding: "FAMILIAR-ABCD-EFGH-JKMN-PQRS").last, "X48", "挤掉最旧的")

eq(F.code(fromLink: URL(string: "familiar://share?code=FAMILIAR-7KQ2-X9M3-4N8P-A2BQ")!), "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ", "familiar:// 链接")
eq(F.code(fromLink: URL(string: "familiar://share?code=familiar-7kq2-x9m3-4n8p-a2bo")!), "FAMILIAR-7KQ2-X9M3-4N8P-A2B0", "familiar:// 链接规范化")
eq(F.code(fromLink: URL(string: "https://familiar.yoliyoli.uk/s#FAMILIAR-7KQ2-X9M3-4N8P-A2BQ")!), "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ", "口令页链接 # 后")
eq(F.code(fromLink: URL(string: "https://familiar.yoliyoli.uk/s#FAMILIAR-%E2%80%A6")!), nil, "占位符 FAMILIAR-… 不是口令")
eq(F.code(fromLink: URL(string: "file:///tmp/FAMILIAR-7KQ2-X9M3-4N8P-A2BQ")!), nil, "别的协议不认")
eq(F.code(fromLink: URL(string: "familiar://share?code=abc")!), nil, "口令格式不对返回 nil（调用方弹框提示，0.3.7 B6）")
eq(F.code(fromLink: URL(string: "familiar://share?code=FAMILIAR-TEST-0000")!), nil, "口令位数不够返回 nil")
eq(F.code(fromLink: URL(string: "familiar://share")!), nil, "没带 code 返回 nil")
eq(F.code(fromLink: URL(string: "familiar://share?code=FAMILIAR-7KQ2-X9M3-4N8P-A2BQ-XXXX")!), "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ", "多出来的尾巴只取前 16 位")
// 分享人署名（口令页 #FAMILIAR-…&from=<昵称>、familiar://share?code=…&from=…）：带给页面「<署名> 送了你算力」
eq(F.sharer(in: "https://familiar.yoliyoli.uk/s#FAMILIAR-7KQ2-X9M3-4N8P-A2BQ&from=%E5%B0%8F%E5%AE%87"), "小宇", "口令页链接里的署名，% 解码")
eq(F.sharer(in: "familiar://share?code=FAMILIAR-7KQ2-X9M3-4N8P-A2BQ&from=Yoli"), "Yoli", "familiar:// 链接里的署名")
eq(F.sharer(in: "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ&from=%3Cb%3EX%3C%2Fb%3E"), "bX/b", "去尖括号")
eq(F.sharer(in: "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ"), nil, "没署名")
eq(F.sharer(in: "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ&from=" + String(repeating: "a", count: 30)), String(repeating: "a", count: 20), "最多 20 字")
eq(F.withSharer("FAMILIAR-7KQ2-X9M3-4N8P-A2BQ", "小宇"), "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ&from=%E5%B0%8F%E5%AE%87", "交给页面：口令&from=署名")
eq(F.withSharer("FAMILIAR-7KQ2-X9M3-4N8P-A2BQ", nil), "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ", "没署名只给口令")
eq(F.normalizeCode(F.shareCode(in: F.withSharer("FAMILIAR-7KQ2-X9M3-4N8P-A2BQ", "Yoli"))!), "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ", "带署名后口令照样认得")
// 连字符变体与历史前缀（7 端同一份字符类）：屏幕 / 转发文本里的连字符常常不是 ASCII ——
// U+2011 NON-BREAKING HYPHEN（旧版网页 keepCodeText 的产物）与全角 U+FF0D 都要折掉；
// 历史前缀（FirstOpen.historicPrefixes）也认，出口一律规范化成当前前缀 FAMILIAR-…；em dash（U+2014）与全角斜杠（U+FF0F）不是连字符，不折。
let oldPrefix = F.historicPrefixes[0]  // 唯一真源是 core/src/pam/data/pre_rename_identity.json；本端把那几个前缀导出成常量
let inviteText = "老王送了你 10M 的算力：FAMILIAR\u{2011}E8NV\u{2011}PH5G\u{2011}R4XP\u{2011}2HH6 ，打开 Familiar 粘贴就能用"
eq(F.shareCode(in: inviteText).map(F.normalizeCode), "FAMILIAR-E8NV-PH5G-R4XP-2HH6", "整段中文邀请里含 U+2011 的算力链接照样认得")
eq(F.shareCode(in: "FAMILIAR\u{FF0D}E8NV\u{FF0D}PH5G\u{FF0D}R4XP\u{FF0D}2HH6").map(F.normalizeCode), "FAMILIAR-E8NV-PH5G-R4XP-2HH6", "全角 － 分隔的算力链接也认得")
eq(F.pendingCode(fromClipboard: "Hi，我送了你 10M 的额度：" + oldPrefix + "\u{2011}E8NV\u{2011}PH5G\u{2011}R4XP\u{2011}2HH6 快点在 Familiar 里用吧"), "FAMILIAR-E8NV-PH5G-R4XP-2HH6", "历史前缀 + U+2011：认出来并规范化成 FAMILIAR-…")
eq(F.code(fromLink: URL(string: "familiar://share?code=" + oldPrefix + "-E8NV-PH5G-R4XP-2HH6")!), "FAMILIAR-E8NV-PH5G-R4XP-2HH6", "旧前缀的 familiar:// 链接照样能用")
eq(F.pendingCode(fromClipboard: oldPrefix + "-E8NV-PH5G-R4XP"), nil, "前缀宽容不等于本体宽容：旧前缀 + 不够位数不认")
eq(F.pendingCode(fromClipboard: oldPrefix + "-E8NV-PH5G-R4XP-2HH6"), "FAMILIAR-E8NV-PH5G-R4XP-2HH6", "旧前缀的光口令也认，出口规范化成 FAMILIAR-…")
eq(F.shareCode(in: "FAMILIAR\u{2014}E8NV\u{2014}PH5G\u{2014}R4XP\u{2014}2HH6"), nil, "em dash 是破折号不是连字符，不认")
eq(F.shareCode(in: "FAMILIAR\u{FF0F}E8NV\u{FF0F}PH5G\u{FF0F}R4XP\u{FF0F}2HH6"), nil, "全角斜杠不折，不认")
eq(F.looksLikeBrokenCode(oldPrefix + "-FAKE-TEST-0000"), true, "旧前缀没写全的也算「像算力链接」")
// A10：剪贴板只扫前 4096 字时，长转发文本里的口令在后半段就漏识别（现在扫到 32768 字）
let longText = String(repeating: "转发的话。", count: 1200) + " FAMILIAR-ABCD-EFGH-JKMN-PQRS"
eq(longText.count > 5000, true, "长文本本身超过 4096 字（用例前提）")
eq(F.shareCode(in: longText).map(F.normalizeCode), "FAMILIAR-ABCD-EFGH-JKMN-PQRS", "很长的一段转发文字里口令在后半段也认得出")
// 加入链接 familiar://join#<base64url(JSON)>（pam pair 打出来的）
func link(_ o: [String: Any]) -> String {
    let d = try! JSONSerialization.data(withJSONObject: o)
    return "familiar://join#" + d.base64EncodedString().replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "")
}
let pub = Data(repeating: 7, count: 32).base64EncodedString().replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "")
let good = link(["v": 1, "t": "PT", "k": pub, "h": "abcdefghijklmnop", "r": [["url": "http://192.168.1.8:18820/", "kind": "lan"], ["url": "https://relay.example/h/abcdefghijklmnop", "kind": "relay"]]])
let j = F.parseJoin("在服务器上打出来的：" + good + " 30 分钟内有效")
eq(j?.token, "PT", "加入链接：夹在一段话里也认")
eq(j?.roster, [F.Join.Addr(url: "http://192.168.1.8:18820", kind: "lan"), F.Join.Addr(url: "https://relay.example/h/abcdefghijklmnop", kind: "relay")], "名册去末尾斜杠、保留类型")
eq(j?.hostId, "abcdefghijklmnop", "host_id")
let pastedText = "在服务器上打出来的：" + good + " 30 分钟内有效"
eq(F.joinLinkRange(in: pastedText).map { String(pastedText[$0]) }, good, "粘贴加入链接：只取链接那一段")
eq(F.joinLinkRange(in: "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ").map { String("FAMILIAR-7KQ2-X9M3-4N8P-A2BQ"[$0]) }, nil, "粘贴口令不当成加入链接")
eq(F.parseJoin(link(["v": 2, "t": "PT", "k": pub, "r": [["url": "http://a"]]])), nil, "版本不是 1 不认")
eq(F.parseJoin(link(["v": 1, "t": "", "k": pub, "r": [["url": "http://a"]]])), nil, "没令牌不认")
eq(F.parseJoin(link(["v": 1, "t": "PT", "k": "AAAA", "r": [["url": "http://a"]]])), nil, "core_pub 不是 32 字节不认")
eq(F.parseJoin(link(["v": 1, "t": "PT", "k": pub, "r": []])), nil, "名册空不认")
eq(F.parseJoin("familiar://join#!!!"), nil, "乱码不认")
eq(F.parseEntry(good), nil, "加入链接不当入口地址")
eq(F.entryHint(good), nil, "完整加入链接不提示（框下的那句话只在认不出时说）")
// 同源网页入口的写法（Core /v1/health 的 web_link、下载页给的链接）：https://<入口>#join=<同一个载荷>
let web = "https://relay.example/h/abcdefghijklmnop#join=" + good.components(separatedBy: "#").last!
eq(F.parseJoin(web)?.token, "PT", "https 加入链接：认出令牌")
eq(F.parseJoin(web)?.roster.count, 2, "https 加入链接：名册同 scheme 那条")
eq(F.parseEntry(web), nil, "https 加入链接不当入口地址")
let webInText = "打开这个：" + web + " 就行"
eq(F.joinLinkRange(in: webInText).map { String(webInText[$0]) }, web, "https 加入链接：夹在一段话里也只取链接那一段")
eq(F.joinPayload(web), good.components(separatedBy: "#").last, "https 加入链接：取出同一段载荷")
eq(F.parseJoin("https://relay.example/h/abcdefghijklmnop#join=!!!"), nil, "https 加入链接：乱码不认")
eq(F.parseJoin("https://relay.example/h/abcdefghijklmnop"), nil, "没有 #join= 的普通地址不是加入链接")
if let j {
    let s = F.joinSession(auth: ["access_token": "AT", "refresh_token": "RT", "roster": [["core_id": "c", "url": "http://10.0.0.2:18820", "priority": 0], ["core_id": "c", "url": "http://192.168.1.8:18820", "priority": 0], ["core_id": "c", "url": "http://127.0.0.1:18821", "priority": 0], ["core_id": "c", "url": "http://localhost:18821", "priority": 0]]], join: j, worked: 1)
    let r = s["roster"] as? [[String: Any]] ?? []
    eq(r.map { $0["url"] as? String ?? "" }, ["http://192.168.1.8:18820", "https://relay.example/h/abcdefghijklmnop", "http://10.0.0.2:18820"], "会话名册：链接里的在前，Core 报的去重补在后，服务器的回环地址不要")
    eq(r.map { $0["priority"] as? Int ?? 99 }, [0, -1, 0], "连上的那条最优先")
    eq(s["core_pub"] as? String, pub, "auth 没带 core_pub 用链接里的")
    eq(s["access_token"] as? String, "AT", "令牌原样")
}

// ── 加入链接载荷里可选的 `s`（算力链接，契约 CONTRACT-1plusn §3.1）：有它就在配对成功后自动接上算力，用户只贴这一条 ──
//    老端忽略未知键，缺 s 时行为与今天完全一致（向后兼容）；s 认不出（抄错 / 截断）就当没带，绝不让一条坏码挡住加入
let withS = link(["v": 1, "t": "PT", "k": pub, "h": "abcdefghijklmnop", "s": "familiar-7kq2 x9m3 4n8p a2bq",
                  "r": [["url": "http://192.168.1.8:18820", "kind": "lan"]]])
eq(F.parseJoin(withS)?.shareCode, "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ", "载荷带 s：解析成规范形算力链接")
eq(F.parseJoin(withS)?.token, "PT", "载荷带 s：令牌照旧")
eq(F.parseJoin(withS)?.roster.count, 1, "载荷带 s：名册不受影响")
eq(F.parseJoin(withS)?.hostId, "abcdefghijklmnop", "载荷带 s：host_id 照旧")
eq(F.parseJoin(link(["v": 1, "t": "PT", "k": pub, "r": [["url": "http://a"]]]))?.shareCode, nil, "没带 s：向后兼容")
eq(F.parseJoin(link(["v": 1, "t": "PT", "k": pub, "s": "", "r": [["url": "http://a"]]]))?.shareCode, nil, "s 是空串：当没带")
eq(F.parseJoin(link(["v": 1, "t": "PT", "k": pub, "s": "FAMILIAR-FAKE-TEST-0000", "r": [["url": "http://a"]]]))?.shareCode, nil, "s 认不出（抄错）：当没带，不影响加入")
eq(F.parseJoin(link(["v": 1, "t": "PT", "k": pub, "s": "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ&from=%E5%B0%8F%E5%AE%87", "r": [["url": "http://a"]]]))?.shareCode, "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ", "s 带署名：只取链接那段")
eq(F.parseJoin(link(["v": 1, "t": "PT", "k": pub, "s": 42, "r": [["url": "http://a"]]]))?.shareCode, nil, "s 不是字符串：当没带")
eq(F.joinSession(auth: ["access_token": "AT"], join: F.parseJoin(withS)!, worked: 0)["roster"] as? [[String: Any]] != nil, true, "带 s 的会话名册照旧")

// ── 首屏只有一个粘贴口（点开「连接我已有的 Agent Computer」才出现）：贴进来的是什么，只由 pasteKind 一处判断 ──
//    误粘算力链接 → 一键转本机装；误粘 sk-… API Key → 先装本机再填 Key；都算「贴错东西要有解释」，不再默默吞掉
func kindName(_ k: FirstOpen.PasteKind?) -> String {
    switch k {
    case .none: return "empty"
    case .join?: return "join"
    case .shareCode?: return "shareCode"
    case .apiKey?: return "apiKey"
    case .entry?: return "entry"
    case .brokenCode?: return "brokenCode"
    case .brokenLink?: return "brokenLink"
    }
}
eq(kindName(F.pasteKind("")), "empty", "空着不分类")
eq(kindName(F.pasteKind("   \n")), "empty", "只有空白也不分类")
eq(kindName(F.pasteKind(good)), "join", "加入链接（familiar://join#…）")
eq(kindName(F.pasteKind(web)), "join", "加入链接（https://…#join=…）")
eq(kindName(F.pasteKind("我把算力分享给你了：familiar-7kq2 x9m3 4n8p a2bq 打开 Familiar")), "shareCode", "夹在话里的算力链接也认成算力链接")
eq(kindName(F.pasteKind("FAMILIAR-7KQ2-X9M3-4N8P-A2BQ")), "shareCode", "算力链接：不是加入链接，提示转本机装")
eq(kindName(F.pasteKind("sk-ant-api03-abcdefghijklmnop")), "apiKey", "API Key（sk-ant-…）：先装本机再填 Key")
eq(kindName(F.pasteKind("sk-proj-1234567890abcdef")), "apiKey", "API Key（sk-proj-…）：同样拦下")
eq(kindName(F.pasteKind("我的 key 是 sk-1234567890abcdef 别外传")), "apiKey", "夹在话里的 API Key")
eq(kindName(F.pasteKind("http://192.168.1.8:18820")), "entry", "入口地址：存成自选入口")
eq(kindName(F.pasteKind("https://relay.example/h/abcdefghijklmnop")), "entry", "中继入口地址")
eq(kindName(F.pasteKind("FAMILIAR-FAKE-TEST-0000")), "brokenCode", "没写全的算力链接")
eq(kindName(F.pasteKind("随便写点什么 不是链接")), "brokenLink", "其余认不出的文字")
// API Key 也长得像主机名：分类顺序必须先认 Key，否则会被改写成 http://sk-… 拿去连
eq(kindName(F.pasteKind("sk-ant-api03-abcdefghijklmnop")) != "entry", true, "API Key 不会被当成入口地址")
eq(F.apiKey(in: "sk-ant-api03-abcdefghijklmnop"), "sk-ant-api03-abcdefghijklmnop", "取出 API Key")
eq(F.apiKey(in: "前前后后 sk-1234567890abcdef 还有字"), "sk-1234567890abcdef", "夹在文字里也取得到")
eq(F.apiKey(in: nil), nil, "没有文字")
eq(F.apiKey(in: "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ"), nil, "算力链接不是 API Key")
eq(F.apiKey(in: "sk-ant"), nil, "太短的 sk- 不当 Key（长 ≥ 8 才算）")

// 误粘之后的收尾（FirstOpen.pasteAction）：算力链接 / API Key 要清空输入框，但纠偏提示必须留住——
// 视图里「程序清空输入框」和「用户改字」都走同一个 onChange，曾经把刚设好的提示（连同 API Key 那条的按钮）一起抹掉
eq(F.pasteAction(F.PasteKind.apiKey).clearsInput, true, "误粘 API Key：清空输入框")
eq(kindName(F.pasteAction(F.PasteKind.apiKey).advice), "apiKey", "误粘 API Key：留下纠偏提示（按钮靠它显示）")
eq(F.pasteAction(F.PasteKind.apiKey).message?.isEmpty, false, "误粘 API Key：提示句非空")
eq(F.pasteAction(F.PasteKind.shareCode).clearsInput, true, "误粘算力链接：清空输入框")
eq(kindName(F.pasteAction(F.PasteKind.shareCode).advice), "shareCode", "误粘算力链接：留下纠偏提示")
eq(F.pasteAction(F.PasteKind.shareCode).message?.isEmpty, false, "误粘算力链接：提示句非空")
eq(F.pasteAction(F.PasteKind.join).clearsInput, false, "加入链接：不清框（加入成功就换页）")
eq(F.pasteAction(F.PasteKind.join).advice, nil, "加入链接：不留纠偏提示")
eq(F.pasteAction(F.PasteKind.entry).clearsInput, false, "入口地址：不清框")
eq(F.pasteAction(F.PasteKind.entry).advice, nil, "入口地址：不留纠偏提示")
eq(F.pasteAction(F.PasteKind.brokenCode).advice, nil, "没写全的算力链接：不留纠偏提示（由 hint 说）")
eq(F.pasteAction(F.PasteKind.brokenLink).clearsInput, false, "认不出的文字：不清框")

// 「不用这条算力」= 拒绝这条码：记进已处理清单后，剪贴板里还留着同一条也不再自动入待兑换（首屏 / 启动读剪贴板 / 壳的
// clipboard.share_code 桥三处同一判据）。只清 Store.pendingShareCode 不够——装好的页面会经桥把同一条再读一遍
let rejected = F.handledCodes([], rejecting: "familiar-7kq2 x9m3 4n8p a2bq")
eq(rejected, ["FAMILIAR-7KQ2-X9M3-4N8P-A2BQ"], "拒绝：记成规范形")
eq(F.pendingCode(fromClipboard: "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ 谢谢", handled: rejected), nil, "拒绝过：剪贴板里还留着也不再记成待兑换")
eq(F.pendingCode(fromClipboard: "familiar 7kq2-x9m3-4n8p-a2bq", handled: rejected), nil, "拒绝过：写法不同也认得是同一条")
eq(F.pendingCode(fromClipboard: "FAMILIAR-ABCD-EFGH-JKMN-PQRS", handled: rejected), "FAMILIAR-ABCD-EFGH-JKMN-PQRS", "拒绝的只是那一条，别的码照记")
eq(F.handledCodes([], rejecting: nil), [], "没有码时清单不变")
eq(F.handledCodes(F.handledCodes([], rejecting: "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ"), rejecting: "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ"), ["FAMILIAR-7KQ2-X9M3-4N8P-A2BQ"], "同一条拒绝两次不多一条")

// 换核（设置 ›「用我自己的 Familiar」/ 被移除页换核）后要不要把上一次问过的码重新记成待兑换（FirstOpen.requeueAfterCoreSwitch）：
// 拒绝过的不再弹（换核不是「改变主意」），其余照旧；换了一条新码 / 重新粘贴同一条都不受拒绝清单拦
let A = "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ", B = "FAMILIAR-ABCD-EFGH-JKMN-PQRS"
eq(F.requeueAfterCoreSwitch(handled: [A, B], rejected: []), A, "没拒绝过：换核后照旧重新问上一次那条")
eq(F.requeueAfterCoreSwitch(handled: [A, B], rejected: [A]), nil, "拒绝过的那条：换核后不再进待兑换队列、不弹确认")
eq(F.requeueAfterCoreSwitch(handled: [A, B], rejected: [B]), A, "拒绝的是别的码：照常问这一条")
eq(F.requeueAfterCoreSwitch(handled: [B], rejected: [A]), B, "换了一条新 code：照常进队列（旧码的拒绝不拦新码）")
eq(F.requeueAfterCoreSwitch(handled: [], rejected: [A]), nil, "没有问过的码：没什么可重问")
eq(F.requeueAfterCoreSwitch(handled: [A], rejected: F.handledCodes([A], removing: A)), A, "重新粘贴同一条（解除拒绝）之后：换核又可以问")

// ── 并发探路：先并发 GET /v1/health 选一条入口（LAN 优先），再用它做唯一一次带 pairing_token 的握手（plan Worker 5）──
let lanAddr = F.Join.Addr(url: "http://192.168.1.8:18820", kind: "lan")
let relayAddr = F.Join.Addr(url: "https://relay.example/h/abcdefghijklmnop", kind: "relay")
let publicAddr = F.Join.Addr(url: "https://familiar.example.com", kind: nil)
func probe(_ url: String, _ kind: String?, _ up: Bool, _ ms: Int) -> F.LineProbe { F.LineProbe(url: url, kind: kind, up: up, ms: ms) }

// 探路上限与 CoreHTTP.health 同一个口径：明文 http / 局域网 3 s，https（可能经 Cloudflare）8 s
eq(F.probeLimit(lanAddr.url), 3, "http 入口探路上限 3 秒")
eq(F.probeLimit(relayAddr.url), 8, "https 入口（中继 / 公网）探路上限 8 秒")

// 1) 混合 LAN + Relay 名册：并发了，但优先走 LAN（中继探得再快也不用）
eq(F.pickLine([probe(lanAddr.url, "lan", true, 40), probe(relayAddr.url, "relay", true, 5)]), 0, "混合 LAN + Relay：两条都通但先走局域网（不按毫秒抢）")
eq(F.pickLine([probe(relayAddr.url, "relay", true, 5), probe(lanAddr.url, "lan", true, 40)]), 1, "名册把中继写在前面也照样先走局域网")
// 同档比耗时；一样快才回头看名册顺序
eq(F.pickLine([probe("http://10.0.0.2:18820", "lan", true, 90), probe(lanAddr.url, "lan", true, 12)]), 1, "两条局域网：取探得最快的那条")
eq(F.pickLine([probe("http://10.0.0.2:18820", "lan", true, 12), probe(lanAddr.url, "lan", true, 12)]), 0, "一样快：取名册里靠前的")
eq(F.pickLine([probe(relayAddr.url, "relay", true, 90), probe(publicAddr.url, nil, true, 900)]), 1, "公网入口能通就不走中继（中继长连接最易断）")

// 2) LAN 不可达：直接走剩下那条（探不通的那条到 3 s 上限就判死，不再死等它的 30 s 握手超时）
eq(F.pickLine([probe(lanAddr.url, "lan", false, 3000), probe(relayAddr.url, "relay", true, 180)]), 1, "局域网不可达：秒切中继")
eq(F.pickLine([probe(lanAddr.url, "lan", false, 3000), probe(publicAddr.url, nil, true, 200)]), 1, "局域网不可达：走公网入口（档位 1 先于中继）")
eq(F.pickLine([probe(lanAddr.url, "lan", false, 3000), probe(relayAddr.url, "relay", false, 8000)]), nil, "全不通：没有胜出入口")

// 3) 全不通：逐条诊断（开头一句结论 + 每行一条线路），不是一个笼统错误
let dead = [probe(lanAddr.url, "lan", false, 3000), probe(relayAddr.url, "relay", false, 8000)]
let d = F.diagnosis(dead)
eq(d.split(separator: "\n").count, 1 + dead.count + 1, "全不通：一句结论 + 每条线路一行 + 最后一句该查什么")
eq(dead.allSatisfy { d.contains($0.url) }, true, "逐条诊断里每条线路的地址都在")
eq(d.contains("3.0") && d.contains("8.0"), true, "逐条诊断说清各等了多久（3.0 秒 / 8.0 秒）")
eq(d.contains(F.lineLabel(kind: "lan")) && d.contains(F.lineLabel(kind: "relay")), true, "逐条诊断标出线路类型（局域网 / 中继）")
eq(d.contains("在外面也能连回电脑"), true, "全不通时最后给一句该查什么")
// 握手失败（探通了、拿去握手的是局域网）：把 Core 的稳定码带出来，其余线路照样逐条列
let dh = F.diagnosis([probe(lanAddr.url, "lan", true, 18), probe(relayAddr.url, "relay", false, 8000)], winner: 0, handshake: "unauthorized")
eq(dh.split(separator: "\n").count, 1 + 2, "握手失败：同样一句结论 + 每条线路一行")
eq(dh.contains("unauthorized"), true, "握手失败：把 Core 的码（unauthorized）带出来")
eq(dh.contains(lanAddr.url) && dh.contains(relayAddr.url), true, "握手失败：逐条线路仍在")
eq(dh.contains("18"), true, "握手失败：说清哪条探通了、探了多久")
// 诊断里的 index 越界 / kind 缺省不炸
eq(F.diagnosis(dead, winner: 9, handshake: "timeout").split(separator: "\n").count, 1 + 2 + 1, "winner 越界时退回「都连不上」那句")
eq(F.diagnosis([]).isEmpty, false, "空名册也给一句话，不返回空字符串")

// 4) 真并发 + 探路上限：局域网一直不回（3 s 上限判不通），中继 40 ms 就通 —— 整次探路按上限收口，不按 30 s 握手超时
let t0 = Date()
let probed = await F.probeRoster([lanAddr, relayAddr]) { url in
    if url.hasPrefix("https://") { try? await Task.sleep(nanoseconds: 40_000_000); return true }
    try? await Task.sleep(nanoseconds: 60_000_000_000)  // 局域网：永远不回（被取消即止）
    return false
}
let waited = Date().timeIntervalSince(t0)
eq(probed.map { $0.up }, [false, true], "并发探路：局域网到上限判不通，中继通")
eq(probed.map { $0.url }, [lanAddr.url, relayAddr.url], "并发探路：结果顺序同名册")
eq(F.pickLine(probed), 1, "并发探路：胜出的是中继，直接拿它握手")
eq(waited < 4.5, true, "探路在局域网的上限（3 s）内收口，不死等：实测 " + String(format: "%.2f", waited) + " s")
eq(probed[0].ms >= 2900 && probed[0].ms <= 3800, true, "局域网那条记的是它耗到上限的耗时：\(probed[0].ms) ms")
eq(probed[1].ms < 1000, true, "中继那条记的是真实耗时：\(probed[1].ms) ms")

// 5) 收口：局域网 20 ms 就通，https 中继要探满 8 s —— 已经在手的局域网不会被它拖住（收口时那条记「还没探完」）
let t1 = Date()
let fast = await F.probeRoster([lanAddr, relayAddr]) { url in
    if url.hasPrefix("https://") { try? await Task.sleep(nanoseconds: 60_000_000_000); return false }  // 中继：慢（会拖到 8 s）
    try? await Task.sleep(nanoseconds: 20_000_000); return true
}
let fastWaited = Date().timeIntervalSince(t1)
eq(fast.map { $0.up }, [true, nil], "收口：局域网通了就定，中继那条记「还没探完」")
eq(F.pickLine(fast), 0, "收口：胜出的是局域网")
eq(fastWaited < 1.0, true, "收口不等慢线路：实测 " + String(format: "%.2f", fastWaited) + " s（中继要 8 s）")
eq(F.diagnosis(fast, winner: 0, handshake: "timeout").split(separator: "\n").count, 1 + 2, "收口后握手失败：逐条诊断仍每条一行（含没探完那条）")
eq(F.diagnosis(fast, winner: 0, handshake: "timeout").contains(relayAddr.url), true, "收口后握手失败：没探完那条也列出来")

// 6) 握手失败后顺延下一条线路（plan：与 ClaimLogin 注释里「继续试下一条」一致）：首选回 too_many（Core 回过话、令牌没被消费）
//    → 换次优那条再试一次，成功就成功。以前 too_many 一响整次加入就结束，同一局域网里第一条入口忙就挡住第二条
let three = [probe(relayAddr.url, "relay", true, 30), probe(lanAddr.url, "lan", true, 40), probe(publicAddr.url, nil, true, 10)]
let order = F.rankedLines(three)
eq(order, [1, 2, 0], "顺延顺序：局域网 → 公网 → 中继，同档按耗时（不是名册顺序）")
eq(F.pickLine(three), order.first, "首选就是顺延顺序的第一条（两处规则同一份）")
eq(F.rankedLines([probe(lanAddr.url, "lan", false, 3000), probe(relayAddr.url, "relay", true, 20)]), [1], "探不通的不进顺延名单")
eq(F.rankedLines([F.LineProbe]()).isEmpty, true, "空名册没有可顺延的线路")

// 顺延的条件是「Core 有没有可能已经消费掉 pairing_token」：network / 非终态 refused 可以，timeout / bad_response / 终态不行
eq(F.retryableHandshake("too_many", terminal: false), true, "too_many：Core 回过话但没消费令牌，换下一条线路再来")
eq(F.retryableHandshake("bad_request", terminal: false), true, "bad_request：同上，只是这条入口不认这版参数")
eq(F.retryableHandshake("some_future_code", terminal: false), true, "将来新加的码：不在终态白名单就还能换线路")
eq(F.retryableHandshake("network", terminal: false), true, "连不上：令牌根本没到 Core")
eq(F.retryableHandshake("timeout", terminal: false), false, "超时：Core 可能已经收下令牌，再试只会变成「已用过」")
eq(F.retryableHandshake("bad_response", terminal: false), false, "帧不对：重试同样的握手结果一样")
eq(F.retryableHandshake("unauthorized", terminal: true), false, "终态（unauthorized）：Core 已经给这次加入定了性")
eq(F.retryableHandshake("node_taken", terminal: true), false, "终态（node_taken）：换线路也是同一句答复")

// 真走一遍顺延（模拟每条线路的握手结果，不联网）：首选线路回 too_many → 次优那条成功
var attempts: [String] = []
for (n, i) in order.enumerated() {
    attempts.append(three[i].url)
    let code = i == 1 ? "too_many" : ""   // 首选（局域网）回 too_many，次优（公网）成功
    if code.isEmpty { break }
    guard n == 0, order.count > 1, F.retryableHandshake(code, terminal: false) else { break }
}
eq(attempts, [lanAddr.url, publicAddr.url], "首选 too_many → 顺延次优那条，成功即止（只多烧一次握手，不遍历整份名册）")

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
swiftc -O ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/main.swift" Sources/PamMac/FirstOpen.swift) "$OUT/main.swift"
"$OUT/run"
