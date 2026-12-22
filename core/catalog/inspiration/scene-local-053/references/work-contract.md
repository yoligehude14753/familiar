# 工作契约

本项的唯一工作是测量指定 H3 模型服务的推理和上下文性能。输入为模型实验配置、固定文本样本、独立判据和历史性能记录，输出为逐次性能记录与可比性说明。

## 来源与可复用范围

主要方法来源为 `~/Documents/h3/artifacts/h3-speed-post-20260909/run-01/run-01-measured-summary.json` 及其批次记录。它固定了 MiniMax-H3 Ref2VA 的视频生成配置、预热 batch 1、测量 batch 2–4、三个 worker、226 帧输出，并分列提交至 ComfyUI 终态回执时间、执行时间和下载时间。该记录没有文本 completion token、上下文长度梯度或文本评分器，所以不能计算 token 吞吐或文本上下文性能。

只复用预热与测量批次分离、固定模型条件/输入/worker/seed、逐样本保存状态和耗时、按阶段区分时钟等实验纪律。相邻方法 `~/Documents/h3/production/live360/benchmark_h3_grid.py` 会检查 worker 状态，并从 ComfyUI history 取 execution start/success 时间及 RTF。它是视频帧数实验，不是 token benchmark。本包没有复制这些历史 JSON、提示词、媒体文件、原脚本或隐藏报告，也没有把视频帧转换为 token。

历史素材作者、客户数据、第三方依赖和公开再分发权尚未逐件核实。公开可见不代表允许再分发。包内来源登记仅用于追溯，不授予复制、展示或公开使用权。新的固定文本样本和回放日志必须另行授权、去标识并与个人真实材料隔离。历史数据仅能作为明确标记的不可比对照。

## 在线请求输入

`scripts/benchmark_h3.py` 接受外部 JSON suite 和单一上下文 case。suite 显式给出模型名与版本、OpenAI-compatible `/chat/completions` URL、密钥环境变量名、请求参数、fixture 授权状态、预热/测量重复数以及每个 case 的固定 messages、上下文档位、目标 prompt token 数和容差。脚本要求 fixture 已获准提交给模型，且由操作者对刚重启的隔离服务给出冷态说明。脚本只将 API key 放在 Authorization header，不把密钥写入报告。

脚本不会生成测试提示词、上下文档位、期望答案或质量分数。响应正文只在进程内用于计数和哈希，报告不保存正文。suite hash 与 case id 用于输入追溯；原始 suite 由调用者按其许可范围单独保管。

## 计时口径

请求耗时从提交 HTTP 请求到 SSE 流结束。首 token 延迟从提交到第一个非空输出块。输出生成区间从第一个非空输出块到最后一个非空输出块。吞吐是 API 返回的 `completion_tokens` 除以该输出区间；不会计入 prompt token、视频帧或本地 token 估算。只有一个输出块或 usage 不完整时，生成区间/吞吐不可用，值为 null。HTTP、解析、结束帧或 token usage 缺失都保留成失败或缺失记录，不自动重试。

每个上下文 case 必须独立执行。冷态由操作者在请求前重启服务并留下说明，报告清楚标为操作者声明而非脚本验证。完成 cold 请求后，脚本使用同一 case 做预热和热态重复。
