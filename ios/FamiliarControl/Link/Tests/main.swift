// 接通层纯逻辑单测：状态机、文案、配对文件识别、镜像校验和续传换源、回环包对调。
// swiftc 把这些源码和本文件编成一个 Mac 可执行文件跑，不联网、不要 Xcode。跑法：bash ios/FamiliarControl/Link/Tests/run.sh
import Foundation

var fails = 0
func eq<T: Equatable>(_ a: T, _ b: T, _ label: String) { if a == b { print("  ✓ \(label)") } else { print("  ✗ \(label)：\(a) ≠ \(b)"); fails += 1 } }
func ok(_ c: Bool, _ label: String) { eq(c, true, label) }

// MARK: 状态机

print("状态机")
func facts(_ edit: (inout LinkFacts) -> Void = { _ in }) -> LinkFacts {
    var f = LinkFacts()
    f.os = (18, 2); f.bootID = "boot-1"; f.pairing = .present(.lockdown); f.tunnel = .connected
    f.imageFiles = .ready; f.mountedBootID = "boot-1"; f.automation = .ready; f.automationBootID = "boot-1"
    edit(&f)
    return f
}
func step(_ f: LinkFacts) -> String { let (s, r) = LinkState.step(f); return r.map { "\(s.rawValue)/\($0)" } ?? s.rawValue }

eq(step(facts()), "ready", "都齐了就绪")
eq(LinkState.evaluate(facts()).ready, true, "就绪 ready=true")
eq(step(facts { $0.os = (17, 3) }), "unsupported/ios_too_old", "17.3 不支持")
eq(step(facts { $0.os = (17, 4) }), "ready", "17.4 支持")
eq(step(facts { $0.os = (16, 7) }), "unsupported/ios_too_old", "16 不支持")
eq(step(facts { $0.launcherCode = "ios_too_old" }), "unsupported/ios_too_old", "launcher 说系统太旧")
eq(step(facts { $0.launcherCode = "developer_mode" }), "developerMode", "手机说开发者模式关着")
eq(step(facts { $0.pairing = .missing }), "pairing/missing", "没配对文件")
eq(step(facts { $0.pairing = .rejected }), "pairing/rejected", "配对文件被拒")
eq(step(facts { $0.launcherCode = "pairing" }), "pairing/rejected", "launcher 报 pairing 当被拒")
eq(step(facts { $0.pairing = .missing; $0.launcherCode = "developer_mode" }), "developerMode", "开发者模式排在配对前面")

// 换了开机：镜像和锁屏密码都要重来
let rebooted = facts { $0.bootID = "boot-2" }
eq(step(rebooted), "diskImage/mount", "重启后要重新挂镜像")
eq(step(facts { $0.bootID = "boot-2"; $0.tunnel = .off }), "loopback/off", "重启后先要本机连接")
eq(step(facts { $0.bootID = "boot-2"; $0.tunnel = .denied }), "loopback/denied", "VPN 没允许")
eq(step(facts { $0.bootID = "boot-2"; $0.tunnel = .unavailable }), "loopback/unavailable", "包里没有扩展")
eq(step(facts { $0.bootID = "boot-2"; $0.tunnel = .connecting }), "loopback/connecting", "正在连")
eq(step(facts { $0.bootID = "boot-2"; $0.launcherCode = "loopback" }), "loopback/loopback", "连上 VPN 但到不了手机")
eq(step(facts { $0.bootID = "boot-2"; $0.launcherCode = "unreachable" }), "loopback/unreachable", "隧道后面断了")
eq(step(facts { $0.bootID = "boot-2"; $0.imageFiles = .missing }), "diskImage/download", "没下载镜像")
eq(step(facts { $0.bootID = "boot-2"; $0.imageFiles = .downloading(0.3) }), "diskImage/downloading", "下载中")
eq(step(facts { $0.bootID = "boot-2"; $0.imageFiles = .failed }), "diskImage/download_failed", "下载失败")
eq(step(facts { $0.bootID = "boot-2"; $0.launcherCode = "network" }), "diskImage/network", "挂镜像要联网")
eq(step(facts { $0.bootID = "boot-2"; $0.launcherCode = "ddi_timeout" }), "diskImage/network", "挂镜像超时当没网")
eq(step(facts { $0.bootID = "boot-2"; $0.launcherCode = "ddi_refused" }), "diskImage/refused", "苹果不给签")
eq(step(facts { $0.bootID = "boot-2"; $0.launcherCode = "ddi_bad" }), "diskImage/bad", "镜像坏了")
eq(step(facts { $0.bootID = "boot-2"; $0.launcherCode = "no_cryptexd" }), "developerMode/unknown", "没有 cryptexd 且说不清")
eq(step(facts { $0.bootID = "boot-2"; $0.mounting = true }), "diskImage/mounting", "正在挂")
// 这次开机挂好了：VPN 关了、文件删了都不影响
eq(step(facts { $0.tunnel = .off; $0.imageFiles = .missing; $0.launcherCode = "loopback" }), "ready", "挂好后不再要 VPN")
eq(step(facts { $0.automation = .uiAutomationOff }), "uiAutomation", "没开启用 UI 自动化")
eq(step(facts { $0.automation = .waitingForPasscode }), "passcode/waiting", "等输锁屏密码")
eq(step(facts { $0.automation = .passcodeDeclined }), "passcode/declined", "密码框被取消")
eq(step(facts { $0.automation = .uiAutomationOff; $0.automationBootID = "boot-0" }), "ready", "上次开机的自动化情况不算")
let fresh = LinkState.evaluate(facts { $0.automation = .unknown; $0.automationBootID = nil })
eq(fresh.ready, true, "这次开机还没开过自动化也算能操控")
eq(fresh.passcodeNeededOnFirstUse, true, "但要提示第一次会要锁屏密码")
eq(LinkState.evaluate(facts()).passcodeNeededOnFirstUse, false, "开过了不提示")
eq(LinkState.evaluate(rebooted).selfHealing, true, "重启后挂镜像我自己来")
eq(LinkState.evaluate(facts { $0.automation = .uiAutomationOff }).selfHealing, false, "UI 自动化要用户自己开")
eq(LinkState.evaluate(facts { $0.automation = .uiAutomationOff }).settingsURL, "App-prefs:DEVELOPER_SETTINGS", "UI 自动化给设置链接")
eq(LinkState.evaluate(facts { $0.pairing = .missing }).settingsURL, nil, "配对没有设置链接")
let blank = LinkState.evaluate(LinkFacts())
eq(blank.step, .pairing, "什么都没有时先要配对文件")

print("报给 Core 的名字")
eq(LinkState.evaluate(facts()).nodeState, "ready", "就绪 ready")
eq(blank.nodeState, "unpaired", "没配对 unpaired")
eq(LinkState.evaluate(facts { $0.launcherCode = "developer_mode" }).nodeState, "developer_off", "开发者模式 developer_off")
eq(LinkState.evaluate(facts { $0.bootID = "boot-2"; $0.tunnel = .denied }).nodeState, "not_running", "本机连接没起来 not_running")
eq(LinkState.evaluate(rebooted).nodeState, "no_image", "没挂 no_image")
eq(LinkState.evaluate(facts { $0.automation = .uiAutomationOff }).nodeState, "automation_off", "UI 自动化 automation_off")
eq(LinkState.evaluate(facts { $0.automation = .waitingForPasscode }).nodeState, "passcode", "锁屏密码 passcode")
eq(LinkState.evaluate(facts { $0.os = (17, 3) }).nodeState, "unsupported", "系统太老 unsupported")
let names = Set(LinkStep.allCases.map { s in LinkReadiness(ready: false, step: s, reason: nil, say: "", whereToGo: nil, settingsURL: nil, selfHealing: false, passcodeNeededOnFirstUse: false).nodeState })
eq(names.count, LinkStep.allCases.count - 1, "每一步都有名字（信任开发者和开发者模式同名）")

print("文案")
for lang in [LinkLang.zh, .en] {
    for s in LinkStep.allCases {
        for r in [nil, "missing", "rejected", "off", "denied", "unavailable", "connecting", "loopback", "download", "downloading",
                  "download_failed", "network", "refused", "bad", "mount", "mounting", "waiting", "declined", "unknown"] as [String?] {
            let line = LinkCopy.say(s, reason: r, lang: lang)
            if line.say.isEmpty { ok(false, "\(lang) \(s) \(r ?? "-") 有文案") }
            // 第一人称、不讲原理：不出现这些内部说法
            for word in ["DDI", "lockdown", "RemotePairing", "cryptexd", "TSS", "10.7.0.1", "launcher", "镜像", "回环", "隧道"] where line.say.contains(word) {
                ok(false, "\(lang) \(s) \(r ?? "-") 不出现「\(word)」")
            }
        }
        ok(!LinkCopy.title(s, lang: lang).isEmpty, "\(lang) \(s) 有标题")
    }
}
ok(LinkCopy.say(.uiAutomation, reason: nil, lang: .zh).whereToGo == "设置 › 开发者 › 启用 UI 自动化", "UI 自动化说去哪里点")
ok(LinkCopy.say(.diskImage, reason: "network", lang: .zh).say.contains("每次开机"), "联网挂镜像说清每次开机一次")
ok(LinkCopy.everyRestart(.zh).contains("锁屏密码") && LinkCopy.everyRestart(.zh).contains("联网"), "每次重启两件事都提到")
ok(LinkCopy.say(.ready, reason: nil, lang: .zh).say.hasPrefix("我"), "第一人称")

// MARK: 配对文件

print("配对文件")
func plist(_ dict: [String: Any]) -> Data { try! PropertyListSerialization.data(fromPropertyList: dict, format: .xml, options: 0) }
let cert = Data("-----BEGIN CERTIFICATE-----".utf8)
var lockdown: [String: Any] = ["DeviceCertificate": cert, "HostPrivateKey": cert, "HostCertificate": cert, "RootPrivateKey": cert,
                               "RootCertificate": cert, "SystemBUID": "B", "HostID": "H", "WiFiMACAddress": "aa:bb:cc:dd:ee:ff", "UDID": "00008110-000A"]
eq(try? LinkPairingFile.parse(plist(lockdown)), LinkPairingFile.Parsed(kind: .lockdown, udid: "00008110-000A"), "lockdown 配对记录")
lockdown["WiFiMACAddress"] = nil
eq(try? LinkPairingFile.parse(plist(lockdown)), nil, "缺 WiFiMACAddress 不认（idevice 要它）")
let rp: [String: Any] = ["public_key": Data(repeating: 1, count: 32), "private_key": Data(repeating: 2, count: 32), "identifier": "ID"]
eq(try? LinkPairingFile.parse(plist(rp)), LinkPairingFile.Parsed(kind: .remote, udid: nil), "RPPairing 文件")
do { _ = try LinkPairingFile.parse(Data("not a plist".utf8)); ok(false, "非 plist 抛错") } catch { eq(error as? LinkPairingFile.Problem, .notPlist, "非 plist 抛错") }
do { _ = try LinkPairingFile.parse(plist(["x": "y"])); ok(false, "别的 plist 抛错") } catch { eq(error as? LinkPairingFile.Problem, .unknownFormat, "别的 plist 抛错") }
do { _ = try LinkPairingFile.parse(Data(count: LinkPairingFile.maxBytes + 1)); ok(false, "太大抛错") } catch { eq(error as? LinkPairingFile.Problem, .tooLarge, "太大抛错") }

// MARK: 回环包对调（Poki LoopbackTests 的构造包）

print("回环包对调")
func hex(_ s: String) -> Data {
    var d = Data(); var i = s.startIndex
    while i < s.endIndex { let j = s.index(i, offsetBy: 2); d.append(UInt8(s[i..<j], radix: 16)!); i = j }
    return d
}
let tcp = [
    ("4500002800014000400626bf0a0700020a070001c350c00000000001000000005002ffff18800000",
     "4500002800014000400626bf0a0700010a070002c350c00000000001000000005002ffff18800000"),
    ("4500002800024000400626be0a0700020a070001c000c35000000002000000025012ffff186d0000",
     "4500002800024000400626be0a0700010a070002c000c35000000002000000025012ffff186d0000"),
    ("4500002c00034000400626b90a0700020a070001c350d6d800000003000000035018ffff25b00000706f6b69",
     "4500002c00034000400626b90a0700010a070002c350d6d800000003000000035018ffff25b00000706f6b69"),
]
for (i, (sent, back)) in tcp.enumerated() { eq(LoopbackPacket.reflect(hex(sent)), hex(back), "TCP 包 \(i + 1) 源和目的对调，端口、内容、校验和不变") }
let syn = hex(tcp[0].0)
var bad: [Data] = [Data(), syn.prefix(19), syn.prefix(39)]
for (offset, value) in [(0, 0x65), (0, 0x44), (2, 1), (3, 20), (6, 0x20), (7, 1), (9, 17), (15, 3), (19, 8), (32, 0x40), (32, 0xf0)] {
    var p = syn; p[offset] = UInt8(value); bad.append(p)
}
ok(bad.allSatisfy { LoopbackPacket.reflect($0) == nil }, "不是 10.7.0.2→10.7.0.1 的 TCP、分片、坏头都丢掉（\(bad.count) 个）")
// 对调后再对调不回来：回去的包是 10.7.0.1→10.7.0.2，不在接管范围
eq(LoopbackPacket.reflect(hex(tcp[0].1)), nil, "回程包不再对调")

await diskImageTests()

print(fails == 0 ? "全部通过" : "\(fails) 处失败")
exit(fails == 0 ? 0 : 1)
