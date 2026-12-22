# 验收与发布边界

在独立审核、授权并冻结的事件、来源、查询和响应上运行评分器，应逐项核对：

- 查询时点包含式生效，只用同会话同字段的最新有效事件，过去时点不能读到未来状态。
- 被新断言覆盖的旧值不能算正确。撤回当前断言后答案为 null，不能退回旧值。撤回非当前断言不误删新值。
- 无证据字段回答 null，编造值不得得分。撤回未知与从未有证据分别报告原因。
- 每个有效引用必须独立核验来源文件 SHA-256 和具体 JSONL 行内容。只有答案文本正确或模型自报引用正确均不足以通过。
- 报告保留所有查询，失败、缺失、无效不缩小分母。人工检查遗漏 ID，不能只看聚合分数。

本地边界检查命令：

```sh
python3 -B -I -m unittest discover -s core/catalog/inspiration/scene-local-003/tests -v
```

测试临时文件创建在本包目录下并自动删除，只是合成算法边界数据。CLI 测试也使用这些临时文件，不包含真实模型调用、公开 fixture 或正式 demo。实际结果记录在 ../verification.json。

包格式检查必须调用 core/src/pam/skills.py 的 Skills.validate，核对 snake_case name、category=Work and knowledge、正文必备固定节与末节。catalog.json 采用 Core v1，skill_ref 与 yaml name 一致。市场类别为知识工作。

发布仍未验收：缺获准公开且去标识的长会话夹具、独立参考标注及检查表，历史方法与数据再分发许可未核准，缺 Familiar 连接、同版本真实 run 和跨端结果读回，缺该次运行的连续实录及经核准 GIF。Run 与 Show 均不可启用。无需也不得用合成素材、历史分数或宣传视频补证。
