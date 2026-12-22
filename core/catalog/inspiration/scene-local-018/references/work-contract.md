# 输入、输出与来源约定

冻结 ID 为 scene-local-018，名称为「模型基准成绩册」，单一工作为「汇总指定模型多项基准并标明阻塞」。本实现是薄导入器，不是评测执行器。共用评测执行/样本版本/结果存储/报告包由 Core 负责，本包只提供输入约定、口径检查和本地结果出口，尚未接入共用包或三端市场动作。

## 本地入口

从仓库工作树运行，使用包内脚本绝对路径或相对路径均可。

```sh
python3 -I core/catalog/inspiration/scene-local-018/scripts/gradebook.py --input /private/input.json --evidence-root /private/evidence --output /private/report.json --markdown /private/report.md
```

所有输出的父目录须已存在。输出必须与输入和证据文件不同。输入原件不改动。不要把未知许可的原生内容及本地报告放入公开目录。`--status` 可替换 `--input`，接收 `qwen35-1104-native-per-benchmark-status.v1` 历史状态结构，使用 `--evidence-root` 解析其 run_path。历史资产只能作为导入证据，不成为未来执行依赖。历史适配器不会补齐它没有的全局模型路由、时点、任务版本和选择版本。

退出码 0 表示字段校验通过，2 表示完成导入但存在阻塞，二者都生成报告。退出码 1 是格式、读取或写入错误，错误写 stderr，此次没有可采信新报告，不得读取上次文件作为此次结果。即使退出 0，发布状态仍 blocked，Familiar run_id 仍 null。字段匹配不认证来源真实性、权限证明或评分器正确性。

## 参数化输入 v1

`--input` 顶层含 schema=`benchmark-gradebook-input.v1`、model={id,route}、recorded_at、task_version 和非空 benchmarks 数组。模型和路由使用非敏感稳定标识，不放凭证。运行时点、任务版本必须来自真实运行记录，不从目录名称补填。

每个 benchmark 含唯一 id、selected_n、selection={version,sha256,path,count_pointer}、evaluator={name,revision}、permission、status、reason、counts、metrics、evidence。selection 的 count_pointer 使用 RFC 6901 JSON Pointer，目标是选择 ID 数组或原生选择数量，必须等于 selected_n。选择集 SHA256 是文件字节哈希，version 是调用者冻结的版本。permission 只有 private-authorized 或 public-approved 可通过本地权限字段检查，unknown 始终阻塞。public-approved 是调用者声明，发布仍需要独立审核，并不被脚本认证。

counts 是名称到 {value,unit} 的映射。value 为非负整数或 null，unit 明确使用 tasks、http_requests、model_calls、complete_sse 等单位。unknown 显示缺口。脚本不对不同单位相加，不把 attempted 自动当作请求数，也不应用 success+blocked=selected_n。

metrics 数组中每项含 name、value、scope、unit、numerator、denominator、source。scope 必须是 selected_native、success_only、partial_selection 或 diagnostic。value 原样保存，可以为数字、百分比字符串、原生 N/A 或 null。source 含 path、pointer，并为存在的分子分母提供 numerator_pointer、denominator_pointer。这些指针必须逐字段对上原生 JSON。不可用比例反推分子。null 必须提供 reason。按任务计量的 selected_native 指标分母必须等于 selected_n，success_only prompt 分母须与 success 计数一致。指令分母独立保留，不同于 prompt 数。

普通指标缺分母会阻塞。weighted_cross_section 单位允许没有单一分母，用于原生加权截面值，必须附 note 解释来自上游的语义，不重组其权重。数字比例与原生分子/分母不一致会阻塞，容许四位小数的原生舍入。

evidence 数组逐件记录 path、sha256。指标引用的文件若未在 evidence 中固定哈希，仍可读字段但结果阻塞。文件必须位于显式 evidence-root 之内，不接受符号链接，不执行文件中的任何代码。JSON Pointer 只读取字段，不接受表达式。

## 原生方法适配

历史适配按 ID 对齐状态和可定位的结构化结果。IFEval 核对 requested/success/failed 与摘要，并导入 strict/loose 两种 prompt/instruction 独立分子分母。RuleTaker 保留正式 metric=null 与 completed_subset_diagnostic 分离。LongMemEval 保留非原生 judge 标识及其诊断子集，不读取会话正文。FalseQA 导入真实 score=null 及 reason。BFCL 优先读取 BFCL_CATEGORY_RESULT.json，保留 selected_categories、原生 Overall、范围和 CSV 歧义说明，逐类分母绑定该类别 n。歧义 CSV 未修复，缺上游列顺序和显示名验证时维持阻塞。

其他布局保留原始 status 与 native_metric_raw 声明，但不假装已经逐字段复核。即使找到 native_score.json 或 native_result.json，也需要经审阅的指标映射，可通过参数化 --input 提供。文件缺失时保留证据缺口。历史 JSON 的 model_success 对 AppWorld 代表调用数，对 MARBLE 代表完整 SSE 数，其他没有独立说明的字段单位标 unknown。Terminal-Bench 历史元数据口径保持原样，不改用 agent_and_grader_started_task_count 作分母。

## 结果与共享依赖

结果 schema 为 benchmark-gradebook-report.v1，每项含 metrics、原始状态、选择信息、计数和单位、checked_evidence、issues、validation。checked_evidence 记录实际哈希及读取情况，预期哈希未冻结会有 evidence_hash_unpinned。指标 verification=field_matched 只代表数值与引用字段匹配，整个 benchmark 仍可能因许可、版本或摘要冲突 blocked。原生分数 0 与 null 区分，所有诊断保持独立 scope。报告无总分、归一化、模型排名或成功子集聚合。

Core 尚缺市场任务提交/结果读回、共用版本/存储/报告绑定，不能虚构 RPC 或共用 runner。本包不改 proto/CONTRACT.md，不声明 Skills.publish 或市场注册已完成。新模型测试另需 fresh upstream/exact revision、授权任务和参考判据、执行轨迹、合法模型路由及额度，这些不由历史导入提供。

## 来源、许可与时点

唯一任务名称/范围信源为 additional-review 下 phase1-skill-manifest.json、phase1-skill-contracts.json、phase1-prerequisites.json、phase1-display-names.json 的本 ID 完整记录，本次已逐件读取。来源根为 ~/Documents/familiar-capability-research/additional-review/。

方法线索来自 ~/Documents/benchmark/native_runs/qwen35_1104_native_results.md 及同目录 qwen35_1104_native_status.json。本次只参照口径、结构和行为，脚本独立编写，未移植历史执行代码。其素材、源码移植和公开展示许可未核清，未将原报告、题目、答案、模型文本或会话正文复制入包。

进一步证据定位包括 native_runs/ifeval 下 SCORING_RESULT.json、direct_remaining_20260803T072000Z 下 RuleTaker/FalseQA/LongMemEval 的 native_score.json，以及 BFCL 下 BFCL_CATEGORY_RESULT.json。来源许可统一 unknown，导入成功不改变许可。FRESH_DATA_LOCK.json 和 SOURCE_LOCK.json 仅是后续核对版本线索，不等于已取得完整上游源码、数据和再分发许可。~/Documents/benchmark/AGENTS.md 明确历史根只作只读证据，新执行须 fresh upstream/exact revision。

未取得对应 fresh 官方源码与可复评环境，upstream_downloads 缺失的条目不能现场核验。3 个小基准各 5 例只是冻结候选，未获核准，不生产替代夹具。公开 Run、同版本真实 Familiar run、三端接入、原始连续录屏和 GIF 均单独阻塞。
