// Copyright (c) 2026 Joseph Zhou and contributors. SPDX-License-Identifier: AGPL-3.0-only
// 改编自 Poki https://github.com/JosssphZhou/poki @ 291a904c4，native/ios-app/Poki/Runtime/RustLauncher.swift（RustLauncher 部分）。
// Familiar 改动：经 modulemap（import PokiLauncherFFI）调，不用 bridging header；配置固定成进程内模式（只挂镜像、不起 runner）；
// 事件解成 LinkLauncher.Event；去掉了设备上自己配对（iOS 27，RustPairing），等有 iOS 27 再接。
import Foundation
import PokiLauncherFFI

/// PokiLauncher（Rust，ios/FamiliarControl/Link/rust）：经回环连上这台手机自己的开发者服务，没挂镜像就挂上。
/// 事件在 launcher 的线程上来。
final class LinkLauncher {
    struct Config: Encodable {
        var device_address = "10.7.0.1"
        var pairing_file: String
        var host_name = "Familiar"
        var ddi_dir: String
        /// 自动化在 App 自己进程里做：launcher 只挂镜像，不起 runner
        var in_process = true
    }

    /// supervisor.rs 的状态事件
    struct Event: Decodable, Equatable {
        /// idle | connecting | pairing | mounting_ddi | launching | running | waiting_network | failed
        var state: String
        var attempt: Int?
        var pairing: String?
        var ios: String?
        var detail: String?
        var code: String?
    }

    private var handle: OpaquePointer?
    private var box: Unmanaged<EventBox>?

    final class EventBox {
        let onEvent: @Sendable (Event) -> Void
        init(_ onEvent: @escaping @Sendable (Event) -> Void) { self.onEvent = onEvent }
    }

    var running: Bool { handle != nil }

    func start(_ config: Config, onEvent: @escaping @Sendable (Event) -> Void) throws {
        stop()
        let json = String(decoding: try JSONEncoder().encode(config), as: UTF8.self)
        let box = Unmanaged.passRetained(EventBox(onEvent))
        let handle = json.withCString { poki_launcher_new($0, { context, text in
            guard let context, let text else { return }
            let box = Unmanaged<EventBox>.fromOpaque(context).takeUnretainedValue()
            if let event = try? JSONDecoder().decode(Event.self, from: Data(String(cString: text).utf8)) { box.onEvent(event) }
        }, box.toOpaque()) }
        guard let handle else {
            box.release()
            throw NSError(domain: "FamiliarLink", code: 10, userInfo: [NSLocalizedDescriptionKey: "the launcher did not accept its configuration"])
        }
        self.handle = handle
        self.box = box
        guard poki_launcher_start(handle) == 0 else {
            stop()
            throw NSError(domain: "FamiliarLink", code: 11, userInfo: [NSLocalizedDescriptionKey: "the launcher did not start"])
        }
    }

    /// 跳过退避立刻再试
    func restart() { if let handle { poki_launcher_restart(handle) } }

    func stop() {
        if let handle { poki_launcher_free(handle) }  // 先停再释放
        handle = nil
        // launcher 线程上可能还有一个事件在路上：box 晚点再放
        if let box { DispatchQueue.main.asyncAfter(deadline: .now() + 5) { box.release() } }
        box = nil
    }

    deinit { stop() }
}
