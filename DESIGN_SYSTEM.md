# Familiar 设计系统规范

> Web、Android 和桌面应用共用 mili 的暖色视觉语言。

## 配色系统

Familiar 固定使用浅暖色。启动、登录、聊天和设置采用同一套配色，系统切换到深色时界面保持不变。用户打开的网页、文件和年报内容保留各自的设计。

设置中的「外观与偏好」已改为「回复偏好」（Reply preferences），保留长报告格式、结果同步到动态和回复过程中的发送方式。原有链接 `#/settings?p=appearance` 仍打开此页。主题选择已移除，设置搜索只列出当前可用的选项。

### 界面用色

下表对应 [Web 样式](web/src/styles.css) 和 [Android 主题](android/app/src/main/java/dev/yoli/pam/ui/Theme.kt)。蜂蜜橙适合加载圆点和进度条。浅底上的小字、链接、焦点和选中控件使用对比度更高的棕橙色。

| Web 变量 | Android Muse 属性 | 色值 | 用途 |
|---|---|---|---|
| `--bg-primary` | `bg` | `#FFFAF2` | 页面和启动背景 |
| `--fill-primary` | `surface` | `#FFFFFF` | 卡片、输入框和弹窗 |
| `--fill-secondary` | `fill` | `#F9F1E5` | 次级表面 |
| `--fill-divider` | `divider` | `#EDDFCD` | 分隔线、卡片描边 |
| `--text-primary` | `text` | `#49250F` | 标题和正文 |
| `--text-secondary` | `textSecondary` | `#70513E` | 辅助文字 |
| `--text-tertiary` | `textTertiary` | `#80624E` | 时间、说明和占位文字 |
| `--honey` | `honey` | `#F49224` | 点缀 |
| `--button-primary` | `primary` | `#532B13` | 主按钮底色，搭配白字 |
| `--button-hover` | `primaryHover` | `#6C391A` | 主按钮悬停 |
| `--button-pressed` | `primaryPressed` | `#3F1E0A` | 主按钮按下 |
| `--accent`、`--text-link` | `accent`、`link` | `#98460B` | 链接、焦点、开关 |
| `--accent-hover` | `accentHover` | `#753100` | 强调色悬停 |
| `--accent-bg` | `accentSoft` | `#FFE8BD` | 选中行和强调按钮底色 |
| `--accent-border` | `accentBorder` | `#D89A4D` | 选项描边 |
| `--fill-pressed` | `pressed` | `#FBD9A3` | 控件按下和文字选区 |
| `--chat-user-bubble` | `userBubble` | `#FFE8B7` | 用户气泡，正文使用主文字色 |
| `--chat-user-link` | `userLink` | `#873B04` | 用户气泡中的链接 |
| `--chat-agent-bubble` | `agentBubble` | `#FFFFFF` | 助手消息卡片 |
| `--file-surface`、`--file-line` | `fileBg`、`fileInk` | `#FBF3E7`、`#845123` | 文件图标底色和线条 |
| `--text-destructive`、`--fill-destructive` | `destructive`、`destructiveFill` | `#B4233B`、`#FFF0F2` | 删除和错误 |
| `--text-success`、`--fill-success` | `success`、`successFill` | `#1B7040`、`#EAF6EE` | 成功 |
| `--text-warning`、`--fill-warning` | `warn`、`warnFill` | `#89510C`、`#FFF4DE` | 警告 |

正文与页面背景的对比度为 13.00∶1，三级文字与页面背景为 5.35∶1，强调文字与选中行背景为 5.45∶1，主按钮白字与底色为 12.19∶1。

## 字体层级

所有平台统一使用系统字体，字号和行高保持一致：

| 层级 | 字号 | 行高 | 字重 | 用途 |
|------|------|------|------|------|
| `page-title` | 22 | 28 | 600 (SemiBold) | 页面标题 |
| `group-title` | 17 | 22 | 700 (Bold) | 分组标题 |
| `section` | 13 | 18 | 600 (SemiBold) | 分区标题 |
| `card-title` | 15 | 20 | 600 (SemiBold) | 卡片标题 |
| `body` | 14 | 21 | 400 (Regular) | 正文 |
| `caption` | 12 | 16 | 400 (Regular) | 说明文字 |

**单位：** Web 使用 `px`，Android 使用 `sp`，macOS 使用 `pt`

**字间距：** 所有层级统一使用 `-0.01em`

## 间距系统

### 基础单位

- 基础间距单位：`4dp/px/pt`
- 密度系数：`1` (标准)
- 计算方式：`spacing = 4 × multiplier`

### 常用间距

| Multiplier | 值 | 用途 |
|------------|-----|------|
| 1 | 4 | 最小间距 |
| 2 | 8 | 紧密间距 |
| 3 | 12 | 标准间距 |
| 4 | 16 | 松散间距 |
| 5 | 20 | 内边距 |
| 6 | 24 | 区块间距 |

### 例外：对齐 Muse 的非 4 倍数内边距

Web `styles.css` 里有一批 10 / 14 / 6 / 3 / 8.5px 的内边距，是照 Muse 实测值写的（`/Applications/Muse.app/Contents/Resources/hatch/index.html` 里同样大量使用 `px-3.5`=14、`py-2.5`=10、`py-1.5`=6、`px-[8.5px]`、`padding:10px 14px`），不取整，以免和 Muse 的像素对不上：

- 气泡 `.bubble` 10/14、输入框 `.input/.textarea` 10/14、聊天卡 `.pcard` 14/16、顶部胶囊 `.tb-pill` 4/14
- 侧栏行 `.sb-row` 0/10、更新入口 `.update-mark` 0/14/0/10、产物筛选 `.art-chip` 0/14、点子行 `.idea-row` 14/12
- 目标行 `.goal-row`、详情行 `.idd-row` 10/0，详情顶栏 `.ap-top/.idd-top` 10/16
- 反应徽章 `.react-badge` 0/8.5（Muse `px-[8.5px]`）、分段控件 `.seg` 3

新写的组件一律用 4 的倍数。整页状态（`PageState`）和顶部连接条 `.connbar`（8/24）已按 4 的倍数。

## 圆角系统

| Token | 值 | 用途 |
|-------|-----|------|
| `r-8` | 8 | 小组件 |
| `r-12` | 12 | 按钮/输入框/小卡片 |
| `r-16` | 16 | 中型卡片 |
| `r-22` | 22 | 气泡/胶囊按钮 |
| `r-24` | 24 | 大卡片 |
| `r-32` | 32 | 弹窗 |
| `pill` | 999 | 完全圆角 |

**超椭圆支持 (Web)：** 支持 `corner-shape: squircle` 时圆角值 × 1.6

## 阴影系统

Web 的常规卡片使用白底和浅棕描边，`--card-shadow` 为 `none`。悬浮菜单和弹窗使用 `--float-shadow`，值为 `0 16px 48px #49250F1A`。Android 的悬浮阴影使用 `Muse.floatShadow`，颜色为 10% 不透明度的主文字色。

## 动效系统

### 时长

- **标准：** 260ms（Web `--dur`，Android `MuseDuration.standard`）
- **快速：** 150ms
- **慢速：** 420ms

### 缓动曲线

- **ease-out：** `cubic-bezier(0, 0, 0.2, 1)` - 进入动画
- **ease-in：** `cubic-bezier(0.4, 0, 1, 1)` - 退出动画
- **ease-in-out：** `cubic-bezier(0.4, 0, 0.2, 1)` - 双向动画

### 无障碍

尊重系统的减弱动效设置：
- Web: `@media (prefers-reduced-motion: reduce)`
- Android: `ANIMATOR_DURATION_SCALE = 0`
- macOS: `NSWorkspace.shared.accessibilityDisplayShouldReduceMotion`

## 按钮系统

### 尺寸

| 类型 | 高度 | 水平内边距 | 字号 |
|------|------|------------|------|
| 大按钮 | 44 | 16 | 15 |
| 标准 | 36 | 16 | 14 |
| 小按钮 | 30 | 12 | 13 |
| 图标按钮 | 32×32 | - | - |
| 圆形按钮 | 40×40 | - | - |

### 样式

| 样式 | 背景 | 文字 | 用途 |
|------|------|------|------|
| Primary | button-primary | on-accent | 主操作 |
| Secondary | fill-primary | text-primary | 次要操作 |
| Ghost | transparent | text-primary | 轻量操作 |
| Danger | destructive-bg | destructive-fg | 危险操作 |

## 图标系统

### 尺寸

- 小图标：16×16
- 标准图标：20×20
- 大图标：24×24
- 装饰图标：32×32

### 风格

- 线条粗细：1.5-2px
- 圆角：2px
- 风格：线性图标，统一使用 Lucide 或 SF Symbols

## Muse 对齐 11-05（历史参考）

> 本节记录当时的对照稿和测量值。现行主题、配色和阴影见本文开头的规范。

> 桌面两栏主聊天照 Muse 的尺寸和审美对齐；结构仍是两栏（三栏预研见 Figma 页 13，未定稿）。
> 来源：`pam-muse-ref/specs/ref-11-05/muse-mac-chat.webp`（Muse Mac，深色）逐像素量取。比例按红绿灯定标：三灯圆心间距 38px = 20pt，即 **1.9 px/pt**，下表全部换算成 pt（Web 写 px，数值相同）。
> 标「估算」的是截图里边缘不清、或只有一处样本的值；标「推定」的是截图里没有、按本表其余规则推出来的值（浅色模式全部属于此类，参考图只有深色）。
> 对照稿：Figma 页「12 Muse 对齐 · 主聊天（11-05）」浅色 / 深色，https://www.figma.com/design/UmuhRkGShhFgNfXJaKD1ag/?node-id=490-29
> 三栏预研：Figma 页「13 三栏预研（11-05）」方案 A / B 及与 Muse 的差异说明，https://www.figma.com/design/UmuhRkGShhFgNfXJaKD1ag/?node-id=496-29

### 1. 图标

| 用途 | 外框 | 线宽 | 颜色 | 依据 |
|------|------|------|------|------|
| 侧栏导航（聊天、动态、点子、目标、产物） | 24 | 1.75 | `text-primary` | 字形约 19.5pt 宽，等于 Lucide 24 网格的 20/24；描边 6px ÷ 1.9 ≈ 1.6–2.1 |
| 消息操作条（表情、回复、更多） | 16 | 1.5 | `text-tertiary` | 字形 23px ≈ 12pt，等于 16 网格的 20/24；颜色量得 `#929194` |
| 输入框 `+`、麦克风 | 20 | 1.5 | `text-primary` | `+` 字形 22px ≈ 11.6pt（估算） |
| 搜索框放大镜 | 16 | 1.5 | `text-secondary` | 字形 26px ≈ 13.7pt（估算） |

- 改动：现在侧栏图标 20、描边 1.5（`docs/design/icons.md` 第 2、3 条）。侧栏导航改用 24 档，描边 1.75 只用于这一档；其余场景保持 1.5。`gen_icons.py` 的 `STROKE` 不改，侧栏用 `stroke-width` 覆盖。
- 实心态规则不变（选中的导航图标用实心）。

### 2. 侧栏（两栏版）

两栏版沿用现在的单列侧栏，宽度和行样式照 Muse 会话列表列：

| 项 | 值 | 现在 | 依据 |
|----|----|------|------|
| 侧栏宽 | **240** | 256 | Muse 图标栏 68 + 会话列 208；两栏版取 240（估算，单列需放导航图标 + 文字） |
| 侧栏底色 | `bg-primary` | `--fill-sidebar` | Muse 侧栏与主区同色 `#181818`，只靠 1px 分隔线区分 |
| 分隔线 | 1px `divider` | 同 | 量得 `#2B2B2B`，深色 token `#34353A` 偏亮，保留 token |
| 左右内边距 | 8 | 12 | 选中行左缘距列边 6pt（估算） |
| 行高（导航） | 36 | 36 | 不变 |
| 行高（旁聊/会话） | **32** | 32 | 会话行间距 61.5px ≈ 32pt |
| 行圆角 | **12** | 12 | 选中行 28pt 高、端部接近半圆（估算 12–14） |
| 选中态 | 底 `surface-elevated`，文字 500（Medium） | `--fill-elevated` + 600 | 量得 `#262628`；Muse 选中行字重与未选中接近，取 500 |
| 悬停 | `surface-secondary` 50% | `--fill-hover` | 推定 |
| 会话字号 | **13 / 18**，400，`text-primary` | `type-body` 14 | CJK 字身 20px ≈ 10.5pt → 13pt 字号 |
| 分组标题（旁聊） | 13 / 18，400，`text-tertiary` | `t-section` 600 | 量得 `#919395`；Muse 不加粗 |
| 未读点 | 7 圆点，`accent`，行尾右侧 12 | 8 | 13px ≈ 7pt |
| 搜索框 | 高 28、全圆角、底 `surface-primary`、放在侧栏**顶部** | 底部 36 | 55px ≈ 29pt；`#323232` |
| 产品名「Familiar」 | **去掉**；侧栏顶部从红绿灯下方直接接搜索框（`paddingTop` 44） | 侧栏左上 `.sb-brand` 22 号字 | Muse 侧栏没有产品名；窗口标题栏、Dock 已显示应用名，侧栏顶部留给搜索 |

### 3. 消息区

| 项 | 值 | 依据 |
|----|----|------|
| 内容栏宽 | 680（消息与输入框同宽、居中于主区） | 输入框 1225px ≈ 645；气泡最宽 1035px ≈ 545 + 留白（估算）。现在 760 |
| agent 气泡底 | 深 `#212121` / 浅 `chat-agent-bubble` | 量得 `#212121`；现 token `#252628` 偏亮 2 级，可留 token |
| 气泡内边距 | 左右 14，上下 12 | 文字左缘距气泡左缘 27px ≈ 14 |
| 气泡圆角 | 22（不变） | 与 `chat-messages.md` 一致 |
| 正文 | **15 / 20** | 行距 36.5–37px ≈ 19.5pt；现在 `type-body` 14/21（估算，桌面消息正文单独一档 `type-message`） |
| 组间距 | 20 | 两个气泡之间 37px ≈ 19.5 |

### 4. 消息操作条（悬停出现）

| 项 | 值 | 依据 |
|----|----|------|
| 内容 | 表情、回复、更多（`more` 三点），三个都是 ghost 图标 | 参考图；现在是 表情 / 回复 / 复制，**复制收进「更多」** |
| 图标 | 16，`text-tertiary`，悬停 `text-primary` | 见 §1 |
| 点击区 | 24×24，圆角 6，悬停底 `surface-secondary` | 图标圆心间距 47px ≈ 24.5，三个点击区首尾相接 |
| 间距 | 点击区之间 0（圆心距 24） | 同上 |
| 位置 | 气泡**右侧外**，左缘距气泡右缘 8；**竖直居中于气泡**；超长气泡（> 视口）改为贴视口中线 | 第二个气泡中心 y≈861，操作条 y≈862 |
| 出现 | 悬停气泡或操作条时淡入 150ms（`dur-fast`），离开 150ms 后淡出 | 推定 |
| 没有底板 | 不加卡片底和阴影 | 参考图无底板；Familiar 0.3.0 也无，保持 |

### 5. 输入框

| 项 | 值 | 现在 | 依据 |
|----|----|------|------|
| 高度（单行） | **50** | ≈ 46（34 按钮 + 2×6） | 96px |
| 宽 | 跟内容栏 680 | 760 | §3 |
| 圆角 | **全圆角**（单行 25；多行时 24，超椭圆） | `r-24` | 端部是半圆 |
| 底色 | 深 `#323232` / 浅 `surface-secondary` `#F3F4F5` | `--fill-primary` + 1px 描边 + 阴影 | Muse 深色无描边无阴影；浅色推定同样去描边 |
| 底边距 | 距窗口底 14 | 16 | 26px |
| 左右内边距 | 左 12（`+` 圆心距左缘 25），右 10 | 6 | 估算 |
| 占位字 | 「消息」，15，`text-tertiary` | 同 | |
| 发送按钮 | **28** 圆，`accent`；空输入时 `accent` 40% 不透明 | 34，空时灰底 | 55px ≈ 29；空输入时量得 `#2A4D7D`（≈ 蓝 40%） |
| 发送图标 | `send`（上箭头）16，白 | 20 | 估算 |
| 麦克风 | 20 图标，32 点击区，位于发送按钮左 8 | 同 | |

### 6. 角色头像与名字胶囊

| 项 | 值 | 现在 | 依据 |
|----|----|------|------|
| 位置 | 主区（不含侧栏）水平居中；**压在消息区顶部**，消息从它下面滚过 | 顶栏内，占独立高度 92 | 参考图气泡文字直接穿过头像背后 |
| 头像直径 | **48** | 56 | 92px ≈ 48 |
| 距窗口顶 | 10 | 8 | 20px |
| 名字胶囊 | 高 **22**，左右内边距 10，全圆角，深 `#393B3C` / 浅 `surface-primary` + 卡片阴影，字 `caption` 12/16 500 `text-primary` | `card-title`，内边距 14/4 | 胶囊中线 y=113–157（44px ≈ 23pt），宽 88px ≈ 46pt |
| 胶囊叠压 | 胶囊上沿压进头像下沿 **2**；胶囊比头像宽，盖住头像底部弧线两侧 | 10 | 头像中线亮区 y=20–111，胶囊顶 y≈113，几乎齐平（估算） |
| 遮挡 | 头像和胶囊下方不铺底色；消息列表顶 64 用 `mask-image` 从透明渐到不透明 | 有不透明顶栏 | 参考图文字在头像两侧仍可见，但头像正后方被头像本体遮住 |
| 消息列表顶内边距 | 80（首条消息不被头像挡住） | — | 推定 |

> avatar-flash 会话注意：头像不再占顶栏高度，切换会话时头像位置固定，只换内容，不做位移动画。

### 7. 颜色（深色量得 / 浅色推定）

| 用途 | 深色量得 | 现有 token（深） | 浅色（推定） |
|------|---------|----------------|-------------|
| 窗口 / 主区 / 侧栏底 | `#181818` | `bg-primary` `#181819` ✓ | `bg-primary` `#FCFCFC` |
| agent 气泡 | `#212121` | `chat-agent-bubble` `#252628` | `chat-agent-bubble` `#E9EAEB` |
| 输入框、搜索框 | `#323232` | 新增 `fill-input` | `#F3F4F5` |
| 侧栏选中行 | `#262628` | `surface-elevated` `#2A2B2F` | `#EDEEF0` |
| 分隔线 | `#2B2B2B` | `divider` `#34353A` | `divider` `#E6E7EA` |
| 次要标签 | `#919395` | `text-tertiary` `#8C9199` ✓ | `text-tertiary` `#80868F` |
| 发送按钮 | `#2B4F7F`（空输入态） | `accent` `#4B93FF` @40% | `accent` `#0064D4` @40% |

新增 token：`fill-input`（深 `#323232` / 浅 `#F3F4F5`）、`type-message`（15/20）、`type-list`（13/18）。

### 8. 三端

- **Web / macOS（WKWebView）**：照本节全部数值，单位 px。
- **Android**：手机没有侧栏（抽屉保持 `shell.md` 规格），只取 §1 操作条图标、§4 操作条（长按出现，位置改为气泡下方居左）、§5 输入框（高 50dp、全圆角、发送 28dp → 触屏点击区补到 44dp）、§7 颜色。头像尺寸保持 72dp（手机另定，`shell.md` SH-04）。

## 实现注意事项

### Web
- 首帧与 React 登录占位共用 Familiar 字标和暖色背景。应用及年报查看器通过 `color-scheme: only light` 固定外观，忽略旧版 `pam.theme` 偏好。
- 超椭圆需要 `@supports (corner-shape: squircle)` 降级
- 字号使用 `px` 单位

### Android
- 使用 Jetpack Compose Material3
- `Muse` 集中定义语义色，`PamTheme` 使用 `lightColorScheme`。窗口启动时设置系统栏图标，清理旧版夜间模式偏好。
- 字号使用 `sp` 单位
- 圆角使用 `dp` 单位

### macOS
- 主界面使用 WKWebView (继承 Web 样式)
- 原生组件遵循 SwiftUI 规范
- 字号使用 `pt` 单位
- 主窗口启动前设置 `.aqua`，原生状态页使用 `StateColor` 中的暖色。

### Windows / Linux
- Electron 使用 `nativeTheme.themeSource = 'light'`。启动和重试页使用包内图标，窗口背景与 Web 首帧一致。

## 更新日志

- **2024-11-02**: 初始版本，统一三端配色、字体、间距系统
- **2026-11-05**: 新增「Muse 对齐 11-05」：桌面两栏主聊天的图标、侧栏、消息操作条、输入框、头像胶囊尺寸，按 Muse Mac 截图量取
- **2026-11-04**: 浅色 text-tertiary / success / warning 调深到 AA；Web 加 `--float-shadow`、`--dur-fast`/`--dur-slow`；Android Typography 映射到本表字号
- **2026-12-21** 统一 mili 暖色界面，移除主题切换，保留回复偏好。
