# 视频节点路由评测台

先获得已授权的视频节点配置、可追溯路由尝试记录、固定输入快照和人工维护的输出检查表，再使用脚本离线回放。脚本不会连接模型服务，目前没有可公开的固定夹具，因此 Run 与 Show demo 仍不可用。

## 固定 A/B 条件

冻结同一输入快照、Prompt 版本、节点 Schema、目标时长和评估器版本。每个比较臂保留自己的参数及哈希。参数不相同就不得解释为单纯模型差异。不要把缓存命中、失败、重试或不同解析型号折叠成单一模型成绩。

## 路由证据与资格

按目录可见、传输成功、结构化输出成功、节点合格逐级判定。每次尝试并列记录 requestedModel、resolvedModel、路由依据、目录快照、参数哈希、attempt、状态、finishReason、token、费用、延迟、错误和输出哈希。解析型号不同于请求型号时，结果归到 resolvedModel。费用未返回必须为 null。只有显式配置的 fallback 才能继续尝试。

## 回放和解释

准备符合 references/work-contract.md 的本地证据包，运行 `python -I scripts/compare_routes.py --input <bundle.json> --output <new-report.json>`。脚本校验引用文件哈希、节点 Schema 与独立检查，逐 attempt 生成四级状态并单列缓存和失败。导入的路由记录仅做完整性校验，不视为签名认证。综合检查比例是可复算的确定性指标，不代表审美或最终画质，必须结合实际视频渲染、QC 与人工复核。

## Available connectors

当前没有已接入的模型路由、视频节点或 Familiar 市场运行连接器。不得声称脚本已发起模型调用、验证路由真实性或创建 Familiar run。等待 Core 市场 runner 和经许可的 fixture/运行记录。

## Alternatives for better results

若只有历史目录或 canary 摘要，交付来源、四级状态定义和缺项，不生成排名。只有在输入许可、可复跑入口、固定检查表及运行证据齐备后才比较。如各臂 prompt、Schema、输入、时长或评估器不一致，先修齐条件或把差异作为限制呈现。