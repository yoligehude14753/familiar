# 任务：在 Figma 新建并画好 personal-ai-muse 的 PRD

你已配置并登录 figma MCP。工具可能是延迟加载的：先搜索 figma 工具（create_new_file、use_figma、get_screenshot、get_metadata），确认可用后再开始。

## 输入
- 内容唯一来源：`/Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prd.html`（先完整读一遍）。不得新增 HTML 里没有的事实、数字或决策；可以压缩措辞。
- 不要改动已有原型文件 `UmuhRkGShhFgNfXJaKD1ag`。

## 产出
1. 用 create_new_file 新建 design 文件，名为 `personal-ai-muse PRD`。
2. 一个页面 `PRD`，横向排开以下 Frame（每个 1440 宽、高度按内容，用 auto layout 竖排，Frame 之间间距 160）：
   - P0 封面：标题、一句话定位、版本日期 2026-10-28、五个顶层入口芯片
   - P1 概述与原则 + 对 Muse 的偏离
   - P2 本期目标与验收（R21 六条，做成表格行）
   - P3 范围与边界（本期做 / 只设计 / 不做 / 约束 四张卡）
   - P4 信息架构：五入口卡 + 设置项 + macOS / Android 布局说明；画一个简单的 macOS 左侧导航线框和 Android 底部 5 tab 线框
   - P5 功能需求：5.1–5.11 每节一张卡（标题 + 来源标签 Muse/用户 + 要点列表）
   - P6 交互细节表 + 四条关键流程（用箭头连接的胶囊节点）
   - P7 系统架构图（用矩形和连线画：macOS App、Android App、Agent Core(heyi 主/daheng 备)、mac-local、model-relay ×2、tailnet 边框）+ 核心角色表 + 主备/复制/合并/路由要点
   - P8 端与节点（三张卡）+ P9 接口约定要点
   - P10 视觉规范：色板色块（带名称和色值）、字体、圆角 16/24 对比方块、气泡分组示意
   - P11 当前进度与阻塞表（状态用彩色胶囊：可用绿、进行中橙、阻塞红、未开始灰）
   - P12 决策记录（已定表 + 待检查列表）+ 来源
3. 视觉照 Muse：背景 #FAFAFA、白卡片圆角 24（cornerSmoothing 0.6）、极轻阴影（y=2 blur=12 黑 6%）、卡片内边距 24；主色 #0866FF、危险 #E0243A；正文 15–16px、卡片标题 20px、页标题 32px Semibold；文字中文。字体用 Inter（中文回落 PingFang SC），写字前 loadFontAsync，失败就换可用字体继续。
4. 脚本长就分多次 use_figma 调用，一次画一两个 Frame。

## 收尾
- 每画完几个 Frame 用 get_screenshot 检查：不重叠、不裁切、文字不溢出卡片。发现问题修一次。
- 整页截图保存到 `/Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype/prd-figma.png`（返回 URL 就 curl 下载，返回 base64 就解码写入）。
- 最终输出（简短）：文件 URL 和 file key、画了哪些 Frame、截图路径、剩余问题、遇到的错误。不要输出任何 token 或密钥。
