# 任务：执行预写好的 use_figma 脚本并截图
你已登录 figma MCP（工具可能延迟加载，先搜索 figma 工具：use_figma、get_screenshot）。use_figma 要求的 figma-use 技能在 /Users/yoligehude/.codex/.tmp/plugins/plugins/figma/skills/figma-use/SKILL.md，先用 cat 读它再调用。文件 fileKey `UmuhRkGShhFgNfXJaKD1ag`。不要读取或参考 /Applications/Muse.app 或任何 Muse 安装包。

目录 D=/Users/yoligehude/Documents/pam-wt-ota-badge/.kiro/specs/personal-ai-muse/prototype
1. 读取 `$D/figma-js/out/ota-badge.js` 全文，**原样**作为 use_figma code 执行，不要改写。返回 JSON 原样写入 `$D/figma-js/out/ota-badge-result.json`。报错就把首个真实错误原文写进最终输出并停止（不要自行改脚本重试）。
2. 截图（用 get_screenshot，按 schema 里控制尺寸/倍率的参数让输出不小于节点原尺寸；返回 URL 就 curl，base64 就解码写入）：
   - 返回 JSON 里 m13.id → `$D/m13.png`
   - 返回 JSON 里 a10.id → `$D/a10.png`
   - 返回 JSON 里 components.side 与 components.top 两个组件 → `$D/ota-badge-side.png`、`$D/ota-badge-top.png`
3. 用 `file` 命令打印截图像素尺寸。
4. 最终输出（简短）：脚本返回 JSON、截图尺寸、错误。不要输出任何 token 或密钥。
