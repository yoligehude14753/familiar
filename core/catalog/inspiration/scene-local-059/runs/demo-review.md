# scene-local-059 热评审复核（gsm8k-hot-review-6）

## 运行概况
- 评测包：hot-review-records.v1，evaluation id gsm8k-hot-review-6，rubric_version 1，repeats 1。
- 被评模型：familiar-qwen3.8-flash（route direct-chat-no-tool-use），本次由 Familiar 逐题独立推理作答，非外部 runner 调用。
- 样本集 gsm8k-test-subset v1（GSM8K test.jsonl 行 3/45/150/300/640/777，MIT，permission public_authorized），evaluation 冻结字段未改动；评分脚本自动校验的样本集哈希与输入文件 sha256 全部匹配。
- 计数：planned=6，complete=6，failed=0，missing=0，invalid=0。

## 两种分母得分
- 计划分母（planned_denominator）：600 / 600 加权分 = 100.0%。
- 已完成分母（completed_denominator）：600 / 600 加权分 = 100.0%。
- 两种分母相同是因为全部 6 题都完成且有效，没有缺失或无效记录被移出计划分母。

## 逐题结果与边界复核
| task | final_answer | 客观检查 | rubric reasoning_traceable | 备注 |
|---|---|---|---|---|
| gsm8k-test-3 | 540 | 3/3 通过 | 2/2 | 3×3=9 次冲刺 ×60 米，推导完整 |
| gsm8k-test-45 | 104 | 3/3 通过 | 2/2 | "2/5 times more" 按多出 2 篇解读（5+2=7），周三 14，共 26 篇 ×4h=104 |
| gsm8k-test-150 | 4 | 3/3 通过 | 2/2 | 英里→英尺换算明确；Steve 36 分钟为胜者，等待 40−36=4 分钟 |
| gsm8k-test-300 | 78 | 3/3 通过 | 2/2 | (23+16)×2=78 |
| gsm8k-test-640 | 43500 | 3/3 通过 | 2/2 | 边界例：towing package 题目列了但没给价格，按 $0 计入并在推理中写明该假设；期望值 43500 与此解读一致 |
| gsm8k-test-777 | 4400 | 3/3 通过 | 2/2 | 系列片 200×$6 + 旧片 160×$5 + 普通 240×$10 = 4400 |

边界复核：唯一有歧义的是 gsm8k-test-640 的 towing package（无价格给出，按 0 处理）与 gsm8k-test-45 的 "2/5 times more"（按增量解读），两种解读均与冻结期望值一致，无需改判。证据文件（outputs/*.json）sha256 与记录中登记值逐一匹配，可回放。

## 复跑一致性
在同一工作目录重新运行 score_hot_eval.py，输出与 scene-local-059-score_report.json 完全相同（逐字段比对 identical=True）。repeats=1，无重复间波动可观测。

## 限制
- 这只是 6 道 GSM8K 公开题的单次运行（repeat=1），分数 100% 仅代表这 6 题本次作答表现，不是模型总体成绩，也不外推为普遍能力结论。
- 评分脚本只对本轮真实写出的输出做确定性评分，不调用模型；发布状态仍为 blocked（无 Familiar runner 集成、public_release 门未开），这是方法示例运行，不是新的正式模型评测。
