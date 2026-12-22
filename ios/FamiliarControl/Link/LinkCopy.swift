// 引导页和 LinkReadiness.say 里给用户看的字：第一人称，只说现在差什么、去哪里点，不讲原理。
import Foundation

enum LinkLang: String, Codable {
    case zh, en
    static var current: LinkLang {
        (Locale.preferredLanguages.first ?? "zh").lowercased().hasPrefix("zh") ? .zh : .en
    }
}

enum LinkCopy {
    struct Line: Equatable { var say: String; var whereToGo: String? }

    static func say(_ step: LinkStep, reason: String?, lang: LinkLang) -> Line {
        lang == .zh ? zh(step, reason) : en(step, reason)
    }

    /// 步骤的短标题（引导页的一行）
    static func title(_ step: LinkStep, lang: LinkLang) -> String {
        switch (step, lang) {
        case (.unsupported, .zh): "系统版本"
        case (.unsupported, .en): "iOS version"
        case (.developerMode, .zh): "开发者模式"
        case (.developerMode, .en): "Developer Mode"
        case (.trustDeveloper, .zh): "信任开发者"
        case (.trustDeveloper, .en): "Trust the developer"
        case (.pairing, .zh): "配对文件"
        case (.pairing, .en): "Pairing file"
        case (.loopback, .zh): "本机连接"
        case (.loopback, .en): "Local connection"
        case (.diskImage, .zh): "接上这台手机"
        case (.diskImage, .en): "Connect to this iPhone"
        case (.uiAutomation, .zh): "启用 UI 自动化"
        case (.uiAutomation, .en): "Enable UI Automation"
        case (.passcode, .zh): "锁屏密码"
        case (.passcode, .en): "Passcode"
        case (.ready, .zh): "就绪"
        case (.ready, .en): "Ready"
        }
    }

    /// 开机后第一次操作前的提醒（LinkReadiness.passcodeNeededOnFirstUse）
    static func firstUseHint(_ lang: LinkLang) -> String {
        lang == .zh ? "开机后我第一次操作时，手机会要你输一次锁屏密码。"
            : "The first time I act after the iPhone restarts, it will ask you for your passcode once."
    }

    /// 每次开机后要做的两件事（引导页底部常驻一句）
    static func everyRestart(_ lang: LinkLang) -> String {
        lang == .zh ? "手机每次重启后，我需要联网一次重新接上，第一次操作时还要你输一次锁屏密码。"
            : "After each restart of this iPhone, I need the internet once to connect again, and you'll enter your passcode once the first time I act."
    }

    /// 能直接跳的设置页。App-prefs 链接只在侧载包里用；打不开时引导页退回打开「设置」。
    static func settingsURL(_ step: LinkStep) -> String? {
        switch step {
        case .developerMode: "App-prefs:Privacy&path=DEVELOPER_MODE"
        case .trustDeveloper: "App-prefs:General&path=ManagedConfigurationList"
        case .uiAutomation: "App-prefs:DEVELOPER_SETTINGS"
        case .unsupported: "App-prefs:General&path=SOFTWARE_UPDATE_LINK"
        default: nil
        }
    }

    private static func zh(_ step: LinkStep, _ reason: String?) -> Line {
        switch (step, reason) {
        case (.unsupported, _):
            return Line(say: "这台 iPhone 的系统版本太旧，我在上面替你操作不了。升级到 iOS 17.4 或更新的版本后再打开我。", whereToGo: "设置 › 通用 › 软件更新")
        case (.developerMode, "unknown"):
            return Line(say: "我接不上这台手机。请确认「开发者模式」已经打开，系统是 iOS 17.4 或更新的版本。", whereToGo: "设置 › 隐私与安全性 › 开发者模式")
        case (.developerMode, _):
            return Line(say: "需要你打开「开发者模式」。打开后手机会重启，重启后在弹出的提示里点「打开」。", whereToGo: "设置 › 隐私与安全性 › 开发者模式")
        case (.trustDeveloper, _):
            return Line(say: "需要你在手机上信任 Familiar 的开发者，我才能打开。", whereToGo: "设置 › 通用 › VPN 与设备管理")
        case (.pairing, "rejected"):
            return Line(say: "这台 iPhone 不再认我手上的配对文件了。请用数据线把手机连到 Mac，在 Mac 上重新做一次准备。", whereToGo: nil)
        case (.pairing, _):
            return Line(say: "我还没拿到这台 iPhone 的配对文件。用数据线把手机连到 Mac，在 Mac 上做一次准备就行；也可以把配对文件隔空投送到这台手机，用我打开。", whereToGo: nil)
        case (.loopback, "unavailable"):
            return Line(say: "这个安装包里少了本机连接，我接不上这台手机。请从下载页重新安装 Familiar 操控。", whereToGo: nil)
        case (.loopback, "denied"):
            return Line(say: "本机连接还没打开。点下面的按钮，系统问要不要添加 VPN 配置时选「允许」。", whereToGo: nil)
        case (.loopback, "connecting"):
            return Line(say: "我在打开本机连接，稍等一下。", whereToGo: nil)
        case (.loopback, "off"), (.loopback, nil):
            return Line(say: "我需要打开本机连接才能接上这台手机。点下面的按钮；第一次系统会问要不要添加 VPN 配置，选「允许」。", whereToGo: nil)
        case (.loopback, _):
            return Line(say: "本机连接开着，但我还是接不上这台手机。连上 Wi-Fi，把本机连接关掉再打开；还不行的话用数据线连上 Mac 重新做一次准备。", whereToGo: nil)
        case (.diskImage, "download"):
            return Line(say: "我要先从网上下载一个约 20 MB 的文件，连上网络我就自己下。", whereToGo: nil)
        case (.diskImage, "downloading"):
            return Line(say: "我在下载需要的文件，稍等一下。", whereToGo: nil)
        case (.diskImage, "download_failed"):
            return Line(say: "需要的文件我没下载下来。连上网络后点「重试」。", whereToGo: nil)
        case (.diskImage, "network"):
            return Line(say: "我需要联网一次才能接上这台手机，每次开机后都要一次。连上 Wi-Fi 或蜂窝网络，我会自己再试。", whereToGo: nil)
        case (.diskImage, "refused"):
            return Line(say: "这台手机的系统比我手上的文件新，我接不上。请更新 Familiar 操控后再试。", whereToGo: nil)
        case (.diskImage, "bad"):
            return Line(say: "需要的文件坏了，我重新下载一次。", whereToGo: nil)
        case (.diskImage, _):
            return Line(say: "我在接上这台手机，稍等一下。要联网，每次开机后都要一次。", whereToGo: nil)
        case (.uiAutomation, _):
            return Line(say: "需要你打开「启用 UI 自动化」，我才能在别的 App 里替你点和输入。", whereToGo: "设置 › 开发者 › 启用 UI 自动化")
        case (.passcode, "declined"):
            return Line(say: "刚才的锁屏密码框被取消了。需要你在手机上输一次锁屏密码，我才能开始。", whereToGo: nil)
        case (.passcode, _):
            return Line(say: "手机开机后我第一次操作，需要你在手机上输一次锁屏密码。", whereToGo: nil)
        case (.ready, _):
            return Line(say: "我可以在这台 iPhone 上替你操作了。", whereToGo: nil)
        }
    }

    private static func en(_ step: LinkStep, _ reason: String?) -> Line {
        switch (step, reason) {
        case (.unsupported, _):
            return Line(say: "This iPhone's iOS is too old for me to work on it. Update to iOS 17.4 or later, then open me again.", whereToGo: "Settings › General › Software Update")
        case (.developerMode, "unknown"):
            return Line(say: "I can't connect to this iPhone. Check that Developer Mode is on and that iOS is 17.4 or later.", whereToGo: "Settings › Privacy & Security › Developer Mode")
        case (.developerMode, _):
            return Line(say: "Please turn on Developer Mode. The iPhone restarts; after that, tap Turn On in the prompt.", whereToGo: "Settings › Privacy & Security › Developer Mode")
        case (.trustDeveloper, _):
            return Line(say: "Please trust Familiar's developer on this iPhone so I can open.", whereToGo: "Settings › General › VPN & Device Management")
        case (.pairing, "rejected"):
            return Line(say: "This iPhone no longer accepts my pairing file. Connect it to your Mac with a cable and run the setup on the Mac again.", whereToGo: nil)
        case (.pairing, _):
            return Line(say: "I don't have this iPhone's pairing file yet. Connect the iPhone to your Mac with a cable and run the setup on the Mac once, or AirDrop the pairing file to this iPhone and open it with me.", whereToGo: nil)
        case (.loopback, "unavailable"):
            return Line(say: "This build is missing the local connection, so I can't reach this iPhone. Install Familiar Control again from the download page.", whereToGo: nil)
        case (.loopback, "denied"):
            return Line(say: "The local connection isn't on yet. Tap the button below, and choose Allow when iOS asks to add a VPN configuration.", whereToGo: nil)
        case (.loopback, "connecting"):
            return Line(say: "I'm turning on the local connection. One moment.", whereToGo: nil)
        case (.loopback, "off"), (.loopback, nil):
            return Line(say: "I need the local connection to reach this iPhone. Tap the button below; the first time, choose Allow when iOS asks to add a VPN configuration.", whereToGo: nil)
        case (.loopback, _):
            return Line(say: "The local connection is on, but I still can't reach this iPhone. Join Wi-Fi and turn the local connection off and on again; if that doesn't help, connect to your Mac and run the setup again.", whereToGo: nil)
        case (.diskImage, "download"):
            return Line(say: "I need to download a file of about 20 MB first. I'll do it myself once you're online.", whereToGo: nil)
        case (.diskImage, "downloading"):
            return Line(say: "I'm downloading what I need. One moment.", whereToGo: nil)
        case (.diskImage, "download_failed"):
            return Line(say: "I couldn't download what I need. Get online, then tap Try Again.", whereToGo: nil)
        case (.diskImage, "network"):
            return Line(say: "I need the internet once to connect to this iPhone, once after every restart. Join Wi-Fi or cellular and I'll try again myself.", whereToGo: nil)
        case (.diskImage, "refused"):
            return Line(say: "This iPhone's iOS is newer than the files I have. Update Familiar Control, then try again.", whereToGo: nil)
        case (.diskImage, "bad"):
            return Line(say: "A file I need is damaged. I'm downloading it again.", whereToGo: nil)
        case (.diskImage, _):
            return Line(say: "I'm connecting to this iPhone. One moment. It needs the internet, once after every restart.", whereToGo: nil)
        case (.uiAutomation, _):
            return Line(say: "Please turn on Enable UI Automation so I can tap and type in other apps for you.", whereToGo: "Settings › Developer › Enable UI Automation")
        case (.passcode, "declined"):
            return Line(say: "The passcode prompt was cancelled. Enter your passcode on the iPhone once so I can start.", whereToGo: nil)
        case (.passcode, _):
            return Line(say: "This is my first action since the iPhone restarted. Please enter your passcode on the iPhone once.", whereToGo: nil)
        case (.ready, _):
            return Line(say: "I'm ready to work on this iPhone for you.", whereToGo: nil)
        }
    }
}
