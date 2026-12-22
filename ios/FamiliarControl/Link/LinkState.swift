// 接通这一层的状态机：把看到的事实（配对文件、回环 VPN、镜像、launcher 报的错、自动化层报的情况）
// 归成「现在能不能操控、不能的话差哪一步」。平台无关，Mac 上单测（ios/FamiliarControl/Link/Tests/run.sh）。
import Foundation

/// 用户要走的一步。顺序就是新用户的顺序；`evaluate` 回第一条没过的。
enum LinkStep: String, Codable, CaseIterable {
    /// iOS 低于 17.4：挂不了镜像
    case unsupported
    /// 设置 › 隐私与安全性 › 开发者模式（App 能打开就说明已开；只在手机明说关着时出现）
    case developerMode
    /// 设置 › 通用 › VPN 与设备管理 › 信任开发者（App 能打开就说明已信任；只出现在首次准备清单里）
    case trustDeveloper
    /// 没有配对文件，或手机不认它了
    case pairing
    /// 本机连接（回环 VPN）没开，或开了连不上手机自己
    case loopback
    /// 开发者磁盘镜像：没下载 / 下载中 / 没挂上（开机后要联网挂一次）
    case diskImage
    /// 设置 › 开发者 › 启用 UI 自动化
    case uiAutomation
    /// 开机后第一次操作要在手机上输一次锁屏密码
    case passcode
    case ready
}

enum PairingFact: Equatable {
    case missing
    /// lockdown（:62078）或 RemotePairing（:49152）
    case present(PairingKind)
    /// 手机不认这个配对文件了（launcher 报 pairing）
    case rejected
}

enum TunnelFact: Equatable {
    case off, connecting, connected
    /// 用户在系统弹窗里没允许，或签名里没有 NetworkExtension
    case denied
    /// 模拟器 / 没有内嵌扩展
    case unavailable
}

enum ImageFilesFact: Equatable {
    case missing
    /// 0...1；不知道总大小时 nil
    case downloading(Double?)
    case ready
    /// 所有下载源都试过了
    case failed
}

/// 自动化层（ios-ctl-core）报来的情况，按开机分开记。
enum AutomationFact: Equatable {
    case unknown
    /// 设置 › 开发者 › 启用 UI 自动化 没开
    case uiAutomationOff
    /// 在等用户在手机上输锁屏密码
    case waitingForPasscode
    /// 用户在密码框点了取消
    case passcodeDeclined
    /// 这次开机已经开过自动化模式
    case ready
}

struct LinkFacts: Equatable {
    /// iOS 版本，如 (18, 2)
    var os: (major: Int, minor: Int) = (0, 0)
    /// 这次开机的标识（sysctl kern.boottime）；镜像和锁屏密码都是每次开机一次
    var bootID: String = ""
    var pairing: PairingFact = .missing
    var tunnel: TunnelFact = .off
    var imageFiles: ImageFilesFact = .missing
    /// 上次确认挂好时的开机标识；和 bootID 一样才算挂着
    var mountedBootID: String?
    var mounting = false
    /// launcher 最近一次失败的 code（device.rs / ddi.rs / supervisor.rs 的 Failure.code），成功后清掉
    var launcherCode: String?
    var automation: AutomationFact = .unknown
    /// automation 是哪次开机报的；换了开机就当 unknown
    var automationBootID: String?

    static func == (a: LinkFacts, b: LinkFacts) -> Bool {
        a.os == b.os && a.bootID == b.bootID && a.pairing == b.pairing && a.tunnel == b.tunnel
            && a.imageFiles == b.imageFiles && a.mountedBootID == b.mountedBootID && a.mounting == b.mounting
            && a.launcherCode == b.launcherCode && a.automation == b.automation && a.automationBootID == b.automationBootID
    }

    var mountedThisBoot: Bool { !bootID.isEmpty && mountedBootID == bootID }
    var automationThisBoot: AutomationFact { automationBootID == bootID ? automation : .unknown }
}

/// 给 ios-ctl-node 的答复：现在能不能操控，不能的话差哪一步、跟用户怎么说、去哪里点。
struct LinkReadiness: Codable, Equatable {
    /// 现在可以操控
    var ready: Bool
    var step: LinkStep
    /// 更细的原因（见 README 的表），没有就 nil
    var reason: String?
    /// 给用户看的一句话（第一人称，当前语言）
    var say: String
    /// 用户要亲手去做的地方（如「设置 › 开发者 › 启用 UI 自动化」），没有就 nil
    var whereToGo: String?
    /// 能直接跳的设置页（App-prefs: 链接），没有就 nil
    var settingsURL: String?
    /// 我自己能接着做（下载、挂镜像、重连），不用用户动手
    var selfHealing: Bool
    /// 这次开机还没输过锁屏密码：第一次操作时手机会要密码
    var passcodeNeededOnFirstUse: Bool

    /// 报给 Core（node.register）的名字，ios-ctl-node 定的：ready / unpaired / developer_off / not_running / no_image；
    /// 自动化层那两步是 automation_off / passcode，系统太老是 unsupported。
    var nodeState: String {
        switch step {
        case .ready: "ready"
        case .pairing: "unpaired"
        case .developerMode, .trustDeveloper: "developer_off"
        case .loopback: "not_running"
        case .diskImage: "no_image"
        case .uiAutomation: "automation_off"
        case .passcode: "passcode"
        case .unsupported: "unsupported"
        }
    }
}

enum LinkState {
    static let minOS = (major: 17, minor: 4)

    /// 第一条没过的步骤和原因。
    static func step(_ f: LinkFacts) -> (LinkStep, String?) {
        if f.os.major > 0, f.os.major < minOS.major || (f.os.major == minOS.major && f.os.minor < minOS.minor) {
            return (.unsupported, "ios_too_old")
        }
        if f.launcherCode == "ios_too_old" { return (.unsupported, "ios_too_old") }
        if f.launcherCode == "developer_mode" { return (.developerMode, nil) }
        switch f.pairing {
        case .missing: return (.pairing, "missing")
        case .rejected: return (.pairing, "rejected")
        case .present: break
        }
        if f.launcherCode == "pairing" { return (.pairing, "rejected") }
        // 镜像这次开机挂好了：之后不再需要回环 VPN
        if !f.mountedThisBoot {
            switch f.tunnel {
            case .unavailable: return (.loopback, "unavailable")
            case .denied: return (.loopback, "denied")
            case .off: return (.loopback, "off")
            case .connecting: return (.loopback, "connecting")
            case .connected: break
            }
            switch f.launcherCode {
            case "loopback", "handshake", "unreachable": return (.loopback, f.launcherCode)
            default: break
            }
            switch f.imageFiles {
            case .missing: return (.diskImage, "download")
            case .downloading: return (.diskImage, "downloading")
            case .failed: return (.diskImage, "download_failed")
            case .ready: break
            }
            switch f.launcherCode {
            case "network", "ddi_timeout": return (.diskImage, "network")
            case "ddi_refused": return (.diskImage, "refused")
            case "ddi_bad": return (.diskImage, "bad")
            case "no_cryptexd": return (.developerMode, "unknown")
            default: break
            }
            return (.diskImage, f.mounting ? "mounting" : "mount")
        }
        switch f.automationThisBoot {
        case .uiAutomationOff: return (.uiAutomation, nil)
        case .waitingForPasscode: return (.passcode, "waiting")
        case .passcodeDeclined: return (.passcode, "declined")
        case .unknown, .ready: return (.ready, nil)
        }
    }

    static func evaluate(_ f: LinkFacts, lang: LinkLang = .current) -> LinkReadiness {
        let (step, reason) = step(f)
        let copy = LinkCopy.say(step, reason: reason, lang: lang)
        let selfHealing: Bool = {
            switch (step, reason) {
            case (.diskImage, "downloading"), (.diskImage, "mounting"), (.diskImage, "mount"), (.diskImage, "bad"),
                 (.loopback, "connecting"), (.loopback, "off"): return true
            default: return false
            }
        }()
        return LinkReadiness(
            ready: step == .ready, step: step, reason: reason, say: copy.say, whereToGo: copy.whereToGo,
            settingsURL: LinkCopy.settingsURL(step), selfHealing: selfHealing,
            passcodeNeededOnFirstUse: step == .ready && f.automationThisBoot == .unknown)
    }
}
