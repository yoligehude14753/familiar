import SwiftUI

/// 「用自己的机器当 Core」安装进度页：固定 6 步，每步带预计用时，已完成的打 ✓，当前步骤显示文字 + 假进度条，出错打 ✗ 并给中文说明和「重试」。
/// 假进度：0.6 s 内平滑到 30%，之后越来越慢，最多停在 90%；stepState 变 done 立刻 100%。减弱动态时不做动画。
/// 文案映射和进度曲线是纯函数（errorText / fakeProgress），测试见 macos/scripts/test_install_progress.sh。
struct InstallProgressView<M: OwnMachineModeling>: View {
    @ObservedObject var model: M
    @Environment(\.accessibilityReduceMotion) private var reduce
    /// 当前步骤开始计时的时刻和它对应的步骤号；step 变化时重置
    @State private var stepStart = Date()
    @State private var startedStep = -1

    /// 固定 6 步，顺序同服务端安装流程
    static var steps: [String] { [L("连接服务器"), L("检查系统"), L("下载 Familiar"), L("安装并启动"), L("连上 Familiar 通道"), L("检测模型引擎")] }
    /// 每步预计用时（国内网络、第一次装的量级；装过的机器会快很多），和 steps 一一对应
    static var estimates: [String] { [L("约 5 秒"), L("约 10 秒"), L("约 10 秒"), L("1–3 分钟"), L("约 5 秒"), L("约 10 秒")] }

    /// 按错误 code 给中文说明；不认识的 code 回落 message 原文
    static func errorText(code: String, message: String) -> String {
        switch code {
        case "hostUnreachable": return L("连不上服务器，检查地址和端口")
        case "authFailed": return L("用户名或密码不对")
        case "hostFingerprintMismatch", "hostIdMismatch": return L("服务器身份变了，可能被冒充，已停止")
        case "permissionDenied": return L("这个用户没有 sudo 权限，或 sudo 密码不对")
        case "pairingExpired": return L("加入码过期了，点重试重新开始")
        case "claimFailed": return L("首次登录没通过，点重试重新开始")
        default: return InstallFailureText.parts(message).line
        }
    }

    /// 错误说明里的原始报错（放「查看详情」）：只有没有固定文案的错误才有（脚本 / 命令的原话，多半是英文）
    static func errorDetail(code: String, message: String) -> String? {
        switch code {
        case "hostUnreachable", "authFailed", "hostFingerprintMismatch", "hostIdMismatch", "permissionDenied", "pairingExpired", "claimFailed": return nil
        default: return InstallFailureText.parts(message).detail
        }
    }

    /// 假进度（0...1）：前 0.6 s 用 smoothstep 平滑到 0.3，之后按指数趋近 0.9（时间常数 8 s），永远不超过 0.9；done 时为 1
    static func fakeProgress(elapsed: TimeInterval, done: Bool) -> Double {
        if done { return 1 }
        let t = max(0, elapsed)
        if t <= 0.6 {
            let x = t / 0.6
            return 0.3 * x * x * (3 - 2 * x)
        }
        return min(0.9, 0.9 - 0.6 * exp(-(t - 0.6) / 8))
    }

    static var fingerprintExplain: String { L("如果你最近重装过这台服务器的系统，指纹变了是正常的；如果没有，可能有人在你和服务器之间冒充它，这时不要继续，先找服务器商核对。") }

    /// 当前步骤已耗时：计时还记在别的步骤上（step 刚变、onChange 还没跑）时按 0 算，避免新步骤进度条先闪到旧步骤的进度再倒退
    static func elapsed(now: Date, start: Date, startedStep: Int, step: Int) -> TimeInterval {
        startedStep == step ? max(0, now.timeIntervalSince(start)) : 0
    }

    /// 当前步骤的错误说明：优先 model.error（按 code 映射），其次 stepState 里的 error 文字
    private var errorMessage: String? {
        if let e = model.error { return Self.errorText(code: e.code, message: e.message) }
        if case .error(let s) = model.stepState { return s }
        return nil
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            ForEach(Array(Self.steps.enumerated()), id: \.offset) { i, title in
                row(i, title)
            }
            if errorMessage == nil && model.reconnecting {
                Text(L("和服务器的连接断了，安装还在服务器上跑，正在重连…")).type(.caption).foregroundStyle(StateColor.textPrimary)
                    .fixedSize(horizontal: false, vertical: true).padding(.top, 4)
            }
            if let msg = errorMessage {
                Text(verbatim: msg).type(.body).foregroundStyle(StateColor.textPrimary)
                    .fixedSize(horizontal: false, vertical: true).padding(.top, 4)
                    .accessibilityAddTraits(.isStaticText)
                if let e = model.error, let d = Self.errorDetail(code: e.code, message: e.message) {
                    DisclosureGroup {
                        Text(verbatim: d).type(.caption).foregroundStyle(StateColor.textSecondary).textSelection(.enabled)
                            .fixedSize(horizontal: false, vertical: true)
                    } label: {
                        Text(L("查看详情"))
                    }.type(.caption).foregroundStyle(StateColor.textSecondary)
                }
                if model.error?.code == "hostFingerprintMismatch" {
                    // ssh 指纹变了：说清两种可能，用户确认是自己重装的才继续（原则 10：交给用户，确认后从原地接着做）
                    Text(verbatim: Self.fingerprintExplain).type(.caption).foregroundStyle(StateColor.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                    Button(L("这是我重装的，继续")) { stepStart = Date(); startedStep = model.step; model.trustNewHostKey() }
                        .buttonStyle(StateButtonStyle())
                    Button(L("不是，回去改")) { model.backToForm() }.buttonStyle(.plain)
                } else {
                    Button(L("重试")) { stepStart = Date(); startedStep = model.step; model.retry() }
                        .buttonStyle(StateButtonStyle())
                }
            }
        }
        .frame(maxWidth: 360, alignment: .leading)
        .padding(.horizontal, 24)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .center)
        .background(StateColor.bgPrimary)
        .onAppear { stepStart = Date(); startedStep = model.step }
        .onChange(of: model.step) { _, s in stepStart = Date(); startedStep = s }
    }

    @ViewBuilder private func row(_ i: Int, _ title: String) -> some View {
        let isCurrent = i == model.step
        let failed = isCurrent && errorMessage != nil
        let done = i < model.step || (isCurrent && model.stepState == .done)
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                // 状态标记：✓ 已完成 / ✗ 出错 / • 进行中或未开始
                Text(verbatim: failed ? "✗" : (done ? "✓" : "•")).type(.body)
                    .foregroundStyle(failed || done || isCurrent ? StateColor.textPrimary : StateColor.textSecondary)
                    .frame(width: 16).accessibilityHidden(true)
                Text(verbatim: title).type(isCurrent ? .cardTitle : .body)
                    .foregroundStyle(i <= model.step ? StateColor.textPrimary : StateColor.textSecondary)
                if !done && !failed {
                    Spacer(minLength: 8)
                    Text(verbatim: Self.estimates[i]).type(.caption).foregroundStyle(StateColor.textSecondary)
                }
            }
            .accessibilityElement(children: .combine)
            .accessibilityValue(Text(failed ? L("出错") : (done ? L("已完成") : (isCurrent ? L("进行中") : L("未开始")))))
            if isCurrent && !failed {
                // 减弱动态：降低刷新频率、不做插值动画，进度只是阶梯式更新
                TimelineView(.periodic(from: stepStart, by: reduce ? 1 : 1.0 / 30)) { ctx in
                    let p = Self.fakeProgress(elapsed: Self.elapsed(now: ctx.date, start: stepStart, startedStep: startedStep, step: model.step), done: model.stepState == .done)
                    ProgressView(value: p).progressViewStyle(.linear).tint(StateColor.textPrimary)
                        .padding(.leading, 24)
                        .animation(reduce ? nil : .easeOut(duration: 0.15), value: p)
                        .accessibilityLabel(title)
                        .accessibilityValue("\(Int((p * 100).rounded()))%")
                }
            }
        }
    }
}
