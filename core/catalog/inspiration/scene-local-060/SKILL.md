# 模型服务稳定性检测器

当你需要根据一次有授权的模型服务请求运行或原始逐请求轨迹，判断服务在明确负载档位下是否稳定时使用。输入应包含服务和模型标识、运行时间、任务版本、分档定义以及每次真实请求的状态记录。不得从历史结论推断当前状态，也不得提交密钥或未经授权的请求材料。

## 固定运行条件

先冻结输入版本、样本版本和 SHA256、服务与模型标识、任务版本、时间窗口、档位和各档请求数。每档使用五个固定样本，各串行请求四次，正式分母必须是 20。正式请求必须串行且客户端零重试。档位和样本是调用者提供的数据，不从历史实验复制。实际 prompt token 数须先校准，最多三次并达到目标值的正负百分之五，未校准时保留缺项，不把估算当实测。准备检查、health 或 readiness 结果只表示可以开始，不进入任务请求成功分母。

## 判定单次请求

把一条真实请求计入 attempted。只有 HTTP 请求成功、记录显示完整终止状态且有最终内容才计 succeeded。流式请求还必须观察到配置所用协议的终止标记，缺少终止标记、截断、只有 usage 或空结果均记 failed/incomplete。非流式响应也须有明确的完整终态，不能把 `empty` 状态仅凭响应 id 或 usage 升格为成功。不得在客户端自动重试，失败尝试留在原分母中。

## 执行分档并汇总

按输入声明的档位顺序逐条检查。首个请求失败后停止当前档和所有更高档，若轨迹显示失败后仍发送请求，保留真实 attempted 数并标出流程违规，不伪装成遵守停点。每档报告 attempted、succeeded、failed、基础设施错误数、prompt/completion token 范围及延迟 median、p95、max。所有必需档位分别达到 20/20 才能报告必需档通过。30k 扩展档独立判定，较低档的通过不能代替它。

## 交付与限制

使用 `references/work-contract.md` 核验输入和输出字段，再按 `references/acceptance.md` 检查终态、停止规则和分母。可用 `python3 -I core/catalog/inspiration/scene-local-060/scripts/analyze_stability.py --input <private-trace.json> --output <private-report.json> --markdown <private-report.md>` 分析调用者提供的标准化轨迹。输出应关联输入版本、服务/模型标识、运行时间、原始记录引用和限制。分析器不发起模型调用、不运行共享 evaluator，也不创建 Familiar run。稳定性结果不代表回答质量通过。

## Available connectors

当前没有接入模型服务连接器或 Familiar 市场 runner。此包的脚本只读取调用者明确指定的本地 JSON 轨迹，不得声称已连接服务、提交了任务或创建 Familiar run。未获授权的端点、服务凭据和真实用户数据不能作为样例。

## Alternatives for better results

若只有历史报告，先保留为未经本次复核的历史声明，不导入成当前结果。若没有真实逐请求轨迹、版本、服务标识或记录引用，输出阻塞和缺项而不是推算通过率。若需要回答质量结论，应另行建立独立质量判据，请求稳定性统计不能替代它。Run 和 Show 在授权夹具、Core runner、真实 Familiar 执行和同版本实录验收完成前保持禁用。
