# 口播精剪师

把授权口播原片、转写和创作说明转换为可审查的删留计划、对成片的字幕和最终剪辑输入。

## 建立删留依据
- 先读取转写和 brief，用 ffmpeg silencedetect 把原片切成有声块，再逐块写出保留或删除及语义原因。
- 保留语义必要的指代词和连接词，例如表顺序的然后和指代的那个，不按词面匹配自动删除。
- 把删留决定、每块之后的目标停顿和字幕分组写进 decisions.json，字幕每行不超过 16 个字。

## 规划音画时间线
- 在 Familiar 里运行示例时，先在 `skills/<本技能>/` 下按 catalog.json 的 fixture 路径把附件还原成 `fixtures/` 目录结构，包括子目录，再从该技能目录运行包内脚本，出错就修正输入或参数，不要另写脚本替代。把最终交付文件写到工作区 `outputs/<任务名>/`，Familiar 只把 `outputs/` 里的文件登记为本次产物。
- 运行 `python3 -I scripts/talking_head.py --chunks decisions.json --out-dir DIR --verify`，生成 segments.json、cut-list.csv、对成片的 clean.srt 和 crossing-report.json。
- 脚本保证保留块完整、删除块不残留，剪点距删除块至少 1.5 帧，并按帧号裁切，避免音频逐段漂移。
- 读 crossing-report.json，确认原始自动字幕里每条被切开的都只切在删除块或停顿处。
- 只有旧的逐句 SRT 和历史 cut.py 时，可用 `--source-script cut.py --srt raw.srt --fps 25 --audit-edl segments.json` 审计已有剪辑。

## 审听与交付
- 用户批准后运行 `--render OUT.mp4` 编码成片，并用 ffprobe 读回时长和帧数。
- 连续看听核对剪点、音画同步、语义完整性和字幕换行。
- 缺少授权原片、转写、ffmpeg 或 Familiar 运行记录时停在计划阶段，并列出 blocker。

## Available connectors
- 本地文件连接用于读取用户明确提供的原片、字幕和输出目录。

## Alternatives for better results
- 提供准确的逐句转写和说话人边界以减少错误删留。
- 对重说或语义删改先提供人工决定，再让工具计算时间段。
