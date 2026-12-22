# 本地适配器

`ai-video-editor/references/local-routes.md` 指向 H3/Pixelle helper：`file://~/Documents/h3/Pixelle-Video/automation/hyperframes_edit.py`。

已检查接口为 `load_manifest(path)` 与 `build_clips(manifest, manifest_path, transition_duration)`。前者要求 `clips` 数组长度 1 到 100。每段使用 `path`、可选 `start`、`duration`、`fit`、`position`、`preserve_audio`。后者以 ffprobe 读时长，限制单段时长大于 0.5 秒并核对源范围，返回 Clip 数组和时间线总长。字幕、语义挑镜头和调色不是该接口能力。

```sh
python3 -I scripts/h3_edit.py --helper /path/to/hyperframes_edit.py --manifest inputs/edit.json
```

manifest 路径相对包根。每个素材路径相对 manifest，必须保持在本包内，禁止绝对路径、`..` 和越界符号链接。先取得素材授权，再放入任务私有输入目录，不把未知许可素材加入公共夹具。

本适配器只读检查剪辑范围，不调用 helper 的 `prepare`、`run_check` 或 `run`，不创建 HTML、不编码、不渲染。源 helper 真正执行使用的参数是 `manifest [--check] [--render --approved] [--output PATH] [--quality draft|standard|high]`。它默认写源工程 `output/hyperframes_edits`，本批不调用此写入路径。

旧 rough-cut 项目真实 CLI 是 `build.py --materials PATH --out PATH`，但其 SHOTS 列表对固定旧案例硬编码，因此没有把它当通用剪辑器复制。旧录制和旧 GIF 均不算本次执行。所有来源代码与媒体授权仍为 unknown。