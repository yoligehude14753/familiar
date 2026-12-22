# Mika手机助理

> 已下线（2026-11-10）：本包依赖另装的 Mika App / CLI。Familiar 已内置手机操作器，手机 App 里的事直接用 `phone.use`（Familiar 自己的无障碍服务 + 节点树引擎），不再用本包。以下为存档。

## 何时使用

用户明确要求通过 Mika 在 Android 手机上完成一个范围清楚的手机任务时使用。每次只处理一个目标，提交后持续核对同一 task ID。上游 Mika CLI 是设备连接与任务 API 的真实执行组件。本技能适配层不冒充手机执行器，也不以本地静态检查替代手机结果。

## 输入与停点

先取得目标 App、完整任务目标、需要读取或写入的数据范围、用户账号状态及允许的操作。真实执行还必须取得对限定设备、账号、目标 App 和任务写入范围的明确授权，授权 JSON 必须绑定设备 serial、完整目标 SHA-256、设备范围标记、禁止付款/下单/联系他人标记和授权依据。只允许两类设备：隔离模拟器 `ChubV2Shots`（`isolated_test_device: true`），或用户 2026-11-07 明确授权的本人手机 `UserRedmiK20Pro`（serial 固定为 `87be1e43`，`owner_authorized_device: true`，微信只允许发给「文件传输助手」）。不可操作 `Medium_Phone` 或其他未授权手机。Mika 操作手机 App 需要 Android 12+，`UserRedmiK20Pro` 是 Android 11，只能跑聊天、网页、文件类任务，App 操作任务会以 `failed` 结束。

没有设备选择或用户提供的 Wi-Fi URL 和 token 文件时，不尝试发现设备或网络。不要查看、输出或放进目标文本的 token 内容。连接/doctor 仅能证明连接及 API 能力，不证明模型配置或目标 App 可用。出现登录、验证码、付款、下单、对外发送、联系第三方、权限弹窗或目标含义不清时停止，向用户说明本人接管点。本项不可执行付款、下单或联系外人。

## 执行步骤

1. 核实用户目标和范围，只接受对已授权设备、账号和 App 的操作。先读 `references/work-contract.md` 与 `references/acceptance.md` 的输入和状态约定。
2. 检查 Python 3.10+ 和用户已提供的 Mika CLI。不安装依赖。先执行 `python3 -I scripts/mika_task.py audit-materials --input RESEARCH.json --run-id RUN_ID --out REPORT.json` 时，它只按 `scope-mika` 精确提取研究记录并报告材料缺项，不连接手机，不是任务运行或演示。
3. 真正运行须在输出目录已存在时执行 `python3 -I scripts/mika_task.py run --device SERIAL --authorization AUTH.json --goal-file GOAL.txt --run-id RUN_ID --out REPORT.json`。只有在授权已由用户提供且确认适用于当前操作后才能运行。CLI 调用 `doctor` 确认 API v1，再生成并持久化 recoverable request UUID，然后只提交一次任务。持久化中的 task ID 需保留。
4. 用 `status` 或单次 `wait` 读取同一 ID。命令格式为 `python3 -I scripts/mika_task.py status --device SERIAL --authorization AUTH.json --goal-file GOAL.txt --previous PRIOR.json --run-id RUN_ID --out NEXT.json`，等待用 `wait --wait-seconds 45`。每次只等待 1 到 50 秒。可继续查看进行中的任务，但不要在超时或受理结果丢失时重新提交。
5. `waiting_for_answer` 时只根据已知指令回答，否则停下询问用户。`waiting_on_phone` 时要求用户在手机本人处理。`done` 也必须看同一 ID 的答案和实际验证字段。没有 `verified: true` 或目标 App 独立读回证据，就不宣称验收通过。`failed` 和 `cancelled` 连同报告里的 `remote_reason`、`failure_kind` 如实报告。CLI 返回 outcome unknown 时先查原 task ID，不重发写入。
6. 报告交付 task ID、最终观测状态、是否真实终态、验证字段、上游返回的答案/结果及其本地证据文件、运行 ID、输入哈希和未独立核验部分。答案可能含私密内容，运行报告保持本地，不复制到公开 catalog。

## 限制

来源 Mika CLI 和 task API 必须单独安装/运行并由用户授权。本技能不会带入上游 APK、模型、图片、人物素材或 README 样例。doctor 不检查模型设置。连接成功、任务被接受、CLI 返回码 0、离线单测和本地 JSON 报告都不等于手机任务成功。`evidence/device-run-2026-11-07/` 记录了用户授权真机上的两次实跑：微信任务因 Android 11 不支持 App 操作而 `failed`、未发送，纯文字任务 `done`。目前仍没有目标 App 写入成功并独立读回的记录、第二组可泛化材料、Familiar 集成实录或授权连续录像，故 `catalog.json` 必须保持 blocked，录屏为 null。

## Available connectors

没有配置 Core Connector。本包适配器通过用户已有 Mika CLI 和显式 USB ADB serial 操作已授权设备。上游还支持用户提供的 Wi-Fi URL/token 文件，本包没有封装 Wi-Fi 入口，不声称已接通。Python 脚本只使用标准库。

## Websites

本技能不访问网站、不搜索账号内容，也不需要联网研究。私人设备 URL 仅作为用户显式配置传给 Mika CLI。无法连接时保留错误，不改用其他地址、代理或未授权网络。

## Alternatives for better results

如果用户只是要写笔记、待办或浏览网页，不需要 Mika 专属手机能力时，优先使用 Core 中已获准且可验证的对应工具。若手机需要登录、验证码或本人操作，让用户在手机上处理后再查询原 task ID。