# 评测结果输入与状态契约

稳定ID为 `scene-local-019`，名称为模型评测结果审查台。单一工作是核对评测集结果有效性并保留撤回。它审查记录，不代替模型运行器或总评测平台。

## 输入字段

提供 `evaluation`，包含evaluation_id、任务描述、冻结时间、样本版本、模型/服务标识、运行配置、执行位置、独立判据及统计单位。提供 `fixtures[]`，包含fixture_id、原始路径、sha256、来源与许可、版本、内容完整性检查、有效性判据及独立来源证据。提供 `results[]`，包含result_id、fixture_id、run_id、模型与配置、原始输出路径/hash、状态、时间、错误类别、参考判据、评分和原始报告引用。提供 `withdrawals[]`，包含withdrawal_id、目标result/fixture、申请人权限证据、时间、原因、范围、原记录哈希及替代关系。

拒绝将聚合报告或summary当逐条结果输入。没有原始记录、可确认的判据或授权说明时保留字段未知，不能推定完整性。对`model-frontier-v10-integration`，冻结契约只给出项目目录与handoff/设计文档线索，许可默认private；现未定位可对应本工作的具体公开夹具和有效性撤回记录。契约中提议的10条样本不是已存在可用夹具，不得自行创建来填满演示。

## 有效性状态

每条记录输出四个彼此独立的状态。

- `fixture_validity`：`valid / invalid / unknown`。按已批准的来源、内容完整性、输入schema、版本冻结与参考判据独立性证据判断。
- `run_validity`：`valid / invalid / unknown`。核对run_id、执行状态、调用轨迹、模型/配置对应、输出可读和时间关系。基础设施错误或记录断裂不能判模型能力失败。
- `capability_verdict`：`pass / fail / not_measured`，只沿用原评测判据，审查者不能臆造答案或改阈值。
- `disposition`：`included / excluded_invalid_fixture / excluded_invalid_run / retracted / unverified`。无效夹具与无效运行均不得进成功或失败数，撤回项同样从当前有效统计剔除。

每条排除必须保留原因码、证据和复核状态。原因码至少区分来源不明、授权不足、样本损坏、参考答案不独立、版本不匹配、服务未执行、基础设施故障、记录无法回放、撤回权属待确认。信息不足为unknown，不因异常看似严重而自动判invalid。

## 撤回事件和统计

撤回只追加事件，不原地覆盖结果。withdrawal事件引用原始result_id、fixture_id、run_id和原文件sha256，记录授权人依据、范围、理由、时间、旧状态与新状态。授权人或范围未核实则另设 `withdrawal_status = pending`，不覆盖当前disposition，先不剔除已发布结论并请求确认。确认后标 `retracted`，保留旧能力结论用于历史追溯，但当前分析剔除并显示撤回原因。重新执行须建立新的run_id和result_id，通过supersedes引用旧结果，不能复用旧id覆盖。

报告需分别列 `N_valid_included`、`N_invalid_fixture`、`N_invalid_run`、`N_retracted`、`N_not_run`、`N_unknown`。能力成功率只在有效且未撤回并有明确pass/fail的集合计算，给出分子和分母；`not_measured`不进入能力率，但另列数量。各统计类别互斥，每个result只归一类，依次优先判已确认撤回、无效夹具、无效运行、未执行、未知，剩余同时具备有效夹具及有效运行才纳入N_valid_included，同时保留事件历史。N_total必须等于这六类之和，N_valid_included内再分pass、fail和not_measured。未执行是有证据证明尚未运行，缺状态证据则为unknown。

## 交付格式

输出evaluation_scope、frozen_versions、result_ledger、withdrawal_events、counts、blockers和audit_timestamp。result_ledger每项包括原始引用/hash、四类状态、证据锚点、有效性理由、纳入/排除统计理由及复核人。withdrawal_events须能回到不可变原结果及其替代运行。输入缺项时只输出有证据的状态和待核字段，不补造答案。
