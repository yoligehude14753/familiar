// Copyright (c) 2026 Joseph Zhou and contributors. SPDX-License-Identifier: AGPL-3.0-only
// 改编自 Poki https://github.com/JosssphZhou/poki @ 291a904c4，native/ios-app/Poki/Loopback/LoopbackTunnel.swift。
// Familiar 改动：ObservableObject 代替 @Observable；去掉外部代理 App、自动重连计划和别的 VPN 检测（Familiar 只用自带的本机连接，
// 挂好镜像就关掉）；状态归成 LinkState 的 TunnelFact；文案换成 Familiar 的。
import Foundation
import NetworkExtension

@MainActor
final class LinkTunnel: ObservableObject {
    @Published private(set) var fact: TunnelFact = .off
    private var manager: NETunnelProviderManager?
    private var statusObserver: NSObjectProtocol?
    private var busy = false
    /// 用户在设置里关掉了、或别的 VPN 顶掉了：不自己再连，等用户在引导页点
    private(set) var endedByOwner = false

    /// 读内嵌扩展的 id：签名工具可能改 bundle id
    private let providerID: String? = {
        guard let plugins = Bundle.main.builtInPlugInsURL else { return nil }
        return Bundle(url: plugins.appendingPathComponent("FamiliarTunnel.appex"))?.bundleIdentifier
    }()

    init() {
        if providerID == nil { fact = .unavailable }
        listenForEndedOnPurpose()
        statusObserver = NotificationCenter.default.addObserver(forName: .NEVPNStatusDidChange, object: nil, queue: .main) { [weak self] note in
            MainActor.assumeIsolated {
                guard let self, let connection = note.object as? NEVPNConnection, connection === self.manager?.connection else { return }
                self.updateStatus()
            }
        }
    }

    func refresh() async {
        #if !targetEnvironment(simulator)
        guard providerID != nil, !busy else { return }
        manager = try? await savedManager()
        updateStatus()
        #endif
    }

    /// 打开本机连接。第一次系统会问要不要添加 VPN 配置；没允许就是 .denied。
    func connect() async {
        #if targetEnvironment(simulator)
        fact = .unavailable
        #else
        guard let providerID else { fact = .unavailable; return }
        guard !busy else { return }
        busy = true
        defer { busy = false }
        endedByOwner = false
        do {
            let manager = try await savedManager() ?? NETunnelProviderManager()
            self.manager = manager
            switch manager.connection.status {
            case .connected, .connecting, .reasserting: updateStatus(); return
            default: break
            }
            let proto = NETunnelProviderProtocol()
            proto.providerBundleIdentifier = providerID
            proto.serverAddress = "On this iPhone"
            proto.disconnectOnSleep = false
            proto.includeAllNetworks = false
            manager.protocolConfiguration = proto
            manager.localizedDescription = "Familiar 本机连接"
            manager.isEnabled = true
            // 从不按需自动连：iOS 不能自己把它连上（会顶掉用户别的 VPN）
            manager.isOnDemandEnabled = false
            fact = .connecting
            try await manager.saveToPreferences()
            try await manager.loadFromPreferences()
            try manager.connection.startVPNTunnel()
            updateStatus()
        } catch {
            // 用户在系统弹窗里点了「不允许」，或签名里没有 NetworkExtension
            fact = .denied
        }
        #endif
    }

    func disconnect() {
        guard let manager, manager.connection.status != .disconnected, manager.connection.status != .invalid else { return }
        manager.connection.stopVPNTunnel()
    }

    /// 等到连上或明确失败，最多 seconds 秒
    func waitConnected(seconds: Double) async -> Bool {
        let until = Date().addingTimeInterval(seconds)
        while Date() < until {
            if fact == .connected { return true }
            if fact == .denied || fact == .unavailable || fact == .off { return false }
            try? await Task.sleep(nanoseconds: 300_000_000)
        }
        return fact == .connected
    }

    private func savedManager() async throws -> NETunnelProviderManager? {
        let managers = try await NETunnelProviderManager.loadAllFromPreferences()
        return managers.first { ($0.protocolConfiguration as? NETunnelProviderProtocol)?.providerBundleIdentifier == providerID }
    }

    private func updateStatus() {
        guard providerID != nil else { fact = .unavailable; return }
        switch manager?.connection.status ?? .invalid {
        case .connected: fact = .connected
        case .connecting, .reasserting: fact = .connecting
        case .disconnecting, .disconnected, .invalid: if !(busy && fact == .connecting) { fact = .off }
        @unknown default: fact = .off
        }
    }

    /// 扩展在用户关掉、别的 VPN 顶掉时发 Darwin 通知（FamiliarTunnel/PacketTunnelProvider.swift 的 TunnelStopSignal）
    private func listenForEndedOnPurpose() {
        guard let providerID else { return }
        CFNotificationCenterAddObserver(CFNotificationCenterGetDarwinNotifyCenter(), Unmanaged.passUnretained(self).toOpaque(), { _, observer, _, _, _ in
            guard let observer else { return }
            let tunnel = Unmanaged<LinkTunnel>.fromOpaque(observer).takeUnretainedValue()
            Task { @MainActor in tunnel.endedByOwner = true; tunnel.updateStatus() }
        }, (providerID + ".stopped-on-purpose") as CFString, nil, .deliverImmediately)
    }
}
