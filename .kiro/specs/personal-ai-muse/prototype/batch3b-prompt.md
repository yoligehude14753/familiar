# 任务：personal-ai-muse 原型 · Android 批次 b（第 2 页）

你已登录 figma MCP（工具可能延迟加载，先搜索 figma 工具：upload_assets、use_figma、get_metadata、get_screenshot）。文件 fileKey `UmuhRkGShhFgNfXJaKD1ag`，只动页面 `2 Android`。

来源是我们自己实现的 Android 原生 App（Jetpack Compose）的真机/模拟器截图（1080×2400）。不要读取或参考 /Applications/Muse.app 或任何 Muse 安装包。

## 本批画面
| 列号 | 画面名 | 文件名 | 截图（第一张为主截图） |
|---|---|---|---|
| 3 | A4 点子 | a4 | /Users/yoligehude/Documents/personal-ai-muse/android/screenshots/v2/19-idea-scores.png、/Users/yoligehude/Documents/personal-ai-muse/android/screenshots/v2/21-idea-executing.png |
| 4 | A5 目标 + 定时任务 | a5 | /Users/yoligehude/Documents/personal-ai-muse/android/screenshots/v2/23-goals-tree.png、/Users/yoligehude/Documents/personal-ai-muse/android/screenshots/v2/27-runs-sheet.png、/Users/yoligehude/Documents/personal-ai-muse/android/screenshots/v2/26-task-result.png |
| 5 | A6 产物 | a6 | /Users/yoligehude/Documents/personal-ai-muse/android/screenshots/v2/30-artifacts-grid.png、/Users/yoligehude/Documents/personal-ai-muse/android/screenshots/v2/32-artifact-markdown-preview.png |


## 先修底栏（A1–A3 已有重建帧的共同缺陷）
A1 聊天 45:2、A2 审批卡 45:47、A3 动态 45:112 的底部 5 tab 画坏了：选中态灰色胶囊飘在 tab 上方、与选中项不对齐，首个 tab 文字被裁，"点子"图标画成了三叶草。按实现（参考 /Users/yoligehude/Documents/personal-ai-muse/android/screenshots/v2/14-feed-expanded-reacted.png 底部）在 `2 Android` 页建一个 Component `底栏 / 5 tab`（412×88，白/#FAFAFA 底，5 等分，每项图标 24 在上、12–13px 文字在下；图标：聊天=对话气泡、动态=四角星闪光、点子=灯泡、目标=旗帜、产物=归档盒，灰 #6B6E73 描边线性风格；选中项：图标背后 64×32 圆角 16 的 #E9EAEB 胶囊、居中于该图标，文字黑色加粗），属性 选中=聊天|动态|点子|目标|产物（Component Set）。放在页面 y=1100、x=0 处。然后把 A1（选中聊天）、A2（选中聊天）、A3（选中动态）原来的底栏删掉，换成该组件实例贴底。之后本批新画的 A4–A6 也用这个实例。修完对 A1–A3 重新 get_screenshot，覆盖 a1.png a2.png a3.png。

## 步骤
1. 用 get_metadata 看 `2 Android` 页现有顶层节点。若本批某个 Frame 名已存在，该画面跳过（已画好的不重画）。
2. 每个画面一列：x = 列号 × 2000（列号见表），y = 0 起。列内从上到下：
   - 标题文字（28px Semibold，内容=画面名），y 偏移 0；
   - 截图参考：每张截图一个 412×915 的 Frame（名 `<画面键> 参考 · <截图文件名>`），用 upload_assets（currentPageId=该页）上传截图后把图片作为填充（FILL）放进该 Frame；多张截图在列内横向排开，间距 40，y=60。
   - 可编辑重建：一个 412×915 的 Frame（名 = 画面名），放在参考帧右侧（x = 列起点 + 参考帧数 × 452），按该画面"主截图"用 use_figma 重建真实图层：auto layout、文字为可编辑文本（中文用 Noto Sans SC 或可用中文字体，写字前 loadFontAsync，失败就换可用字体）、按钮/卡片/气泡/底部 5 tab（聊天 动态 点子 目标 产物）/顶部栏都画出来，文案与截图一致。颜色取实现的令牌：页面背景 #FAFAFA→#EFF5FD 竖向渐变、卡片白 #FFFFFF 圆角 16–24（cornerSmoothing 0.6）、agent 气泡 #E9EAEB、用户气泡 #CBE5FF、正文 #111112、次要文字 #000409 不透明度 59%、主按钮渐变 #0860F0→#4C4EE8 白字、危险 #C01F37、成功 #008200、警示 #C65323。截图里有键盘、系统通知栏时：键盘不画，系统状态栏画成一条简化的 24px 栏。
3. 每画完一个重建 Frame 就 get_screenshot 它，存到 `/Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype/<文件名>.png`（返回 URL 就 curl 下载，返回 base64 就解码写入），并与主截图对比，修一次明显的错位/溢出/缺项。
4. 最终输出（简短）：每个 Frame 名称与节点 ID、截图路径、重建与截图的差异、遇到的错误。不要输出任何 token 或密钥。

