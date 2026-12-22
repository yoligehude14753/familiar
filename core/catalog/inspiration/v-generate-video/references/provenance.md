# 来源与改编范围

## 冻结契约

本包遵循 `proto/CONTRACT.md` 中内容包 schema v1。entry 身份取自 `phase1-skill-manifest.json` 的 `v-generate-video` 行，工作范围取自 `phase1-skill-contracts.json` 同 ID 行，前置项和阻塞事实取自 `phase1-prerequisites.json` 同 ID 行。研究将本条标为 `planning_only`，有效性为 `insufficient`，要求可选参考图/首尾帧输入、分离任务排队/生成/下载/验收，并明确历史 GIF 不能当成本次录屏。

## 可复用来源

历史 `cx-video-gen-clip` 的 `entry.json`、`run.md` 和 `research.md` 记录了首帧 I2VA 的任务边界和质量验收方法。`run.md` 记载其先由操作者准备请求，再由另一会话调度 H3 FL2VA；这不是本包版本的 Familiar 运行，且历史素材和输出未获本次公开分发授权。本包没有复用其提交接口或请求格式，也没有复制提示词、代码、素材或成片。

研究引用的 SkillHub 条目、Runway、WorkBuddy、ChatCut、H3 和本机历史工程的许可状态均未在本任务中核实，按 `unknown` 记录。外部来源仅作溯源，不作为依赖或能力声明。未核实许可证的原始模板、脚本、媒体和模型文件均未复制。

## 当前状态

- 本包的当前身份是 `v-generate-video`，显示名与冻结清单一致。
- 本包只有一个离线、本地规划请求的字段与图片路径预检；它不构造 ComfyUI payload，也不提交或查询任务，不能称作已接入的生成适配器。该手工预检形状不等于历史记录中的实际服务请求格式。
- 预检目前只接收首帧 I2VA，不接受首尾帧或纯文生视频模式；这是有意限制的草案边界，不满足研究条目完整的参考约束生成范围。其他列出的候选服务没有被实现或验证。
- 当前 Core 源码中未发现视频生成入口，本任务也没有可访问的生成 GPU 或服务凭据。
- `fixture` 与 `media` 均为 null。研究中的历史 demo GIF、海报、首帧图和输出不是本包公开 fixture 或当前 Familiar 录屏。
- 当前没有可发布的公开授权素材，没有本包版本的生成记录或验收证据，状态保持 `blocked`。
