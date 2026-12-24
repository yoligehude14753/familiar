// 引擎页：显示检测到的推理引擎和机器信息。有在跑的引擎时不用用户确认——模型由 Core 自己接上（OwnMachineModel.linkModel），
// 这里只显示「正在接上模型（引擎 · 模型）…」，接上自动进就绪页；没接上显示原因，可以再试、手动填引擎地址或先跳过。
// 停着的引擎可以在这里启动；guide no_engine → 手动填地址 + 模型（默认收起）；no_weights → 用引擎地址，只填模型名。
// 「测试并完成」只在手动填地址的表单开着时出现（models.test → models.set）。
import SwiftUI

/// 检测结果的引导：no_weights 时给「检测到 X，但没找到模型权重」和要沿用的引擎地址
enum EnginesGuide: Equatable {
    case none
    case noEngine
    case noWeights(name: String, baseURL: String)
}

func enginesGuide(_ d: DetectResult?) -> EnginesGuide {
    switch d?.guide?.kind {
    case "no_engine": return .noEngine
    case "no_weights":
        let e = d?.engines.first(where: { !$0.base_url.isEmpty }) ?? d?.engines.first
        return .noWeights(name: engineDisplayName(e?.kind ?? "unknown"), baseURL: e?.base_url ?? "")
    default: return (d?.engines.isEmpty ?? true) ? .noEngine : .none
    }
}

/// 引擎显示名映射
func engineDisplayName(_ kind: String) -> String {
    switch kind.lowercased() {
    case "strata": return "Strata"
    case "vllm": return "vLLM"
    case "sglang": return "SGLang"
    case "ollama": return "Ollama"
    case "lmstudio": return "LM Studio"
    case "llamacpp": return "llama.cpp"
    case "tgi": return "TGI"
    case "unknown": return L("推理引擎")
    default: return kind
    }
}

/// 引擎页「正在接上模型」一行的文案（纯函数）：name 是「引擎 · 模型」
func enginesLinkingText(_ name: String) -> String {
    name.isEmpty ? L("正在接上模型…") : L("正在接上模型（%@）…", name)
}

/// 引擎视图
struct EnginesView<M: OwnMachineModeling>: View {
    @ObservedObject var model: M
    @State private var manualURL: String = ""
    @State private var manualModel: String = ""
    @State private var showStartConfirm: [String: Bool] = [:]
    @State private var testingInProgress = false
    @State private var testResult: ModelTestResult?
    @State private var showManual = false  // 手动填引擎地址默认收起：有引擎的由 Core 自己接；没算力的用户走 API key / 算力链接，不用填地址和模型名

    private var guide: EnginesGuide { enginesGuide(model.detect) }
    /// 手动填地址的表单开着没有：没权重时一直开着（只填模型名），其余要用户点开
    private var manualOpen: Bool {
        if case .noWeights = guide { return true }
        return showManual
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            // 机器信息
            if let detect = model.detect {
                machineInfoRow(detect)
                    .padding(.bottom, 8)
            }

            // 引擎列表 / 引导
            switch guide {
            case .noEngine:
                noEnginesView()
            case .noWeights(let name, let base):
                noWeightsView(name: name, baseURL: base)
            case .none:
                enginesList(model.detect?.engines ?? [])
            }

            linkBlock()

            if model.detect?.hasGpu == true, model.enginePlan != nil || model.engineInstall != .idle { engineInstallBlock() }

            if let r = testResult, !r.ok { testFailure(r) }

            Spacer()

            HStack(spacing: 12) {
                if manualOpen { testButton() }
                // 正在接上时等结果；其余时候都能先进就绪页，在那里填 API key 或共享算力链接
                if !model.modelLink.isLinking {
                    Button(guide == .noEngine ? L("用 API key 或共享算力链接") : L("先跳过，用 API key 或共享算力链接")) { model.continueWithoutModel() }
                        .buttonStyle(StateButtonStyle())
                        .keyboardShortcut(.defaultAction)
                }
            }
        }
        .padding(24)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .onAppear {
            // 检查需要显示启动确认的引擎
            checkStartConfirmation()
        }
    }

    /// 有在跑的引擎：Core 正在接上 / 没接上的原因（再试一次、手动填地址）
    @ViewBuilder
    private func linkBlock() -> some View {
        switch model.modelLink {
        case .linking(let name):
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                Text(verbatim: enginesLinkingText(name)).type(.body).foregroundStyle(StateColor.textPrimary)
            }
        case .failed(let why):
            VStack(alignment: .leading, spacing: 8) {
                Text(verbatim: L("模型还没接上：%@", why)).type(.caption).foregroundStyle(Color.red).fixedSize(horizontal: false, vertical: true)
                HStack(spacing: 12) {
                    Button(L("再试一次")) { model.linkModel() }.buttonStyle(StateButtonStyle())
                    if guide == .none {
                        Button(showManual ? L("收起") : L("手动填引擎地址")) { toggleManual() }
                            .buttonStyle(.plain).foregroundStyle(StateColor.textSecondary).type(.caption)
                    }
                }
                if guide == .none, showManual { manualFields() }
            }
        case .idle, .choose:
            EmptyView()
        }
    }

    /// 点开手动填地址：地址、模型名空着时先填上在跑的那个引擎的
    private func toggleManual() {
        showManual.toggle()
        guard showManual, manualURL.isEmpty,
              let e = model.detect?.engines.first(where: { model.engineStates[$0.key] == .running && !$0.base_url.isEmpty }) else { return }
        manualURL = e.base_url
        if manualModel.isEmpty { manualModel = e.modelLabel ?? "" }
    }

    /// 手动填：引擎地址 + 模型名
    private func manualFields() -> some View {
        VStack(alignment: .leading, spacing: 4) {
            TextField(L("服务器地址"), text: $manualURL)
                .textFieldStyle(.roundedBorder)

            TextField(L("模型名称"), text: $manualModel)
                .textFieldStyle(.roundedBorder)
        }
    }

    /// 有 GPU 没引擎：按 `install_engine.sh --plan` 的结果给「安装推理引擎（约 N 分钟、占 X GB）」，点了才装
    @ViewBuilder
    private func engineInstallBlock() -> some View {
        switch model.engineInstall {
        case .idle:
            if let plan = model.enginePlan {
                if plan.ok {
                    VStack(alignment: .leading, spacing: 6) {
                        Button(plan.buttonTitle) { model.installEngine() }.buttonStyle(StateButtonStyle())
                        Text(verbatim: plan.text.isEmpty ? L("%@，显存 %d GB；装 Strata 并下载 %@，装好开机自动启动", plan.gpu, plan.vramGB, plan.label)
                                                         : L("%@，显存 %d GB。%@装好开机自动启动。", plan.gpu, plan.vramGB, plan.text))
                            .type(.caption).foregroundStyle(StateColor.textSecondary).fixedSize(horizontal: false, vertical: true)
                    }
                } else {
                    Text(verbatim: L("这台机器暂时装不了推理引擎：%@", plan.unavailableText))
                        .type(.caption).foregroundStyle(StateColor.textSecondary).fixedSize(horizontal: false, vertical: true)
                }
            }
        case .running(let last):
            HStack(alignment: .top, spacing: 8) {
                ProgressView().controlSize(.small)
                VStack(alignment: .leading, spacing: 2) {
                    Text(verbatim: L("正在安装推理引擎，下载期间可以放着不管")).type(.body).foregroundStyle(StateColor.textPrimary)
                    Text(verbatim: last).type(.caption).foregroundStyle(StateColor.textSecondary).lineLimit(2)
                    Button(L("取消安装")) { model.cancelEngineInstall() }.buttonStyle(.plain)
                        .type(.caption).foregroundStyle(StateColor.textSecondary).padding(.top, 2)
                }
            }
        case .done(let models):
            Text(verbatim: models.isEmpty ? L("推理引擎已装好") : L("推理引擎已装好，模型 %@", models.joined(separator: L("、"))))
                .type(.body).foregroundStyle(StateColor.textPrimary)
        case .failed(let e):
            VStack(alignment: .leading, spacing: 6) {
                Text(verbatim: L("安装没成功：%@", e)).type(.caption).foregroundStyle(Color.red).fixedSize(horizontal: false, vertical: true)
                Button(L("重试")) { model.installEngine() }.buttonStyle(StateButtonStyle())
            }
        }
    }

    /// 机器信息行
    private func machineInfoRow(_ detect: DetectResult) -> some View {
        var parts = [
            detect.os,
            L("%d 核", detect.cpu_cores),
            L("%d GB 内存", detect.mem_gb),
            L("%d GB 可用", detect.disk_free_gb)
        ]
        if let gpuInfo = detect.gpu_info {
            parts.append(gpuInfo)
        }
        let infoText = parts.joined(separator: " · ")

        return Text(verbatim: infoText)
            .type(.caption)
            .foregroundStyle(StateColor.textSecondary)
    }

    /// 引擎列表
    private func enginesList(_ engines: [DetectEngine]) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            ForEach(engines, id: \.key) { engine in
                engineRow(engine)
            }
        }
    }

    /// 单个引擎行
    private func engineRow(_ engine: DetectEngine) -> some View {
        let state = model.engineStates[engine.key] ?? .stopped
        let displayName = engineDisplayName(engine.kind)
        let modelName = modelDisplayName(engine)

        return VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 12) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(verbatim: displayName)
                        .type(.body)
                        .foregroundStyle(StateColor.textPrimary)

                    // 用哪个模型由 Core 接上时自己定（之后可以在 设置 › 模型 里换），这里只显示
                    Text(verbatim: modelName)
                        .type(.caption)
                        .foregroundStyle(StateColor.textSecondary)

                    // 状态显示
                    engineStateView(state, engine: engine)
                }

                Spacer()
            }
            .padding(12)
            .background(StateColor.fillSecondary, in: RoundedRectangle(cornerRadius: 12, style: .continuous))

            // 启动确认卡片
            if showStartConfirm[engine.key] == true {
                startConfirmCard(engine)
            }
        }
    }

    /// 引擎状态视图
    @ViewBuilder
    private func engineStateView(_ state: EngineRunState, engine: DetectEngine) -> some View {
        switch state {
        case .running:
            HStack(spacing: 4) {
                Image(systemName: "checkmark.circle.fill")
                    .foregroundStyle(Color.green)
                Text(verbatim: L("运行中"))
                    .type(.caption)
                    .foregroundStyle(StateColor.textSecondary)
            }

        case .starting(let auto):
            HStack(spacing: 6) {
                ProgressView()
                    .scaleEffect(0.7)
                    .frame(width: 12, height: 12)
                if auto, let reason = engine.auto_start_reason {
                    Text(verbatim: L("正在自动启动 · %@", reason))
                        .type(.caption)
                        .foregroundStyle(StateColor.textSecondary)
                } else {
                    Text(verbatim: L("正在启动"))
                        .type(.caption)
                        .foregroundStyle(StateColor.textSecondary)
                }
            }

        case .failed(let msg):
            VStack(alignment: .leading, spacing: 4) {
                Text(verbatim: L("启动失败：%@", msg))
                    .type(.caption)
                    .foregroundStyle(Color.red)
                Button(L("启动")) {
                    model.startEngine(key: engine.key)
                }
                .buttonStyle(StateButtonStyle())
            }

        case .skipped:
            Text(verbatim: L("未启动"))
                .type(.caption)
                .foregroundStyle(StateColor.textSecondary)

        case .stopped:
            // stopped 且 auto_start != true 时由 onAppear 中的 checkStartConfirmation 触发确认卡
            EmptyView()
        }
    }

    /// 启动确认卡片
    private func startConfirmCard(_ engine: DetectEngine) -> some View {
        let displayName = engineDisplayName(engine.kind)
        let modelName = modelDisplayName(engine)
        // 有多个权重时检测给的说明是「请选择要用哪个」，这里不让选（引擎加载哪个就用哪个），换一句
        let reason = engine.needs_choice == true ? L("本机有多个模型，启动后用引擎加载的那一个") : (engine.auto_start_reason ?? "")

        return VStack(alignment: .leading, spacing: 12) {
            Text(verbatim: L("检测到 %@ · %@（未启动）。%@。要启动吗？", displayName, modelName, reason))
                .type(.body)
                .foregroundStyle(StateColor.textPrimary)
                .fixedSize(horizontal: false, vertical: true)

            HStack(spacing: 12) {
                Button(L("启动")) {
                    showStartConfirm[engine.key] = false
                    model.startEngine(key: engine.key)
                }
                .buttonStyle(StateButtonStyle())

                Button(L("暂不")) {
                    showStartConfirm[engine.key] = false
                    model.skipEngine(key: engine.key)
                }
                .buttonStyle(StateButtonStyle())
            }
        }
        .padding(12)
        .background(StateColor.fillSecondary, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }

    /// 没有引擎时的视图
    private func noEnginesView() -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(verbatim: L("这台机器上没有推理引擎"))
                .type(.body)
                .foregroundStyle(StateColor.textPrimary)
            Text(verbatim: L("可以直接用模型来源的 API key，或朋友分享的共享算力链接，不用填地址和模型名。"))
                .type(.caption)
                .foregroundStyle(StateColor.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
            Button(showManual ? L("收起") : L("我有推理引擎地址")) { showManual.toggle() }
                .buttonStyle(.plain).foregroundStyle(StateColor.textSecondary).type(.caption)

            if showManual { manualFields() }
        }
    }

    /// 有引擎服务但没找到权重：地址用引擎的 base_url，只让用户填模型名
    private func noWeightsView(name: String, baseURL: String) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(verbatim: L("检测到 %@，但没找到模型权重，请手动填写模型名", name))
                .type(.body)
                .foregroundStyle(StateColor.textPrimary)
                .fixedSize(horizontal: false, vertical: true)
            if !baseURL.isEmpty {
                Text(verbatim: baseURL)
                    .type(.caption)
                    .foregroundStyle(StateColor.textSecondary)
            }
            TextField(L("模型名称"), text: $manualModel)
                .textFieldStyle(.roundedBorder)
        }
        .onAppear {
            if manualURL.isEmpty { manualURL = baseURL }
        }
    }

    /// 测试没过：每项结果和说明
    private func testFailure(_ r: ModelTestResult) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            if let e = r.error, !e.isEmpty {
                Text(verbatim: e).type(.caption).foregroundStyle(Color.red)
            }
            ForEach(r.checks.filter { !$0.ok }, id: \.name) { c in
                Text(verbatim: L("%@：%@", c.name, c.detail ?? L("没通过"))).type(.caption).foregroundStyle(Color.red)
            }
        }
    }

    /// 测试按钮：只测手动填的地址 + 模型名
    private func testButton() -> some View {
        Button {
            Task {
                testingInProgress = true
                testResult = nil
                testResult = await model.testModel(key: manualURL, model: manualModel)
                testingInProgress = false
            }
        } label: {
            if testingInProgress {
                HStack(spacing: 8) {
                    ProgressView()
                        .scaleEffect(0.8)
                    Text(verbatim: L("测试中..."))
                        .type(.body)
                }
            } else {
                Text(verbatim: L("测试并完成"))
                    .type(.body)
            }
        }
        .buttonStyle(StateButtonStyle())
        .disabled(!canTest())
    }

    // MARK: - 辅助函数

    /// 获取引擎的模型名称显示
    private func modelDisplayName(_ engine: DetectEngine) -> String {
        engine.modelLabel ?? L("模型未知")
    }

    /// 判断是否可以测试：地址和模型名都填了
    private func canTest() -> Bool {
        !testingInProgress && !manualURL.isEmpty && !manualModel.isEmpty
    }
}

// MARK: - 检查启动确认需求

extension EnginesView {
    /// 检查并显示启动确认卡片
    func checkStartConfirmation() {
        guard let engines = model.detect?.engines else { return }

        for engine in engines {
            let state = model.engineStates[engine.key] ?? .stopped
            if case .stopped = state, engine.auto_start != true {
                showStartConfirm[engine.key] = true
            }
        }
    }
}
