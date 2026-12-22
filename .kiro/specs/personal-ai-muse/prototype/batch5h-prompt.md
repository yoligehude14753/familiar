# 任务：第 0 页 D 组件中 6 个有缺陷的组件逐个修正
你已登录 figma MCP（工具可能延迟加载，先搜索 figma 工具：use_figma、get_metadata、get_screenshot）。文件 fileKey `UmuhRkGShhFgNfXJaKD1ag`。只改第 0 页 `0 令牌与组件` 中下列组件本身；`1 macOS` 页只读。不要读取或参考 /Applications/Muse.app。

当前截图 /Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype/tokens-d.png 里这些组件有问题：
1. `斜杠菜单`：整块伸出灰色格子和 D 画布右边界。目标：组件宽度等于菜单卡片可见宽度，菜单卡片 x=0 y=0，clipsContent=true，高度显示全部命令行。
2. `审批 / 更多决策菜单`：菜单伸出格子上沿，与标签重叠。同样让菜单卡片位于组件 (0,0)，组件尺寸=菜单卡片尺寸。
3. `浏览器任务卡`：标题"浏览器"、副标题与"接管"按钮重叠，组件被压缩。目标：对照 `1 macOS` 页 M3（22:2）里该卡片的原始宽高（约 560×72），把组件 resize 回原尺寸，子节点恢复原 x/y（可从 M3 中同名节点读取相对坐标）。
4. `构件卡`：被裁掉一半。对照 M9（35:2）中原卡片尺寸 resize 并恢复子节点坐标。
5. `连接状态条`：几乎是空的，只剩一个蓝点。对照 M12（40:2）顶部"已切到本机（heyi），主 Core 恢复后自动切回"条：若组件内文字丢失，就从 M12 重新 clone 该条（整条宽度 1364、高 32，蓝点 + 文字居中），替换组件内容，保持组件名不变。
6. `登录卡`：只剩"登录 Muse"标题。对照 M11（39:2）里的整张登录卡（头像、标题、Core 地址、口令、登录按钮、说明）重新 clone 替换组件内容，保持组件名不变。

做法：每个组件用一次 use_figma，先读 M 画面里的原节点（按文字查找），再改第 0 页组件。改完后执行 `/Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype/figma-js/out/tokens-d-layout.js`（读取全文原样作为 use_figma code，幂等重排），再 get_screenshot `D 组件` Frame 覆盖 tokens-d.png、整个第 0 页覆盖 tokens.png（同目录；返回 URL 就 curl，base64 就解码写入）。检查这 6 个组件都在格子内、不重叠；不行的只再修一次。

最终输出（简短）：每个组件修了什么、是否达标、截图路径、错误。不要输出任何 token 或密钥。
