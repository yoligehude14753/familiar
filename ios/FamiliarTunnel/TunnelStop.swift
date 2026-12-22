// Copyright (c) 2026 Joseph Zhou and contributors. SPDX-License-Identifier: AGPL-3.0-only
// 出处：Poki https://github.com/JosssphZhou/poki @ 291a904c4，native/ios/PokiLoopback/Sources/PokiLoopback/TunnelStop.swift。Familiar 改动：public 去掉，注释里 Poki 换成 Familiar。
import NetworkExtension

/// What the tunnel tells the app when iOS stops it, so the app can tell the owner's choice (or another
/// VPN taking over) from a failure it should dial again after.
enum TunnelStop {
    /// True when the owner, or another VPN, ended the connection: Familiar must not turn it on again.
    static func isOnPurpose(_ reason: NEProviderStopReason) -> Bool {
        switch reason {
        case .userInitiated, .superceded, .providerDisabled, .configurationDisabled, .configurationRemoved, .authenticationCanceled, .userLogout, .userSwitch: true
        default: false
        }
    }
}
