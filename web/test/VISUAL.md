# Web 视觉与交互走查（每次冒烟的固定步骤）

一条命令：

```sh
PW=内部规格文档 \
CHROME="$HOME/Library/Caches/ms-playwright/chromium-1248/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing" \
web/test/visual_all.sh ~/.cache/pamsmoke/visual-all/<版本或日期>
```

在 备用服务器 上跑（本机负载高、或想和别的检查并行时；同一套脚本，结果拉回本机）：

```sh
web/test/visual_all_remote.sh ~/.cache/pamsmoke/visual-all/<版本或日期>
```

它把 `web/` 源码 rsync 到 备用服务器 的 `~/pam-visual-all/web`，`node_modules` 链到那边现成的一份（`VA_NM`），用 `/usr/bin/chromium-browser` 和那边的 playwright-core，在远端构建 zh / en、起 mock（端口从 18961 起）、跑 `visual_all.sh`，最后把截图和报告拉回给定目录；退出码同 `visual_all.sh`。ssh 不通时 `VA_HOST=备用服务器-cf`。

- 每次冒烟都跑其中一条（本机或 备用服务器），退出码 0 才算过；报告里的警告也要清零或在 bugs 清单里逐条说明。
- 本机和 备用服务器 上 Playwright 自带的 headless shell 都会崩，要用完整 Chromium（`CHROME=`）。
- 本机没有 `timeout`：要限时就 `perl -e 'alarm 1800; exec @ARGV' web/test/visual_all.sh …`。
- 只跑几页：`web/test/visual_all.sh /tmp/v -- --grep=settings,chat --vp=w1440,m390 --scheme=dark`（`--` 后面的参数传给 `allpages-shot.mjs`）。
- 已经构建过：`BUILD=0`。端口从 `VA_PORT`（默认 18931）起连续占 5 个（被占用会直接报错退出），只起本机 mock，不连线上 Core。全量本机约 10 分钟。
- 查点击区 / 技术词的具体元素：`VA_TAPDBG=1`，报告里会带上元素类名、尺寸和命中文字的上下文。mock 样例数据里的技术词（新闻标题、目标名、样例地址）不算，排除清单在 `allpages-shot.mjs` 的 `sample`。

## 跑了什么

| 脚本 | 覆盖 |
| --- | --- |
| `web/mock/allpages-shot.mjs` | App 全部页面与状态（清单见文件里的 `PAGES`）× 手机 390 / Mac 窗口 1200 / 1440 × 深浅色，外加交互：手机抽屉、⌘K、? 快捷键、⌘N 新旁聊、Esc、模型来源测试（引擎自检）；连接中 / 连不上 / 断线条 |
| `web/mock/desktop-shot.mjs --check` | 审批卡、设置分栏、聊天顶栏、卡片按钮、告知页的桌面 / 手机两套布局 |
| `web/mock/desktop-ux-shot.mjs --check` | 桌面版式网格（同版式的页标题左缘、内容列宽一致，宽列 ≤ 960、阅读列 ≤ 720）、非聊天页页头无形象、设置子页页头吸顶；键盘：Esc / ⌘[ 返回上一级、⌘K 居中命令面板（不换页、选中只有一行、结果无 HTML 标签、Esc 收起、再开接着上次的词、回车打开）、⌘A 只选当前消息 |
| `web/mock/layout-shot.mjs` | 告知页、长标题旁聊，中英文 × 三种视口 × 深浅色 |
| `web/mock/visual-shot.mjs`（有就跑） | 共享算力各页与口令落地页、共享链路交互 |
| `web/mock/inspiration-use-shot.mjs --check` | 灵感「直接用」（390 / 1200 / 1440 × 深浅色）：每张卡片（含搜索结果）有「直接用」，带录屏的和「看演示」并排同高、不折行不伸出卡片，手机上 ≥ 44 高；Tab 能到、回车触发；点卡片其余区域仍进详情；对写着「需要：…」的条目点「直接用」不弹确认、按钮先转圈，随即到新旁聊且第一条已带 `inspiration_ids` 发出，返回回到灵感页 |
| `web/mock/brief-bar-shot.mjs --check` | 主聊天输入区上方这一带（手机 360 / 390 / 430、窗口 900 / 1440 × 深浅色 × 中英文；`visual_all.sh` 里只跑中文 390 / 1440 深色，约一分钟，全矩阵单独跑）：任务理解条只在这件事正在做时有（「正在按这个理解做 …」+「改一下」），回合结束消失、下一句和刷新后不回来；「灵感」胶囊不与理解条、算力口令条、没有模型条、输入框相交，「改一下」整个露在外面点得到；给 `MOCK_NOMODEL_URL`（`MOCK_NO_MODEL=1` 的 mock）时再看三条叠在一起 |

`allpages-shot.mjs` 用三个 mock：有数据（`MOCK_APPROVAL=1`）、空数据 + 首次引导（`MOCK_EMPTY=1 MOCK_NAMING=1 MOCK_FIRST_SCREEN=none`，不存登录态时就是「需要确认登录」页）、接口失败（`MOCK_RPC_FAIL=<列表方法> MOCK_LOGIN=removed`）。server.mjs 没有的读接口在 `web/mock/mock-extra.mjs` 里补；报告里出现 `mock-missing` 说明页面调了 mock 没有的方法、截到的是失败态，去 mock-extra.mjs 补上。

## 看结果

- `<输出目录>/allpages/report.md`：按页面汇总，❌ 错误（`--check` 下退出码非 0）、⚠️ 警告、ℹ️ 提示；同一问题合并了出现的宽度 / 配色。
- 截图 `<页面>__<w1440|w1200|m390>-<dark|light>.png`；交互截图 `flow-*`。
- 自动断言抓不到层级、留白、歪斜，**每次还要人眼过一遍截图**，按下面的清单看。

## 检查清单

对齐 / 歪斜；截断与断行；间距一致；信息层级；桌面适配（常驻侧栏、多栏、最大宽度、空白利用——不能是手机布局拉宽）；触屏可点区域 ≥ 44px（手机 390 宽下 24–43 记警告、<24 记错误；小控件在 styles.css 粗指针段用透明 `::before` 外扩，整行控件直接撑到 44）；返回路径；键盘（Tab 顺序、焦点可见、Esc、回车）；加载 / 成功 / 失败反馈；可撤销操作给撤销；文案不技术腔、不中英混杂；深色对比度（正文 ≥ 4.5:1、大字 ≥ 3:1）；读屏（按钮有名字、aria-hidden 里没有能 Tab 到的元素）。

新加页面或状态：在 `allpages-shot.mjs` 的 `PAGES` 里加一行（名字、路由、等待的选择器、`sub` / `mock` 等选项），需要的读接口在 `mock-extra.mjs` 补假数据。
