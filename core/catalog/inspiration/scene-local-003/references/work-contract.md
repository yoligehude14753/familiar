# 输入与输出契约

本机离线评分器接收三份 UTF-8 JSON 数组和一个显式证据根目录。Python 3.10+，无第三方依赖或联网调用。所有输入与报告须有合法使用权限，报告包含期望事实值，不能默认公开。

事件数组每行具有全局唯一 id、conversation_id、非负整数 at、key 和 op。at 是同一会话的有序轮次索引，不是墙钟日期。同会话同轮次多事件拒绝评分，需要独立标注者先确定顺序。事件可以乱序存储，评分按会话与 at 排序。

op=assert 需非空字符串 value，不得有 target。op=retract 需 target 指向同会话、同 key 的更早 assert，不得有 value。最新断言覆盖旧断言。撤回当前断言后值为未知，不复活旧断言。撤回已被覆盖的旧断言不影响当前值。重复撤回保持未知，保留实际生效的首次撤回作为证据。新断言可恢复已知状态。未支持过期、分叉和自然语言隐含撤回，需先规范为经独立审核的事件。

每个事件必须带 source 对象：相对证据根目录的 path、从 1 开始的 JSONL line、整个来源文件字节的 sha256。该来源行必须与事件除 source 外的完整 JSON 对象完全相同。禁止绝对路径和解析后越出根目录的路径，包括指向外部的软链接。实际读取并校验哈希和行内容，不能只检查模型输出是否有引用。来源文件和事件都要由独立标注者冻结，哈希校验不等于来源真实性或公开权属证明。

查询数组每条具有唯一 id、conversation_id、key、非负整数 at。只考虑事件 at <= 查询 at，禁止用未来事件回答过去问题。无匹配会话或字段、或尚无事件时均期望未知。

响应数组每条 id 必须匹配查询 id，可省略部分查询。status 默认为 ok，可为 failed 或 missing。ok 需 answer 为非空字符串或 null，evidence_ids 为不重复的字符串数组。null 唯一表示未知，字符串「未知」不会自动视作 null。答案按字符串精确比较，不提取自由文本、不推断同义词。

已知答案需 evidence_ids 恰好是当前断言 id。撤回后的未知需恰好引用生效撤回 id。无证据未知需空数组。来源必须已经通过独立文件验证。额外旧引用、未来引用或伪造引用不通过。回答中的 correct、verified 等额外自报字段不参与评分。

运行方式：

```sh
python3 -B -I core/catalog/inspiration/scene-local-003/scripts/evaluate_memory.py \
  --events /authorized/events.json --queries /authorized/queries.json \
  --responses /authorized/responses.json --evidence-root /authorized/evidence \
  --output /authorized/report.json
```

三个输入是参数，不提供固定样例路径。调用方负责把输出放在已授权的位置。重复执行会覆盖指定报告。输入错误退出 2，不写新报告，旧报告如存在仍是旧产物，必须检查退出码。报告成功写出不代表模型验收通过。

报告逐查询记录时点、期望值、独立来源定位、unknown_reason、scored/missing/failed/invalid、answer_correct、evidence_correct、correct。correct 要求答案和证据同时正确。accuracy=correct/全部查询，answer_accuracy=answer_correct/全部查询，失败、缺失、无效都保留在分母，空查询得分为 null。omissions 包含所有未通过查询 ID。CLI 记录三份输入的 SHA-256，报告 run_id 始终为 null，verified=false，不充当 Familiar 运行记录。
