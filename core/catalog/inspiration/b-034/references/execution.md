# 执行

全部在 Familiar 工作区里用 pam.exec 跑，只依赖 Pillow（Core 虚拟环境）和 ffmpeg：

1. `previs.py --scene scene.json --out <目录>`：检查交接与放下的接触，渲染 rehearsal.mp4、edit.mp4、timeline.json 和两份 expect.json。
2. `check_playback.py --video <视频> --expect <expect.json> --report <报告>`：逐帧解码，读烧入帧号与机位码，跟踪道具，提取声轨起音并与画面事件对齐。
3. `accept.py --outputs <产物目录>`：验收用，按包内 fixtures/expected 重新检查，并重渲染交付的 scene.json。

早期版本只检查本机 Blender 工程是否存在（scripts/preflight.py），已删除：它依赖本机绝对路径，也不能证明连续播放。
