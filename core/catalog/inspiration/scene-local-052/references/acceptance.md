# 验收与发布边界

## 本机算法验收

运行 `python3 -I -B -m unittest discover -s core/catalog/inspiration/scene-local-052/tests -v`。从工作树根目录调用，不联网、不安装依赖、不调用模型。测试用临时 JSON 仅写入本目录并在结束时删除。

确认多套独立短文本的精确原文范围和来源时点可追溯。对关键因果边做删除、变向、改关系，对事实做删端点、改时点、错引文及新增无支持 ID，断言 checker 的失败类型。原始标注无效、空要求、未知要求和重复 ID 必须拒绝。CLI 分别验证通过、不一致、无效输入的 0/1/2 退出码。

确认删除关键边即使提高压缩率也失败，增加体积即使降低压缩率也不改变一致性判分。该对照仅验证评分机制，不能替代真实压缩质量评测。

## 必须保留的实际缺口

当前仅交付确定性算法与技能文件。没有已授权且独立标注的真实原文、压缩图和回放输入，没有当前 Familiar runner 任务或跨端读回证据，没有本版本真实连续录屏或 GIF。来源 license 为 unknown，公开授权未核准。

因此 catalog 的 publish_state 保持 blocked，fixture 与 media 为 null，run_id 为 null，verified 与 license_verified 为 false。examples/demo/manifest.json 只记录缺项，不含伪造案例。资产清单为空，禁止从私有历史 payload 补公开 demo。

以后若补真实评测，应先冻结版本、独立参考判据和许可，再执行或导入逐样本真实记录，保存输入引用、时点、失败分母、模型版本与调用用量。获准素材和真实 Familiar 任务完成独立复核后才能考虑改变状态。历史报告存在及本机单测通过均不是发布证据。
