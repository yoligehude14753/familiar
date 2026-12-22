# RTL验证工作契约

## 工作边界

单一工作是验证RTL任务夹具与输出正确性。输入应由调用者提供，并包含任务定义、带版本的独立期望输出、同版本DUT逐周期观测和可选波形。脚本不生成RTL，不执行仿真，不选取用户未授权的历史工程。

## 夹具输入

`rtl-fixture.v1` JSON对象包含 `fixture_id`、`revision`、`permission_status`、`provenance`、`inputs`、`outputs`、`reset` 和 `cycles`。`provenance.expected_basis` 描述独立判据，`provenance.independent_of_dut` 必须为 `true`。`reset` 指定输入信号、有效值和正整数复位周期数。每周期必须带从0开始连续递增的 `cycle`、完整输入映射和完整期望输出映射。复位有效值须在开头连续出现指定周期数，之后须至少有一个非复位周期。

`permission_status` 记录为 `public_approved`、`private_authorized` 或 `unknown`。该字段是调用者提供的权属声明，脚本不会认证许可。未知或私有许可不能进入公开示例。

## DUT观测输入

`rtl-observation.v1` JSON对象包含相同的 `fixture_id` 和 `fixture_revision`、非空 `dut_revision` 以及 `cycles`。每条观测包含周期编号和完整输出映射。周期数及编号必须和夹具相同。运行器不得把缺周期、额外周期或不同夹具版本折算为输出通过。

## 输出记录

脚本输出 `rtl-verification-result.v1`。`fixture.status` 单独表示夹具有效或无效。`dut.status` 区分 `pass`、`fail`、`not_evaluated` 和 `invalid_observation`。失败时 `first_difference` 给出首个差异周期和输出信号；如果周期数量不符，则定位到首个缺失或多出的周期。输入摘要包含文件SHA-256，不复制任务正文。

`timing_evidence.status` 为 `not_verified` 或 `attached_not_analyzed`。脚本不会读取波形语义。`run_id` 与 `familiar_run_id` 固定为null，因为本地比较不构成 Familiar 市场执行。
