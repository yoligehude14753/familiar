# 来源与复跑契约

本包固定 ID 为 b-127，展示名“习惯打卡管家”（旧名“打卡习惯追踪”）。逐文件来源、生成脚本、许可和去标识说明见 `provenance.md`。

## 来源与许可

研究来源是历史自制目录 `wb-study-checkin`。其 provenance 声明 needs.md、正常备份、坏备份、线框稿为自制虚构、可对外；本包原样复制前三项。线框稿 HTML 改用 Noto Sans CJK SC（SIL OFL 1.1）重新截图，勾选符号改为内联 SVG，确保渲染字形只来自 Noto。

泛化组为本包新自制的另一家庭/任务组合（上班族阿禾、喝水/散步/背单词，并在本周新增冥想），备份由 `scripts/make_generalize_materials.py` 确定性生成。历史目录的 `generalize/input/` 两份笔记涉及周日开周、按星期排程和疑问格，超出当前适配器范围，未复制。

未进包：`materials/reference/workbuddy-query70.md`（未授权，仅限内部）、历史 HTML/脚本（无再分发许可，仅参考格式）、历史 GIF（截图拼排，非连续录屏）。适配逻辑独立编写。

## 复跑

在本包目录执行，只需 Python 标准库：

```sh
python3 -I scripts/checkin.py --backup fixtures/xiaolu-backup-2026-11-04.json --today 2026-11-05 --operations fixtures/demo-operations.json --checked-at 2026-11-05T18:30:00+08:00 --confirm-changes --export OUT/backup.json --out OUT/report.json
python3 -I scripts/run_evidence.py --work EMPTY_SCRATCH_DIR
```

`run_evidence.py` 对示例组和泛化组各跑一次确认批次，重新打开报告与导出，用独立实现重算周计数、全项完成日、当前/最长连续，核对输入/导出 SHA-256 与重读一致，并跑负例（坏备份、跨周取消）。结果写入 `examples/demo/runs/demo.json` 与 `generalize.json`，路径均为包内相对路径。

## 核验边界

独立测试为 `core/tests/test_inspiration_b_127.py`。当前只验证本地 CLI；尚无 Familiar 集成运行、浏览器交互、通知回执或同版本连续录像，`media` 保持 null。
