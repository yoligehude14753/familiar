# 小Lin式财经视频工作室

只在用户要求制作一支结构化财经或科技解说片时使用。仅借鉴叙事结构与工作方法，不模仿真人创作者，也不复用未获许可的主播形象、声音、成片或媒体素材。

## 建立事实与叙事

先确认主题、目标时长、发布日期和用户提供的来源。把每个数字、事实、出处 URL、发布日期和原文摘录记录在 `facts.json`，拍表每拍用 `facts` 字段引用。运行 `scripts/check_facts.py 拍表 事实表`，图表数值必须等于所引事实乘以写明的单位换算。无法独立核实的内容标为未核实，不进入肯定式旁白。选择危机、博弈或悖论等适合主题的叙事结构，再写逐拍旁白和画面说明。

## 准备可执行时间线

- 在 Familiar 里运行示例时，先在 `skills/<本技能>/` 下按 catalog.json 的 fixture 路径把附件还原成 `fixtures/` 目录结构，包括 `fixtures/` 下的子目录，再从该技能目录运行包内脚本。脚本报错就修正输入或参数，不要另写一份脚本替代它。
按上游 `finance-explainer` 的拍表、素材表和主播配置契约准备输入。运行 `scripts/run_timeline.py --episode --facts --assets --host --art --out`，它依次核对事实，用 `scripts/narrate_say.py` 以 macOS 系统声音逐句配音并写出上游格式的 `timings.json`，再调用 `scripts/upstream/build_timeline.py` 生成 Remotion 时间线。加 `--render` 用 `scripts/upstream/engine` 的 Remotion 4.0.408 工程和本机 Chrome 渲染成片。连续听看，修正字幕、数据、响度和画面后交付源工程与成片。

## 交付与停止条件

- 在 Familiar 中运行时，把 `--out` 指到工作区 `outputs/<任务名>/`，并把报告、波形、模型或成片等最终交付文件留在 `outputs/` 下，Familiar 只把 `outputs/` 里的文件登记为本次产物。
交付事实清单、旁白稿、逐拍时间线、素材来源清单、可编辑工程和实际渲染视频。若缺少素材授权、服务凭据、时间线输入或渲染依赖，应停止在对应阶段并列明阻塞。不能把分镜、旧演示片、时间线或素材占位内容称为验收成片。生成服务会计费时，先展示模型、参数、数量、费用估算和余额并取得明确同意。

## Available connectors

No connector is required for local review. External research, media generation and storage require user-selected services and explicit authorization.

## Websites

Use source URLs supplied by the user or the configured research service. Record publication dates and preserve links for every factual claim. Do not treat an unverified search snippet as evidence.

## Alternatives for better results

For a short unnarrated motion unit, use a motion-graphics workflow. For plain subtitles on existing footage, use an embedded-caption workflow. For a full custom composition, use HyperFrames only when the user selects it and its source-rendering pipeline is configured.
