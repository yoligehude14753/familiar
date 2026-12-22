# 方法来源与边界

读取冻结契约 phase1-skill-contracts.json、phase1-skill-manifest.json、phase1-prerequisites.json、phase1-display-names.json 中 scene-local-004 的完整记录。冻结展示名为信息抽取评测台，市场分类为知识工作，交付为字段抽取对照及错误清单。四份文件位于 file://~/Documents/familiar-capability-research/additional-review/ 。旧名称仅为定位索引，不作为展示名。

冻结来源为 file://~/.hermes/sessions/session_20260517_203334_b4e569.json 。本轮解析会话结构，查看用户和最终回复的字段采集方法片段及调用类型，只提取方法。该会话是浏览器采集和字段对照的历史场景，不含可直接移植的独立评分器、可信参考答案或当前技能验收轨迹。不能把历史结果或报告表格当作当前模型能力测量。

可借用的方法是固定目标字段、按记录提取结构化值、明确数值单位、根据条件进行核验以及保留原文出处。独立字段判据、JSON 参数入口、原文 Unicode 偏移核验和分母统计为本次根据冻结验收要求编写的实现，不宣称历史来源已具备这些能力。

没有复制业务原文、产品身份、页面记录、截图、会话正文、历史结果、浏览器配置或连接信息。来源 license 为 unknown，本机可读并不代表公开再分发授权。没有把未核权来源挂载为示例输入，没有新编公开 demo。

运行技能格式依据本仓库 core/src/pam/skills.py 中 Skills.validate。skill.yaml 使用 Work and knowledge，name 使用 snake_case。SKILL.md 保留 Available connectors、Websites 及位于最后的 Alternatives for better results，并满足方法小节数量和体例约束。
