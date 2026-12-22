# 来源与运行契约

## 上游来源

- 项目：Mika，`https://github.com/wangzan101/Mika`
- 核验版本：`main` commit `7172c91311b2b9142bc395b0f2af4571f4c39c51`，研究记录核验日期 2026-11-03；记录的最新 release 为 `v0.1.34`。
- 项目许可证及 `tools/mika/LICENSE` 为 Apache-2.0。根仓库另有 NOTICE 与第三方组件清单。只复用 CLI 方法时，`tools/mika/pyproject.toml` 声明 Python >=3.10 且无额外依赖。不得据此将 Android APK 视为只有 Apache-2.0，因为 APK 组件清单包含 GPL/LGPL 等许可证。
- 本目录没有复制 Mika CLI 源码、APK 或素材，仅独立编写参数化适配器，调用用户已安装的上游 CLI。需分发上游代码时要重新核对对应版本文件、NOTICE、组件及素材许可。
- 上游方法文档：`https://github.com/wangzan101/Mika/blob/7172c91311b2b9142bc395b0f2af4571f4c39c51/tools/mika/SKILL.md`。其连接、doctor、task run/status/wait 仅为使用方法依据，不是本次 Familiar 执行记录。GitHub 的 CLI 文档当次 API 检索存在网络超时；方法字段取自本地研究核对记录和该 pinned CLI 文档读取结果。
- Task API 源码：`https://github.com/wangzan101/Mika/blob/7172c91311b2b9142bc395b0f2af4571f4c39c51/core/src/main/kotlin/com/wangzan101/mika/core/remote/RemoteTaskApi.kt`，根路径 `/api/v1`，提供任务提交、读取、等待和取消。API 接受提交不意味着完成；调用方需保留 ID 后读回同 ID。

## 本地适配器

`scripts/mika_task.py` 使用 Python 标准库和 subprocess 调用已安装 `mika`，或使用 `--cli-script` 指向用户已提供的上游脚本。没有自带 APK、ADB、设备连接、认证 token 或模型。默认不调用网络、不发现设备、不提交写入。研究材料审计模式只读取输入 JSON，按顶层 `skills` 中精确 `id == scope-mika` 选一条，输出摘要哈希和缺口，不复制整库内容。

真实提交必须有用户明确提供的授权 JSON，字段示例：

```json
{
  "device_label": "USER_NAMED_DEVICE",
  "device": "USER_SELECTED_SERIAL",
  "goal_sha256": "SHA256_OF_EXACT_GOAL_BYTES",
  "isolated_test_device": true,
  "task_authorized": true,
  "no_payment_order_or_contact": true,
  "reference": "User-provided authorization reference",
  "account_scope": "User-provided test account scope",
  "app": "User-provided test app",
  "device_lock_reference": "Explicit device lock confirmation"
}
```

以上只是字段契约，不是已获授权 fixture；不可直接复制为真实授权。设备标签只能是 `ChubV2Shots`（不绑定 serial，要求 `isolated_test_device: true`）或 `UserRedmiK20Pro`（serial 必须是 `87be1e43`，以 `owner_authorized_device: true` 代替隔离标记，依据是用户 2026-11-07 对这台手机做 Mika 实跑的明确授权）。其他设备（包括 `Medium_Phone`）不能由本技能操作。

Mika 手机 App 操作要求 Android 12+（上游 `Prerequisites.MIN_SDK = 31`，`TaskRun.connectPhone` 低于此版本直接抛 `PhoneUnavailable`）。`UserRedmiK20Pro` 是 Android 11：APK 能装、doctor 通过，聊天/网页/文件任务可执行，App 操作任务终态为 `failed`。2026-11-07 的实跑记录在 `evidence/device-run-2026-11-07/summary.json`。目标哈希按 goal 文件原始字节计算，UTF-8 且非空。授权文件与目标不匹配即停止。

`run` 在连接前写入本地证据草稿，绑定生成的 UUID request ID，之后调用 `mika doctor --device SERIAL --json`，确认 API 1 后才调用 `task run --goal-file ... --request-id UUID --json`。提交异常不自动重试。CLI exit 4、超时或回执 ID 不匹配均视为 outcome unknown，检查原 ID。`status` / `wait` 需 `--previous`，并绑定相同技能、goal 哈希、授权哈希和 task ID。wait 一次最长 50 秒。脚本不包含后台轮询。

输出证据包含命令参数、运行时、脚本哈希、上游版本引用、输入/授权哈希、task id、同 ID 状态、验证字段、上游实际返回的 conversation/answer/result/question/progress/steers 及失败时的 reason/failure_kind、前一报告哈希（如有）和 Familiar 限制。不要把含有用户答案、token、私密账号标识或设备数据的报告提交到公开展示包。`acceptance_passed` 固定 false，因为它不能独立检查目标 App 中的数据写入。

## 研究材料边界

三个固定研究记录的 `material_reuse_records` 和 `specific_material_files` 为空。记录将公开任务输入、输出检查与可重跑入口列为缺口。上游 `eval/tasks/skills/notes-create-test.json` 可用作研究候选的测试方法，但本轮未将其作为真实输入、未复制为 fixture，也没有设备写入/读回证据。页面 `https://www.smzdm.com/p/184926490/` 是一个历史购物爆料，和 Mika 手机任务无关，不纳入本包。

记录提及的一般 USB ADB/Wi-Fi 连接方式不是具体获准设备授权。必须获得隔离设备锁定确认、测试账号/App 范围和公开演示许可，才能真实执行、做第二组泛化和录制；缺一项就保持 blocked。