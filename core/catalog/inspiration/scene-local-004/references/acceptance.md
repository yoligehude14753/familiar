# 验收与发布阻塞

本机算法验收使用独立 unittest 断言，测试内临时合成的数据不作业务夹具、不用于展示，也不代表任何模型或设备表现。

运行命令：

```sh
python3 -I -B -m unittest discover -s core/catalog/inspiration/scene-local-004/tests -v
```

核验 absent 字段不补造、额外字段计错、空值与零区分、present 缺失计错。核验十进制相等、错误单位计错、显式单位换算、同源错误数值、数字子串和非有限数边界。核验每条 Unicode 引用偏移和 quote 对应、值有字面支持、越界或伪造引用计错。核验未知参考、参考无法回原文、样本执行失败和可评分分母为零的报告。通过 CLI 真正生成报告，并检查重复 JSON 键拒绝及报告不复制原文。

30 个独立测试方法已通过，详见 ../verification.json。测试中的子场景不另计为测试方法。技能校验和 Core v1 结构检查另行记录，不能冒充业务验收数量。

仍缺少可公开再分发且经脱敏复核的业务原文、字段级独立答案和真实提取结果。来源许可未知，没有授权公开 fixture，因此 catalog.fixture 为 null。

未接入共用 Familiar runner、逐次运行轨迹和三端结果读回，没有真实 Familiar run_id。没有使用真实材料跑通本版本业务验收，也没有连续实录或 GIF，因此 catalog.media 为 null，evidence.verified 与 license_verified 均为 false，publish_state 为 blocked。Run 和 Show 不应启用。

解除阻塞须取得逐项授权材料与独立判据，通过共用 runner 实跑并复核三条验收要求，随后记录同版本真实连续运行并完成去标识和许可复核。本次仅交付本机轻量评分组件，不把这些缺口写成已完成。
