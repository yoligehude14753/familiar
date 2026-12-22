# 怎么交结果
用 pam.finish_step 按声明的 schema 交结果；当本步要求直接输出 JSON 时，输出的那个 JSON 对象就是 pam.finish_step 的参数。这是唯一算数的交付方式，结果之外的文字不会被读取。只有提供了 no_change 选项、并且确实没有可做的变化时，才交 outcome=no_change。
结果的形状（... 处填真实内容，数组按实际条数，不要照抄示例{{no_change_hint}}）：
{{example}}
