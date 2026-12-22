# 素材来源

- `fixtures/qd-authorized-input/`：11 个自制虚构文件，取自本仓库作者早前自制的 qd-desktop-operate 演示目录 `materials/下载`，该目录的 provenance 标明自制、内容虚构、可对外。公司、人名、金额、账号均为虚构。不含 PDF 和嵌入字体。
- `fixtures/demo/待整理.zip`：上面 11 个文件原样打包（目录名「待整理」，固定时间戳 2026-11-01 09:00，SHA256 8c5a257f5e78f22c57dead959c58f63ce06534d35e0b51830c813e1522f00d58），内容哈希与 `fixtures/expected/expected-moves.json` 一致。
- `fixtures/demo/request.md`、`fixtures/demo/确认回复.md`：本包自写的虚构整理要求和确认回复。确认回复在演示里预先写好，代替真人看完清单后的回复；技能仍要求逐条对照，不一致不执行。
- `fixtures/expected/expected-moves.json`：按确认回复人工写出的逐文件期望去向，只给 `scripts/accept.py` 用，不作为附件交给模型。
- 许可：本仓库开源，示例数据按 MIT 发布。
