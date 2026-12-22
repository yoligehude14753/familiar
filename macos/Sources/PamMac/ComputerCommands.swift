// macOS 主机操作命令：鼠标、键盘、窗口、辅助功能读取（specs/macos-native.md 扩展，proto/CONTRACT.md「节点命令」）。
// 需要系统授权：辅助功能(Accessibility)、屏幕录制(Screen Recording)；检测未授权回 permission_missing + 引导文案。
// 坐标系统：CGEvent 全局坐标（多显示器/Retina），observe→act→observe 闭环（每次动作后返回小截图）。
import AppKit
import ApplicationServices
import CoreGraphics
import Foundation

enum ComputerCommands {
    // MARK: - 权限检测
    // 权限检测已内联到各命令中，使用 InvokeResult 而不是抛异常

    // MARK: - 坐标系统与屏幕

    /// CGEvent 全局坐标：主屏左上角为 (0,0)，向右向下为正；多显示器时坐标空间覆盖所有屏幕。
    /// Retina 屏坐标 = 逻辑像素，不是物理像素；1 个坐标单位对应 1 个 point（可能对应 2x2 或更多 pixels）。
    static func screenBounds() -> CGRect {
        var bounds = CGRect.zero
        for screen in NSScreen.screens {
            bounds = bounds.union(screen.frame)
        }
        return bounds
    }

    /// 坐标归一化：确保坐标在屏幕范围内；CGEvent 坐标原点在主屏左上角
    static func clampCoordinate(_ point: CGPoint) -> CGPoint {
        let bounds = screenBounds()
        let x = max(bounds.minX, min(bounds.maxX - 1, point.x))
        let y = max(bounds.minY, min(bounds.maxY - 1, point.y))
        return CGPoint(x: x, y: y)
    }

    // MARK: - 截图（observe 闭环）

    struct CaptureFailed: Error {}

    /// 截屏并按 points 缩放（Retina 屏不按物理像素）：图上的 (x,y) 加上 origin 就是 CGEvent 坐标，可以直接点。
    /// region 为空截主屏。宽度超过 maxWidth 时再等比缩小，points_per_pixel 记缩小倍数（坐标 = origin + 像素 × points_per_pixel）。回 JPEG。
    static func capture(region: CGRect?, maxWidth: Int = 1600) async throws -> [String: Any] {
        let tmp = FileManager.default.temporaryDirectory.appendingPathComponent("pam-computer-\(UUID().uuidString).png")
        defer { try? FileManager.default.removeItem(at: tmp) }
        var args = ["-x", "-t", "png"]
        if let r = region {
            args += ["-R", "\(Int(r.origin.x)),\(Int(r.origin.y)),\(Int(r.width)),\(Int(r.height))"]
        }
        args.append(tmp.path)
        let (code, _, err) = try await NodeCommands.exec("/usr/sbin/screencapture", args)
        guard code == 0, let data = try? Data(contentsOf: tmp), let rep = NSBitmapImageRep(data: data), let cg = rep.cgImage else {
            NSLog("screencapture 失败：\(String(decoding: err, as: UTF8.self))")
            throw CaptureFailed()
        }
        let rect = region ?? CGDisplayBounds(CGMainDisplayID())
        let (w, h, ppp) = ScreenModel.scaledSize(points: rect.size, maxWidth: maxWidth)
        guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
                                  space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { throw CaptureFailed() }
        ctx.interpolationQuality = .high
        ctx.draw(cg, in: CGRect(x: 0, y: 0, width: w, height: h))
        guard let out = ctx.makeImage(),
              let jpg = NSBitmapImageRep(cgImage: out).representation(using: .jpeg, properties: [.compressionFactor: 0.72]) else { throw CaptureFailed() }
        return ["jpeg_base64": jpg.base64EncodedString(), "bytes": jpg.count, "width": w, "height": h,
                "origin": ["x": Int(rect.minX), "y": Int(rect.minY)], "points_per_pixel": ppp]
    }

    /// computer.screenshot：截主屏或区域
    static func screenshot(region: CGRect? = nil) async throws -> InvokeResult {
        guard CGPreflightScreenCaptureAccess() else {
            await MainActor.run { SystemAccess.guide(.screen) }
            return .fail("permission_missing", SystemAccess.missingText("screen_recording_computer"))
        }
        do {
            var r = try await capture(region: region)
            r["coordinate_space"] = "points"
            return InvokeResult(ok: true, result: r)
        } catch is CaptureFailed {
            return .fail("failed", L("这次没截到屏幕，可以再试一次。"))
        }
    }

    /// 动作后的小截图（以动作点为中心 400×260 points）；没有屏幕录制授权或截失败时不带
    static func afterShot(_ p: CGPoint) async -> [String: Any]? {
        guard CGPreflightScreenCaptureAccess() else { return nil }
        return try? await capture(region: CGRect(x: p.x - 200, y: p.y - 130, width: 400, height: 260), maxWidth: 400)
    }

    // MARK: - 鼠标操作

    /// 鼠标点击：left/right/double，坐标在屏幕全局坐标系
    static func click(x: Double, y: Double, button: String = "left", double: Bool = false) async throws -> InvokeResult {
        guard AXIsProcessTrusted() else {
            await MainActor.run { SystemAccess.guide(.accessibility) }
            return .fail("permission_missing", SystemAccess.missingText("accessibility_computer"))
        }

        let point = clampCoordinate(CGPoint(x: x, y: y))
        let mouseButton: CGMouseButton
        let downType: CGEventType
        let upType: CGEventType

        switch button {
        case "right":
            mouseButton = .right
            downType = .rightMouseDown
            upType = .rightMouseUp
        case "middle":
            mouseButton = .center
            downType = .otherMouseDown
            upType = .otherMouseUp
        default:
            mouseButton = .left
            downType = .leftMouseDown
            upType = .leftMouseUp
        }

        // 创建鼠标事件（全局坐标）
        guard let down = CGEvent(mouseEventSource: nil, mouseType: downType, mouseCursorPosition: point, mouseButton: mouseButton),
              let up = CGEvent(mouseEventSource: nil, mouseType: upType, mouseCursorPosition: point, mouseButton: mouseButton) else {
            return .fail("failed", L("无法创建鼠标事件。"))
        }

        if double {
            down.setIntegerValueField(.mouseEventClickState, value: 2)
            up.setIntegerValueField(.mouseEventClickState, value: 2)
        }

        // post 到系统事件流
        down.post(tap: .cghidEventTap)
        try await Task.sleep(nanoseconds: 50_000_000) // 50ms
        up.post(tap: .cghidEventTap)
        try await Task.sleep(nanoseconds: 100_000_000) // 100ms 等稳定

        var out: [String: Any] = ["x": point.x, "y": point.y, "button": button, "double": double]
        if let shot = await afterShot(point) { out["screenshot"] = shot }
        return InvokeResult(ok: true, result: out)
    }

    /// 鼠标移动到指定坐标
    static func move(x: Double, y: Double) async throws -> InvokeResult {
        guard AXIsProcessTrusted() else {
            await MainActor.run { SystemAccess.guide(.accessibility) }
            return .fail("permission_missing", SystemAccess.missingText("accessibility_computer"))
        }

        let point = clampCoordinate(CGPoint(x: x, y: y))
        guard let event = CGEvent(mouseEventSource: nil, mouseType: .mouseMoved, mouseCursorPosition: point, mouseButton: .left) else {
            return .fail("failed", L("无法创建鼠标移动事件。"))
        }

        event.post(tap: .cghidEventTap)
        try await Task.sleep(nanoseconds: 50_000_000)

        return InvokeResult(ok: true, result: ["x": point.x, "y": point.y])
    }

    /// 鼠标拖拽：从 (x1,y1) 拖到 (x2,y2)
    static func drag(x1: Double, y1: Double, x2: Double, y2: Double, button: String = "left") async throws -> InvokeResult {
        guard AXIsProcessTrusted() else {
            await MainActor.run { SystemAccess.guide(.accessibility) }
            return .fail("permission_missing", SystemAccess.missingText("accessibility_computer"))
        }

        let start = clampCoordinate(CGPoint(x: x1, y: y1))
        let end = clampCoordinate(CGPoint(x: x2, y: y2))

        let mouseButton: CGMouseButton = (button == "right") ? .right : .left
        let downType: CGEventType = (button == "right") ? .rightMouseDown : .leftMouseDown
        let dragType: CGEventType = (button == "right") ? .rightMouseDragged : .leftMouseDragged
        let upType: CGEventType = (button == "right") ? .rightMouseUp : .leftMouseUp

        guard let down = CGEvent(mouseEventSource: nil, mouseType: downType, mouseCursorPosition: start, mouseButton: mouseButton) else {
            return .fail("failed", L("无法创建鼠标按下事件。"))
        }
        down.post(tap: .cghidEventTap)
        // 按下之后不响应取消（Core 停了这条命令）：拖到底、松开，不留一个按住的键
        try? await Task.sleep(nanoseconds: 100_000_000) // 100ms

        // 生成中间路径点（简单线性插值，每 20 像素一个点）
        let distance = hypot(end.x - start.x, end.y - start.y)
        let steps = max(2, Int(distance / 20))

        for i in 1...steps {
            let t = Double(i) / Double(steps)
            let x = start.x + (end.x - start.x) * t
            let y = start.y + (end.y - start.y) * t
            let point = clampCoordinate(CGPoint(x: x, y: y))

            if let drag = CGEvent(mouseEventSource: nil, mouseType: dragType, mouseCursorPosition: point, mouseButton: mouseButton) {
                drag.post(tap: .cghidEventTap)
            }
            try? await Task.sleep(nanoseconds: 20_000_000) // 20ms per step
        }

        guard let up = CGEvent(mouseEventSource: nil, mouseType: upType, mouseCursorPosition: end, mouseButton: mouseButton) else {
            return .fail("failed", L("无法创建鼠标释放事件。"))
        }
        up.post(tap: .cghidEventTap)
        try await Task.sleep(nanoseconds: 100_000_000)

        var out: [String: Any] = ["from": ["x": start.x, "y": start.y], "to": ["x": end.x, "y": end.y]]
        if let shot = await afterShot(end) { out["screenshot"] = shot }
        return InvokeResult(ok: true, result: out)
    }

    /// 滚动：direction = up/down/left/right，amount = 滚动量（默认 3 个滚轮刻度）
    static func scroll(x: Double, y: Double, direction: String, amount: Int = 3) async throws -> InvokeResult {
        guard AXIsProcessTrusted() else {
            await MainActor.run { SystemAccess.guide(.accessibility) }
            return .fail("permission_missing", SystemAccess.missingText("accessibility_computer"))
        }

        let point = clampCoordinate(CGPoint(x: x, y: y))

        // CGEvent scrollWheel：wheelCount=1（垂直）或 2（垂直+水平）
        var wheel1: Int32 = 0 // 垂直
        var wheel2: Int32 = 0 // 水平

        switch direction {
        case "up": wheel1 = Int32(amount)
        case "down": wheel1 = -Int32(amount)
        case "left": wheel2 = Int32(amount)
        case "right": wheel2 = -Int32(amount)
        default: return .fail("bad_params", L("direction 必须是 up/down/left/right"))
        }

        guard let event = CGEvent(scrollWheelEvent2Source: nil, units: .pixel, wheelCount: 2, wheel1: wheel1, wheel2: wheel2, wheel3: 0) else {
            return .fail("failed", L("无法创建滚动事件。"))
        }

        // 设置滚动位置（鼠标所在位置）
        event.location = point
        event.post(tap: .cghidEventTap)
        try await Task.sleep(nanoseconds: 200_000_000) // 200ms 等滚动完成

        var out: [String: Any] = ["x": point.x, "y": point.y, "direction": direction, "amount": amount]
        if let shot = await afterShot(point) { out["screenshot"] = shot }
        return InvokeResult(ok: true, result: out)
    }

    // MARK: - 键盘操作

    /// 输入文本（支持中文/Unicode）
    static func type(text: String) async throws -> InvokeResult {
        guard AXIsProcessTrusted() else {
            await MainActor.run { SystemAccess.guide(.accessibility) }
            return .fail("permission_missing", SystemAccess.missingText("accessibility_computer"))
        }

        guard !text.isEmpty else {
            return .fail("bad_params", L("text 不能为空"))
        }

        // CGEventKeyboardSetUnicodeString 一个事件只可靠地带约 20 个 UTF-16 单元，长文本按段发（按字符边界切，不拆 emoji）；
        // 每段一对 keyDown/keyUp，不然有的 App 只收到按下、不出字
        for chunk in ScreenModel.typeChunks(text) {
            let utf16 = Array(chunk.utf16)
            guard let down = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: true),
                  let up = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: false) else {
                return .fail("failed", L("无法创建键盘事件。"))
            }
            down.keyboardSetUnicodeString(stringLength: utf16.count, unicodeString: utf16)
            up.keyboardSetUnicodeString(stringLength: utf16.count, unicodeString: utf16)
            down.post(tap: .cghidEventTap)
            up.post(tap: .cghidEventTap)
            try await Task.sleep(nanoseconds: 30_000_000)
        }

        return InvokeResult(ok: true, result: ["text": text, "length": text.count])
    }

    /// 按键/组合键：key = 按键名（如 "return", "cmd+c", "cmd+shift+4"）
    static func key(keys: String) async throws -> InvokeResult {
        guard AXIsProcessTrusted() else {
            await MainActor.run { SystemAccess.guide(.accessibility) }
            return .fail("permission_missing", SystemAccess.missingText("accessibility_computer"))
        }

        guard !keys.isEmpty else {
            return .fail("bad_params", L("keys 不能为空"))
        }

        // 解析组合键：cmd+shift+a → [cmd, shift, a]
        let parts = keys.lowercased().split(separator: "+").map(String.init)
        var modifiers: CGEventFlags = []
        var mainKey: CGKeyCode?

        for part in parts {
            if let flag = modifierFlag(for: part) {
                modifiers.insert(flag)
            } else if let code = keyCode(for: part) {
                mainKey = code
            } else {
                return .fail("bad_params", L("无法识别按键：%@", part))
            }
        }

        guard let keyCode = mainKey else {
            return .fail("bad_params", L("没有找到主按键（只有修饰键）"))
        }

        // 创建按键事件
        guard let down = CGEvent(keyboardEventSource: nil, virtualKey: keyCode, keyDown: true),
              let up = CGEvent(keyboardEventSource: nil, virtualKey: keyCode, keyDown: false) else {
            return .fail("failed", L("无法创建按键事件。"))
        }

        down.flags = modifiers
        up.flags = modifiers
        down.setIntegerValueField(.eventSourceUserData, value: OperateLease.marker)  // 提示条的 Esc 监听认得出是自己按的
        up.setIntegerValueField(.eventSourceUserData, value: OperateLease.marker)

        down.post(tap: .cghidEventTap)
        try await Task.sleep(nanoseconds: 50_000_000)
        up.post(tap: .cghidEventTap)
        try await Task.sleep(nanoseconds: 50_000_000)

        return InvokeResult(ok: true, result: ["keys": keys])
    }

    // MARK: - 按键名映射（纯函数，可单测）

    static func modifierFlag(for name: String) -> CGEventFlags? {
        switch name {
        case "cmd", "command": return .maskCommand
        case "shift": return .maskShift
        case "option", "alt": return .maskAlternate
        case "control", "ctrl": return .maskControl
        case "fn", "function": return .maskSecondaryFn
        default: return nil
        }
    }

    static func keyCode(for name: String) -> CGKeyCode? {
        // 常用按键映射（kVK_* 常量来自 Carbon.framework/HIToolbox）
        let map: [String: CGKeyCode] = [
            "a": 0x00, "b": 0x0B, "c": 0x08, "d": 0x02, "e": 0x0E, "f": 0x03, "g": 0x05, "h": 0x04,
            "i": 0x22, "j": 0x26, "k": 0x28, "l": 0x25, "m": 0x2E, "n": 0x2D, "o": 0x1F, "p": 0x23,
            "q": 0x0C, "r": 0x0F, "s": 0x01, "t": 0x11, "u": 0x20, "v": 0x09, "w": 0x0D, "x": 0x07,
            "y": 0x10, "z": 0x06,
            "0": 0x1D, "1": 0x12, "2": 0x13, "3": 0x14, "4": 0x15, "5": 0x17,
            "6": 0x16, "7": 0x1A, "8": 0x1C, "9": 0x19,
            "return": 0x24, "enter": 0x4C, "tab": 0x30, "space": 0x31, "delete": 0x33, "escape": 0x35,
            "up": 0x7E, "down": 0x7D, "left": 0x7B, "right": 0x7C,
            "f1": 0x7A, "f2": 0x78, "f3": 0x63, "f4": 0x76, "f5": 0x60, "f6": 0x61,
            "f7": 0x62, "f8": 0x64, "f9": 0x65, "f10": 0x6D, "f11": 0x67, "f12": 0x6F,
            "home": 0x73, "end": 0x77, "pageup": 0x74, "pagedown": 0x79
        ]
        return map[name]
    }

    // MARK: - 窗口管理

    /// 列出所有可见窗口
    static func listWindows() async throws -> InvokeResult {
        guard AXIsProcessTrusted() else {
            await MainActor.run { SystemAccess.guide(.accessibility) }
            return .fail("permission_missing", SystemAccess.missingText("accessibility_computer"))
        }

        let options = CGWindowListOption([.optionOnScreenOnly, .excludeDesktopElements])
        guard let windowList = CGWindowListCopyWindowInfo(options, kCGNullWindowID) as? [[String: Any]] else {
            return .fail("failed", L("无法获取窗口列表。"))
        }

        var windows: [[String: Any]] = []
        for info in windowList {
            guard let owner = info[kCGWindowOwnerName as String] as? String,
                  (info[kCGWindowLayer as String] as? Int ?? 0) == 0,  // 只要普通窗口层，菜单栏、Dock、浮层不算
                  let bounds = info[kCGWindowBounds as String] as? [String: CGFloat],
                  let windowID = info[kCGWindowNumber as String] as? Int else { continue }

            windows.append([
                "id": windowID,
                "owner": owner,
                "title": info[kCGWindowName as String] as? String ?? "",  // 没开屏幕录制时系统不给标题
                "pid": info[kCGWindowOwnerPID as String] as? Int ?? 0,
                "x": bounds["X"] ?? 0,
                "y": bounds["Y"] ?? 0,
                "width": bounds["Width"] ?? 0,
                "height": bounds["Height"] ?? 0
            ])
        }

        return InvokeResult(ok: true, result: ["windows": windows, "count": windows.count])
    }

    /// 聚焦窗口（通过窗口 ID 或应用名）
    static func focusWindow(appName: String) async throws -> InvokeResult {
        guard AXIsProcessTrusted() else {
            await MainActor.run { SystemAccess.guide(.accessibility) }
            return .fail("permission_missing", SystemAccess.missingText("accessibility_computer"))
        }

        guard let app = ScreenReader.runningApp(named: appName) else {  // 先按名字 / bundle id 全等，再按包含
            return .fail("not_found", L("找不到应用：%@", appName))
        }

        let success = app.activate(options: .activateIgnoringOtherApps)
        try await Task.sleep(nanoseconds: 200_000_000) // 等窗口切换

        return InvokeResult(ok: true, result: ["app": app.localizedName ?? appName, "success": success])
    }

    // 读屏（无障碍树 + 截图）、按文字找控件：ScreenReader.swift
}
