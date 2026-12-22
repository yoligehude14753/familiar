# 独立验收与停点

本文件描述算法验收规则，不提供固定 demo 输入或模型服务成绩。包内边界测试以短暂构造的记录验证分类逻辑，不代表服务实测、Familiar 运行或公开夹具。

1. 仅当请求是 2xx、有完整终止状态且存在最终内容时才计成功。流式请求还必须有终止标记；无终止、截断、空内容、只有 usage 或 `empty` 均为失败/不完整。
2. 每一条实际尝试都进入 attempted。无重试且 concurrency 为 1 是运行合规前提。失败后当前及更高档不得再发送请求；已有违反轨迹保留原样并报告违规。
3. 每一档恰为 20 条实际请求，来自 5 个冻结 case 各 4 次请求，重复序号不得缺失或重复。各档单独统计 attempted/succeeded/failed、基础设施错误数、prompt/completion token 范围及延迟 median/p95/max。正式通过要求 20/20 全部成功且样本版本与 SHA256 已固定。扩展档独立判定，不从较低档推断。
4. 必需档均通过才给 required tiers passed。扩展档独立给出状态，不从较低档推断。prompt token 只有在实测值落于目标值正负声明容差内才算校准。
5. 运行缺少输入版本、服务/模型标识、运行时间、任务版本或原始轨迹引用时阻塞。不要以历史报告摘要补齐缺字段。
6. health、readiness、准备和校准请求不计为任务请求成功；稳定性结论不表达回答质量。轨迹必须显式声明阶段。每档实际校准 1–3 次，`attempt` 连续递增且与声明数量一致；校准可调整 prompt token，最后一次须完整成功且处于目标容差内。达到目标后再校准、先正式后校准、缺校准、用正式请求补校准或用校准填 20 次分母均不能通过。
7. 重试声明须是整数零，不能用 false/0.0 代替；concurrency 须是整数一。每条已记录重试尝试仍保留，输出无重试/带重试行数和声明的 retry_count 总数；不会把一条 `retry_count=2` 的汇总行伪造为三条真实尝试。校准和 excluded 阶段也受零重试约束。
8. 本地自测成功只说明分析器边界逻辑运行，不是服务稳定性结论。Familiar `run_id` 保持 null，直到 Core 市场 runner 创建真实运行记录。

运行边界测试：

```sh
python3 -I -m unittest discover -s core/catalog/inspiration/scene-local-060/tests -v
```

本包不提供授权的公开 fixture、expected/check 文件、Core runner 或匹配真实运行 GIF。Run/Show 均保持禁用，直到材料逐项核权、夹具可重置、同版本真实 Familiar run 通过上述验收并录制连续实况。
