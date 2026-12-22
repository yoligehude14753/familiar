# GIF表情工坊

将用户提供的授权帧编码为符合目标规格的循环 GIF，并保留可复查的技术报告。

## 确认输入
- 先确认每个帧文件的授权来源、目标边长、最大字节数和期望帧率。
- 把帧路径写进 frames.json 清单，清单路径相对清单所在目录。
- 根据需求先算出期望帧数、单帧毫秒数和一圈总时长，GIF 以百分之一秒记录延迟，单帧时长按 10ms 取整。

## 编码与检查
- 在 Familiar 里运行示例时，先在 `skills/<本技能>/` 下按 catalog.json 的 fixture 路径把附件还原成 `fixtures/` 目录结构，包括子目录，再从该技能目录运行包内脚本，出错就修正输入或参数，不要另写脚本替代。把最终交付文件写到工作区 `outputs/<任务名>/`，Familiar 只把 `outputs/` 里的文件登记为本次产物。
- 使用 `scripts/gif_sticker.py encode` 调用随包的 Apache-2.0 GIFBuilder，并把帧清单作为显式输入。
- 在 uv 临时环境中运行，例如 `uv run --no-project --python 3.12 --with pillow==11.3.0 --with numpy==2.3.4 --with imageio==2.37.0 python -I scripts/gif_sticker.py encode --source scripts/vendor/slack-gif-creator --manifest fixtures/frames.json --output OUT.gif --size 128 --max-bytes 204800 --fps 8`。
- 使用 `scripts/gif_sticker.py inspect` 检查尺寸、帧延迟、无限循环、首尾差异和体积。
- 将首尾是否无突跳交给连续播放的人审，技术通过不等于视觉验收通过。

## 交付与停点
- 交付 GIF、JSON 检查结果、输入来源记录和未覆盖的视觉判断。
- 缺少授权帧、uv 或 Familiar 运行凭证时停止并报告具体 blocker，不伪造 run_id、录屏或成功状态。

## Available connectors
- 本地文件连接用于读取用户明确提供的帧和输出目录。

## Alternatives for better results
- 提供经过授权的矢量或逐帧源素材以减少压缩伪影。
- 若需要动态绘制，先在独立创作工程中生成帧，再把实际帧清单交给本技能。
