# 材料来源（逐文件）

所有人物、家庭、任务与打卡记录均为虚构；昵称“小鹿”“阿禾”为示例昵称，不含真实姓名、学校、班级、证件号、照片、账号或位置。历史来源用相对标识 `wb-study-checkin/...` 表示历史自制演示目录。

| 文件 | 来源 | 生成方式 | 许可 | 去标识说明 |
|---|---|---|---|---|
| `fixtures/needs.md` | `wb-study-checkin/materials/needs.md`，原样复制 | 手写 | 自制可对外（来源 provenance 声明） | 虚构家长与孩子，仅昵称 |
| `fixtures/xiaolu-backup-2026-11-04.json` | `wb-study-checkin/materials/xiaolu-backup-2026-11-04.json`，原样复制 | 历史 `_make_materials.py`（标准库） | 自制可对外 | 记录全部虚构 |
| `fixtures/broken-backup.json` | `wb-study-checkin/materials/broken-backup.json`，原样复制 | 同上，截断后半段的有意负例 | 自制可对外 | 同上 |
| `fixtures/demo-operations.json` | 本包自制 | 按 `wb-study-checkin/answer_key.json` 步骤 1–5 手写为操作批次 | 自制可对外 | 无个人信息 |
| `fixtures/wireframe.png` | `scripts/wireframe.html`（改自 `wb-study-checkin/_wireframe.html`：字体改 Noto，✓ 改内联 SVG） | `scripts/make_wireframe.py --font-dir <Noto 子集目录>`，playwright Chromium 截图；脚本经 CDP 核对平台字体只有 Noto Sans CJK SC | 自制可对外；字体 Noto Sans CJK SC，SIL OFL 1.1（https://github.com/notofonts/noto-cjk ），PNG 内不嵌字体文件 | 占位文字，无用户数据 |
| `fixtures/generalize/needs-note.md` | 本包自制 | 手写 | 自制可对外 | 虚构上班族，仅昵称 |
| `fixtures/generalize/ahe-backup-2026-12-06.json` | 本包自制 | `scripts/make_generalize_materials.py`（标准库，可重跑，字节一致） | 自制可对外 | 记录全部虚构 |
| `fixtures/generalize/confirmed-operations.json` | 本包自制 | 按 needs-note.md 便签表逐格手写 | 自制可对外 | 无个人信息 |
| `fixtures/generalize/out-of-week-uncheck.json` | 本包自制 | 按 needs-note.md“想改但可能改不了”手写的负例 | 自制可对外 | 无个人信息 |

未进包：`wb-study-checkin/materials/reference/workbuddy-query70.md`（未见许可）、历史 `output/` 代码（无再分发许可）、`preview/demo.gif`（非连续录屏）、`wb-study-checkin/generalize/input/*`（需求超出适配器范围）。
