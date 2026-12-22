# Node（归 ios-ctl-node）

把 Automation 接成节点命令：对齐安卓 `phone.use` 的命令契约（读屏结构、截图、点、滑、打字、开关 App、回桌面），平台 `ios`。审批、任务卡、结果判定都走 Core 现有逻辑。iPhone 特有的情况如实报（锁屏了、没挂镜像、横幅、没有返回键）。

注意：操控版 bundle id 是 `dev.yoli.pam.ios.control`，APNs 推送的 topic 和标准版不同，Core 发推送时要按设备登记的 bundle id 选 topic。

只编进操控版。`ControlNode.swift` 是占位，随便改。
