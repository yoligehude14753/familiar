// 安装失败给人看的：脚本 / 命令给的原始报错（多半是英文）只放进「查看详情」，主行只写一句通用的话（同 web/src/lib/installFail.ts）。
// 这里的来源（本机装 Familiar、脚本带回一句原因）没有结构化类别，不按报错原文猜原因（不用正则 / 关键词理解文字）。
// 已经是中文的说明（install_core.sh 自带的原因和下一步）原样保留。纯函数，测试见 macos/scripts/test_install_progress.sh。
import Foundation

enum InstallFailureText {
    private static func hasCJK(_ s: String) -> Bool { s.unicodeScalars.contains { (0x4E00...0x9FFF).contains($0.value) } }

    /// line：给人看的一句；detail：原始报错（放「查看详情」，没有则 nil）。原文本来就是中文说明：原样当 line、没有详情
    static func parts(_ raw: String?) -> (line: String, detail: String?) {
        let text = (raw ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if text.isEmpty { return (L("安装失败，请重试"), nil) }
        if hasCJK(text) { return (text, nil) }
        return (L("没装成。再点一次；还不行，点开「查看详情」，把内容发给我们。"), text)
    }
}
