# Familiar 图标规范

web、macOS（内嵌 web）和 Android 共用一套图标。参考产品 原版用细描边、圆头的线性图标，底部 tab 只放图标不放字，我们按同样的风格做。

## 规则

1. **只用一套图标。** 来源是 [Lucide](https://lucide.dev) `lucide-static@1.64.0`，ISC 许可，许可证全文见 `design/icons/LICENSE-lucide.txt`。Lucide 里找不到的，按同样的网格和描边自己画（目前有 `menu`、`ring`）。不从 Muse.app 或 APK 里提取素材。不再用 Material `Icons.*`、emoji 或单独的 drawable 当界面图标。系统通知栏的小图标 `R.drawable.ic_stat` 不在此列。
2. **几何。** 24×24 网格，描边 1.75，圆头圆角（`round` cap 和 join），默认不填充。改描边只需改 `gen_icons.py` 头部的 `STROKE`，两端会一起变。
3. **尺寸只有三档。** 16 用于正文里的小标记和小按钮里的图标；20 是默认，用于列表行首、按钮和侧边栏；24 用于底部 tab、顶栏圆钮和目标分类。web 的默认值是 `size` 20；Android 的 `Icon()` 默认是 24dp，行首图标写 `Modifier.size(20.dp)`。
4. **颜色只用 token，跟随文字颜色。** 主操作用 `--text-primary` / `Muse.text`；行首和辅助图标用 `--text-secondary` / `Muse.textSecondary`；状态和强调（新版本、已选中、批准）用 `--accent` / `Muse.accent`；删除用 `--text-destructive`。图标文件里不写颜色：web 走 `currentColor`，Android 走 `tint`。
5. **点按区域。** 触屏至少 44×44（Android 顶栏圆钮和更新胶囊是 46dp），桌面指针至少 32×32（`.icon-btn` 32px，`.sb-round` 36px）。图标本身不放大，靠外层按钮补足点按区域。
6. **实心态。** 只有 manifest 里 `fill=1` 的图标才有实心版。web 写 `<Icon name="like" fill />`，Android 写 `FamiliarIcons.likeFilled`。灵感入口和选中态共用双星轮廓。线条细节填实后会糊掉的（`feed` 的字行、`goal` 的勾），另画 `svg/<概念>.filled.svg`，细节做成镂空（evenodd），脚本优先用它。
7. **一个概念对应一个图标，两端相同。** 同一个概念在 web 和 Android 必须用同一个名字、同一个图形，对照表在下面。新页面先在表里找现成的概念，找不到再新增。

## 加一个图标

1. 在 `design/icons/manifest.tsv` 加一行：`概念名<TAB>lucide:<Lucide 名>（或 custom）<TAB>0/1<TAB>用在哪`。概念名按语义起（例如 `share`），不要按形状起（例如 `arrow-box`）。
2. 如果来源是 Lucide：`cd /tmp && npm pack lucide-static@1.64.0 && tar xzf lucide-static-1.64.0.tgz`，然后运行 `python3 design/icons/gen_icons.py --import /tmp/package`。如果是 custom：在 `design/icons/svg/<概念>.svg` 按 24 网格、描边 1.5 画好，再运行 `python3 design/icons/gen_icons.py`。
3. 脚本会重写 `web/src/components/Icon.tsx`、`android/app/src/main/java/dev/yoli/pam/ui/FamiliarIcons.kt`，以及本文件下面的对照表。这三处都不要手改。脚本是幂等的，重复运行结果相同。
4. 使用方式：web 写 `<Icon name="share" />`；Android 写 `Icon`，概念名里有连字符的转成驼峰（`more-vertical` → `moreVertical`）。

升级 Lucide 版本：改上面命令里的版本号，用新包重新 `--import`，看一遍对照表里的图形，再更新本文件和 `THIRD_PARTY_NOTICES.md` 里的版本号。

## 更新提示

- Android：顶栏右侧放一个和圆钮同高（46dp）的胶囊，白底、细边，里面是强调色的 `update` 图标加短字「更新」/“Update”。读屏读“新版本已就绪”，点一下直接安装。没有下载好的新版时不占位置。
- web / macOS：侧边栏底部放一个 36px 高的胶囊，里面是强调色的 `update` 图标加「新版本已就绪」，点一下替换 .app 并重启。

## 迁移对照（Material → FamiliarIcons）

Android 的 Material 图标由 `design/icons/migrate_android.py` 批量换成 FamiliarIcons，脚本可以重复运行。web 一直用 `<Icon name>`，概念名没变，生成文件换掉以后所有调用自动用上新图形。Android 这一批里有几处图形改了：动态 tab 从 ✦ 改成报纸，目标 tab 从旗子改成方框勾，产物 tab 从箱子改成三形状，新建旁聊从铅笔改成 `compose`，web 和 Android 统一用一个图标。

`ChatBubbleOutline`→`chat` · `Forum`→`side` · `AutoAwesome`→`feed` · `RssFeed`→`feed` · `Lightbulb`→`idea` · `Flag`→`goal` · `Inventory`→`artifact` · `Inventory2`→`artifact` · `MenuBook`→`diary` · `Notes`→`diary` · `Menu`→`menu` · `MoreHoriz`→`more` · `MoreVert`→`moreVertical` · `Settings`→`settings` · `Search`→`search` · `SearchOff`→`searchOff` · `History`→`history` · `Edit`→`compose` · `Add`→`plus` · `Close`→`close` · `Check`→`check` · `ArrowBack`→`back` · `KeyboardArrowRight`→`chev` · `ChevronRight`→`chev` · `KeyboardArrowDown`→`expand` · `Download`→`down` · `ArrowUpward`→`send` · `Stop`→`stopFilled` · `ThumbUp`→`like` · `ThumbDown`→`dislike` · `FavoriteBorder`→`heart` · `Reply`→`reply` · `ContentCopy`→`copy` · `Refresh`→`refresh` · `Delete`→`trash` · `Archive`→`archive` · `Unarchive`→`unarchive` · `PushPin`→`pin` · `Share`→`share` · `OpenInNew`→`ext` · `AttachFile`→`clip` · `Image`→`image` · `Description`→`file` · `Mail`→`letter` · `Language`→`globe` · `Devices`→`monitor` · `LaptopMac`→`laptop` · `GridView`→`grid` · `ViewList`→`rows` · `DragIndicator`→`grip` · `Schedule`→`clock` · `Visibility`→`eye` · `CloudOff`→`cloudOff` · `Assistant`→`assistant` · `ShoppingCart`→`cart` · `Send`→`plane` · `PeopleOutline`→`people` · `AttachMoney`→`dollar` · `Apartment`→`building` · `Palette`→`palette` · `RadioButtonChecked`→`ring` · `Email`→`letter` · `CalendarMonth`→`calendar` · `Power`→`plug`

`Filled` 的 `ThumbUp`、`ThumbDown`、`Stop` 换成对应的 `*Filled` 版；`Filled.Check`、`Filled.ArrowBack`、`Filled.ArrowUpward` 换成线性版。

## 概念 → 图标对照表

<!-- icons:table -->
| 概念（web `name`） | Android | 来源 | 实心态 | 用在哪 |
|---|---|---|---|---|
| `chat` | `FamiliarIcons.chat` | Lucide `message-circle` | 有 | 主要聊天 tab、搜索分组、点子来源、首次引导 |
| `feed` | `FamiliarIcons.feed` | Lucide `newspaper` | 有 | 动态 tab、搜索分组、点子来源、首次引导、动态空状态 |
| `idea` | `FamiliarIcons.idea` | Lucide `lightbulb` | 有 | 点子 tab、搜索分组 |
| `goal` | `FamiliarIcons.goal` | Lucide `square-check` | 有 | 目标 tab、搜索分组、点子来源（Muse 目标 tab 是方框勾） |
| `artifact` | `FamiliarIcons.artifact` | custom | 有 | 产物 tab（Muse 资源库 tab 是 2×2 四形状：菱形、三角、圆、方块）、搜索分组 |
| `diary` | `FamiliarIcons.diary` | Lucide `notebook` | 有 | 日记、点子默认来源 |
| `memory` | `FamiliarIcons.memory` | Lucide `book-heart` |  | 设置「记忆」行（memory-ui E01） |
| `side` | `FamiliarIcons.side` | Lucide `messages-square` |  | 旁聊（搜索分组） |
| `menu` | `FamiliarIcons.menu` | custom |  | 顶栏会话列表（Muse 两横线） |
| `more` | `FamiliarIcons.more` | Lucide `ellipsis` |  | ⋯ 更多 |
| `more-vertical` | `FamiliarIcons.moreVertical` | Lucide `ellipsis-vertical` |  | 文件卡菜单 |
| `settings` | `FamiliarIcons.settings` | Lucide `settings` |  | 设置 |
| `search` | `FamiliarIcons.search` | Lucide `search` |  | 搜索 |
| `search-off` | `FamiliarIcons.searchOff` | Lucide `search-x` |  | 搜索无结果 |
| `history` | `FamiliarIcons.history` | Lucide `history` |  | 最近搜索 |
| `compose` | `FamiliarIcons.compose` | Lucide `square-pen` |  | 新建旁聊 |
| `edit` | `FamiliarIcons.edit` | Lucide `pencil` |  | 编辑、改写 |
| `plus` | `FamiliarIcons.plus` | Lucide `plus` |  | 新增、附件菜单 |
| `minus` | `FamiliarIcons.minus` | Lucide `minus` |  | 减少数量 |
| `close` | `FamiliarIcons.close` | Lucide `x` |  | 关闭、拒绝 |
| `check` | `FamiliarIcons.check` | Lucide `check` |  | 完成、批准、已选 |
| `back` | `FamiliarIcons.back` | Lucide `chevron-left` |  | 返回 |
| `chev` | `FamiliarIcons.chev` | Lucide `chevron-right` |  | 进入下一级（列表行右箭头） |
| `expand` | `FamiliarIcons.expand` | Lucide `chevron-down` |  | 展开、折叠 |
| `down` | `FamiliarIcons.down` | Lucide `arrow-down` |  | 下载、跳到最新 |
| `send` | `FamiliarIcons.send` | Lucide `arrow-up` |  | 发送消息 |
| `stop` | `FamiliarIcons.stop` | Lucide `square` | 有 | 停止回复 |
| `like` | `FamiliarIcons.like` | Lucide `thumbs-up` | 有 | 赞、多来点这种 |
| `dislike` | `FamiliarIcons.dislike` | Lucide `thumbs-down` | 有 | 踩、少来点这种 |
| `heart` | `FamiliarIcons.heart` | Lucide `heart` | 有 | 喜欢、健康类目标 |
| `reply` | `FamiliarIcons.reply` | Lucide `reply` |  | 回复消息 |
| `copy` | `FamiliarIcons.copy` | Lucide `copy` |  | 复制 |
| `refresh` | `FamiliarIcons.refresh` | Lucide `refresh-cw` |  | 重新生成、刷新 |
| `retry` | `FamiliarIcons.retry` | Lucide `rotate-ccw` |  | 重试 |
| `undo` | `FamiliarIcons.undo` | Lucide `undo-2` |  | 撤销、恢复 |
| `trash` | `FamiliarIcons.trash` | Lucide `trash-2` |  | 删除 |
| `archive` | `FamiliarIcons.archive` | Lucide `archive` |  | 归档 |
| `unarchive` | `FamiliarIcons.unarchive` | Lucide `archive-restore` |  | 取消归档 |
| `pin` | `FamiliarIcons.pin` | Lucide `pin` |  | 置顶 |
| `share` | `FamiliarIcons.share` | Lucide `share-2` |  | 分享文件 |
| `ext` | `FamiliarIcons.ext` | Lucide `external-link` |  | 在外部打开 |
| `link` | `FamiliarIcons.link` | Lucide `link` |  | 链接 |
| `clip` | `FamiliarIcons.clip` | Lucide `paperclip` |  | 附件 |
| `image` | `FamiliarIcons.image` | Lucide `image` |  | 图片 |
| `file` | `FamiliarIcons.file` | Lucide `file-text` |  | 文档、产物默认 |
| `letter` | `FamiliarIcons.letter` | Lucide `mail` |  | 简报、邮件 |
| `list` | `FamiliarIcons.list` | Lucide `list` |  | 清单 |
| `globe` | `FamiliarIcons.globe` | Lucide `globe` |  | 网页、网络来源 |
| `monitor` | `FamiliarIcons.monitor` | Lucide `monitor` |  | 本设备、设备来源、设备页电脑 |
| `phone` | `FamiliarIcons.phone` | Lucide `smartphone` |  | 设备页手机 |
| `laptop` | `FamiliarIcons.laptop` | Lucide `laptop` |  | 效率类目标 |
| `grid` | `FamiliarIcons.grid` | Lucide `layout-grid` |  | 网格视图 |
| `rows` | `FamiliarIcons.rows` | Lucide `rows-3` |  | 列表视图 |
| `grip` | `FamiliarIcons.grip` | Lucide `grip-vertical` |  | 目标页折叠行「再显示 N 项」的点阵 |
| `clock` | `FamiliarIcons.clock` | Lucide `clock` |  | 时间、定时、过期 |
| `eye` | `FamiliarIcons.eye` | Lucide `eye` |  | 心跳任务、可见 |
| `warn` | `FamiliarIcons.warn` | Lucide `triangle-alert` |  | 出错、警告 |
| `cloud-off` | `FamiliarIcons.cloudOff` | Lucide `cloud-off` |  | 连接断开 |
| `shield` | `FamiliarIcons.shield` | Lucide `shield` |  | 权限、安全 |
| `tool` | `FamiliarIcons.tool` | Lucide `wrench` |  | 工具、代码 |
| `sparkle` | `FamiliarIcons.sparkle` | Lucide `sparkles` |  | AI 生成 |
| `inspiration` | `FamiliarIcons.inspiration` | custom | 有 | 灵感入口、聊天操作与灵感详情 |
| `assistant` | `FamiliarIcons.assistant` | Lucide `bot` |  | 设为默认助手 |
| `moon` | `FamiliarIcons.moon` | Lucide `moon` |  | 深色 |
| `play` | `FamiliarIcons.play` | Lucide `play` | 有 | 播放 |
| `quote` | `FamiliarIcons.quote` | Lucide `quote` |  | 引用 |
| `discuss` | `FamiliarIcons.discuss` | Lucide `message-square-text` |  | 讨论 |
| `cmd` | `FamiliarIcons.cmd` | Lucide `command` |  | 快捷键提示 |
| `cart` | `FamiliarIcons.cart` | Lucide `shopping-cart` |  | 付款审批 |
| `plane` | `FamiliarIcons.plane` | Lucide `send` |  | 对外发送审批 |
| `emoji` | `FamiliarIcons.emoji` | Lucide `smile` |  | 心情、表情回应 |
| `user` | `FamiliarIcons.user` | Lucide `user` |  | 单人头像（账号卡没设称呼时） |
| `people` | `FamiliarIcons.people` | Lucide `users` |  | 人际关系类目标 |
| `wallet` | `FamiliarIcons.wallet` | Lucide `wallet` |  | 钱包与金融 |
| `dollar` | `FamiliarIcons.dollar` | Lucide `dollar-sign` |  | 金融类目标 |
| `building` | `FamiliarIcons.building` | Lucide `building-2` |  | 事业类目标 |
| `palette` | `FamiliarIcons.palette` | Lucide `palette` |  | 兴趣类目标 |
| `ring` | `FamiliarIcons.ring` | custom |  | 其他类目标（Muse 同心双环） |
| `update` | `FamiliarIcons.update` | Lucide `circle-arrow-up` |  | 新版本已就绪 |
| `plug` | `FamiliarIcons.plug` | Lucide `plug` |  | 连接器（设置根页） |
| `bell` | `FamiliarIcons.bell` | Lucide `bell` |  | 通知（设置根页） |
| `lock` | `FamiliarIcons.lock` | Lucide `lock` |  | 应用锁（设置根页） |
| `info` | `FamiliarIcons.info` | Lucide `info` |  | 关于（设置根页）；报告问题改用 flag |
| `calendar` | `FamiliarIcons.calendar` | Lucide `calendar` |  | 日历连接器 |
| `mic` | `FamiliarIcons.mic` | Lucide `mic` |  | 输入栏语音输入入口（chat-composer） |
| `contrast` | `FamiliarIcons.contrast` | Lucide `contrast` |  | 外观（设置根页） |
| `slides` | `FamiliarIcons.slides` | custom |  | 产物类型：幻灯片 |
| `table` | `FamiliarIcons.table` | custom |  | 产物类型：表格 |
| `code` | `FamiliarIcons.code` | custom |  | 产物类型：代码 |
| `pdf` | `FamiliarIcons.pdf` | custom |  | 产物类型：PDF |
| `map-pin` | `FamiliarIcons.mapPin` | Lucide `map-pin` |  | 设置 > 权限：位置（settings-permissions） |
| `battery` | `FamiliarIcons.battery` | Lucide `battery` |  | 设置 > 权限：后台运行（settings-permissions） |
| `power` | `FamiliarIcons.power` | Lucide `power` |  | 设置 > 权限：自启动（settings-permissions） |
| `keyboard` | `FamiliarIcons.keyboard` | Lucide `keyboard` |  | 浏览器查看器控制中弹出软键盘（Android，browser-ui BU-16） |
| `folder` | `FamiliarIcons.folder` | Lucide `folder` |  | 被屏蔽的文件夹（设置 > 权限） |
| `grid4` | `FamiliarIcons.grid4` | Lucide `layout-grid` |  | 连接器（设置根页，Muse 四宫格） |
| `hand` | `FamiliarIcons.hand` | Lucide `hand` |  | 权限（设置根页，Muse 手形） |
| `device-glasses` | `FamiliarIcons.deviceGlasses` | custom |  | 设备（设置根页，Muse 手机加眼镜） |
| `brush` | `FamiliarIcons.brush` | Lucide `brush` |  | 外观（设置根页，Muse 刷子） |
| `house-keyhole` | `FamiliarIcons.houseKeyhole` | custom |  | 应用锁（设置根页，Muse 带钥匙孔的房子） |
| `phone-badge` | `FamiliarIcons.phoneBadge` | custom |  | 设为默认助手（设置根页，Muse 带徽标的手机） |
| `text-select` | `FamiliarIcons.textSelect` | custom |  | 长按菜单「选择文本」（Android，react-ui：几行字 + 光标） |
| `drag-lines` | `FamiliarIcons.dragLines` | custom |  | 目标页手动排序的拖动手柄（三横线，和折叠行的 grip 点阵区分） |
| `zipfile` | `FamiliarIcons.zipfile` | Lucide `file-archive` |  | 文件类型：压缩包（不用 archive，它是“归档会话”） |
| `audio` | `FamiliarIcons.audio` | Lucide `audio-lines` |  | 文件类型：音频 |
| `video` | `FamiliarIcons.video` | Lucide `clapperboard` |  | 文件类型：视频 |
| `pause` | `FamiliarIcons.pause` | Lucide `pause` |  | 文件卡音频播放条：暂停 |
| `flag` | `FamiliarIcons.flag` | Lucide `flag` |  | 报告问题（设置根页，照 Muse） |
| `cpu` | `FamiliarIcons.cpu` | Lucide `cpu` |  | 模型（设置根页；Bot 用 assistant） |
| `key` | `FamiliarIcons.key` | Lucide `key-round` |  | 密码（设置根页，服务器凭据 Vault） |
| `sliders` | `FamiliarIcons.sliders` | Lucide `sliders-horizontal` |  | 管理（设置根页：选项卡顺序、功能开关） |
| `database` | `FamiliarIcons.database` | Lucide `database` |  | 数据控制（设置根页：下载、恢复、重置你的数据） |
<!-- /icons:table -->
