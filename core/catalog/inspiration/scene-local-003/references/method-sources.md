# 冻结来源与方法适配

冻结 ID 为 scene-local-003，名称为长会话记忆评测台，交付为记忆召回得分与遗漏样例。已逐条读取 ~/Documents/familiar-capability-research/additional-review/ 下 phase1-skill-contracts.json、phase1-skill-manifest.json、phase1-prerequisites.json、phase1-display-names.json 的本 ID 完整记录。

冻结来源 URL：file://~/Desktop/all/_platforms/principles/factstore/experiments/2026-05-28_e2.1-real-trace-replay 。license=unknown，默认 private method reference。没有推定 MIT、Apache 或公开再分发权。

具体读取的来源方法：

- PLAN.md 第 30–55 行定义相同历史消息下的分组对照、在末尾追加查询、关键词与独立 judge 维度。第 58–84 行区分 confirmed/pinned 与 refuted 状态。这里只吸收方法，不复制历史对话或事实正文。
- run_v2.py 第 49–62 行将 reminder 放在最终查询之前。第 65–98 行逐次保存模型、参数、消息规模、查询、答案、耗时。本包只做导入响应的本机评分，不移植其私有调用路由或执行历史记录。
- analysis.py 第 54–66 行定义关键词与 judge 的职责，第 119–133 行对输出查关键词、提取 fact ID。单纯 fact ID 命中无法证明该 ID 来源存在、状态有效或符合查询时点，所以本包不将其作为独立证据标准。
- RESULT.md 第 49–96 行记录 reminder 位置实验与历史结论，DECISION.md 第 35–56 行区分数据正确性和执行约束效果。历史实验数字未复用为本轮成绩，也不把其单场景结果推广为新模型能力。

本次移植范围是逐查询可解释判分与来源定位。独立新写标准库事件评分器，补齐冻结验收要求中的最新有效事件、撤回、无证据未知。整数时点、明确撤回目标、精确字符串答案和独立 JSONL 哈希核对是本包明示的输入契约，不宣称原实验已经具备这些功能。

未复制来源 fixtures/、data/、真实 trace、模型响应、内部调用配置或历史报告正文。sources 路径仅用于私有方法定位，不是授权公开素材。没有制作 proposed_new_materials 中的虚构行程 demo，没有 examples/demo 或 GIF 占位文件。
