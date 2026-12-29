// 本机硬件真实采集（node.register 的 hardware 字段）：物理内存 / 主卷磁盘可用与总量 / CPU 核心数 /
// 芯片型号 / Apple Silicon 统一内存标记。采不到的项不写，不用假的数字顶替。
import Foundation
import Darwin

enum SystemInfo {
    private static let gib = Double(1 << 30)

    static func hardware() -> [String: Any] {
        var out: [String: Any] = [:]
        let totalMemory = ProcessInfo.processInfo.physicalMemory
        if totalMemory > 0 {
            out["ram_total_gb"] = round1(Double(totalMemory) / gib)
        }
        if let disk = diskUsage() {
            out["disk_total_gb"] = round1(disk.total / gib)
            out["disk_free_gb"] = round1(disk.free / gib)
        }
        let cores = ProcessInfo.processInfo.processorCount
        if cores > 0 {
            out["cpu_cores"] = cores
        }
        if let chip = sysctlString("machdep.cpu.brand_string"), !chip.isEmpty {
            out["chip"] = chip
        }
        out["unified_memory"] = isAppleSilicon()
        return out
    }

    private static func round1(_ value: Double) -> Double {
        (value * 10).rounded() / 10
    }

    /// 主目录所在卷（主卷）的可用 / 总量；可用量优先用「重要用途」口径（系统允许腾出的空间），拿不到退回普通可用容量。
    private static func diskUsage() -> (total: Double, free: Double)? {
        let url = URL(fileURLWithPath: NSHomeDirectory())
        let keys: Set<URLResourceKey> = [
            .volumeTotalCapacityKey,
            .volumeAvailableCapacityForImportantUsageKey,
            .volumeAvailableCapacityKey,
        ]
        guard let values = try? url.resourceValues(forKeys: keys),
              let total = values.volumeTotalCapacity, total > 0 else { return nil }
        let free: Int64?
        if let important = values.volumeAvailableCapacityForImportantUsage {
            free = important
        } else if let capacity = values.volumeAvailableCapacity {
            free = Int64(capacity)
        } else {
            free = nil
        }
        guard let free else { return nil }
        return (Double(total), Double(max(0, free)))
    }

    private static func sysctlString(_ name: String) -> String? {
        var size = 0
        guard sysctlbyname(name, nil, &size, nil, 0) == 0, size > 0 else { return nil }
        var buffer = [UInt8](repeating: 0, count: size)
        guard sysctlbyname(name, &buffer, &size, nil, 0) == 0 else { return nil }
        if let nul = buffer.firstIndex(of: 0) {
            buffer = Array(buffer[..<nul])
        }
        return String(bytes: buffer, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private static func isAppleSilicon() -> Bool {
        var value: Int32 = 0
        var size = MemoryLayout<Int32>.size
        if sysctlbyname("hw.optional.arm64", &value, &size, nil, 0) == 0 {
            return value == 1
        }
        return false
    }
}
