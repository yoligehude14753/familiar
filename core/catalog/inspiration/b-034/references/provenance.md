# 来源

- `fixtures/demo/brief.md`：本包自写的虚构单场说明（快递员把纸箱交给店主再放到桌上），人物、时间、位置都是为演示编的。
- `fixtures/expected/*.expect.json`：按 brief.md 人工换算的逐帧机位（24 fps，第 42、66 帧切机位）和四个声音时点，只给 `scripts/accept.py` 用。
- `scripts/previs.py`、`scripts/check_playback.py`、`scripts/accept.py`：本包自写，用 Pillow 画 2D 侧视代理几何、用标准库合成临时声（噪声、低频衰减、两音节哼声，不是真人声），ffmpeg 编码。不复制、不依赖任何本机 Blender 工程。
- 方法参考（不随包分发，也不在运行时读取）：作者本机的 performance-previs 方法笔记和一个 107 帧 Blender 交接样段的记录，从中借用了「同一时间轴多机位、连续观看、分开报告可读性和同步」的做法，以及「静帧联系表不能证明连续播放」这条教训。
- 许可：本仓库开源，本包脚本与示例数据按 MIT 发布。
