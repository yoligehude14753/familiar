# 任务：执行预写好的 use_figma 脚本并高清截图
你已登录 figma MCP（工具可能延迟加载，先搜索 figma 工具：use_figma、get_screenshot）。use_figma 要求的 figma-use 技能在 /Users/yoligehude/.codex/.tmp/plugins/plugins/figma/skills/figma-use/SKILL.md，先用 cat 读它再调用。文件 fileKey `UmuhRkGShhFgNfXJaKD1ag`。不要读取或参考 /Applications/Muse.app 或任何 Muse 安装包。

目录 D=/Users/yoligehude/Documents/pam-wt-figma/.kiro/specs/personal-ai-muse/prototype
1. 读取 `$D/figma-js/fix6b-a6.js` 全文，**原样**作为 use_figma code 执行，不要改写。返回 JSON 原样写入 `$D/figma-js/out/fix6b-result.json`。报错就把首个真实错误原文写进最终输出并停止。
2. 截图：先查看 get_screenshot 工具的参数 schema。上次默认返回最长边被压到 1024px，太小。本次请用 schema 中控制尺寸/倍率的参数（如 scale、maxDimension 等，以 schema 为准）让输出达到节点原尺寸或更大（1x 起）。覆盖写入（返回 URL 就 curl，base64 就解码写入）：
   - 85:2 → `$D/tokens-d.png`（节点约 1600×5335）
   - 28:2 → `$D/m4.png`（1440×900）
   - 45:2 → `$D/a1.png`（412×915）
   - 61:201 → `$D/a6.png`（412×915）
   若 schema 没有任何尺寸参数，按默认写入并在输出中说明。
3. 用 `file` 命令打印四张图的像素尺寸。
4. 最终输出（简短）：脚本返回 JSON、四张图像素尺寸、使用的尺寸参数、错误。不要输出任何 token 或密钥。
