# 任务：只读探查 OTA 小标记的挂载点（不修改任何东西）
你已登录 figma MCP（工具可能延迟加载，先搜索 figma 工具：use_figma）。use_figma 要求的 figma-use 技能在 /Users/yoligehude/.codex/.tmp/plugins/plugins/figma/skills/figma-use/SKILL.md，先用 cat 读它再调用。文件 fileKey `UmuhRkGShhFgNfXJaKD1ag`。不要读取或参考 /Applications/Muse.app 或任何 Muse 安装包。
用 use_figma 执行只读脚本，返回 JSON，写入 `/Users/yoligehude/Documents/pam-wt-ota-badge/.kiro/specs/personal-ai-muse/prototype/figma-js/out/ota-probe.json`：
1. 每个页面：id、name、顶层子节点（id、name、type、x、y、w、h）。
2. 页面 `1 macOS`（或名称以 1 开头的页）里 M1 主界面帧（id 可能是 20:2）：找到左侧导航栏容器（含“设置”文字的按钮所在的父容器），输出该容器及其直接子节点的 id、name、type、x、y、w、h、layoutMode、itemSpacing、padding、fills；以及“设置”按钮的完整子树（id、name、type、尺寸、fills、文字内容、fontSize、fontName）。
3. 页面 `2 Android`（1:3）里 A1 聊天帧（45:2）：找到顶栏（含设置圆钮）的容器，输出容器和设置圆钮的同类信息（子树），以及 A1 帧的宽高。
4. 第 0 页 `D 组件`（85:2）的直接子节点 id/name/type/layoutMode/w/h（只到第一层），以及其中一个“格 · ”开头子帧的完整第一、二层结构（名称、类型、layoutMode、padding、fills、文字）作为样例。
不要修改文件。最终输出：JSON 文件路径与一句话摘要；报错就输出首个真实错误原文。不要输出任何 token 或密钥。
