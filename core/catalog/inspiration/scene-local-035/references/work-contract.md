# 视频产品端到端审计契约

稳定ID为 `scene-local-035`，名称为视频产品验收台。只交付逐产品端到端审计，不生产视频、不重建执行器。

## 输入与停点

提供冻结 `products[]`，逐项包含 product_id、产品版本/commit、能力族、核心功能声明、入口、原生与适配器边界。提供 `tasks[]`，含 task_id、输入路径与sha256、素材许可、目标、预算、判据版本、独立验收人或参考记录。提供 `runs[]`，含产品与任务关联、实际运行标识、日期、环境、命令、退出状态、各阶段记录、原始调用轨迹、输出路径与sha256、适配器行为及错误类别。提供媒体/工程的可访问路径和处理权。

只有报告时可以制作缺证项清单，不能生成最终通过结论。没有真实原生命令或轨迹的阶段记unverified。新增模型调用、GPU生成、渲染和服务安装不属于本技能自动动作。

## 阶段证据账

为每个product/task/run维护独立的以下阶段，按任务声明适用性，不能跳过失败阶段。

1. 输入与目标冻结。记录输入及判据版本、许可、预算和控制条件。
2. 原生功能执行。记录原始命令、状态、真实调用、实际输入输出，不接受help、import、build或测试集代替。
3. 编排与适配。指出每个adapter替代了什么，底层provider是真实调用、缓存还是复用媒体，自动图与角色手动调用各自记录。
4. 交付完整性。记录媒体全量解码或结构化产物解析及工程可编辑性证据。历史QC结果只对历史版本有效。
5. 目标效果。按任务硬条件和连续看听的语义/身份/运动/声音等判据审查，不从QC通过直接推出效果通过。

每项阶段使用 `status = pass / fail / blocked / unverified / not_applicable`，绑定 evidence_ref、判据、观察事实、错误类别与审查时间。blocked说明具体缺账号、额度、硬件或素材的哪一项，unverified说明缺什么证据。外部错误不是已证明的产品质量失败。

## 判定与计算

只有原生必需阶段、交付完整性和目标效果全部pass，且没有替代核心功能的adapter，才能归原生效果通过。适配器参与完成必需功能且效果通过应归适配后效果通过并披露替代范围。原生执行pass而目标fail归执行通过/效果失败。编排pass但provider未真实生成归仅编排通过。自动图失败而角色工具有成片，应分别保留两条事实。外部鉴权阻断保留blocked，不判底层服务效果。

逐阶段记录 `N_total`、`N_applicable`、`N_pass`、`N_fail`、`N_blocked`、`N_unverified`、`N_not_applicable`。要求 `N_total = N_applicable + N_not_applicable`，且 `N_applicable = N_pass + N_fail + N_blocked + N_unverified`。如给已检查通过率，分母为pass+fail并同时给适用总数，分母为零时写null。端到端总通过只数必需阶段全pass的product/task，另列适配通过，不能从媒体个数推算。

## 交付模板

输出 audit_scope、input_revisions、product_rows、stage_counts、contradictions、missing_evidence。每行包含product_id、task_id、run_ref、原生与适配边界、五阶段判定、每个判据与证据引用、总体分类、限制和可回放产物位置。历史时间、当前审查时间与新的执行时间必须区分。

保持两条比较轴独立：产品相对同任务通用基线的差异，以及适配后的实现相对产品原生的差异。没有同条件对照时写未测量，不能凭印象给增益。
