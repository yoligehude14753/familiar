// macOS 节点命令（proto/CONTRACT.md「节点命令（第一版）」）+ 三档权限（每次询问 / 始终允许 / 始终拒绝，design.md §7.1）。
// 每次询问档里，文件读写点了允许 / 拒绝后按「能力 + 文件夹」记到本次运行结束（PermissionScope.swift），命令、脚本等仍每条都问。
// 三档按能力管（settings-permissions 4.3）：操作电脑 / 运行命令 / 读取文件 / 修改文件 / 读取剪贴板 / 写入剪贴板 / 位置；notify 不进三档，由系统通知开关管。
// 第一期新增命令（dev-contract-v1 §4）的实现在 MacCommands.swift（文件、脚本、剪贴板、定位）和 ScreenReader.swift（读屏、找控件）。
// 进三档的命令 timeout 120 s，等用户点确认框（4.10）；缺系统授权回 permission_missing，被拒回 denied，message 都是人话（4.11）。
import AppKit
import CoreGraphics
import Foundation
import UserNotifications

struct InvokeResult {
    var ok: Bool
    var result: [String: Any] = [:]
    var code = ""
    var message = ""
    static func fail(_ code: String, _ msg: String) -> InvokeResult { InvokeResult(ok: false, code: code, message: msg) }
}

enum NodeCommands {
    struct Spec { let name, description: String; let schema: [String: Any]; let timeoutMs: Int }

    /// description 只给模型看（不上界面），按渠道包语言写
    static let all: [Spec] = [
        Spec(name: "screen.snap", description: L("截取主屏幕，返回 PNG base64"), schema: [:], timeoutMs: 120_000),
        Spec(name: "system.run", description: L("在本机 zsh 里执行命令，返回 stdout/stderr/exit_code"),
             schema: ["cmd": "string", "cwd": "string?"], timeoutMs: 120_000),
        Spec(name: "fs.read", description: L("读文件的一段（offset 起最多 max_bytes 字节，默认 1 MB、最多 4 MB）；UTF-8 文本返回 text，否则 base64；带 size（整个文件多大）和 more（后面还有）"),
             schema: ["path": "string", "offset": "number?", "max_bytes": "number?"], timeoutMs: 120_000),
        Spec(name: "fs.write", description: L("写文件（覆盖），encoding=utf8|base64"),
             schema: ["path": "string", "content": "string", "encoding": "string?"], timeoutMs: 120_000),
        Spec(name: "fs.list", description: L("列目录"), schema: ["path": "string"], timeoutMs: 120_000),
        Spec(name: "fs.mkdir", description: L("建文件夹（默认连上级一起建）"), schema: ["path": "string", "parents": "boolean?"], timeoutMs: 120_000),
        Spec(name: "fs.move", description: L("移动或改名；to 是已有文件夹时放进去；目标已存在时不覆盖"),
             schema: ["path": "string", "to": "string", "parents": "boolean?"], timeoutMs: 120_000),
        Spec(name: "fs.trash", description: L("移到废纸篓（唯一的删除方式，可在废纸篓里放回）"), schema: ["path": "string"], timeoutMs: 120_000),
        Spec(name: "fs.upload", description: L("把这台 Mac 上的文件传到 Familiar，回附件 file（file_id 等），≤100 MB"),
             schema: ["path": "string", "name": "string?", "session_id": "string?"], timeoutMs: 120_000),
        Spec(name: "fs.ocr", description: L("图片文字识别（本机 Vision）；不给 path 识别当前主屏。回 text 和每行的框"),
             schema: ["path": "string?", "languages": "string[]?", "fast": "boolean?"], timeoutMs: 120_000),
        Spec(name: "system.applescript", description: L("跑 AppleScript（lang=applescript）或 JXA（lang=javascript），回 output/stderr/exit_code"),
             schema: ["script": "string", "lang": "string?"], timeoutMs: 120_000),
        Spec(name: "clipboard.get", description: L("读剪贴板文本"), schema: [:], timeoutMs: 120_000),
        Spec(name: "clipboard.set", description: L("写剪贴板文本（覆盖原内容）"), schema: ["text": "string"], timeoutMs: 120_000),
        Spec(name: "location.get", description: L("这台 Mac 的大致位置（经纬度、精度米数）"), schema: ["timeout_s": "number?"], timeoutMs: 120_000),
        Spec(name: "notify", description: L("弹系统通知"), schema: ["title": "string", "body": "string?"], timeoutMs: 10_000),
        // computer.* 主机操作命令
        Spec(name: "computer.screenshot", description: L("截取屏幕或区域，返回 PNG base64 + 尺寸"),
             schema: ["x": "number?", "y": "number?", "width": "number?", "height": "number?"], timeoutMs: 120_000),
        Spec(name: "computer.click", description: L("鼠标点击指定坐标"),
             schema: ["x": "number", "y": "number", "button": "string?", "double": "boolean?"], timeoutMs: 120_000),
        Spec(name: "computer.type", description: L("输入文本（支持中文）"),
             schema: ["text": "string"], timeoutMs: 120_000),
        Spec(name: "computer.key", description: L("按键/组合键（如 return, cmd+c, cmd+shift+4）"),
             schema: ["keys": "string"], timeoutMs: 120_000),
        Spec(name: "computer.move", description: L("移动鼠标到指定坐标"),
             schema: ["x": "number", "y": "number"], timeoutMs: 120_000),
        Spec(name: "computer.drag", description: L("鼠标拖拽从 (x1,y1) 到 (x2,y2)"),
             schema: ["x1": "number", "y1": "number", "x2": "number", "y2": "number", "button": "string?"], timeoutMs: 120_000),
        Spec(name: "computer.scroll", description: L("滚动屏幕"),
             schema: ["x": "number", "y": "number", "direction": "string", "amount": "number?"], timeoutMs: 120_000),
        Spec(name: "computer.window.list", description: L("列出所有可见窗口"), schema: [:], timeoutMs: 120_000),
        Spec(name: "computer.window.focus", description: L("聚焦指定应用的窗口"),
             schema: ["app": "string"], timeoutMs: 120_000),
        Spec(name: "computer.read_screen", description: L("读屏：前台（或 app 指定、x,y 所在）App 窗口的无障碍大纲（每行一个控件，带可点坐标）+ 该 App 的菜单栏状态项（标题、是否被刘海挡住）+ 截图"),
             schema: ["app": "string?", "x": "number?", "y": "number?", "max_depth": "number?", "max_lines": "number?", "screenshot": "boolean?"],
             timeoutMs: 120_000),
        Spec(name: "computer.find_element", description: L("按文字找控件（标题、说明、占位、值），回可点的中心坐标；role 可选（button、text_field…）"),
             schema: ["text": "string", "role": "string?", "app": "string?", "limit": "number?"], timeoutMs: 120_000),
        // C0 数据摄取（IngestRuntime.swift）的诊断与手动触发；开关走 Core 的 sources.set。只有计数和状态，不回内容
        Spec(name: "ingest.status", description: L("这台 Mac 各数据源的更新状态（是否开着、回填是否完成、已推条数、上次更新、缺的权限），不含内容"),
             schema: [:], timeoutMs: 10_000),
        Spec(name: "ingest.sync", description: L("立刻更新一个数据源（不给 source 就全部触发一次）；mode=backfill 重新回填、forward 增量、reconcile 对账"),
             schema: ["source": "string?", "mode": "string?"], timeoutMs: 120_000),
    ]

    /// 能力 → 命令（权限页的 5 行）
    static let capabilityCommands: [String: [String]] = [
        "computer_control": [
            "screen.snap",  // 保留兼容
            "computer.screenshot", "computer.click", "computer.type", "computer.key",
            "computer.move", "computer.drag", "computer.scroll",
            "computer.window.list", "computer.window.focus", "computer.read_screen", "computer.find_element"
        ],
        "system_run": ["system.run", "system.applescript"],
        "files_read": ["fs.read", "fs.list", "fs.upload", "fs.ocr"],
        "files_write": ["fs.write", "fs.mkdir", "fs.move", "fs.trash"],
        "clipboard_read": ["clipboard.get"],
        "clipboard_write": ["clipboard.set"],
        "location": ["location.get"],
    ]
    static let capabilities = ["computer_control", "system_run", "files_read", "files_write", "clipboard_read", "clipboard_write", "location"]

    static func capability(_ cmd: String) -> String? { capabilityCommands.first { $0.value.contains(cmd) }?.key }

    /// 被拒档回给模型的话：写能力名，不写命令 id
    static func deniedText(_ cap: String) -> String {
        switch cap {
        case "computer_control": return L("你设置了不允许 %@ 操作这台 Mac（截屏、鼠标、键盘、窗口）。", productName)
        case "system_run": return L("你设置了不允许 %@ 在这台 Mac 上运行命令。", productName)
        case "files_read": return L("你设置了不允许 %@ 读取这台 Mac 上的文件。", productName)
        case "files_write": return L("你设置了不允许 %@ 修改这台 Mac 上的文件。", productName)
        case "clipboard_read": return L("你设置了不允许 %@ 读取剪贴板。", productName)
        case "clipboard_write": return L("你设置了不允许 %@ 写入剪贴板。", productName)
        case "location": return L("你设置了不允许 %@ 获取这台 Mac 的位置。", productName)
        default: return L("你设置了不允许 %@ 做这件事。", productName)
        }
    }

    static var specs: [[String: Any]] {
        all.map { ["name": $0.name, "description": $0.description, "params_schema": $0.schema, "timeout_ms": $0.timeoutMs] }
    }

    static func run(_ cmd: String, _ p: [String: Any]) async -> InvokeResult {
        guard all.contains(where: { $0.name == cmd }) else { return .fail("unknown_command", cmd) }
        // 被屏蔽的文件夹先于三档判断：始终允许也不碰，也不为它弹确认框
        if let b = blockedFolder(cmd, p) { return .fail("denied", L("你屏蔽了 %@，%@ 不会读取、修改或在里面运行命令。", display(b), productName)) }
        if let c = credential(cmd, p) { return .fail("denied", L("%@ 是凭证或密码文件，%@ 不读也不在命令里碰它。", display(c), productName)) }
        if let a = await blockedApp(cmd, p) { return .fail("denied", L("你屏蔽了 %@，%@ 不会查看或操作它。", a, productName)) }
        if let h = await secureInput(cmd, p) { return h }
        if let cap = capability(cmd) {
            // 系统设置、钥匙串、密码类 App、系统认证窗：每次都先问，「始终允许」也不跳过，确认框里也不给（DEC-125）
            if let s = await sensitiveApp(cmd, p) {
                if Store.policy(capability: cap) == .deny { return .fail("denied", NodeCommands.deniedText(cap)) }
                if let r = Permission.refusal(await Permission.askSensitive(cmd, cap, p, app: s), cap) { return r }
            } else if let r = Permission.refusal(await Permission.check(cmd, cap, p), cap) { return r }
        }
        // 不给 path 的 fs.ocr 识别的是屏幕：还要过「操作电脑」这一档
        if cmd == "fs.ocr", ((p["path"] as? String) ?? "").isEmpty {
            if let r = Permission.refusal(await Permission.check("screen.snap", "computer_control", p), "computer_control") { return r }
        }
        do {
            switch cmd {
            case "screen.snap": return try await screenSnap()
            case "system.run": return try await systemRun(p)
            case "fs.read": return try fsRead(p)
            case "fs.write": return try fsWrite(p)
            case "fs.list": return try fsList(p)
            case "fs.mkdir": return try MacCommands.mkdir(p)
            case "fs.move": return try MacCommands.move(p)
            case "fs.trash": return try MacCommands.trash(p)
            case "fs.upload": return try await MacCommands.upload(p)
            case "fs.ocr": return try await MacCommands.ocr(p)
            case "system.applescript": return try await MacCommands.applescript(p)
            case "clipboard.get": return await MacCommands.clipboardGet()
            case "clipboard.set": return await MacCommands.clipboardSet(p)
            case "location.get": return await MacCommands.location(p)
            case "notify": return await notify(p)
            // computer.* 主机操作命令
            case "computer.screenshot":
                let x = num(p["x"]), y = num(p["y"]), w = num(p["width"]), h = num(p["height"])
                let region = (x != nil && y != nil && w != nil && h != nil) ? CGRect(x: x!, y: y!, width: w!, height: h!) : nil
                return try await ComputerCommands.screenshot(region: region)
            case "computer.click":
                guard let x = num(p["x"]), let y = num(p["y"]) else {
                    return .fail("bad_params", L("缺少坐标 x, y"))
                }
                let button = p["button"] as? String ?? "left"
                let double = p["double"] as? Bool ?? false
                return try await ComputerCommands.click(x: x, y: y, button: button, double: double)
            case "computer.type":
                guard let text = p["text"] as? String else {
                    return .fail("bad_params", L("缺少 text"))
                }
                return try await ComputerCommands.type(text: text)
            case "computer.key":
                guard let keys = p["keys"] as? String else {
                    return .fail("bad_params", L("缺少 keys"))
                }
                return try await ComputerCommands.key(keys: keys)
            case "computer.move":
                guard let x = num(p["x"]), let y = num(p["y"]) else {
                    return .fail("bad_params", L("缺少坐标 x, y"))
                }
                return try await ComputerCommands.move(x: x, y: y)
            case "computer.drag":
                guard let x1 = num(p["x1"]), let y1 = num(p["y1"]), let x2 = num(p["x2"]), let y2 = num(p["y2"]) else {
                    return .fail("bad_params", L("缺少坐标 x1, y1, x2, y2"))
                }
                let button = p["button"] as? String ?? "left"
                return try await ComputerCommands.drag(x1: x1, y1: y1, x2: x2, y2: y2, button: button)
            case "computer.scroll":
                guard let x = num(p["x"]), let y = num(p["y"]),
                      let direction = p["direction"] as? String else {
                    return .fail("bad_params", L("缺少 x, y, direction"))
                }
                let amount = int(p["amount"]) ?? 3
                return try await ComputerCommands.scroll(x: x, y: y, direction: direction, amount: amount)
            case "computer.window.list":
                return try await ComputerCommands.listWindows()
            case "computer.window.focus":
                guard let app = p["app"] as? String else {
                    return .fail("bad_params", L("缺少 app"))
                }
                return try await ComputerCommands.focusWindow(appName: app)
            case "computer.read_screen":
                return try await ScreenReader.readScreen(p)
            case "computer.find_element":
                return try await ScreenReader.findElement(p)
            case "ingest.status", "ingest.sync":
                return await IngestHub.run(cmd, p)
            default: return .fail("unknown_command", cmd)
            }
        } catch {
            let ns = error as NSError  // 系统拒绝访问（TCC 保护的文件夹）：引导去系统设置
            if (ns.domain == NSCocoaErrorDomain && (ns.code == NSFileReadNoPermissionError || ns.code == NSFileWriteNoPermissionError))
                || (ns.domain == NSPOSIXErrorDomain && ns.code == Int(EPERM)) {
                // 已开完全磁盘访问还被拒：是位置本身不让碰（别的用户 / 系统的目录，如猜错的 /Users/admin），去系统设置也解决不了
                if SystemAccess.fullDiskAccess() == "granted" {
                    NSLog("\(cmd) 无权访问：\(ns.domain) \(ns.code) \(error.localizedDescription)")
                    return .fail("failed", L("这台 Mac 上没有权限访问 %1$@，那里属于系统或别的用户。这台 Mac 当前用户的主目录是 %2$@。",
                                             display(p["path"] as? String ?? ""), NSHomeDirectory()))
                }
                await MainActor.run { SystemAccess.guide(.files) }
                return .fail("permission_missing", SystemAccess.missingText("full_disk_access"))
            }
            if let b = error as? BadParams { return .fail("bad_params", b.message) }
            NSLog("\(cmd) 失败：\(ns.domain) \(ns.code) \(error.localizedDescription)")
            return .fail("failed", failText(ns, p["path"] as? String))  // 系统错误文案跟系统语言走，换成渠道包语言的人话
        }
    }

    struct BadParams: Error { let message: String }

    /// JSON 数字（NSNumber）→ Double / Int：整数和小数都认
    static func num(_ v: Any?) -> Double? { (v as? NSNumber)?.doubleValue ?? (v as? String).flatMap(Double.init) }
    static func int(_ v: Any?) -> Int? { num(v).map { Int($0.rounded()) } }
    static func point(_ p: [String: Any]) -> CGPoint? {
        guard let x = num(p["x"]), let y = num(p["y"]) else { return nil }
        return CGPoint(x: x, y: y)
    }

    // MARK: 被屏蔽的文件夹（SP-24）

    /// 命中的被屏蔽文件夹（判断在 BlockedPaths：按磁盘上的同一个文件夹比，不按字符串）。文件命令看 path；
    /// 运行命令看 cwd 和命令原文里能认出的路径（shell 实际访问的路径算不全，属尽力而为，界面文案写明）
    static func blockedFolder(_ cmd: String, _ p: [String: Any]) -> String? {
        let folders = Store.blockedFolders
        guard !folders.isEmpty else { return nil }
        switch cmd {
        case "fs.read", "fs.list", "fs.write", "fs.mkdir", "fs.trash", "fs.upload", "fs.ocr":
            guard let s = p["path"] as? String, !s.isEmpty else { return nil }
            return BlockedPaths.match(s, in: folders)
        case "fs.move":  // 搬进、搬出被屏蔽的文件夹都不行
            for k in ["path", "to"] { if let s = p[k] as? String, !s.isEmpty, let f = BlockedPaths.match(s, in: folders) { return f } }
            return nil
        case "system.applescript":  // 脚本原文里能认出的路径（POSIX file "/x"、do shell script "…"），同 system.run 尽力而为
            return BlockedPaths.matchCommand(p["script"] as? String ?? "", cwd: nil, in: folders)
        case "system.run":
            let cwd = (p["cwd"] as? String).flatMap { $0.isEmpty ? nil : $0 }
            if let d = cwd, let f = BlockedPaths.match(d, in: folders) { return f }
            return BlockedPaths.matchCommand(p["cmd"] as? String ?? "", cwd: cwd, in: folders)
        default: return nil
        }
    }

    /// 碰凭证的命令（CredentialGuard）：文件命令看 path / to，运行命令和脚本看原文。先于三档，始终允许也不碰
    static func credential(_ cmd: String, _ p: [String: Any]) -> String? {
        switch cmd {
        case "fs.read", "fs.list", "fs.write", "fs.mkdir", "fs.trash", "fs.upload", "fs.ocr", "fs.move":
            for k in ["path", "to"] { if let s = p[k] as? String, !s.isEmpty, CredentialGuard.denied(s) { return s } }
            return nil
        case "system.run":
            return CredentialGuard.matchCommand(p["cmd"] as? String ?? "", cwd: p["cwd"] as? String)
        case "system.applescript":
            return CredentialGuard.matchCommand(p["script"] as? String ?? "", cwd: nil)
        default: return nil
        }
    }

    // MARK: 被屏蔽的 App（照 Muse Blocked apps）

    /// 命中的被屏蔽 App 名。电脑操作看目标 App：focus / read_screen / find_element 的 app 参数，带坐标的看那个点上的 App，
    /// 键盘输入和不带坐标的读屏看前台 App；脚本看原文里 tell application 的名字。截整屏不拦（截图里有什么事先算不出）
    static func blockedApp(_ cmd: String, _ p: [String: Any]) async -> String? {
        let apps = Store.blockedApps
        guard !apps.isEmpty else { return nil }
        switch cmd {
        case "system.applescript":
            return ScreenModel.scriptApps(p["script"] as? String ?? "").lazy.compactMap { ScreenModel.appBlocked($0, bundleID: $0, in: apps) }.first
        case "computer.window.focus", "computer.read_screen", "computer.find_element", "computer.click", "computer.move",
             "computer.scroll", "computer.drag", "computer.type", "computer.key":
            if let name = p["app"] as? String, !name.isEmpty {
                if let hit = ScreenModel.appBlocked(name, in: apps) { return hit }
                if let a = ScreenReader.runningApp(named: name) { return ScreenModel.appBlocked(a.localizedName, bundleID: a.bundleIdentifier, in: apps) }
                return nil
            }
            var pts: [CGPoint] = []
            if let pt = point(p) { pts.append(pt) }
            if let x = num(p["x2"]), let y = num(p["y2"]) { pts.append(CGPoint(x: x, y: y)) }
            if let x = num(p["x1"]), let y = num(p["y1"]) { pts.append(CGPoint(x: x, y: y)) }
            if AXIsProcessTrusted() {
                for pt in pts {
                    if let a = ScreenReader.app(at: pt), let hit = ScreenModel.appBlocked(a.localizedName, bundleID: a.bundleIdentifier, in: apps) { return hit }
                }
            }
            if pts.isEmpty || cmd == "computer.type" || cmd == "computer.key", let a = NSWorkspace.shared.frontmostApplication {
                return ScreenModel.appBlocked(a.localizedName, bundleID: a.bundleIdentifier, in: apps)
            }
            return nil
        default: return nil
        }
    }

    // MARK: 密码框、系统认证和敏感 App（T-046）

    /// 往密码框 / 系统认证窗里打字：不替用户输，交给用户（回 handoff，Core 照「请你自己输完再告诉我」转达）。
    /// 光标在密码框里时 computer.key 只放行回车、Tab、Esc（用户输完让 Familiar 按回车提交）
    static func secureInput(_ cmd: String, _ p: [String: Any]) async -> InvokeResult? {
        guard cmd == "computer.type" || cmd == "computer.key", AXIsProcessTrusted() else { return nil }
        if cmd == "computer.key", ["return", "enter", "tab", "escape", "esc"].contains(((p["keys"] as? String) ?? "").lowercased()) { return nil }
        let front = NSWorkspace.shared.frontmostApplication
        let secure = await MainActor.run { () -> Bool in
            guard let f = ScreenReader.attr(AXUIElementCreateSystemWide(), kAXFocusedUIElementAttribute),
                  CFGetTypeID(f) == AXUIElementGetTypeID() else { return false }
            return ScreenReader.str(f as! AXUIElement, kAXSubroleAttribute) == "AXSecureTextField"
        }
        if secure || CredentialGuard.authWindow(bundleID: front?.bundleIdentifier) {
            return .fail("handoff", L("光标在密码框或系统认证窗里，%@ 不替你输入密码。请你自己输完，再告诉 %@ 接着做。", productName, productName))
        }
        return nil
    }

    /// 电脑操作 / 脚本的目标是系统设置、钥匙串、密码类 App、系统认证窗时回它的名字（Familiar 自己不算）。目标的认法同 blockedApp
    static func sensitiveApp(_ cmd: String, _ p: [String: Any]) async -> String? {
        func hit(_ a: NSRunningApplication?) -> String? {
            guard let a, a.bundleIdentifier != Bundle.main.bundleIdentifier,
                  CredentialGuard.sensitiveApp(bundleID: a.bundleIdentifier, name: a.localizedName) else { return nil }
            return a.localizedName ?? a.bundleIdentifier ?? ""
        }
        switch cmd {
        case "system.applescript":
            return ScreenModel.scriptApps(p["script"] as? String ?? "").first {
                CredentialGuard.sensitiveApp(bundleID: ScreenReader.runningApp(named: $0)?.bundleIdentifier, name: $0)
            }
        case "computer.window.focus", "computer.read_screen", "computer.find_element", "computer.click", "computer.move",
             "computer.scroll", "computer.drag", "computer.type", "computer.key":
            if let name = p["app"] as? String, !name.isEmpty {
                if let a = ScreenReader.runningApp(named: name) { return hit(a) }
                return CredentialGuard.sensitiveApp(bundleID: nil, name: name) ? name : nil
            }
            var pts: [CGPoint] = []
            if let pt = point(p) { pts.append(pt) }
            if let x = num(p["x2"]), let y = num(p["y2"]), cmd == "computer.drag" { pts.append(CGPoint(x: x, y: y)) }
            if AXIsProcessTrusted() { for pt in pts { if let h = hit(ScreenReader.app(at: pt)) { return h } } }
            if pts.isEmpty || cmd == "computer.type" || cmd == "computer.key" { return hit(NSWorkspace.shared.frontmostApplication) }
            return nil
        default: return nil
        }
    }

    /// 给人看的路径：家目录写成 ~
    static func display(_ path: String) -> String { (path as NSString).abbreviatingWithTildeInPath }

    /// 文件类命令失败时回给模型的话（按渠道包语言，§4.11）；细节只进日志
    static func failText(_ ns: NSError, _ path: String?) -> String {
        let p = path ?? ""
        let notFound = (ns.domain == NSCocoaErrorDomain && (ns.code == NSFileReadNoSuchFileError || ns.code == NSFileNoSuchFileError))
            || (ns.domain == NSPOSIXErrorDomain && ns.code == Int(ENOENT))
        if notFound { return L("找不到 %@。", p) }
        if ns.domain == NSCocoaErrorDomain && ns.code == NSFileWriteOutOfSpaceError { return L("这台 Mac 的磁盘空间不够了。") }
        // FileManager 抛的 Cocoa 错误把真正的 POSIX 码放在 NSUnderlyingError 里（如 256 ← ENOTDIR），按底层码判
        let posix = ns.domain == NSPOSIXErrorDomain ? ns : (ns.userInfo[NSUnderlyingErrorKey] as? NSError).flatMap { $0.domain == NSPOSIXErrorDomain ? $0 : nil }
        if let posix, posix.code == Int(ENOTDIR) { return L("%@ 不是文件夹。", p) }
        if let posix, posix.code == Int(EISDIR) { return L("%@ 是文件夹，不是文件。", p) }
        return L("这次没做成，可以再试一次。")
    }

    // MARK: 实现

    private static func path(_ p: [String: Any]) throws -> URL {
        guard let s = p["path"] as? String, !s.isEmpty else { throw BadParams(message: L("缺少 path")) }
        return URL(fileURLWithPath: (s as NSString).expandingTildeInPath)
    }

    private final class Box: @unchecked Sendable { var out = Data(); var err = Data() }

    /// 跑子进程，返回 (exit, stdout, stderr)。（internal 供 ComputerCommands 使用）
    /// onStart：子进程起来后回调一次（AutomationGate.Watch 用它盯着命令是不是在等系统授权框）
    /// 在 Core 发来的命令里跑（InvokeContext.run）时：子进程挂到这条命令上，Core 停这条命令或超时时连子孙进程一起杀；输出边跑边报回 Core
    static func exec(_ launch: String, _ args: [String], cwd: String? = nil, onStart: ((Process) -> Void)? = nil) async throws -> (Int32, Data, Data) {
        let run = InvokeContext.run
        if run?.isStopped == true { throw CancellationError() }
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: launch)
        proc.arguments = args
        if let cwd { proc.currentDirectoryURL = URL(fileURLWithPath: (cwd as NSString).expandingTildeInPath) }
        let o = Pipe(), e = Pipe(), box = Box()
        proc.standardOutput = o
        proc.standardError = e
        try proc.run()
        run?.adopt(proc)
        onStart?(proc)
        return await withCheckedContinuation { c in
            // stdout/stderr 并发读完再等退出，避免输出超过管道缓冲时死锁。
            DispatchQueue.global().async {
                let g = DispatchGroup()
                g.enter(); DispatchQueue.global().async { box.out = drain(o.fileHandleForReading, run); g.leave() }
                g.enter(); DispatchQueue.global().async { box.err = drain(e.fileHandleForReading, run); g.leave() }
                g.wait()
                proc.waitUntilExit()
                run?.release(proc)
                c.resume(returning: (proc.terminationStatus, box.out, box.err))
            }
        }
    }

    private static func drain(_ h: FileHandle, _ run: InvokeRun?) -> Data {
        guard let run else { return h.readDataToEndOfFile() }
        var all = Data()
        while true {
            let d = h.availableData
            if d.isEmpty { return all }
            all.append(d)
            run.output(d)
        }
    }

    private static func screenSnap() async throws -> InvokeResult {
        // 用系统 screencapture（需要屏幕录制权限，归属本 App）。事先查一次，没授权就引导去系统设置，不拿到一张只有壁纸的图。
        guard CGPreflightScreenCaptureAccess() else {
            await MainActor.run { SystemAccess.guide(.screen) }
            return .fail("permission_missing", SystemAccess.missingText("screen_recording"))
        }
        let tmp = FileManager.default.temporaryDirectory.appendingPathComponent("pam-snap-\(UUID().uuidString).png")
        defer { try? FileManager.default.removeItem(at: tmp) }
        let (code, _, err) = try await exec("/usr/sbin/screencapture", ["-x", "-t", "png", tmp.path])
        guard code == 0, let data = try? Data(contentsOf: tmp) else {
            NSLog("screencapture 失败：\(String(decoding: err, as: UTF8.self))")
            return .fail("failed", L("这次没截到屏幕，可以再试一次。"))
        }
        return InvokeResult(ok: true, result: ["png_base64": data.base64EncodedString(), "bytes": data.count])
    }

    private static func systemRun(_ p: [String: Any]) async throws -> InvokeResult {
        guard let cmd = p["cmd"] as? String, !cmd.isEmpty else { return .fail("bad_params", L("缺少 cmd")) }
        // 不传 cwd 时默认用户主目录：App 由 launchd/Finder 拉起时进程 cwd 是 /，命令里的相对路径会落到根目录（巡检 444934 E11）
        let cwd = (p["cwd"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? NSHomeDirectory()
        // 命令里的 osascript 要操作的 App 还没授权过：系统会弹授权框并把命令卡住。执行前、执行中都看，在等人点就立刻回话（AutomationGate）
        let apps = AutomationGate.targets(shell: cmd)
        if let m = AutomationGate.preflight(apps) { return .fail("permission_missing", m) }
        let watch = AutomationGate.Watch(apps)
        let (launch, args) = CredentialGuard.sandboxed(cmd, blocked: Store.blockedFolders)  // 凭证路径和被屏蔽的文件夹读写都拒，命令原文认不出的写法也挡住
        let (code, out, err) = try await exec(launch, args, cwd: cwd) { watch.start($0) }
        watch.stop()
        if let app = watch.hit { return .fail("permission_missing", AutomationGate.waitingText(app, started: true)) }
        let cap = 200_000
        if code != 0, let k = SystemAccess.kind(forError: String(decoding: err.suffix(4000), as: UTF8.self)) {
            await MainActor.run { SystemAccess.guide(k) }  // osascript 被拒（-1743）等：引导去系统设置
            // 缺辅助功能 / 自动化：回 permission_missing 和人话（4.11），模型不用读原始 stderr；文件类 EPERM 可能是 SIP 等别的原因，仍按原样回
            switch k {
            case .accessibility: return .fail("permission_missing", SystemAccess.missingText("accessibility"))
            case .automation: return .fail("permission_missing", SystemAccess.missingText("automation"))
            default: break
            }
        }
        return InvokeResult(ok: true, result: [
            "exit_code": Int(code),
            "stdout": String(decoding: out.prefix(cap), as: UTF8.self),
            "stderr": String(decoding: err.prefix(cap), as: UTF8.self),
            "truncated": out.count > cap || err.count > cap,
        ])
    }

    /// 一次最多读多少：大文件不再整份读进内存、整份发回（拖垮 App 和连接）。Core 按 more 接着要下一段（builtin_tools._node_read）
    static let readChunk = 1 << 20, readChunkMax = 4 << 20

    private static func fsRead(_ p: [String: Any]) throws -> InvokeResult {
        let url = try path(p)
        let size = (try FileManager.default.attributesOfItem(atPath: url.path)[.size] as? NSNumber)?.intValue ?? 0
        let offset = max(0, (p["offset"] as? NSNumber)?.intValue ?? 0)
        let want = min(max(1, (p["max_bytes"] as? NSNumber)?.intValue ?? readChunk), readChunkMax)
        let h = try FileHandle(forReadingFrom: url)
        defer { try? h.close() }
        try h.seek(toOffset: UInt64(min(offset, size)))
        var data = try h.read(upToCount: want) ?? Data()
        var text = String(data: data, encoding: .utf8)
        if text == nil, offset + data.count < size {  // 段尾切在一个汉字中间：退回到完整字符，下一段从那里接
            for cut in 1...3 where data.count > cut {
                if let t = String(data: data.prefix(data.count - cut), encoding: .utf8) { data = data.prefix(data.count - cut); text = t; break }
            }
        }
        let end = offset + data.count
        var r: [String: Any] = ["bytes": data.count, "size": size, "offset": offset, "more": end < size]
        if let text { r["text"] = text } else { r["base64"] = data.base64EncodedString() }
        return InvokeResult(ok: true, result: r)
    }

    private static func fsWrite(_ p: [String: Any]) throws -> InvokeResult {
        let url = try path(p)
        guard let content = p["content"] as? String else { return .fail("bad_params", L("缺少 content")) }
        let data: Data
        if (p["encoding"] as? String) == "base64" {
            guard let d = Data(base64Encoded: content) else { return .fail("bad_params", L("base64 无效")) }
            data = d
        } else {
            data = Data(content.utf8)
        }
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try data.write(to: url, options: .atomic)
        return InvokeResult(ok: true, result: ["path": url.path, "bytes": data.count])
    }

    private static func fsList(_ p: [String: Any]) throws -> InvokeResult {
        let url = try path(p)
        // 对文件调 fs.list：contentsOfDirectory 抛的是 Cocoa 256（底层才是 ENOTDIR），failText 认不出来会回笼统的「没做成」；先自己判（§4.11 要求「不是文件夹」）
        var isDir: ObjCBool = false
        if FileManager.default.fileExists(atPath: url.path, isDirectory: &isDir), !isDir.boolValue {
            return .fail("failed", L("%@ 不是文件夹。", display(url.path)))
        }
        let keys: [URLResourceKey] = [.isDirectoryKey, .fileSizeKey, .contentModificationDateKey]
        let items = try FileManager.default.contentsOfDirectory(at: url, includingPropertiesForKeys: keys)
        let entries: [[String: Any]] = items.sorted { $0.lastPathComponent < $1.lastPathComponent }.map { u in
            let v = try? u.resourceValues(forKeys: Set(keys))
            return ["name": u.lastPathComponent, "is_dir": v?.isDirectory ?? false,
                    "size": v?.fileSize ?? 0,
                    "mtime": Int(v?.contentModificationDate?.timeIntervalSince1970 ?? 0)]
        }
        return InvokeResult(ok: true, result: ["path": url.path, "entries": entries])
    }

    /// agent 的 notify 命令：默认允许（Store.policy），直接弹。
    static func notify(_ p: [String: Any]) async -> InvokeResult {
        guard Bundle.main.bundleIdentifier != nil else { return .fail("unavailable", L("非 .app 运行，无法通知")) }
        let s = await UNUserNotificationCenter.current().notificationSettings()
        guard s.authorizationStatus == .authorized || s.authorizationStatus == .provisional, Store.notifyAllowed(nil) else {
            return .fail("permission_missing", SystemAccess.missingText("notifications"))  // 系统没授权或「设置 → 通知」总开关关着（§4.7）
        }
        await MainActor.run {
            Notifier.shared.post(id: "notify:\(UUID().uuidString)", thread: "notify", title: p["title"] as? String ?? appTitle,
                                 body: p["body"] as? String ?? "", route: "#/chat")
        }
        return InvokeResult(ok: true, result: ["delivered": true])
    }
}

/// 三档权限（按能力）。ask 用不阻塞主线程的 sheet，避免心跳和 WebSocket 收包被卡住。
@MainActor
enum Permission {
    static func check(_ cmd: String, _ cap: String, _ p: [String: Any]) async -> AskGate.Answer {
        switch Store.policy(capability: cap) {
        case .allow: return .allow
        case .deny: return .deny
        case .ask:
            // 等用户点的这段报给 Core（phase=confirming），不算进这条命令的执行时限
            InvokeContext.run?.phase("confirming")
            defer { InvokeContext.run?.phase("running") }
            // 文件类：允许 / 拒绝按「能力 + 文件夹」记到本次运行结束（PermissionScope.swift）；其余能力照旧每次询问
            guard let folders = PermissionScope.folders(cmd, cap, p) else { return await ask(cmd, cap, p, scoped: false) }
            return await gate.check(cap, folders) { await ask(cmd, cap, p, scoped: true) }
        }
    }

    /// 不是 allow 时回给 Core 的失败：没人回应确认框不能说成用户拒绝
    nonisolated static func refusal(_ a: AskGate.Answer, _ cap: String) -> InvokeResult? {
        switch a {
        case .allow: return nil
        case .deny: return .fail("denied", NodeCommands.deniedText(cap))
        case .expired: return .fail("no_answer", L("这台 Mac 上的确认框约 2 分钟没人回应，没有执行。用户没有拒绝，可能不在电脑前；等用户回来再问一次。"))
        }
    }

    /// 本次运行内记住的文件夹级决定（不落盘）
    static let gate = AskGate()

    /// 确认框标题（4.9）：句式照 Muse，不露命令名
    static func title(_ cmd: String) -> String {
        switch cmd {
        case "screen.snap": return L("%@ 想截取你的屏幕", productName)
        case "system.run": return L("%@ 想在这台 Mac 上运行命令", productName)
        case "fs.read": return L("%@ 想打开一个文件", productName)
        case "fs.list": return L("%@ 想查看一个文件夹", productName)
        case "fs.write": return L("%@ 想写入一个文件", productName)
        case "clipboard.get": return L("%@ 想读取你复制的文字", productName)
        case "clipboard.set": return L("%@ 想把一段文字放进剪贴板", productName)
        case "fs.mkdir": return L("%@ 想新建一个文件夹", productName)
        case "fs.move": return L("%@ 想移动一个文件", productName)
        case "fs.trash": return L("%@ 想把一个文件移到废纸篓", productName)
        case "fs.upload": return L("%@ 想上传一个文件", productName)
        case "fs.ocr": return L("%@ 想识别图片里的文字", productName)
        case "system.applescript": return L("%@ 想在这台 Mac 上运行脚本", productName)
        case "location.get": return L("%@ 想知道这台 Mac 的位置", productName)
        case "computer.read_screen", "computer.find_element", "computer.screenshot": return L("%@ 想查看你的屏幕", productName)
        case "computer.window.list": return L("%@ 想查看打开的窗口", productName)
        case "computer.click", "computer.move", "computer.drag", "computer.scroll", "computer.type", "computer.key", "computer.window.focus":
            return L("%@ 想操作这台 Mac", productName)
        default: return L("%@ 想在这台 Mac 上做一件事", productName)
        }
    }

    /// 确认框正文：只列用户需要据此判断的内容（路径、命令原文），不放 JSON
    private static func detail(_ cmd: String, _ p: [String: Any]) -> String {
        let path = ((p["path"] as? String ?? "") as NSString).expandingTildeInPath
        switch cmd {
        case "system.run":
            if let d = p["cwd"] as? String, !d.isEmpty { return L("在 %@ 中", d) }
            return ""
        case "fs.read", "fs.list", "fs.mkdir", "fs.upload": return path
        case "fs.ocr": return path.isEmpty ? L("当前屏幕") : path
        case "fs.write":
            return FileManager.default.fileExists(atPath: path) ? path + "\n" + L("会覆盖原文件。") : path
        case "fs.move": return path + "\n→ " + ((p["to"] as? String ?? "") as NSString).expandingTildeInPath
        case "fs.trash": return path + "\n" + L("可以在废纸篓里放回。")
        case "clipboard.set":
            let t = p["text"] as? String ?? ""
            return t.count <= 200 ? t : String(t.prefix(200)) + "…"
        case "computer.type": return L("输入：%@", { let t = p["text"] as? String ?? ""; return t.count <= 120 ? t : String(t.prefix(120)) + "…" }())
        case "computer.key": return L("按键：%@", p["keys"] as? String ?? "")
        case "computer.window.focus": return L("切换到 %@", p["app"] as? String ?? "")
        default: return ""
        }
    }

    /// 运行命令：命令原文用等宽字体，最多 6 行
    private static func commandView(_ p: [String: Any]) -> NSView? {
        guard let cmd = p["cmd"] as? String, !cmd.isEmpty else { return nil }
        let lines = cmd.split(separator: "\n", omittingEmptySubsequences: false)
        let shown = lines.prefix(6).joined(separator: "\n") + (lines.count > 6 ? "\n…" : "")
        let f = NSTextField(wrappingLabelWithString: shown)
        f.font = .monospacedSystemFont(ofSize: NSFont.smallSystemFontSize, weight: .regular)
        f.isSelectable = true
        f.preferredMaxLayoutWidth = 320
        f.frame.size = f.fittingSize
        return f
    }

    /// 敏感 App（系统设置、钥匙串、密码类、系统认证窗）：每次都问，只有「允许一次 / 拒绝」
    static func askSensitive(_ cmd: String, _ cap: String, _ p: [String: Any], app: String) async -> AskGate.Answer {
        await ask(cmd, cap, p, scoped: false, sensitive: app)
    }

    /// scoped：文件类，「允许 / 拒绝」对这个文件夹管到本次运行结束，按钮和提示按此写
    private static func ask(_ cmd: String, _ cap: String, _ p: [String: Any], scoped: Bool, sensitive: String? = nil) async -> AskGate.Answer {
        let alert = NSAlert()
        let what = title(cmd)
        alert.messageText = what
        alert.informativeText = detail(cmd, p)
        if scoped { alert.informativeText += (alert.informativeText.isEmpty ? "" : "\n\n") + L("选允许或拒绝后，本次运行内这个文件夹不再询问。") }
        if let s = sensitive {
            alert.informativeText += (alert.informativeText.isEmpty ? "" : "\n\n") + L("目标是 %@：系统设置、钥匙串、密码类 App 和系统认证窗每次都会先问你。", s)
        }
        if cmd == "system.run" { alert.accessoryView = commandView(p) }
        if cmd == "system.applescript" { alert.accessoryView = commandView(["cmd": p["script"] ?? ""]) }
        alert.addButton(withTitle: scoped ? L("允许这个文件夹") : L("允许一次"))    // 1000
        alert.addButton(withTitle: scoped ? L("拒绝这个文件夹") : L("拒绝"))        // 1001
        if sensitive == nil {
            alert.addButton(withTitle: L("始终允许"))    // 1002
            alert.addButton(withTitle: L("始终拒绝"))    // 1003
        }
        // 不抢焦点：App 不在前台时只发通知，用户点通知回来再看确认框；没有主窗口时重建窗口但不激活 App。
        // sheet 只挂在主窗口上（不挂到菜单栏等其他窗口，不用会卡主线程的 runModal）；同一窗口上的多个确认框由 AppKit 依次排队。
        // 确认框挂出来之后最多等 115 s；排队等前一个确认框、等解锁的时间不算，但连排队合计不超过 590 s（Core 等确认最多 600 s，
        // 不让用户在 Core 已放弃之后点「允许」还把命令跑了）。Core 停了这条命令时确认框立刻收起（present 随 Task 取消）
        let deadline = Date().addingTimeInterval(590)
        let noteID = "ask:\(UUID().uuidString)"  // 每次确认一个 id：并发两次时互不覆盖、互不撤销
        // 应用锁锁着时同样只发通知：确认框等解锁后才弹（AppLock.present），锁屏上面不露命令、不能点允许
        if !Shell.foreground || AppLock.shared.locked, Store.notifyAllowed(nil), PushGate.pushes("blocked") {  // 受「设置 → 通知」总开关和「推到系统通知的事」管（§4.7、docs/design/push.md）；单独一组，不和 Core 审批混在一起
            Notifier.shared.post(id: noteID, thread: "confirm", title: L("需要你确认"), body: what, route: "")
        }
        if Shell.mainWindow?.isVisible != true { Shell.open(activate: false) }
        guard let w = await Shell.waitMainWindow() else {
            Notifier.shared.remove(noteID)
            NSLog("确认框没有可用的主窗口，按拒绝处理")
            return .expired
        }
        let resp = await AppLock.shared.present(alert, on: w, until: deadline, visibleFor: 115)
        Notifier.shared.remove(noteID)
        guard Date() < deadline else { return .expired }  // 刚好过点才点的也不算；超时不记住，下次照常问
        switch resp.rawValue {
        case 1000: return .allow
        case 1001: return .deny
        case 1002: Store.setPolicy(capability: cap, .allow); SystemAccess.changed(); return .allow  // 同步改掉权限页那一行
        case 1003: Store.setPolicy(capability: cap, .deny); SystemAccess.changed(); return .deny
        default: return .expired
        }
    }
}
