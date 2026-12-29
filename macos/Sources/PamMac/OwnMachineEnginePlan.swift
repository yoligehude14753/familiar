import Foundation

/// 解析安装计划与进度。服务器的说明可能含操作命令或路径，界面根据结构化字段生成本地化文案。
struct EnginePlan: Equatable {
    let ok: Bool
    let model: String
    let label: String
    let downloadGB: Double
    let minutes: Int
    let gpu: String
    let vramGB: Int
    let reason: String
    var text: String = ""
    var failClass: String = ""
    var platform: String = ""

    static func parse(_ lines: [String]) -> EnginePlan? {
        guard let line = lines.map({ $0.trimmingCharacters(in: .whitespacesAndNewlines) }).last(where: { $0.hasPrefix("{") }),
              let o = (try? JSONSerialization.jsonObject(with: Data(line.utf8))) as? [String: Any] else { return nil }
        let ok = o["ok"] as? Bool ?? false
        let label = o["label"] as? String ?? ""
        let kind = o["class"] as? String
        let reason = ok ? "" : failureText(kind, detail: o["reason"] as? String)
        var notes = [label.isEmpty ? L("安装推理引擎。") : L("安装模型 %@。", label)]
        if let disk = o["disk_need_gb"] as? NSNumber, disk.doubleValue > 0 {
            notes.append(L("需 %@ GB 可用磁盘空间。", disk.stringValue))
        }
        if let need = o["vram_need_gb"] as? NSNumber, need.doubleValue > 0 {
            notes.append(L("预计需要 %@ GB 显存。", need.stringValue))
            if o["vram_busy"] as? Bool == true, let free = o["vram_free_gb"] as? NSNumber {
                notes.append(L("当前可用 %@ GB，请先释放显存。", free.stringValue))
            } else if let total = o["vram_gb"] as? NSNumber, need.doubleValue > total.doubleValue {
                notes.append(L("显存不足，请选择更小的模型。"))
            }
        }
        if o["low_ram"] as? Bool == true { notes.append(L("内存有限，回复可能较慢。")) }
        return EnginePlan(ok: ok, model: o["model"] as? String ?? "", label: label,
                          downloadGB: (o["download_gb"] as? NSNumber)?.doubleValue ?? 0, minutes: (o["minutes"] as? NSNumber)?.intValue ?? 0,
                          gpu: o["gpu"] as? String ?? "", vramGB: (o["vram_gb"] as? NSNumber)?.intValue ?? 0, reason: reason,
                          text: ok ? notes.joined(separator: " ") : "", failClass: kind ?? "", platform: o["platform"] as? String ?? "")
    }

    static func failureClass(_ line: String) -> String? {
        guard line.hasPrefix("FAILURE:"),
              let o = (try? JSONSerialization.jsonObject(with: Data(line.dropFirst("FAILURE:".count).utf8))) as? [String: Any] else { return nil }
        return o["class"] as? String
    }

    static func failureText(_ kind: String?, detail: String?) -> String {
        switch kind {
        case "network": return L("请检查服务器的网络连接后重试")
        case "disk": return L("请释放服务器上的磁盘空间后重试")
        case "permission": return L("请检查安装文件夹的写入权限")
        case "gpu_unsupported": return L("这台服务器没有支持的显卡，请选择其他模型来源")
        case "os_version": return L("请更新服务器的系统后重试")
        case "memory", "memory_untested": return L("可用内存有限，请选择更小的模型")
        case "manual_model": return L("请先在服务器上准备好模型文件")
        case "startup": return L("推理引擎未能启动，请检查服务器上的运行日志")
        default:
            // 旧版安装程序未提供分类。
            if detail?.contains("磁盘写满") == true || detail?.localizedCaseInsensitiveContains("no space left") == true {
                return L("请释放服务器上的磁盘空间后重试")
            }
            return L("请查看服务器上的安装日志后重试")
        }
    }

    static func progressText(_ line: String) -> String? {
        guard line.hasPrefix("PROGRESS:"),
              let o = (try? JSONSerialization.jsonObject(with: Data(line.dropFirst("PROGRESS:".count).utf8))) as? [String: Any] else { return nil }
        var parts: [String] = []
        if let done = o["done_gb"] as? NSNumber {
            if let total = o["total_gb"] as? NSNumber, total.doubleValue > 0 {
                parts.append(L("已下载 %@ / %@ GB", done.stringValue, total.stringValue))
            } else {
                parts.append(L("已下载 %@ GB", done.stringValue))
            }
        } else if let percent = o["percent"] as? NSNumber {
            parts.append("\(percent.stringValue)%")
        }
        if let speed = o["mbps"] as? NSNumber { parts.append("\(speed.stringValue) MB/s") }
        if let eta = o["eta_min"] as? NSNumber { parts.append(L("还需约 %d 分钟", eta.intValue)) }
        if o["stage"] as? String == "wait" { parts.append(L("正在启动推理引擎…")) }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }

    var buttonTitle: String {
        let gb = downloadGB == downloadGB.rounded() ? String(Int(downloadGB)) : String(format: "%.1f", downloadGB)
        return L("安装推理引擎（约 %d 分钟、占 %@ GB）", minutes, gb)
    }
}
