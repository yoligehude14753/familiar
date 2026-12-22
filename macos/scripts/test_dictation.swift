// 语音输入本机识别自检（test_dictation.sh 调）：用和 Dictation.swift 一样的设置（requiresOnDeviceRecognition、dictation、加标点）识别一段音频文件，
// 证明这台 Mac 能离线识别这种语言。用法：run <音频文件> [zh-CN|en-US] [期望包含的字]。退出码：0 通过 / 1 失败 / 77 环境不满足（SKIP）。不开麦克风，不联网也能跑。
import Foundation
import Speech

let args = CommandLine.arguments
guard args.count >= 2 else { print("用法：run <音频文件> [locale] [期望]"); exit(2) }
let url = URL(fileURLWithPath: args[1])
let id = args.count > 2 ? args[2] : "zh-CN"
let expect = args.count > 3 ? args[3] : ""

// 授权闸门：requestAuthorization 在「没授权又弹不出框」的环境（CI runner、ssh 会话、没给终端授权）里会被 TCC 直接 abort（Abort trap: 6），
// 不是返回 denied，所以未授权时根本不能调它。约定：打印 ⊘ SKIP 和原因、退出 77（test_dictation.sh 收到 77 就整体 SKIP、退出 0，和其他脚本一致）；已授权才真跑。
// 本机想在 .notDetermined 时弹框授权：PAM_DICTATION_ASK=1 bash macos/scripts/test_dictation.sh（要在有界面的终端里）。
setvbuf(stdout, nil, _IOLBF, 0)
let authStatus = SFSpeechRecognizer.authorizationStatus()
if authStatus != .authorized {
    let askOK = authStatus == .notDetermined && ProcessInfo.processInfo.environment["PAM_DICTATION_ASK"] == "1"
    if !askOK {
        let why: String
        switch authStatus {
        case .notDetermined: why = "还没授权（notDetermined）；在有界面的终端设 PAM_DICTATION_ASK=1 重跑会弹框"
        case .denied: why = "语音识别被拒绝（denied）；系统设置 › 隐私与安全性 › 语音识别 里允许运行它的终端"
        case .restricted: why = "语音识别被系统限制（restricted）"
        default: why = "语音识别授权状态 \(authStatus.rawValue)"
        }
        print("⊘ SKIP：\(why)；未授权时 requestAuthorization 会 Abort trap，不调")
        exit(77)
    }
}

guard let r = SFSpeechRecognizer(locale: Locale(identifier: id)) else { print("FAIL 不支持 \(id)"); exit(1) }
print("locale=\(id) supportsOnDevice=\(r.supportsOnDeviceRecognition) auth=\(SFSpeechRecognizer.authorizationStatus().rawValue)")
guard r.supportsOnDeviceRecognition else { print("⊘ SKIP：这台 Mac 没下载 \(id) 的本机识别语言包（系统设置 › 键盘 › 听写 里下载），测不了离线识别"); exit(77) }

let sem = DispatchSemaphore(value: 0)
var status: Int32 = 1
SFSpeechRecognizer.requestAuthorization { st in
    guard st == .authorized else { print("FAIL 语音识别权限 \(st.rawValue)（终端需要在 系统设置 › 隐私与安全性 › 语音识别 里允许）"); sem.signal(); return }
    let req = SFSpeechURLRecognitionRequest(url: url)
    req.requiresOnDeviceRecognition = true
    req.taskHint = .dictation
    if #available(macOS 13, *) { req.addsPunctuation = true }
    _ = r.recognitionTask(with: req) { res, err in
        if let res, res.isFinal {
            let text = res.bestTranscription.formattedString
            let ok = expect.isEmpty || text.contains(expect)
            print("\(ok ? "OK" : "FAIL") 识别结果：\(text)")
            status = ok ? 0 : 1
            sem.signal()
        } else if let err {
            print("FAIL \(err.localizedDescription)")
            sem.signal()
        }
    }
}
if sem.wait(timeout: .now() + 60) == .timedOut { print("FAIL 60 秒没出结果") }
exit(status)
