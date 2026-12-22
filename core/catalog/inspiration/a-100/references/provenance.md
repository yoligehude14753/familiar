# 来源与许可

## 明确来源

历史案例根为 `~/Documents/pam-wt-inspiration/inspiration/catalog/demos/b2-homework-mistake-book`。

- `provenance.md:5` 原文称 `materials/作业照片_第12练.jpg` 自制、虚构，使用 STHeiti 和 Bradley Hand Bold 系统字体，内部 demo 可用，公开前须确认系统字体栅格化后的使用许可。该项未决，不复制图片。
- `provenance.md:6` 原文称 `materials/家长留言.md` 自制、人物虚构、可对外。该文件 `:7` 至 `:13` 仍在请求批改与错因诊断，不能单独充当已经确认错因的输入。
- `provenance.md:7` 至 `:8` 将答案键和素材生成脚本限定为内部。未复制、未运行，也未用其答案作为本次生成结果。
- `provenance.md:14` 仅记载 Qoder 方法参考是 MIT。没有将该声明扩展为历史全部输出的再分发许可。
- 历史 `output/check_variants.py:11` 至 `:22` 固定九道变式及答案，`:65` 至 `:66` 按原题编号选择校验方法。`output/grade.py:89` 至 `:93`、`:129` 至 `:133` 含样例特定讲解。只借鉴核对思路，不迁移固定脚本或用它重跑冒充泛化。

文件身份、用途和许可未决见 `../assets/manifest.json`。所有历史输入、输出和 GIF 保持原路径引用，没有复制进本包。

## 具体服务入口

- `https://api.skillhub.cn/user_6d79eef2/k12-smart-teacher`
- `https://api.skillhub.cn/showapi/showapi-error-question-intelligent-analysis`

本次直接使用 WebFetch 请求这两个给定 URL，均收到 `HTTP 405 Method Not Allowed`，未拿到页面正文。服务实现、调用契约、账号前置、素材再分发条款都未知，不改用其他搜索或接口推测。

## 冻结依据与未知

冻结定义位于 `~/Documents/familiar-capability-research/additional-review/phase1-skill-contracts.json` 的 `skills[id=a-100]`、`phase1-prerequisites.json` 的同 ID 记录和 `phase1-display-names.json` 的 `names[id=a-100]`。冻结合同仍将历史输入许可列为 unknown，要求独立验证和公开审核。

缺少已经确认错因的本次固定输入、第二套有许可材料、当前 Familiar 实跑、题型难度人工复核和真实连续录像。`preview/demo.gif` 未审片，不能作为当前 Show demo。