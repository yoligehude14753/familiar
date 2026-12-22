# 工作契约

来源是 phase1-skill-contracts.json 的 b-357 和 `b2-long-video-clips/output/build.py`。输入为长视频、转写、目标主题及输出要求，输出为片段文件与原片起止时间。

已检查源脚本的真实输入是 `materials/lecture.mp4`、`materials/lecture.srt`，片段由首尾 cue 和 PAD 计算，编码使用 ffmpeg。adapter 只执行 cue 和时间码审计，不复制历史视频或 GIF，不伪造渲染结果。
