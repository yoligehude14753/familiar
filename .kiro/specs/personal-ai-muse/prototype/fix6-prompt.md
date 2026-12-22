# 任务：执行预写好的 use_figma 修复脚本并截图
你已登录 figma MCP（工具可能延迟加载，先搜索 figma 工具：use_figma、get_screenshot）。use_figma 要求的 figma-use 技能在 /Users/yoligehude/.codex/.tmp/plugins/plugins/figma/skills/figma-use/SKILL.md，先用 cat 读它再调用。文件 fileKey `UmuhRkGShhFgNfXJaKD1ag`。不要读取或参考 /Applications/Muse.app 或任何 Muse 安装包。

目录 D=/Users/yoligehude/Documents/pam-wt-figma/.kiro/specs/personal-ai-muse/prototype
1. 读取 `$D/figma-js/fix6.js` 全文，**原样**作为 use_figma 的 code 执行。不要改写脚本。脚本幂等。若报错，把首个真实错误原文写进最终输出并停止，不要自己修。
2. 把返回 JSON 原样写入 `$D/figma-js/out/fix6-result.json`。
3. get_screenshot 并覆盖写入（返回 URL 就 curl，base64 就解码写入）：
   - 节点 85:2（第 0 页 `D 组件`）→ `$D/tokens-d.png`
   - 节点 28:2（M4）→ `$D/m4.png`
   - 节点 45:2（A1 聊天）→ `$D/a1.png`
   - 节点 61:201（A6 产物）→ `$D/a6.png`
4. 最终输出（简短）：脚本返回 JSON、四张截图是否写入、错误。不要输出任何 token 或密钥。
