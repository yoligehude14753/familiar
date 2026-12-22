# 输入、输出与来源约定

本包对应冻结 ID `scene-local-060`，名称为「模型服务稳定性检测器」，单一工作是测量模型服务请求稳定性。输入为获准服务的逐请求轨迹；输出为分档稳定性结果及适用限制。这里实现的是可复跑的轨迹分析器，不是 HTTP client、模型服务执行器或 Core 共用 runner。

## 轨迹输入

输入是 UTF-8 JSON，顶层 schema 为 `model-stability-trace.v1`，含 `run` 和 `requests`。`run` 必须提供 `input_version`、`sample_version`、`sample_set_sha256`、`service_id`、`model_id`、`recorded_at`、`task_version`、`trace_ref`、`client_retries`、`concurrency` 和有序 `tiers`。样本哈希须是 64 位十六进制 SHA256，版本和哈希来自本次实际固定的样本集，不从历史目录名推断。`client_retries` 必须为零，`concurrency` 必须为一。每个 tier 含唯一 `id`、`case_count`、`repetitions_per_case`、`target_attempts`、布尔 `required`、布尔 `extension`，以及 `target_prompt_tokens` 和可选 `token_tolerance`。正式每档必须配置 5 个冻结样本、每个重复 4 次、总计恰好 20 次。不能以少于或多于目标的请求量声称正式通过。

每档还须声明 `calibration_attempts`，为实际已记录的 1–3 次校准，不是可省略的默认值，也不是正式 20 次的组成部分。每条轨迹必须有明确 `phase`：`calibration`、`formal`、`health`、`readiness` 或 `preparation`；未声明或未知阶段拒绝分析，不能猜成正式请求。校准轨迹使用从 1 连续递增的 `attempt`，无需 `case_id` / `repeat_index`；正式轨迹使用后两者。health、readiness 和 preparation 单独计入 excluded，不填正式分母；所有阶段仍核对真实时间、传输、重试和 token 字段。

每项 request 代表一条真实尝试，需含 `tier_id`、`case_id`、`request_id`、`repeat_index`（1 到 4）、`retry_count`、非负 `started_at_ms` / `finished_at_ms` 单调时钟偏移、与两者差值一致的 `elapsed_ms`、HTTP 状态码、传输类型、终止状态、最终内容字节数和 prompt/completion token 数。每档须恰有五个 case id，每个 id 对应四个不同的 repeat_index。流式记录还须有布尔 `stream_done`。`complete_terminal_states` 只能使用 `completed`、`end_turn`、`succeeded` 或 `done`，不能把 `empty`、截断或未终止状态配置为成功。终止状态必须来自执行端对实际协议事件的映射，不能凭 usage、响应 id 或 readiness 生成。脚本用请求时间区间检查串行，不只相信 `concurrency` 声明。脚本不接收或写出响应正文、密钥或 endpoint 配置。

## 输出报告

输出 schema 为 `model-stability-report.v1`，关联输入版本、服务/模型标识、运行时间、任务版本与原始轨迹引用。每档给出真实 attempted、succeeded、failed、基础设施错误数、prompt/completion token 的观测范围、延迟 median/p95/max、终态失败明细、样本量门槛和 prompt token 校准状态。必要字段缺失、版本缺失、分母不足、失败后的越档执行、重试/并发条件不合规时，报告 `blocked`。

输出另含 `total_recorded_attempts`、`formal_attempts`、`calibration_attempts` 和 `excluded_attempts`，四者明确区分总轨迹与正式分母。每档 `calibration` 独立给出 attempted/succeeded/failed、基础设施错误、逐次 prompt token、最后校准是否通过及失败明细；正式 token 范围和延迟仅由正式轨迹计算。校准允许前两次完整成功但 token 偏离目标，最后一次必须完整成功且落入容差；零或缺失的 prompt usage 不能继续调整后洗成通过。成功达到目标后继续校准、校准发生在正式之后或实际数量与声明不符均阻塞。校准失败也触发停点，后续已有轨迹仍保留。`retry_accounting` 给出无重试行数、带重试行数、声明的 retry_count 总和；只统计实际输入行，不按计数臆造缺失轨迹，非零或无效重试均不合规。失败明细保留 phase、retry_count、HTTP 状态、terminal_state、stream_done，且不保存正文。

成功规则为 HTTP 2xx、明确的完整终态、最终内容字节数大于零；流式调用还要求实际 `stream_done=true`。任何失败尝试都留在 attempted 分母。首个失败之后的已有请求轨迹照实计入并标记停点违规，不会把后续行删除。required tiers 全部达成其 minimum_attempts 且每次都成功、无合规违规时，才报告 required tiers passed。extension tier 仅独立显示状态。

## 本地调用

```sh
python3 -I core/catalog/inspiration/scene-local-060/scripts/analyze_stability.py --input /private/authorized-trace.json --output /private/stability-report.json --markdown /private/stability-report.md
```

输出目录须已存在，输入、JSON 输出和 Markdown 输出必须互不相同。报告应写到私有位置。脚本不会扫描文件夹或原始实验目录，不跟随符号链接，不从文件名补齐版本，不重试，不发网络请求，也不创建 Familiar run。退出码 0 表示必需档位通过；2 表示报告生成但阻塞或未通过；1 表示输入/IO 错误，不生成可采信报告。

## 来源与许可

方法线索是冻结材料所列历史文件 `~/Documents/model-frontier-v10-integration/experiments/2026-07-10_kimi-k27-heyi-stability/RESULTS.md`。其历史分档、停点和结果呈现结构仅作为方法线索。报告、提示词、运行记录、截图、服务配置及历史通过数字均未复制。源项目缺少根级 LICENSE，历史报告的再分发许可和客户/第三方数据清理情况未证实；公开可见或本机可读不构成授权。

同目录 `setup/run.py` 的实现依赖其源项目注册表、客户端和服务配置，`eval_registry/`、`runs/` 及逐请求原始结果均未定位。历史 runner 是非流式请求，不能实现流式终止判据。本包独立实现轨迹统计和终态门槛，没有把历史 runner 或成绩作为可重跑依据。尚未确认是否存在可公开的固定输入、期望检查、匹配 GIF 原片或服务执行入口。
