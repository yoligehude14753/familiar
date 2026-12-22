# 工作契约

来源是 phase1-skill-contracts.json 的 b-031 和 `cx-talking-head-cleanup/output/_scripts/cut.py`。输入为原始音视频、创作说明、目标时长及声音与画幅要求，输出为删除停顿赘余并调整节奏的口播视频文件。

已检查历史脚本的实际入口：`--materials`、`--out`，输入 `raw-talking-head.mp4` 与 `raw-transcript.srt`，使用 ffmpeg/ffprobe 和明确的 DECISIONS。adapter 只提取 parse/read/plan/mapper 接口做时间线审计，实际渲染需在用户明确授权和可用 ffmpeg 环境中执行。

历史材料的画面、系统语音和字体只标内部 demo，未作为本包 fixture 或公开 media。
