# 工作契约

本包唯一工作是按独立参考转写评测会议 ASR。输入是调用者提供的音频引用、ASR 假设文本、参考文本/分段和基准记录；输出是逐段字符错误、S/D/I 计数、CER、分母及未覆盖说明。本地评分器不启动 ASR，也不复用私有运行记录充当假设文本。

## 输入

JSON 顶层使用 `meeting-asr-evaluation.v1`，包含 `record` 对象和非空 `segments` 数组。`record` 由调用者记录实际模型/路由标识、运行时间、任务/样本版本及来源引用，不含凭证。每段使用唯一 `id`，可提供 `audio_ref` 和 `benchmark_ref`。`reference` 为 `{text, source}` 或 null；`text` 为 null/缺失表示没有参考，空串或规范化后为空表示没有可评分字符。`hypothesis` 为 `{text, status, source, reason?}` 或 null；状态为 `provided`、`recognized`、`recognition_failed`、`silence` 或 `missing`。`silence` 必须是来源明确标注的静音，不由空假设推断。

输入文件和输出文件必须不同。程序只读取显式传入的 JSON，不解析录音，也不访问网络、模型或历史目录。音频与文本引用是审计线索，不证明其真实性、完整性或许可。

## 计算规则

规范化先应用 Unicode NFKC（包括全角字母数字转换），再保留 Unicode 字母/数字和 U+4E00-U+9FFF，全部小写并移除其余字符。对规范化字符执行 Levenshtein 编辑距离。DP 平局按替换、删除、插入顺序回溯，同字符优先匹配。每段输出 S、D、I、编辑距离、参考字符数、假设字符数及 CER。CER = 编辑距离 / 参考字符数，保留六位小数；参考缺失或字符数为零时 CER 为 null。空假设对非空参考文本计为删除，不表示无语音。

总体 CER 使用所有有非空规范化参考的可评分片段的编辑距离总和除以参考字符总数。失败识别、缺失假设、无参考和空参考均单独列段 ID 与数量；无可评分参考时总体 CER 为 null。状态和文本不一致时保留覆盖说明，不吞掉失败项。

## 输出与执行边界

`meeting-asr-evaluation-report.v1` 报告记录输入引用、逐段结果、聚合分子/分母、覆盖状态、`execution_kind=local_reference_scoring`、`run_id=null` 和 `publish_state=blocked`。退出码 0 表示报告已生成，不表示 ASR 成功、评测通过、公开许可通过或 Familiar 接入完成；输入/文件错误退出 1 并写 stderr。脚本不会提交模型请求。

本地入口：

```sh
python3 -I core/catalog/inspiration/scene-local-055/scripts/evaluate_asr.py --input /private/evaluation.json --output /private/report.json
```

正式公开 Run 仍需获准固定音频、独立核验的逐段参考文本、版本化 ASR 执行记录、Core 共用 runner、Familiar 真实 run_id 以及三端发起/结果读回。公开 Show 还需上述同一版本真实运行的去标识连续录屏和逐素材许可。缺少任一项不得宣称 demo 就绪。
