// 「用自己的机器当 Core」一键配置的最后一页：就绪页。列模型、对话、云电脑、独立数据空间、主动产出五项，任何状态都不挡「开始使用」。
// 云电脑一项由 model 发起 BrowserSelfCheck.run（GET /v1/browser/selfcheck），客户端 10 秒总超时；超时 / 报错 / 非 200 / 解析不了一律「未验证」，绝不报 ok。
// 模型一行没好时：「填 API key / 输入共享算力链接」之外有「让 Familiar 帮我配」（Core 的 models.autosetup {lan: true}：本机有引擎直接接上，
// 局域网里找到的列出来每个一个「接上」→ models.adopt，没找到 / 没通过显示原因）。
// 测试：macos/scripts/test_ready_view.sh
import Foundation
import SwiftUI

/// 云电脑自检客户端。session 默认 .shared：App 启动时注册了 TunnelURLProtocol（PamMacApp.swift），
/// 发往当前 Core（含名册 / 出厂入口里的地址）的 /v1/ 请求在 Noise 连上时自动走加密通道；中继地址先经 url(base:tunnelHost:) 改写。
enum BrowserSelfCheck {
    static let path = "v1/browser/selfcheck"

    static func run(base: URL, accessToken: String, session: URLSession = .shared, timeout: TimeInterval = 10) async -> BrowserCheck {
        guard let url = url(base: base, tunnelHost: Tunnel.current?.host) else {
            return BrowserCheck(status: .unverified, reason: L("经 Familiar 通道时要先建好加密连接"))
        }
        var req = URLRequest(url: url)
        req.httpMethod = "GET"
        req.timeoutInterval = timeout
        req.setValue("Bearer " + accessToken, forHTTPHeaderField: "Authorization")
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        // 总超时：请求和计时器赛跑，先到的为准，另一个取消
        return await withTaskGroup(of: BrowserCheck?.self) { g in
            g.addTask {
                do {
                    let (data, resp) = try await session.data(for: req)
                    return parse(status: (resp as? HTTPURLResponse)?.statusCode ?? 0, body: data)
                } catch {
                    if Task.isCancelled { return nil }
                    return BrowserCheck(status: .unverified, reason: L("请求失败：%@", error.localizedDescription))
                }
            }
            g.addTask {
                try? await Task.sleep(nanoseconds: UInt64(max(0, timeout) * 1_000_000_000))
                return Task.isCancelled ? nil : BrowserCheck(status: .unverified, reason: L("检查超时（%d 秒）", Int(timeout.rounded())))
            }
            var out = BrowserCheck(status: .unverified, reason: L("检查超时（%d 秒）", Int(timeout.rounded())))
            for await r in g { if let r { out = r; break } }
            g.cancelAll()
            return out
        }
    }

    /// 请求地址。中继地址 <relay>/h/<host_id> 不转 HTTP，只能走 Noise 里的 HTTP：TunnelURLProtocol 只认路径以 /v1/ 开头、
    /// 主机是当前隧道的请求，所以去掉 /h/<host_id> 前缀拼到中继根上，隧道收到的路径就是 /v1/browser/selfcheck。
    /// 当前没有连到这个中继的隧道时返回 nil（直连中继必然拿不到结果，直接判未验证）。
    /// 注意：隧道只记主机，同一中继上连的是不是这台 host_id 由调用方（model）保证。
    static func url(base: URL, tunnelHost: String?) -> URL? {
        let s = base.absoluteString
        guard let r = s.range(of: #"/h/[a-z2-7]{16}/?$"#, options: .regularExpression) else { return base.appendingPathComponent(path) }
        guard let root = URL(string: String(s[..<r.lowerBound])), let h = root.host,
              h + (root.port.map { ":\($0)" } ?? "") == tunnelHost else { return nil }
        return root.appendingPathComponent(path)
    }

    /// 解析 {status, reason, checked_ms}；只有 HTTP 200 且 status 是 ok / failed / unverified 才照搬，其余都算未验证
    static func parse(status code: Int, body: Data) -> BrowserCheck {
        guard code == 200 else { return BrowserCheck(status: .unverified, reason: "HTTP \(code)") }
        guard let o = (try? JSONSerialization.jsonObject(with: body)) as? [String: Any], let s = o["status"] as? String else {
            return BrowserCheck(status: .unverified, reason: L("返回内容无法解析"))
        }
        let reason = (o["reason"] as? String) ?? ""
        switch BrowserStatus(rawValue: s) {
        case .ok?: return BrowserCheck(status: .ok, reason: reason)
        case .failed?: return BrowserCheck(status: .failed, reason: reason.isEmpty ? L("检查未通过") : reason)
        case .unverified?: return BrowserCheck(status: .unverified, reason: reason.isEmpty ? L("未给出原因") : reason)
        case nil: return BrowserCheck(status: .unverified, reason: L("未知状态 %@", s))
        }
    }
}

/// 就绪页每一项的显示：图标种类 + 右侧文字（纯函数，测试直接比字符串）
enum ReadyLine: Equatable {
    case checking, ok, failed(String), unverified(String)

    static func browser(_ b: BrowserCheck?) -> ReadyLine {
        guard let b else { return .checking }
        switch b.status {
        case .ok: return .ok
        case .failed: return .failed(b.reason)
        case .unverified: return .unverified(b.reason)
        }
    }

    /// 模型一行：nil = 正在读 models.list；false = 一个可用来源都没有
    static func model(_ ready: Bool?) -> ReadyLine {
        guard let ready else { return .checking }
        return ready ? .ok : .failed(L("还没有"))
    }

    var text: String {
        switch self {
        case .checking: return L("正在检查…")
        case .ok: return "✓"
        case .failed(let r): return L("✗ %@", r)
        case .unverified(let r): return L("未验证：%@", r)
        }
    }
}

/// 就绪页「还没有可用的模型」的文案（同 web components/NoModelEntry.tsx）
enum ReadyCopy {
    static func noModel(share: Bool) -> String {
        share ? L("还没有可用的模型。填一个模型来源的 API key，或者输入朋友分享的共享算力链接，就能开始。") : L("还没有可用的模型。填一个模型来源的 API key 就能开始。")
    }
    static func setupButton(share: Bool) -> String { share ? L("填 API key 或输入共享算力链接") : L("填 API key") }

    /// 「让 Familiar 帮我配」进行中的一行：name 为空 = Core 还在找引擎；有名字 = 正在接上它
    static func linking(_ name: String) -> String {
        name.isEmpty ? L("正在找这台机器和它局域网里的推理引擎，可能要一分钟…") : L("正在接上 %@…", name)
    }
    /// 候选一行的标题：`名字 · 主机`
    static func candidateTitle(_ c: EngineCandidate) -> String {
        [c.name, c.host].filter { !$0.isEmpty }.joined(separator: " · ")
    }
}

struct ReadyView<M: OwnMachineModeling>: View {
    @ObservedObject var model: M

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(verbatim: L("已就绪")).type(.pageTitle).foregroundStyle(StateColor.textPrimary)
                .accessibilityAddTraits(.isHeader)
            Text(verbatim: L("你服务器上的 Familiar 已经能用了")).type(.body).foregroundStyle(StateColor.textSecondary)
                .padding(.top, 4)
            VStack(spacing: 0) {
                row(L("模型"), ReadyLine.model(model.modelReady))  // Core 接上模型后进来的是 ✓；引擎页「先跳过」进来的看 models.list.usable
                row(L("对话"), .ok)
                row(L("云电脑"), ReadyLine.browser(model.browser))
                row(L("数据单独存放"), .ok)  // install_core.sh 只用 ~/.pam-own，不碰那台机器上已有的 Core 数据
                row(L("主动产出"), .ok)  // 新装 Core 默认开（pam init），主动程度在 设置 › 主动 里调
            }
            .background(StateColor.fillSecondary, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
            .padding(.top, 16)
            if model.modelReady == false {
                // 打开 web 的 设置 › 模型 › 添加来源（ModelSetupEntry.hash），和 web 就绪页 / 一键模型向导是同一个入口
                VStack(alignment: .leading, spacing: 8) {
                    Text(verbatim: ReadyCopy.noModel(share: model.shareAvailable)).type(.body).foregroundStyle(StateColor.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                    Button(ReadyCopy.setupButton(share: model.shareAvailable)) { model.setupModel() }.buttonStyle(StateButtonStyle())
                    // Core 自己找引擎、登记、自检（models.autosetup {lan: true}）；旧 Core 没有这个能力就不给按钮
                    if model.canAutoSetup, !model.modelLink.isLinking {
                        Button(L("让 Familiar 帮我配")) { model.autoSetupModel() }.buttonStyle(StateButtonStyle())
                    }
                    autoSetupResult
                }
                .padding(.top, 12)
            }
            HStack {
                Spacer()
                Button(L("开始使用")) { model.finish() }.buttonStyle(StateButtonStyle())
            }
            .padding(.top, 16)
        }
        .frame(maxWidth: 360)
        .padding(.horizontal, 24)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .center)
        .background(StateColor.bgPrimary)
    }

    /// 「让 Familiar 帮我配」的结果：正在找 / 局域网里的候选（每个一个「接上」）/ 没成的原因
    @ViewBuilder private var autoSetupResult: some View {
        switch model.modelLink {
        case .idle:
            EmptyView()
        case .linking(let name):
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                Text(verbatim: ReadyCopy.linking(name)).type(.caption).foregroundStyle(StateColor.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        case .choose(let candidates):
            VStack(alignment: .leading, spacing: 8) {
                Text(verbatim: L("这台机器上没有在跑的引擎，局域网里找到这些，点「接上」就用它：")).type(.caption).foregroundStyle(StateColor.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
                ForEach(candidates, id: \.baseURL) { c in
                    HStack(spacing: 8) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(verbatim: ReadyCopy.candidateTitle(c)).type(.body).foregroundStyle(StateColor.textPrimary)
                            if !c.model.isEmpty { Text(verbatim: c.model).type(.caption).foregroundStyle(StateColor.textSecondary) }
                        }
                        Spacer(minLength: 8)
                        Button(L("接上")) { model.adoptEngine(c) }.buttonStyle(StateButtonStyle())
                    }
                    .padding(.horizontal, 12).padding(.vertical, 8)
                    .background(StateColor.fillSecondary, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                }
            }
        case .failed(let why):
            Text(verbatim: why).type(.caption).foregroundStyle(StateColor.textSecondary).fixedSize(horizontal: false, vertical: true)
        }
    }

    private func row(_ title: String, _ line: ReadyLine) -> some View {
        HStack(spacing: 8) {
            Text(verbatim: title).type(.body).foregroundStyle(StateColor.textPrimary)
            Spacer(minLength: 8)
            if line == .checking { ProgressView().controlSize(.small) }
            Text(verbatim: line.text).type(.body)
                .foregroundStyle(line == .ok ? StateColor.textPrimary : StateColor.textSecondary)
                .multilineTextAlignment(.trailing).fixedSize(horizontal: false, vertical: true)
        }
        .padding(.horizontal, 16).frame(minHeight: 44)
        .accessibilityElement(children: .combine)
    }
}
