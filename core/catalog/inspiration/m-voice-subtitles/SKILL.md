# 视频配音字幕台

用户需要为既有画面合成旁白、背景音乐与字幕时使用。只处理用户有权使用的文稿、声音和画面。不得默认克隆真人声音或复用未知许可的音频。

## 核对输入与时长

把文稿整理成逐句计划 JSON，每句写画面、字幕原文和口语读法。字幕每句不超过 16 字且不带标点，数字和专有名词先确认读法。确认音色授权、音乐授权、字体覆盖全部字幕字符和交付规格。

## 生成并混合声音

- 在 Familiar 里运行示例时，先在 `skills/<本技能>/` 下按 catalog.json 的 fixture 路径把附件还原成 `fixtures/` 目录结构，包括子目录，再从该技能目录运行包内脚本，出错就修正输入或参数，不要另写脚本替代。把最终交付文件写到工作区 `outputs/<任务名>/`，Familiar 只把 `outputs/` 里的文件登记为本次产物。
运行 `scripts/voice_subtitles.py --plan 计划.json --font 字体 --output-dir 输出目录`。默认用 macOS say 逐句合成，已有录音时用 `--voice-dir` 传入逐句 wav。句间同画面留 0.25 秒，换画面留 1.2 秒，画面在每段首句前 0.3 秒切换。背景音乐交叉淡化循环铺满，人声段压低 10 dB 并线性起落。整片按实测响度增益到 -14 LUFS，限幅保证峰值不高于 -1 dBFS。

## 字幕与交付

字幕以 Pillow 生成的半透明底图层叠加在画面下方，同时输出独立 `captions.srt`。运行 `scripts/check_output.py` 核对字幕与文稿一致、无重叠、阅读速度、每句可见、压低幅度和响度。交付成片、字幕文件、`timeline.json`、人声和底床音轨与素材来源清单。输入或依赖不完整时停止并报告缺口，不生成替代素材。

## Available connectors

No connector is required for imported audio or macOS system voices. A user-selected TTS service is optional and requires explicit authorization and cost confirmation.

## Websites

Do not fetch or reuse audio and video from websites unless the user supplies the source and confirms editing and publication rights. Record URLs and license evidence for every external asset.

## Alternatives for better results

For word-timed captions on unchanged talking-head footage, use an embedded-caption workflow. For broader composition and motion, use the selected source-rendering pipeline. For HyperFrames audio mixing of already placed tracks, use the HyperFrames audio workflow.
