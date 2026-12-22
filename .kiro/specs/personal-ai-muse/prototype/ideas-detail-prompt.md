# 任务：执行两段预写好的 use_figma 脚本
你已登录 figma MCP（工具可能延迟加载，先搜索 figma 工具：use_figma、get_screenshot）。use_figma 要求的 figma-use 技能在 /Users/yoligehude/.codex/.tmp/plugins/plugins/figma/skills/figma-use/SKILL.md，先用 cat 读它再调用。文件 fileKey `UmuhRkGShhFgNfXJaKD1ag`。不要读取或参考 /Applications/Muse.app 或任何 Muse 安装包。

目录 D=/Users/yoligehude/Documents/pam-wt-ideas-detail/.kiro/specs/personal-ai-muse/prototype
依次对 `android`、`mac` 两个变体：
1. 读取 `$D/figma-js/out/ideas-detail-<变体>.js` 全文，**原样**作为 use_figma code 执行，不要改写。返回 JSON 原样写入 `$D/figma-js/out/ideas-detail-<变体>-result.json`。报错就把首个真实错误原文写进最终输出并停止（不要自行改脚本重试）。
2. 对返回 JSON 里 frames[0]（中文 · 未开始）和名字含“已完成”的第一个 frame 各截一张图（get_screenshot），能拿到 base64 就解码写到 `$D/ideas-detail-<变体>-<序号>.png`；拿不到文件就跳过，不要联网下载。
最终输出（简短）：两段脚本返回 JSON 的 frames 数量与 page、截图路径、错误原文（如有）。不要输出任何 token 或密钥。
