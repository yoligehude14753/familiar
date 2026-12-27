import Foundation

/// `install_engine.sh --plan` 的输出（proto/CONTRACT.md「装推理引擎」）
struct EnginePlan: Equatable {
    let ok: Bool
    let model: String
    let label: String
    let downloadGB: Double
    let minutes: Int
    let gpu: String
    let vramGB: Int
    let reason: String
    /// 脚本拼好的一句说明（下载多少、按什么速度估、要多久、磁盘留多少）；老脚本没有时为空
    var text: String = ""
    /// ok=false 时：原因分类（network / disk / permission / gpu_unsupported / os_version / memory / memory_untested / manual_model …）和「接下来怎么办」；老脚本没有时为空
    var failClass: String = ""
    var next: String = ""
    /// linux-x86_64 / linux-arm64 / macos-arm64 / windows-x86_64；老脚本没有时为空
    var platform: String = ""

    /// 装不了时给人看的整句：原因 + 下一步
    var unavailableText: String { [reason, next].filter { !$0.isEmpty }.joined(separator: " ") }

    /// 脚本 stdout 里以 { 开头的最后一行是 JSON；解不开返回 nil
    static func parse(_ lines: [String]) -> EnginePlan? {
        guard let line = lines.map({ $0.trimmingCharacters(in: .whitespacesAndNewlines) }).last(where: { $0.hasPrefix("{") }),
              let o = (try? JSONSerialization.jsonObject(with: Data(line.utf8))) as? [String: Any] else { return nil }
        return EnginePlan(ok: o["ok"] as? Bool ?? false, model: o["model"] as? String ?? "", label: o["label"] as? String ?? "",
                          downloadGB: (o["download_gb"] as? NSNumber)?.doubleValue ?? 0, minutes: (o["minutes"] as? NSNumber)?.intValue ?? 0,
                          gpu: o["gpu"] as? String ?? "", vramGB: (o["vram_gb"] as? NSNumber)?.intValue ?? 0, reason: o["reason"] as? String ?? "",
                          text: o["text"] as? String ?? "", failClass: o["class"] as? String ?? "", next: o["next"] as? String ?? "",
                          platform: o["platform"] as? String ?? "")
    }

    /// 安装进度行 `PROGRESS:{…,"text":"已下 X / Y GB，当前 Z MB/s，还要约 N 分钟"}` → text；不是进度行返回 nil
    static func progressText(_ line: String) -> String? {
        guard line.hasPrefix("PROGRESS:"),
              let o = (try? JSONSerialization.jsonObject(with: Data(line.dropFirst("PROGRESS:".count).utf8))) as? [String: Any],
              let t = o["text"] as? String, !t.isEmpty else { return nil }
        return t
    }

    /// 按钮文案：「安装推理引擎（约 7 分钟、占 12 GB）」
    var buttonTitle: String {
        let gb = downloadGB == downloadGB.rounded() ? String(Int(downloadGB)) : String(format: "%.1f", downloadGB)
        return "安装推理引擎（约 \(minutes) 分钟、占 \(gb) GB）"
    }
}
