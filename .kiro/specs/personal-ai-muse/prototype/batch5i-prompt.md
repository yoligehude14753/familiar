# 任务：第 0 页 `构件卡`、`登录卡` 两个组件尺寸修正
你已登录 figma MCP（工具可能延迟加载，先搜索 figma 工具：use_figma、get_screenshot）。use_figma 要求的 figma-use 技能在 /Users/yoligehude/.codex/.tmp/plugins/plugins/figma/skills/figma-use/SKILL.md，先用 cat 读它再调用。文件 fileKey `UmuhRkGShhFgNfXJaKD1ag`。只改第 0 页这两个组件；`1 macOS` 页只读。不要读取或参考 /Applications/Muse.app。

原因：重排脚本的自动撑开把这两个组件压缩了（登录卡宽 60、构件卡高 160 < 原 165.5）。重排脚本已改为跳过 clipsContent=true 的组件。
1. `登录卡`：读 M11（39:2）里登录卡原节点的宽高与布局属性；把第 0 页组件设为 layoutMode 与原节点一致、primary/counter sizing 为 FIXED，resize 到原宽高，clipsContent=true；子节点若为 auto layout FILL 就保持，否则恢复原 x/y。
2. `构件卡`：同样按 M9（35:2）原卡片宽高（约 333×166）设 FIXED 尺寸，clipsContent=true。
3. 读取 `/Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype/figma-js/out/tokens-d-layout.js` 全文原样作为 use_figma code 执行（重排）。
4. get_screenshot `D 组件` Frame 覆盖 `/Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype/tokens-d.png`，整个第 0 页覆盖同目录 `tokens.png`（返回 URL 就 curl，base64 就解码写入）。

最终输出（简短）：两组件最终尺寸、是否完整显示、截图路径、错误。不要输出任何 token 或密钥。
