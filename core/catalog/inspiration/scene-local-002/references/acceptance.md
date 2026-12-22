# 方法包验收

## 判分边界

- 推理过程很长且最终答案正确时，只要 `####` 后数值正确就判 correct。
- 推理过程出现 gold、但最终标记后的数值错误时，判 incorrect。
- 合法千位分隔符、外围货币符号和等价十进制格式按显式规范处理；不做近似容差匹配。
- 没有最终标记或标记后不是完整数值时，判 invalid，不能从其他推理文字中回退找数字。
- failed、missing、invalid 分别计数，不进入有效评分分母，也不能静默转为 incorrect。

## 运行与发布边界

包内单测和本地自检只验证算法边界，不是正式 demo、模型测量或 Familiar 运行。当前没有经批准的公开 fixture、独立 expected-results 文件或 Core/Familiar runner；因此没有 Familiar `run_id`，Run、Show 和发布阻塞。没有同版本真实 Familiar 运行录屏，不创建 GIF。
