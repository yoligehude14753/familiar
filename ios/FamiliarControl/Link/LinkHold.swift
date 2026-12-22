// Copyright (c) 2026 Joseph Zhou and contributors. SPDX-License-Identifier: AGPL-3.0-only
// 出处：Poki https://github.com/JosssphZhou/poki @ 291a904c4，native/ios-app/Poki/Runtime/KeepAlive.swift 与 BackgroundKeeper.swift。
// Familiar 改动：合成一个按次数计的 hold()/release()（手机任务开始、结束时调），去掉 iOS 26 continued run 和配对时的定位；
// 定位只在静音音频放不了时兜底，且只用用户已经给过的授权，这里不弹授权框。位置不读、不传。
import AVFoundation
import CoreLocation
import UIKit

/// 替你操作期间留在后台不被挂起：静音音频（和别的声音混着放），放不了时用最粗的定位顶上。
@MainActor
final class LinkHold: NSObject, CLLocationManagerDelegate {
    private var count = 0
    private var engine: AVAudioEngine?
    private var player: AVAudioPlayerNode?
    private var interruption: NSObjectProtocol?
    private let manager = CLLocationManager()
    private var locating = false
    private var grace: UIBackgroundTaskIdentifier = .invalid

    var isOn: Bool { count > 0 }

    override init() {
        super.init()
        manager.delegate = self
        manager.desiredAccuracy = kCLLocationAccuracyThreeKilometers
        manager.distanceFilter = CLLocationDistanceMax
        manager.pausesLocationUpdatesAutomatically = false
    }

    func hold() {
        count += 1
        guard count == 1 else { return }
        // 切到后台那一刻到音频起来之间的空档
        grace = UIApplication.shared.beginBackgroundTask(withName: "familiar.hold") { [weak self] in self?.endGrace() }
        startAudio()
        watchInterruptions()
    }

    func release() {
        guard count > 0 else { return }
        count -= 1
        guard count == 0 else { return }
        if let interruption { NotificationCenter.default.removeObserver(interruption) }
        interruption = nil
        stopAudio()
        stopLocation()
        endGrace()
    }

    private func endGrace() {
        if grace != .invalid { UIApplication.shared.endBackgroundTask(grace); grace = .invalid }
    }

    private func startAudio() {
        guard engine == nil else { return }
        do {
            let session = AVAudioSession.sharedInstance()
            try session.setCategory(.playback, options: [.mixWithOthers])
            try session.setActive(true)
            let engine = AVAudioEngine()
            let player = AVAudioPlayerNode()
            engine.attach(player)
            let format = engine.mainMixerNode.outputFormat(forBus: 0)
            engine.connect(player, to: engine.mainMixerNode, format: format)
            guard let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(format.sampleRate)) else {
                throw NSError(domain: "FamiliarHold", code: 1)
            }
            buffer.frameLength = buffer.frameCapacity // 全零：静音
            engine.mainMixerNode.outputVolume = 0
            try engine.start()
            player.scheduleBuffer(buffer, at: nil, options: .loops)
            player.play()
            self.engine = engine
            self.player = player
            stopLocation()
        } catch {
            startLocation()
        }
    }

    private func stopAudio() {
        guard let engine else { return }
        engine.stop()
        self.engine = nil
        player = nil
        try? AVAudioSession.sharedInstance().setActive(false, options: [.notifyOthersOnDeactivation])
    }

    /// 别的 App 放声音会打断：打断期间定位顶上，结束后音频重新起来
    private func watchInterruptions() {
        guard interruption == nil else { return }
        interruption = NotificationCenter.default.addObserver(forName: AVAudioSession.interruptionNotification, object: nil, queue: .main) { [weak self] note in
            guard let raw = note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt,
                  let type = AVAudioSession.InterruptionType(rawValue: raw) else { return }
            Task { @MainActor in
                guard let self, self.isOn else { return }
                switch type {
                case .began:
                    self.startLocation()
                case .ended:
                    try? AVAudioSession.sharedInstance().setActive(true)
                    if let engine = self.engine, !engine.isRunning {
                        if (try? engine.start()) != nil { self.player?.play(); self.stopLocation() }
                    } else if self.engine == nil {
                        self.startAudio()
                    } else {
                        self.stopLocation()
                    }
                @unknown default: break
                }
            }
        }
    }

    private func startLocation() {
        let status = manager.authorizationStatus
        guard status == .authorizedAlways || status == .authorizedWhenInUse, !locating else { return }
        locating = true
        manager.allowsBackgroundLocationUpdates = true
        manager.showsBackgroundLocationIndicator = status != .authorizedAlways
        manager.startUpdatingLocation()
    }

    private func stopLocation() {
        guard locating else { return }
        locating = false
        manager.stopUpdatingLocation()
    }

    nonisolated func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {}
    nonisolated func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {}
}
