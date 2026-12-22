// 「在这台 Mac 上运行」的本机核身份核对（同 Windows local-core.ts healthServing）：端口上回 health 的 core_id 不是本机核就不接，
// 免得接到别的 Familiar（比如自己另起的开发核）。纯逻辑，测试：scripts/test_app_lock_module.sh（和应用锁的纯逻辑一起编）
import Foundation

enum SoloIdentity {
    /// 本机核的 core_id（install_core.py SOLO_NODE、run_core.sh NODE_ID）
    static let nodeID = "mac-solo"

    /// 端口上答话的 Core 不是本机核：返回给用户看的原因；是本机核返回 nil
    static func occupied(_ coreID: String, port: Int) -> String? {
        coreID == nodeID ? nil : L("端口 %d 被另一个 Familiar（%@）占用，没能接上它。先停掉那个 Familiar 再点一次。", port, coreID.isEmpty ? L("不知道是哪一个") : coreID)
    }
}

/// 「在这台 Mac 上运行」的分步进度（同 web lib/localInstall.ts）：安装器一步里装运行环境并交给 launchd 起来，之后等 /v1/health 就绪
enum SoloSteps {
    static let all: [(label: String, eta: String)] = [
        (L("准备运行环境并启动"), L("第一次约 2–5 分钟")),
        (L("等它就绪"), L("约 10–30 秒")),
    ]
    enum Mark: Equatable { case done, run, bad, todo }
    /// step：当前在第几步（nil = 没开始）；failed：当前步失败了
    static func marks(step: Int?, failed: Bool) -> [Mark] {
        all.indices.map { i in
            guard let step else { return .todo }
            return i < step ? .done : i > step ? .todo : failed ? .bad : .run
        }
    }
}
