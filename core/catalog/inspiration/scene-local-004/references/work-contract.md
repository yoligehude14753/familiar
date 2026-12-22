# 输入输出契约

单一工作是按字段级答案评测结构化信息抽取，输出字段抽取对照及错误清单。脚本只读参数指定的一个 UTF-8 JSON，不遍历业务目录、不执行其内容、不发网络请求。输入和报告路径必须不同，退出码 0 表示报告生成成功，2 表示输入或文件错误。评分错误体现在报告中，不借退出码冒充执行失败。输出会覆盖调用方明确指定的报告文件。

## 参数化 JSON

顶层提供 schema_version 整数 1 和非空 samples 数组。每个样本包含唯一非空字符串 id、source 原文、fields 字段对象、prediction 提取结果对象和可选 status。status 只允许 ok 或 failed，默认 ok。失败记录保留字段数但不评分，原因统一为 execution_failed，不输出可能含敏感内容的错误日志。

fields 的键是字段名，各字段包含 type（text 或 number）、state（present、absent 或 unknown）。present 必须提供独立标注 value 及 citations。absent 表示标注者确认原文没有该字段，不允许非空参考值。unknown 表示独立判据不足，也不允许给参考值。请固定标注版本，不把源中未找到的字段自动填作零或空字符串。

number 字段必须提供规范 unit，可选 unit_factors 为单位到相对规范单位正因子的映射。规范单位因子必须为 1，不作汇率、大小写、百分比、温度或单位猜测。数值允许普通十进制字符串、整数或有限 JSON 小数，不接受布尔、科学计数法、千分分隔符及非有限数。建议用十进制字符串避免 JSON 解析浮点精度损失。计算使用精确有理数，不设误差容限。

prediction 的键对应字段名，值为含 value、citations 的对象。number 结果还需 unit。遗漏键、null 或对象中 null value 视为弃答，空字符串不视为弃答。额外预测字段即使 null 也计错。present 弃答计错，absent 弃答通过，unknown 弃答保持未知。未知参考不豁免明显无效引用或捏造的预测值。

每条 citation 包含 start、end、quote，采用 Python Unicode 码点的零起始、左闭右开偏移，不是 UTF-8 字节或 JavaScript UTF-16 索引。必须满足 source[start:end] == quote，且范围非空、无越界。text 值必须逐字出现在至少一个引用内，数字必须与提交单位一起出现在同一引用内，允许数值与单位间空白。无量纲使用显式单位字符串 1，并且原文也需相同表示，此限制不自动改写。

独立参考值也检查字面引用，不可回原文时标为 reference_not_grounded 的未知。参考数值按规范单位表示且引用需包含该数值与单位，只有另一种单位的原文须先独立补充相应可验证标注，当前版本不猜参考换算。预测单位通过显式因子换算后与参考值精确比较。

## 报告

summary 分别给出 samples_total、samples_failed、fields_total、fields_pass、fields_fail、fields_unknown、fields_execution_failed、scored_denominator、accuracy、all_fields_pass_rate。fields_total 为所有声明字段与额外预测字段的并集计数。必须满足 fields_total = pass + fail + unknown + execution_failed。scored_denominator = pass + fail。accuracy 的零分母输出 null，all_fields_pass_rate = pass / fields_total。

fields 按样本 id 和字段名回指输入，包含 status、机器可读 reason 和合法引用偏移。原文、值、quote、原始错误日志不复制到报告，字段名及样本 id 仍应使用授权代号。引用无法定位、缺失提取、值不一致、单位不一致和补造分别计错。执行失败和未知单列，不伪装为通过。

当前判据只能做字面引用和独立答案的严格对照，不能证明对应实体、否定关系或语义蕴含，也不支持多实体列表自动对齐。引用涵盖错误实体但碰巧含有同值时可能通过，必须由独立标注和人工复核约束。tests 内合成片段仅验证算法边界，不是公开 demo 或真实模型效果证据。
