# 来源与运行边界

## 来源核查

本地参考目录 `wb-bedtime-story` 的来源记录声明 `materials/child-profile.md`、`schedule.md` 和 `story-log.csv` 为自制虚构内容，但使用范围写明为内部使用。历史故事输出、音频、GIF 和运行脚本未获得本包公开再分发授权。因此没有复制这些内容，也没有将其用于本包自动测试。

历史 generalized 输入包含儿童和家庭相关细节，未证来源与许可。它们只作为阻止公开复用的边界，不进入本包。WorkBuddy 模板用于内部方法参考且无已知许可；prompts.chat 页面标注 CC0，仅参考概念，不复制提示词或实现。

本包的 `story_ops.py` 是在本仓库新写的适配器，实现输入验证、重复筛查、本机 TTS 适配、音频量测与摘要日志输出。它没有导入或复制历史 `run_night.py`、`check.py` 或其他脚本。预览 GIF 是从既有故事和日志生成的展示预览，不能当作真实运行记录。

## 运行

纯许可检查可运行：

```sh
python3 -I core/catalog/inspiration/b-258/scripts/story_ops.py preflight
```

本机配音处理需使用用户已授权的三个输入及新建空输出目录。macOS 使用 `say`，Linux 使用 `espeak-ng`。两者都需 `ffmpeg` 与 `ffprobe`。`--voice`、`--rate`、`--volume` 可配置本机合成；工具缺失时脚本失败，不会安装软件或悄悄切换为在线服务。

本地脚本和边界单测均不能证明 Familiar、浏览器、通知、定时调度或 Android 的实际行为。没有真实运行录像时媒体记录保持 `null`。
