# 输入与输出契约 v1

任务输入是获准的 UTF-8 goal 文件、用户选定设备 serial、已绑定目标 SHA-256 的授权 JSON，以及用户已有的 Mika CLI。授权 JSON 的必填字段与限定值见 `source-and-runtime.md`。授权标记只是调用者声明，不能由本脚本生成当作用户同意。设备锁必须由协调者或用户在运行前确认，不可仅凭设备名称推断。

本包真实提交适配器仅支持 USB/ADB 的显式 serial；Wi-Fi 方法属于上游能力，本包没有 Wi-Fi 运行入口。需要 Wi-Fi 时先确认用户提供的 URL/token 文件并使用已授权的上游入口，不得声称由本包跑通。脚本不会 connect/bootstrap 或列出设备，要求用户已有可用 CLI 连接。所有输出目录必须预先存在，拒绝符号链接，首次 CLI 调用前先保存 request UUID。重复执行必须用新的证据输出路径，重查既有任务用 status/wait，不重交。

输出 JSON schema_version 为 1，skill_id 固定 scope-mika。state 为 blocked、prepared_not_submitted、submission_outcome_unknown、outcome_unknown 或 observed。observed 仅说明从上游读取到合法的同 ID 快照，不能当作成功标记。remote_status 使用上游真实状态字面量。remote_verified 仅接受 JSON 布尔值，其他内容与缺失转为 null。terminal 仅在 done/failed/cancelled 时 true。readback 固定 not_independently_checked，acceptance_passed 固定 false。

`familiar_verified` 与 `published` 固定 false，recording 固定 null。完整答案和结果由上游 task status/wait 响应实际携带；适配器将其保存在本地证据文件中以供交付与核对。报告可能含私密内容，必须保持本地，不复制到公开 catalog。

研究审计入口要求含 skills 数组的 JSON，精确选中一条 scope-mika，输出该记录及输入文件哈希、材料计数、阻塞原因。它没有任务目标，没有 task ID，不属于 demo 或泛化验收。