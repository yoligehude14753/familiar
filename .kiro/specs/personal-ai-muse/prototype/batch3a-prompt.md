# 任务：personal-ai-muse 原型 · Android 批次 a（第 2 页）

你已登录 figma MCP（工具可能延迟加载，先搜索 figma 工具：upload_assets、use_figma、get_metadata、get_screenshot）。文件 fileKey `UmuhRkGShhFgNfXJaKD1ag`，只动页面 `2 Android`。

来源是我们自己实现的 Android 原生 App（Jetpack Compose）的真机/模拟器截图（1080×2400）。不要读取或参考 /Applications/Muse.app 或任何 Muse 安装包。

## 本批画面
| 列号 | 画面名 | 文件名 | 截图（第一张为主截图） |
|---|---|---|---|
| 0 | A1 聊天（工具卡、流式、/side /fork 斜杠菜单、旁聊） | a1 | /Users/yoligehude/Documents/personal-ai-muse/android/screenshots/v2/05b-tool-running.png、/Users/yoligehude/Documents/personal-ai-muse/android/screenshots/v2/03-slash-menu.png、/Users/yoligehude/Documents/personal-ai-muse/android/screenshots/19-side-chat.png |
| 1 | A2 审批卡（底部决策菜单）+ 通知里直接审批 | a2 | /Users/yoligehude/Documents/personal-ai-muse/android/screenshots/v2/35-approval-menu.png、/Users/yoligehude/Documents/personal-ai-muse/android/screenshots/11-notification-approval.png、/Users/yoligehude/Documents/personal-ai-muse/android/screenshots/real-core/05e-approval-allowed.png |
| 2 | A3 动态 | a3 | /Users/yoligehude/Documents/personal-ai-muse/android/screenshots/v2/14-feed-expanded-reacted.png、/Users/yoligehude/Documents/personal-ai-muse/android/screenshots/v2/15-feed-generating-skeleton.png |


## 步骤
1. 用 get_metadata 看 `2 Android` 页现有顶层节点。若本批某个 Frame 名已存在，该画面跳过（已画好的不重画）。
2. 每个画面一列：x = 列号 × 1000（列号见表），y = 0 起。列内从上到下：
   - 标题文字（28px Semibold，内容=画面名），y 偏移 0；
   - 截图参考：每张截图一个 412×915 的 Frame（名 `<画面键> 参考 · <截图文件名>`），用 upload_assets（currentPageId=该页）上传截图后把图片作为填充（FILL）放进该 Frame；多张截图在列内横向排开，间距 40，y=60。
   - 可编辑重建：一个 412×915 的 Frame（名 = 画面名），放在参考帧右侧（x = 列起点 + 参考帧数 × 452），按该画面"主截图"用 use_figma 重建真实图层：auto layout、文字为可编辑文本（中文用 Noto Sans SC 或可用中文字体，写字前 loadFontAsync，失败就换可用字体）、按钮/卡片/气泡/底部 5 tab（聊天 动态 点子 目标 产物）/顶部栏都画出来，文案与截图一致。颜色取实现的令牌：页面背景 #FAFAFA→#EFF5FD 竖向渐变、卡片白 #FFFFFF 圆角 16–24（cornerSmoothing 0.6）、agent 气泡 #E9EAEB、用户气泡 #CBE5FF、正文 #111112、次要文字 #000409 不透明度 59%、主按钮渐变 #0860F0→#4C4EE8 白字、危险 #C01F37、成功 #008200、警示 #C65323。截图里有键盘、系统通知栏时：键盘不画，系统状态栏画成一条简化的 24px 栏。
3. 每画完一个重建 Frame 就 get_screenshot 它，存到 `/Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype/<文件名>.png`（返回 URL 就 curl 下载，返回 base64 就解码写入），并与主截图对比，修一次明显的错位/溢出/缺项。
4. 最终输出（简短）：每个 Frame 名称与节点 ID、截图路径、重建与截图的差异、遇到的错误。不要输出任何 token 或密钥。

