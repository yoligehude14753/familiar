# 销售录音教练

按当前转写和业务手册复盘一通销售或回访电话，给出带时间点和原话的逐维评分、三处下次能直接说出口的改法和一个练习重点。

## 确认输入与评分口径

接收获授权的 SRT 转写和当前业务手册，明确被评人与另一方的说话人标签。查阅 references/work-contract.json。要求每个字幕段有递增编号、有效时点和说话人，重叠语音必须先人工对齐，不能静默重复计时。评分维度和分值范围以手册为准，手册没写评分维度或无法定位原话的维度停止评分。仅有录音而没有转写时报告缺项，不编造转写，不上传录音。

## 计算指标

先运行 `python3 -I skills/inspiration_a_138/scripts/review_call.py --srt 转写.srt --speaker 被评人标签 --other 另一方标签 --output 工作目录/metrics.json`，路径用附件的实际路径。脚本按当前文件计算 cue 数、双方字幕时长、被评人问号数、说话占比和最长连续发言。时长是字幕时长估计，不是声学测量。问号数是标点计数，不代表问到了需求。之后报告里的数字一律取自脚本输出，不手算、不改写。

## 逐维评分并写改法

逐段通读转写和手册，按手册的每个维度给 1 至 5 分。打分前逐条对照手册规则找违反点，例如对方说不方便时有没有约回电、推荐前有没有问清年级年龄基础兴趣时间和决策人、推荐的课程是否符合手册写的适龄、有没有承诺手册不允许的折扣、异议有没有先复述确认、收尾有没有约定具体下一步。违反手册明确规则的维度不得给 3 分以上。家长透露的年龄年级要和手册的课程适龄逐项核对，不适龄的推荐要在理由里写明。

写一个 assessment JSON，包含 rubric、scores、fixes、practice_focus。scores 每项包含 dimension、score、reason、handbook_quote、evidence。fixes 恰好三项，各含 replacement、reason、handbook_quote、evidence。evidence 为对象数组，每个对象含 cue_id（整数）、speaker（原标签）、quote（该字幕的连续原文片段，逐字复制）。handbook_quote 必须是手册里逐字复制的连续片段。改法写成下次能直接说出口的话，不复述原通话里的违规承诺，不编手册没有的价格、折扣、课位或体验课时段，只用手册已有的事实。

然后运行 `python3 -I skills/inspiration_a_138/scripts/review_call.py --srt 转写.srt --speaker 被评人标签 --other 另一方标签 --handbook 手册 --assessment 工作目录/assessment.json --output outputs/a138-review.json`。输出路径必须区别于输入。脚本退出码为 2 时读出错信息，修正引用后重跑，直到 status 为 assessment_evidence_checked。

## 交付与核验

用 artifact.publish 把 outputs/a138-review.json 登记为产物，标题含「复盘数据」。再用 artifact.create 产出 kind=markdown 的复盘报告，标题含「复盘报告」。报告先列指标，写明说话占比百分比、被评人问号个数和最长连续发言秒数，然后每个维度一节，写分数、理由、手册依据，并按 `[mm:ss] 说话人：「原话」` 的格式列出全部证据，时间点取该字幕开始时间。接着逐字列出三处改法和一个练习重点。报告要写明证据只来自转写、未听音频核对，单通辅导不构成员工绩效结论。把工具返回的 embed_token 原样写进回复。

## Available connectors

使用当前会话提供的本地转写和手册，无需连接通话系统。仅有录音时先使用已授权的转写工具取得带说话人的时间戳，未接入 ASR 就报告缺项，不自动上传录音。

## Alternatives for better results

补充获授权且人工核听过的分轨录音、明确的评分锚点和完整业务手册，可改善说话时长与评分可靠性。提供多通同口径录音才能比较变化，连接真实通话系统需要另行授权。
