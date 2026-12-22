// InstallProgressParser.swift — 解析 install_core.sh 的输出，产生安装进度事件。
//
// 协议行格式（ASCII，在 stdout 上，但编排层把 stdout/stderr 都 feed 进来）：
//   STEP:start:<id>
//   STEP:done:<id>
//   STEP:fail:<id>:<msg>
//   DETECT_RESULT:<base64-JSON>
// 其他行：普通日志。
//
// 脚本实际执行顺序：preflight → download → install → detect → register → start
//
// id → 步骤索引映射（步骤 0 "连接服务器" 由编排层在 ssh 连上后直接推 done，不经本解析器）：
//   preflight → 1
//   download  → 2
//   install   → 3   detect   → 3   （合并到步骤 3）
//   register  → 4   start    → 4   （合并到步骤 4）
//
// 步骤 5「检测模型引擎」：当 start 的 done 和 DETECT_RESULT 都收到之后，由编排层推 done
//
// install/detect 合并规则（步骤 3）：
//   STEP:start:install → step(3, .running)
//   STEP:done:install  → 不产生事件
//   STEP:start:detect  → step(3, .running)（可能重复推，无妨）
//   STEP:done:detect   → step(3, .done)
//   STEP:fail:install / detect → step(3, .error(msg))
//
// register/start 合并规则（步骤 4）：
//   STEP:start:register→ step(4, .running)
//   STEP:done:register → 不产生事件
//   STEP:start:start   → step(4, .running)（可能重复推，无妨）
//   STEP:done:start    → step(4, .done)
//   STEP:fail:register / start → step(4, .error(msg))
import Foundation

// MARK: - 公开类型

enum StepState: Equatable {
    case running
    case done
    case error(String)
}

enum InstallEvent: Equatable {
    case step(index: Int, state: StepState)
    case detect(Data)
    case log(String)
}

// MARK: - 解析器

final class InstallProgressParser {

    // id → 步骤索引
    private static let stepIndex: [String: Int] = [
        "preflight": 1,
        "download":  2,
        "install":   3,
        "detect":    3,
        "register":  4,
        "start":     4,
    ]

    // 合并步骤中间 id（done 时不产生事件）
    private static let silentDone: Set<String> = [
        "install",    // 步骤 3 等 detect done
        "register",   // 步骤 4 等 start done
    ]

    func feed(line: String) -> [InstallEvent] {
        // 容忍末尾 \r 和空格
        let trimmed = line.trimmingCharacters(in: .init(charactersIn: " \t\r"))

        if trimmed.hasPrefix("STEP:") {
            return parseStep(trimmed)
        } else if trimmed.hasPrefix("DETECT_RESULT:") {
            return parseDetect(trimmed)
        } else {
            return [.log(trimmed)]
        }
    }

    // MARK: - 私有

    private func parseStep(_ line: String) -> [InstallEvent] {
        // STEP:<verb>:<id>[:<msg>]
        let body = String(line.dropFirst("STEP:".count))   // "start:preflight" etc.
        let parts = body.split(separator: ":", maxSplits: 2, omittingEmptySubsequences: false)
        guard parts.count >= 2 else { return [.log(line)] }

        let verb = String(parts[0])
        let id   = String(parts[1])

        guard let idx = Self.stepIndex[id] else {
            return [.log(line)]  // 未知 id 当日志
        }

        switch verb {
        case "start":
            return [.step(index: idx, state: .running)]

        case "done":
            // 合并步骤的中间 id done 不产生事件
            if Self.silentDone.contains(id) { return [] }
            return [.step(index: idx, state: .done)]

        case "fail":
            let msg = parts.count >= 3 ? String(parts[2]) : ""
            return [.step(index: idx, state: .error(msg))]

        default:
            return [.log(line)]  // 未知 verb
        }
    }

    private func parseDetect(_ line: String) -> [InstallEvent] {
        let b64 = String(line.dropFirst("DETECT_RESULT:".count))
        guard let data = Data(base64Encoded: b64) else {
            return [.log(line)]
        }
        guard (try? JSONSerialization.jsonObject(with: data)) != nil else {
            return [.log(line)]
        }
        return [.detect(data)]
    }
}
