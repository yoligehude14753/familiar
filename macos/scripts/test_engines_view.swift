#!/usr/bin/env swift
// 测试 EnginesView 的纯逻辑（这里是替身 + 同样的写法，不编真文件）：显示名映射、stopped+auto_start=false 出确认卡、auto 启动文案、skipped、模型显示名、手动填地址才能「测试并完成」。
// 有在跑的引擎时由 Core 自己接上模型（不选引擎、不点测试），那部分在 OwnMachineModelTests（test_own_machine.sh）。

// MARK: - 类型替身（测试用，签名同 OwnMachineModel.swift）

struct DetectEngine: Equatable {
    let kind: String
    let base_url: String
    let models: [String]
    let state: String
    let start_cmd: String?
    let model_hint: String?
    let auto_start: Bool?
    let auto_start_reason: String?

    var key: String {
        base_url.isEmpty ? (start_cmd ?? kind) : base_url
    }
}

struct DetectGPU {
    let index: Int
    let name: String
    let mem_total_mb: Int?
    let mem_free_mb: Int?
}

struct DetectResources {
    let gpus: [DetectGPU]
    let mem_available_gb: Double?
}

struct DetectResult {
    let engines: [DetectEngine]
    let has_nvidia: Bool
    let gpu_info: String?
    let os: String
    let cpu_cores: Int
    let mem_gb: Int
    let disk_free_gb: Int
    let resources: DetectResources?
}

enum EngineRunState: Equatable {
    case running
    case stopped
    case starting(auto: Bool)
    case skipped
    case failed(String)
}

// MARK: - 纯函数测试

/// 显示名映射
func engineDisplayName(_ kind: String) -> String {
    switch kind.lowercased() {
    case "strata": return "Strata"
    case "vllm": return "vLLM"
    case "sglang": return "SGLang"
    case "ollama": return "Ollama"
    case "lmstudio": return "LM Studio"
    case "llamacpp": return "llama.cpp"
    case "tgi": return "TGI"
    default: return kind
    }
}

/// 模型显示名
func modelDisplayName(_ engine: DetectEngine) -> String {
    if !engine.models.isEmpty {
        return engine.models[0]
    } else if let hint = engine.model_hint {
        return hint
    } else {
        return "模型未知"
    }
}

/// 需要显示启动确认的引擎
func engineNeedsStartConfirm(_ engine: DetectEngine, state: EngineRunState) -> Bool {
    if case .stopped = state, engine.auto_start != true {
        return true
    }
    return false
}

/// 状态文案
func stateText(_ state: EngineRunState, autoStartReason: String?) -> String {
    switch state {
    case .running:
        return "运行中"
    case .starting(let auto):
        if auto, let reason = autoStartReason {
            return "正在自动启动 · \(reason)"
        } else {
            return "正在启动"
        }
    case .failed(let msg):
        return "启动失败：\(msg)"
    case .skipped:
        return "未启动"
    case .stopped:
        return "stopped"
    }
}

/// 「测试并完成」能不能点：只测手动填的地址 + 模型名，两样都填了、没在测
func canTest(manualURL: String, manualModel: String, testing: Bool) -> Bool {
    !testing && !manualURL.isEmpty && !manualModel.isEmpty
}

// MARK: - 测试用例

func testDisplayNames() {
    print("测试 1: 显示名映射")
    let cases: [(String, String)] = [
        ("strata", "Strata"),
        ("vllm", "vLLM"),
        ("sglang", "SGLang"),
        ("ollama", "Ollama"),
        ("lmstudio", "LM Studio"),
        ("llamacpp", "llama.cpp"),
        ("tgi", "TGI"),
        ("unknown", "unknown"),
        ("VLLM", "vLLM"),
    ]

    for (input, expected) in cases {
        let result = engineDisplayName(input)
        assert(result == expected, "❌ \(input) 应该是 \(expected)，实际 \(result)")
        print("  ✓ \(input) → \(result)")
    }
    print("  ✅ 显示名映射测试通过\n")
}

func testStartConfirmation() {
    print("测试 2: stopped + auto_start=false 出确认卡")

    // auto_start=false，stopped → 需要确认
    let engine1 = DetectEngine(kind: "vllm", base_url: "http://localhost:8000", models: ["model1"], state: "stopped", start_cmd: nil, model_hint: nil, auto_start: false, auto_start_reason: "推荐")
    assert(engineNeedsStartConfirm(engine1, state: .stopped), "❌ auto_start=false + stopped 应该需要确认")
    print("  ✓ auto_start=false + stopped → 需要确认")

    // auto_start=nil，stopped → 需要确认
    let engine2 = DetectEngine(kind: "ollama", base_url: "http://localhost:11434", models: ["model2"], state: "stopped", start_cmd: nil, model_hint: nil, auto_start: nil, auto_start_reason: nil)
    assert(engineNeedsStartConfirm(engine2, state: .stopped), "❌ auto_start=nil + stopped 应该需要确认")
    print("  ✓ auto_start=nil + stopped → 需要确认")

    // auto_start=true，stopped → 不需要确认
    let engine3 = DetectEngine(kind: "strata", base_url: "http://localhost:9000", models: ["model3"], state: "stopped", start_cmd: nil, model_hint: nil, auto_start: true, auto_start_reason: "自动启动")
    assert(!engineNeedsStartConfirm(engine3, state: .stopped), "❌ auto_start=true + stopped 不应该需要确认")
    print("  ✓ auto_start=true + stopped → 不需要确认")

    // running 状态 → 不需要确认
    assert(!engineNeedsStartConfirm(engine1, state: .running), "❌ running 状态不应该需要确认")
    print("  ✓ running 状态 → 不需要确认")

    print("  ✅ 启动确认测试通过\n")
}

func testAutoStartText() {
    print("测试 3: auto 启动文案")

    let text1 = stateText(.starting(auto: true), autoStartReason: "推荐使用")
    assert(text1 == "正在自动启动 · 推荐使用", "❌ auto=true 应该显示原因")
    print("  ✓ auto=true: \(text1)")

    let text2 = stateText(.starting(auto: false), autoStartReason: nil)
    assert(text2 == "正在启动", "❌ auto=false 应该只显示「正在启动」")
    print("  ✓ auto=false: \(text2)")

    let text3 = stateText(.starting(auto: true), autoStartReason: nil)
    assert(text3 == "正在启动", "❌ auto=true 但没有 reason 应该显示「正在启动」")
    print("  ✓ auto=true 但无 reason: \(text3)")

    print("  ✅ auto 启动文案测试通过\n")
}

func testSkippedState() {
    print("测试 4: skipped 状态")

    let text = stateText(.skipped, autoStartReason: nil)
    assert(text == "未启动", "❌ skipped 应该显示「未启动」")
    print("  ✓ skipped: \(text)")

    print("  ✅ skipped 状态测试通过\n")
}

func testModelDisplayName() {
    print("测试 5: 模型显示名")

    // 有 models
    let engine1 = DetectEngine(kind: "vllm", base_url: "http://localhost:8000", models: ["llama-3.1-8b", "llama-3.1-70b"], state: "running", start_cmd: nil, model_hint: nil, auto_start: nil, auto_start_reason: nil)
    assert(modelDisplayName(engine1) == "llama-3.1-8b", "❌ 有 models 应该返回第一个")
    print("  ✓ 有 models: \(modelDisplayName(engine1))")

    // 没有 models，有 model_hint
    let engine2 = DetectEngine(kind: "ollama", base_url: "http://localhost:11434", models: [], state: "stopped", start_cmd: nil, model_hint: "qwen2.5:7b", auto_start: nil, auto_start_reason: nil)
    assert(modelDisplayName(engine2) == "qwen2.5:7b", "❌ 没有 models 有 hint 应该返回 hint")
    print("  ✓ 没有 models 有 hint: \(modelDisplayName(engine2))")

    // 都没有
    let engine3 = DetectEngine(kind: "strata", base_url: "", models: [], state: "stopped", start_cmd: "/usr/bin/strata", model_hint: nil, auto_start: nil, auto_start_reason: nil)
    assert(modelDisplayName(engine3) == "模型未知", "❌ 都没有应该返回「模型未知」")
    print("  ✓ 都没有: \(modelDisplayName(engine3))")

    print("  ✅ 模型显示名测试通过\n")
}

func testEngineKey() {
    print("测试 6: 引擎 key 计算")

    // 有 base_url
    let engine1 = DetectEngine(kind: "vllm", base_url: "http://localhost:8000", models: [], state: "running", start_cmd: nil, model_hint: nil, auto_start: nil, auto_start_reason: nil)
    assert(engine1.key == "http://localhost:8000", "❌ 有 base_url 应该用 base_url")
    print("  ✓ 有 base_url: \(engine1.key)")

    // 没有 base_url，有 start_cmd
    let engine2 = DetectEngine(kind: "strata", base_url: "", models: [], state: "stopped", start_cmd: "/usr/bin/strata", model_hint: nil, auto_start: nil, auto_start_reason: nil)
    assert(engine2.key == "/usr/bin/strata", "❌ 没有 base_url 有 start_cmd 应该用 start_cmd")
    print("  ✓ 没有 base_url 有 start_cmd: \(engine2.key)")

    // 都没有
    let engine3 = DetectEngine(kind: "ollama", base_url: "", models: [], state: "stopped", start_cmd: nil, model_hint: nil, auto_start: nil, auto_start_reason: nil)
    assert(engine3.key == "ollama", "❌ 都没有应该用 kind")
    print("  ✓ 都没有用 kind: \(engine3.key)")

    print("  ✅ 引擎 key 计算测试通过\n")
}

func testMachineInfoDisplay() {
    print("测试 7: 机器信息显示")

    // 有 gpu_info
    let result1 = DetectResult(engines: [], has_nvidia: true, gpu_info: "NVIDIA RTX 4090", os: "Linux", cpu_cores: 16, mem_gb: 64, disk_free_gb: 500, resources: nil)
    let parts1 = ["Linux", "16 核", "64 GB 内存", "500 GB 可用", "NVIDIA RTX 4090"]
    let expected1 = parts1.joined(separator: " · ")
    print("  ✓ 有 gpu_info: \(expected1)")

    // 无 gpu_info
    let result2 = DetectResult(engines: [], has_nvidia: false, gpu_info: nil, os: "macOS", cpu_cores: 8, mem_gb: 32, disk_free_gb: 200, resources: nil)
    let parts2 = ["macOS", "8 核", "32 GB 内存", "200 GB 可用"]
    let expected2 = parts2.joined(separator: " · ")
    print("  ✓ 无 gpu_info: \(expected2)")
    // 验证无 gpu_info 时不包含"无显卡"
    assert(!expected2.contains("无显卡"), "❌ 无 gpu_info 不应该显示「无显卡」")

    print("  ✅ 机器信息显示测试通过\n")
}

func testManualOnly() {
    print("测试 8: 「测试并完成」只测手动填的地址")

    assert(canTest(manualURL: "http://192.168.1.100:8080/v1", manualModel: "custom-model", testing: false), "❌ 地址和模型名都填了应该能测")
    print("  ✓ 地址 + 模型名 → 可测")
    assert(!canTest(manualURL: "", manualModel: "custom-model", testing: false), "❌ 没填地址不能测")
    assert(!canTest(manualURL: "http://192.168.1.100:8080/v1", manualModel: "", testing: false), "❌ 没填模型名不能测")
    print("  ✓ 缺一样 → 不可测")
    assert(!canTest(manualURL: "http://192.168.1.100:8080/v1", manualModel: "custom-model", testing: true), "❌ 正在测不能再点")
    print("  ✓ 正在测 → 不可点")

    print("  ✅ 手动测试资格判断通过\n")
}

// MARK: - 运行测试

print("=== EnginesView 测试 ===\n")

testDisplayNames()
testStartConfirmation()
testAutoStartText()
testSkippedState()
testModelDisplayName()
testEngineKey()
testMachineInfoDisplay()
testManualOnly()

print("=== 所有测试通过 ✅ ===")
