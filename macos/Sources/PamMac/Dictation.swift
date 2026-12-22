// 语音输入（voice_input 模块，docs/design/voice-input.md）：输入栏麦克风 → 这台 Mac 本机识别 → 文字流式填回输入框。
// 系统识别这一条只用本机识别；不可用时由网页改用 Core（SFSpeechRecognizer + requiresOnDeviceRecognition：不走 Apple 服务器，本机不支持就报不可用；壳内不放别的识别引擎）。
// 桥（WebView.swift）：页面 → 原生 dictation.status / dictation.start {lang} / dictation.stop / dictation.cancel；
//   原生 → 页面 window.pamNative.dictation({session, kind: partial|final|end|error, text?, reason?})。
// 不可用原因只回代码，名字与 web lib/dictation.ts 的 Reason 一致（unsupported_locale / no_on_device / denied / speech_denied / restricted / no_mic / failed / no_speech），文案在网页；
// 出错事件 failed 多带 os_code（系统给的整数错误码，只进日志 / 诊断）。
// 启动途中被取消回 {error: cancelled}；停止后最终结果的等待上限、离开即停见 DictationRun.swift。
import AppKit
import AVFoundation
import Foundation
import Speech
import WebKit

@MainActor
final class Dictation {
    static let shared = Dictation()
    weak var web: WKWebView?

    /// 一次录音最长（秒）：忘了点停也会自己停，文字留在输入框
    static let maxSeconds: TimeInterval = 120

    private let engine = AVAudioEngine()
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private var session = 0
    private var timer: Timer?
    private var finalTimer: Timer?
    private var run = DictationRun()

    private init() {
        let leave: @Sendable (Notification) -> Void = { _ in Task { @MainActor in Dictation.shared.stop() } }
        NotificationCenter.default.addObserver(forName: Notification.Name(DictationRun.appLeave), object: nil, queue: .main, using: leave)
        for n in DictationRun.workspaceLeave {
            NSWorkspace.shared.notificationCenter.addObserver(forName: Notification.Name(n), object: nil, queue: .main, using: leave)
        }
        for n in DictationRun.distributedLeave {
            DistributedNotificationCenter.default().addObserver(forName: Notification.Name(n), object: nil, queue: .main, using: leave)
        }
    }

    /// 页面语言（zh / en）→ 识别语言；其它值按包语言
    nonisolated static func localeID(_ lang: String?) -> String {
        switch (lang ?? "").lowercased() {
        case let l where l.hasPrefix("en"): return "en-US"
        case let l where l.hasPrefix("zh"): return "zh-CN"
        default: return packLocale.identifier.hasPrefix("en") ? "en-US" : "zh-CN"
        }
    }

    /// 权限状态 → 不可用原因（nil = 不挡）。notDetermined 不挡：点了再弹系统框
    nonisolated static func blockReason(mic: AVAuthorizationStatus, speech: SFSpeechRecognizerAuthorizationStatus) -> String? {
        if mic == .denied { return "denied" }
        if speech == .denied { return "speech_denied" }
        if mic == .restricted || speech == .restricted { return "restricted" }
        return nil
    }

    /// {available, reason?, locale, on_device}：不弹权限框
    func status(lang: String?) -> [String: Any] {
        let id = Self.localeID(lang)
        var out: [String: Any] = ["locale": id, "on_device": true]
        guard let r = SFSpeechRecognizer(locale: Locale(identifier: id)) else {
            out["available"] = false; out["reason"] = "unsupported_locale"; return out
        }
        if !r.supportsOnDeviceRecognition { out["available"] = false; out["reason"] = "no_on_device"; return out }
        if let why = Self.blockReason(mic: AVCaptureDevice.authorizationStatus(for: .audio), speech: SFSpeechRecognizer.authorizationStatus()) {
            out["available"] = false; out["reason"] = why; return out
        }
        if AVCaptureDevice.default(for: .audio) == nil { out["available"] = false; out["reason"] = "no_mic"; return out }
        out["available"] = true
        return out
    }

    /// 开始一次：先要权限（第一次会弹系统框），再开录音。返回 {session} 或 {error: reason}
    func start(lang: String?) async -> [String: Any] {
        if task != nil { cancel() }  // 上一次没收尾：作废，不串文字
        let my = run.begin()
        let id = Self.localeID(lang)
        guard let r = SFSpeechRecognizer(locale: Locale(identifier: id)) else { return ["error": "unsupported_locale"] }
        guard r.supportsOnDeviceRecognition else { return ["error": "no_on_device"] }
        if AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined {
            _ = await AVCaptureDevice.requestAccess(for: .audio)
            guard run.isCurrent(my) else { return ["error": "cancelled"] }  // 等权限框时页面取消了 / 换页了
        }
        if SFSpeechRecognizer.authorizationStatus() == .notDetermined {
            _ = await withCheckedContinuation { (c: CheckedContinuation<SFSpeechRecognizerAuthorizationStatus, Never>) in
                SFSpeechRecognizer.requestAuthorization { c.resume(returning: $0) }
            }
            guard run.isCurrent(my) else { return ["error": "cancelled"] }
        }
        let mic = AVCaptureDevice.authorizationStatus(for: .audio), speech = SFSpeechRecognizer.authorizationStatus()
        if let why = Self.blockReason(mic: mic, speech: speech) { return ["error": why] }
        guard mic == .authorized, speech == .authorized else { return ["error": "speech_denied"] }
        guard AVCaptureDevice.default(for: .audio) != nil else { return ["error": "no_mic"] }

        let req = SFSpeechAudioBufferRecognitionRequest()
        req.requiresOnDeviceRecognition = true  // 硬性本机：不支持时系统报错，不会偷偷走服务器
        req.shouldReportPartialResults = true
        req.taskHint = .dictation
        if #available(macOS 13, *) { req.addsPunctuation = true }

        let input = engine.inputNode
        let fmt = input.outputFormat(forBus: 0)
        guard fmt.sampleRate > 0, fmt.channelCount > 0 else { return ["error": "no_mic"] }
        input.removeTap(onBus: 0)
        input.installTap(onBus: 0, bufferSize: 1024, format: fmt) { [weak req] buf, _ in req?.append(buf) }
        engine.prepare()
        do { try engine.start() } catch {
            input.removeTap(onBus: 0)
            return ["error": "no_mic"]
        }

        session += 1
        let sid = session
        request = req
        task = r.recognitionTask(with: req) { [weak self] result, error in
            let text = result?.bestTranscription.formattedString
            let isFinal = result?.isFinal ?? false
            let code = (error as NSError?)?.code
            Task { @MainActor in self?.handle(sid: sid, text: text, isFinal: isFinal, error: error != nil, code: code) }
        }
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: Self.maxSeconds, repeats: false) { [weak self] _ in
            Task { @MainActor in if self?.session == sid { self?.stop() } }
        }
        return ["session": sid, "locale": id]
    }

    /// 停止录音，等最后一段识别完（final + end 由回调推）；等不到就按已推过的中间结果收尾
    func stop() {
        guard task != nil, engine.isRunning else { return }
        stopAudio()
        request?.endAudio()
        let sid = session
        finalTimer = Timer.scheduledTimer(withTimeInterval: DictationRun.finalWait, repeats: false) { [weak self] _ in
            Task { @MainActor in if self?.session == sid, self?.task != nil { self?.cancel() } }
        }
    }

    /// 作废：不要结果（页面离开、重载、再点一次开始）；启动途中（等权限框）调也算，等完不再开录音
    func cancel() {
        run.cancel()
        guard task != nil || engine.isRunning else { return }
        let sid = session
        stopAudio()
        task?.cancel()
        task = nil; request = nil
        if sid > 0 { emit(["session": sid, "kind": "end"]) }
    }

    private func stopAudio() {
        timer?.invalidate(); timer = nil
        finalTimer?.invalidate(); finalTimer = nil
        if engine.isRunning { engine.stop() }
        engine.inputNode.removeTap(onBus: 0)
    }

    private func handle(sid: Int, text: String?, isFinal: Bool, error: Bool, code: Int?) {
        guard sid == session, task != nil else { return }  // 旧一次的回调
        if let text, !text.isEmpty { emit(["session": sid, "kind": isFinal ? "final" : "partial", "text": text]) }
        guard isFinal || error else { return }
        stopAudio()
        task = nil; request = nil
        // 1110 = 没听到话；216/301 = 被取消；其它错误报 failed 并带系统错误码
        if error, let e = DictationRun.errorEvent(code: code, isFinal: isFinal) {
            var o: [String: Any] = ["session": sid, "kind": "error", "reason": e.reason]
            if let c = e.osCode { o["os_code"] = c }
            emit(o)
        }
        emit(["session": sid, "kind": "end"])
    }

    private func emit(_ o: [String: Any]) {
        guard let web, let d = try? JSONSerialization.data(withJSONObject: o) else { return }
        web.evaluateJavaScript("window.pamNative && window.pamNative.dictation && window.pamNative.dictation(\(String(decoding: d, as: UTF8.self)));")
    }
}
