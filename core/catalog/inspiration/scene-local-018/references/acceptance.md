# 独立验收与停点

以下是动态检查规则，不是硬编码成绩。测试中的临时 JSON 只用于算法边界，不是固定 demo、模型实测或公开素材。每次输入变化后必须重新读取和核验，不使用旧报告作为回退。

1. 将一个已授权基准的原生分子、分母和选择数量同步修改，导入指标随之改变。只改 manifest 指标而不改原生证据，报告 evidence_conflict。只改选择数量，报告 selection_count_conflict 或 denominator_conflict。
2. 以正式原生 0 分运行，value 仍为 0。以 null 运行，value 仍为 null，并要求原因。不得生成替代均值、整体得分或把诊断升级为正式分数。
3. 将 success-only prompt 分母设为总体选择量而与 success 不符，报告 denominator_conflict。instruction 分母独立保存，不套用 prompt 数。
4. 缺证据文件、版本或选择哈希时返回明确缺项。哈希变动、JSON Pointer 指向不符、未固定指标文件哈希、重复 ID 不能称复核通过。
5. BFCL 保持 partial_selection 范围，类别分母是该类别所选 n，Overall 是原生 weighted_cross_section。保留 CSV 异常说明，不猜列重建，也不拿 N/A 填 0。
6. RuleTaker 正式 metric 继续 null，完成子集 accuracy 的 scope 必须 diagnostic。LongMemEval 非匹配 judge 的诊断不得成为总体成绩。FalseQA 和 OSWorld 等保留无法评分/未执行原因。
7. 显示 AppWorld/MARBLE 的原始计数和各自单位，不应用统一的 success+blocked=canonical_n。Terminal-Bench 不能用启动 grader 的子集替代其原始分母。
8. 历史摘要或底层证据变动后，真实导入检验重新对比字段，并报告冲突。来源缺失条目只显示历史声明，不宣称原生复评已完成。

运行包内边界测试：

```sh
python3 -I -m unittest discover -s core/catalog/inspiration/scene-local-018/tests -v
```

运行真实本地历史导入及动态核对，仅输出检验收据，不把原生材料复制到包内：

```sh
python3 -I core/catalog/inspiration/scene-local-018/scripts/verify_local.py --status ~/Documents/benchmark/native_runs/qwen35_1104_native_status.json --evidence-root ~/Documents/benchmark --receipt core/catalog/inspiration/scene-local-018/checks/local-verification.json
```

本地收据注明执行时间、工具版本哈希、通过/未通过和缺项类型，不包含题目、模型响应或历史指标值。它不是 Familiar run_id，也不能证明新模型评测通过。公开 fixture、许可链、Core 共用包接入、Mac/外部登录页/Android 结果读回、正式 Run 及其同版本连续录屏和 GIF 仍各自验收，未满足前 publish_state=blocked、run_id=null、Run/Show 禁用。
