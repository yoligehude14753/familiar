// Copyright (c) 2026 Joseph Zhou and contributors. SPDX-License-Identifier: AGPL-3.0-only
// 出处：Poki https://github.com/JosssphZhou/poki @ 291a904c4，native/ios-app/PokiTunnel/PacketTunnelProvider.swift。
// Familiar 改动：不 import PokiLoopback（同 target 里的 LoopbackPacket / LoopbackNetworkSettings / TunnelStop），
// 停机通知后缀写在本文件（App 那边 LinkTunnel 用同一个字符串），错误文案换成 Familiar。
import NetworkExtension

/// 隧道在不是出错的原因停下前（用户在设置里关了、别的 VPN 顶掉了）发的 Darwin 通知：扩展 bundle id + 这个后缀。
enum TunnelStopSignal {
    static let suffix = ".stopped-on-purpose"
}

final class PacketTunnelProvider: NEPacketTunnelProvider {
    private let packets = DispatchQueue(label: "familiar.loopback.packets")
    private var running = false

    override func startTunnel(options: [String: NSObject]?, completionHandler: @escaping (Error?) -> Void) {
        setTunnelNetworkSettings(LoopbackNetworkSettings.make()) { error in
            self.packets.async {
                if error == nil { self.running = true; self.readPackets() }
                completionHandler(error)
            }
        }
    }

    override func stopTunnel(with reason: NEProviderStopReason, completionHandler: @escaping () -> Void) {
        // The app dials the tunnel again after a failure, but not after the owner turned it off in
        // Settings or another VPN took the single packet tunnel: it hears that from here.
        if TunnelStop.isOnPurpose(reason), let id = Bundle.main.bundleIdentifier {
            CFNotificationCenterPostNotification(CFNotificationCenterGetDarwinNotifyCenter(), CFNotificationName((id + TunnelStopSignal.suffix) as CFString), nil, nil, true)
        }
        packets.async { self.running = false; completionHandler() }
    }

    private func readPackets() {
        guard running else { return }
        packetFlow.readPackets { packets, protocols in
            self.packets.async {
                guard self.running else { return }
                var reflected: [Data] = []
                for (packet, family) in zip(packets, protocols) where family.int32Value == AF_INET {
                    if let packet = LoopbackPacket.reflect(packet) { reflected.append(packet) }
                }
                if !reflected.isEmpty {
                    guard self.packetFlow.writePackets(reflected, withProtocols: Array(repeating: NSNumber(value: AF_INET), count: reflected.count)) else {
                        self.running = false
                        self.cancelTunnelWithError(NSError(domain: "FamiliarLoopback", code: 1,
                            userInfo: [NSLocalizedDescriptionKey: "The local connection stopped accepting packets. Turn it on again in Familiar Control."]))
                        return
                    }
                }
                self.readPackets()
            }
        }
    }
}
