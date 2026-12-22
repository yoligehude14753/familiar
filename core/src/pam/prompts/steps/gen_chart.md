从材料里抽出一组可以画成图的数字，做一张信息流数据卡。只能用材料里出现过的数字，不能估算、不能补全缺失的点。

读者：
{{user_block}}

订单：
{{order}}

材料：
{{refs}}

这张卡给他看的是一张图和下面几项。

{{card_layer}}

这类卡另外注意：
- summary 写从这组数字直接看得出来的那一句结论。
- points：图上已经画出来的数字不再逐个列；没有别的要说就交空数组。
- why_did_i_see_this 从订单的 why 改写。

图和依据：
- chart：{type: line 或 bar, x_label, y_label, unit, series:[{name, points:[{x, y}]}]}。点数 3–12；x 是材料里的原样标签（日期、型号、季度）；y 是数字。
- quotes（界面不显示，代码逐个核对）：每个点对应材料里的原句片段 [{x, y, ref_id, quote}]。quote 必须从材料里逐字复制，并且包含这个数字。
数字不足 3 个、或者单位不统一时，chart 给 null，不要硬画。
