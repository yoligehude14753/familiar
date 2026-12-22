# 术语表：用户看得到的字里只用一套说法

用户不该在任何界面、提示、更新说明里碰到我们自己造的词。这份表是内部文档，「禁用」一栏可以写禁用词；**用户能看到的文字里不能出现它们**。
守卫：`core/tests/test_user_visible_glossary.py`（扫描器 `core/tests/glossary_scan.py`）按这份表的「禁用」栏扫各端用户可见文案，命中就失败；白名单和理由写在测试文件顶部。

## 总规则

1. **一个概念一个叫法**，中英文各一套，各端（web / Android / macOS / Windows / 官网 / Core 发给用户的话）一致。
2. 先想「用户眼里这是什么」：他不知道有「Core」「中继」「token」，他只知道「我的 Familiar」「连不上」「额度用完了」。
3. 不改语义：只换词，不删信息；换完句子要通顺，不能比原来长到撑破布局（按钮、标签、一行的设置项尤其注意）。
4. 日志、注释、协议字段名（`core_version`、`embed_token`、`relay_url`）、给模型看的内部说明、测试里的内部断言字符串不在此列；它们不是「用户可见文字」。
5. 新增文案前先查这张表；表里没有的新概念，先在这里加一行再写文案。

## 概念对照

### 1. Familiar 本体（原 Core / 服务端 / 本机核 / 数据空间）

| 项 | 内容 |
|---|---|
| 禁用（中） | Core、服务端、本机核、数据空间、Agent Core |
| 禁用（英） | Core、server（指 Familiar 本体时）、local core |
| 推荐（中） | 泛指：**「Familiar」**、**「你的 Familiar」**；要分清是哪台机器：**「这台电脑上的 Familiar」**「服务器上的 Familiar」「云端的 Familiar」「另一台电脑上的 Familiar」 |
| 推荐（英） | "Familiar"、"your Familiar"；区分机器："Familiar on this computer"、"Familiar on your server"、"the Familiar in the cloud" |
| 版本行 | 「Familiar 版本」（原「服务端版本」）与「界面版本」（原「网页版本」）；英文 "Familiar version" / "Interface version" |
| 选词规则 | 句子里没有「另一台」要比较时，直接写「Familiar」；用户有多台设备、要分清谁时才写「这台电脑上的 Familiar」。「服务器」是用户自己的那台机器，可以说；不要说「服务端」。「Core 功能」这类形容词用「核心功能」/ "essential" |
| 例句 | 「你的 Familiar 有新版本 0.3.9.50」「正在把你的 Familiar 更新到 0.3.9.50，装好后会自己重启…」「这台电脑上的 Familiar 没能启动」 / "Your Familiar has a new version", "Familiar on this computer couldn't start" |

### 2. 通道（原 中继 / 转接 / 共享中继 / 分享通道 / relay）

| 项 | 内容 |
|---|---|
| 禁用（中） | 中继、转接、共享中继、分享通道、官方通道 |
| 禁用（英） | relay、shared relay、official channel |
| 推荐（中） | **「通道」**，需要点名时写「Familiar 通道」（Familiar 在公网上帮设备互相找到、转送加密数据的那条路；设备之间不用开端口） |
| 推荐（英） | "channel"，点名时 "Familiar channel" |
| 适用 | 设备连不上时的提示、设置里「通道」开关、分享算力时对方连接的路径、自己的服务器注册/解除登记 |
| 例句 | 「经 Familiar 通道时要先建好加密连接」「会解除它在通道上的登记」 / "removes its registration on the channel" |
| 例外 | 网址里的 `relay.` 域名是地址不是措辞，不改 |
| 内置通道 | 显示名叫「默认通道」/ "Default channel"（`share_relay.py` 的 `NAME_ZH / NAME_EN`）：没有「官方云」，通道地址任何人都能换，不叫「官方通道」 |

### 3. 保持一致（原 同步 / sync）

| 项 | 内容 |
|---|---|
| 禁用（中） | 同步 |
| 禁用（英） | sync / syncing / synced（作「保持一致」解释时） |
| 推荐（中） | 状态：**「保持一致」**（「各设备保持一致」）；动作：「更新」（「立刻更新一个数据源」「上次更新」）；等待：「还没更新到」 |
| 推荐（英） | "keep in step"（状态）、"update"（动作）、"refresh" |
| 例句 | 「这台 Mac 各数据源的更新状态」「还没更新到的步骤」 / "Update status of each data source" |

### 4. 混合模式（原 混合模式 / hybrid）

| 项 | 内容 |
|---|---|
| 禁用（中） | 混合模式 |
| 禁用（英） | hybrid mode |
| 推荐（中） | 不给它起名字，直接说发生了什么：**「这件事在云端的 Familiar 里处理」「这台电脑和云端的 Familiar 一起处理时」** |
| 推荐（英） | "when this computer and the Familiar in the cloud work together" |
| 例句 | 「这件事正在云端处理，请在设备上把原话再发一遍」 |

### 5. 加入链接 / 打开链接（原 协议链接）

| 项 | 内容 |
|---|---|
| 禁用（中） | 协议链接 |
| 禁用（英） | protocol link |
| 推荐（中） | 要把人带进 App：**「加入链接」**；点链接直接打开 Familiar：**「打开链接」** |
| 推荐（英） | "join link"、"open link" |
| 例句 | 「可以直接点链接打开 Familiar」「把加入链接粘贴到这里」 / "Paste the join link here" |

### 6. 额度（原 token）

| 项 | 内容 |
|---|---|
| 禁用（中） | token、Token、tokens（下列计量场景除外） |
| 禁用（英） | token / tokens（下列计量场景除外） |
| 推荐（中） | 算力额度的用量和份额用**「额度」**（「今天剩 {0} / {1} 额度」「无限额度」「每天 {0} 额度」）。分享出去的东西整体叫「算力」（「共享算力」「算力口令」，沿用既有说法） |
| 推荐（英） | "credits"（"Unlimited credits"、"{0} credits a day"）；"shared compute" 不变 |
| 机器人/第三方凭证 | 聊天机器人的 Bot token、Verification Token 一律叫**「令牌」**（英文 "key"；机器人令牌、应用级令牌、访问令牌），Familiar 自己的登录凭证用户看不到，不命名 |
| 例句 | 「已用 {0} / {1} 额度」「朋友给你分享了无限额度」 / "{0} credits used today" |
| 年报计量 | 模型处理的文本量以 **Token** 计（如「全年 2.45B Token」或 "2.45B tokens this year"）。年报的总量、单日用量、对应的单位标签、用量徽章和统计说明保留该单位。即使带数字，「今日剩余 100 Token」仍须写成「今日剩余 100 额度」，「Bot Token」仍叫「机器人令牌」。 |
| 例外 | 开发者设置、自建模型引擎的诊断报告里的「每 token 约…」属于技术用户读的日志，见白名单 |

### 7. 加入码（原 配对码 / 接入码）

| 项 | 内容 |
|---|---|
| 禁用（中） | 配对码、接入码 |
| 禁用（英） | pairing code、access code |
| 推荐（中） | **「加入码」**：用来让一台设备（手机、服务器）加入你的 Familiar 的一次性短码；扫码时二维码里带的也是它 |
| 推荐（英） | "join code" |
| 例外 | Android 系统「无线调试」页自己写着「使用配对码配对设备」，那是系统原文，用户要对着点，引用时保留（扫描器只放过这一句）；我们自己的提示里叫「6 位数字」 |
| 例句 | 「加入码已过期，重新生成一个」「待使用的加入码太多，等几分钟再试」 / "The join code has expired" |

### 8. 模型来源（原 服务商）

| 项 | 内容 |
|---|---|
| 禁用（中） | 服务商、云服务商 |
| 禁用（英） | service provider（指模型来源时） |
| 推荐（中） | 给 Familiar 提供模型的地方：**「模型来源」**（设置 › 模型 › 添加模型来源）；云主机的卖家叫「云主机提供方」 |
| 推荐（英） | "model source"；云主机："hosting provider" |
| 例句 | 「填一个模型来源的 API key，或者输入朋友分享的算力口令」 / "Enter an API key from a model source" |

### 9. 其他 AI 工具里没做完的事 · 浏览器里「我来操作」（原 接管 / 接过来）

Familiar **没有「接管」的概念**。对电脑上别的 AI 工具的会话，Familiar 是「自动检测有没有未完成的事，补充进对你的了解」。

| 项 | 内容 |
|---|---|
| 禁用（中） | 接管、接过来、接手别的 AI 工具的事 |
| 禁用（英） | take over / takeover / taking over |
| 其他 AI 工具（中） | **「检测到」「补充了解你」**：「从别的 AI 工具里发现的」「从 {tool} 的会话里发现」「发现你在别的 AI 工具里还有没做完的事，我先记下来，闲着时接着做」 |
| 其他 AI 工具（英） | "found in another AI tool"、"picked up from {tool}'s sessions"（"picked up" 不指接管，指发现） |
| 浏览器（中） | 用户亲手操作云浏览器：**「我来操作」**，配对的按钮是「交还给 Familiar」；句子里写「请你自己来操作」「等你来操作」 |
| 浏览器（英） | "I'll do it" / "Hand back to Familiar"；句子 "needs you to do this step" |
| 例句 | 「从 Claude Code 的会话里发现的」「这一步要你自己来：{why}。点浏览器卡片上的「我来操作」，弄好后点「交还」」 |

### 10. 界面版本（原 网页版本）

| 项 | 内容 |
|---|---|
| 禁用（中） | 网页版本 |
| 禁用（英） | web version |
| 推荐（中） | **「界面版本」**；浏览器里提示「界面版本太旧，刷新一下就能用上新界面」 |
| 推荐（英） | "interface version" |

### 11. 占着的环境（运行中心里的一栏：浏览器窗口、后台命令、手机后台屏、朋友的云电脑）

这一栏列的是此刻占着这台机器资源的东西，用户只需要认四种叫法，不需要知道它们在内部怎么隔离、怎么登记、怎么按时间回收。

| 项 | 内容 |
|---|---|
| 禁用（中） | 沙箱、租约、登记 / 登记表、运行环境（泛称）、容器、lease |
| 禁用（英） | sandbox、lease、registry、container |
| 栏名 | **「占着的环境」** / "Environments in use" |
| 四种叫法（中） | **浏览器窗口**、**后台命令**、**手机后台屏**、**朋友的云电脑**（固定，不换说法） |
| 四种叫法（英） | "Browser window"、"Background command"、"Phone background screen"、"Friend's cloud PC" |
| 谁要的 | 「你交办的」「定时任务」「Familiar 自己」 / "Asked by you"、"Scheduled task"、"Familiar itself" |
| 状态（中） | 「在用」「已暂停」「已暂停（磁盘快满了）」「正在关」「进程已回收，只剩记录」 |
| 状态（英） | "In use"、"Paused"、"Paused (disk almost full)"、"Closing"、"Closed, only the record is left" |
| 限额没生效 | 写了限额但机器上没起作用时要直说：**「限额没生效：{原因}」** / "Limit not applied: {reason}" |
| 按钮 | **「停止」**、**「清理残留」**（只在用户点了才清，不自动清；只清没人用的临时目录和文件，不动任何进程） / "Stop"、"Clean up leftovers" |
| 守卫 | 全局禁词表（`glossary_scan.BANNED`）暂未收「沙箱」「租约」（现有的「沙箱已关」开发者选项、命令运行的报错等还在用「沙箱」，改它们要用户定）；这一栏的文案由 `core/tests/test_runtime_ui.py` 单独守：栏里出现的所有字都不含上面的禁用词 |

### 12. 交办（运行中心、输入框上方「交办的事」、手机任务排队的话）

| 项 | 内容 |
|---|---|
| 定义 | **你这一次明确叫 Familiar 去办的一件事：办的过程不占你当面的对话，结果要交回给你**（唯一定义，task-system.md；`jobs/delegation.py`） |
| 叫法（中） | 统一叫**「交办的事」**（输入框上方那一块、运行中心的行、手机任务排队文案「X 交办的」都用这个）；不再说「交出去的事」「派出去的事」 |
| 叫法（英） | "Delegated tasks"（一件：Delegated task） |
| 不是交办 | 提醒（叫「提醒」，一种定时任务；排在交办档、不排队是已定的例外）；你建的定时任务（叫「定时任务」）；你开的目标（「目标」）；系统自己想做的（判断、准备内容、整理记忆）；朋友借用算力（「朋友的请求」） |
| 「交回」 | 交办的最后一步（结果送回发起的对话），不是另一件交办 |
| 「档」 | 排多前的那一档（第二轴）：用户当面档 / 交办档 / 到点档 / 事件档 / 目标档 / 闲时档；文档里提档位一律用名字，不用数字 |
| 点按钮 | 卡上的「好，去办」「就这么办」就是在交办 |

### 13. 插入 / 排队（回复进行中再发消息）

| 项 | 内容 |
|---|---|
| 禁用（中） | 插话、并入、并进（用户看得到的地方） |
| 禁用（英） | interject、merge into |
| 叫法（中） | 回复进行中再发一句，有两种处理：**「排队」**（排在这一轮后面）和 **「插入」**（下一步之前交给当前这一轮）；设置项叫「回复过程中再发消息」，选项就是「排队 / 插入」，默认排队 |
| 叫法（英） | "Queue" / "Insert"；设置项 "Sending while Familiar is replying" |
| 状态小字（对象是正在跑的这一轮） | 待并入「将插入当前这一轮」/ 已并入「已插入」/ 没赶上「留到下一轮」/ 被删「没有插入」/ 并不进去「没能插入」；英文 "Will be inserted into this reply" / "Inserted" / "Left for the next reply" / "Not inserted" / "Couldn't insert" |
| 状态小字（对象是手机 / 浏览器任务） | **不用「插入」**，说「送达」：「待送达」/「已送达」/「留给下一件」/「任务已停，没送达」/「没送达」；英文 "Waiting to be delivered" / "Delivered" / "Left for the next task" / "Task stopped, not delivered" / "Not delivered" |
| 范围 | 只管界面上的字；接口字段（`steer`、`delivery`、`chat.steer.updated`）不变。「立即发送」（停掉这一轮再发）是另一回事，不叫插入 |

## 不算内部词、可以继续用的词

「服务器」（用户自己的那台机器）、「设备」「算力口令」「共享算力」「模型来源」「后台」「记忆」「目标」「令牌 / 密钥 / API key」（第三方给的凭证，用户自己就这么叫）、「登录」。

## 新词审批

写进用户可见文字的新名词，要先满足三点：用户不用解释就懂；不是我们代码里的名字；已经登记在本表。守卫改词表的方式：改 `core/tests/glossary_scan.py` 里的 `BANNED`，同步改本表「禁用」栏。

## 更新说明（OTA 说明）怎么写

- 更新说明 = `notes-0.3.9.N.txt`（在发版记录目录，不在仓库里），一段面向用户的话。写的时候对着本表，不用禁用词。
- 发版前用 `python3 core/tests/glossary_scan.py --notes <记录目录>/notes-0.3.9.N.txt` 自检，命中就改。
- 历史 notes 已经发出去的不追改；之后的 notes 起照此办理。

### 14. 服务（设置里原来叫「连接器」的那一页）

| 项 | 内容 |
|---|---|
| 定义 | 设置 › 服务：Familiar 接入的外部服务——邮箱、日历、通讯录、MCP 服务，以及浏览器入口、Android 上的「设备通知」（0.4.0.1 起） |
| 叫法（中） | **「服务」**；页内「已连接」「可用」、动作「连接」「断开」不变；审批卡上「服务操作」「以后这个服务都允许」 |
| 叫法（英） | **"Services"**（"Service action"、"No services yet"） |
| 禁用（中） | 「连接器」（用户可见处）。不选「工具」：Bot 设置里已有「工具」选项卡，服务页里 MCP 服务也有「N 个工具」，agent 的工具也叫工具 |
| 不变 | 内部 key `connectors`、RPC `connectors.*`、深链 `p=connectors`、`connector:` 授权 scope、`connector_search` 工具、CONNECTOR.md、`pam-connector` 都不改名；给模型看的提示词和工具说明里仍说 connector，只有指路给用户时说「设置 > 服务」 |
| 与已有词的关系 | 「模型服务」「分享服务」「Familiar 服务器」「后台服务（保活）」里的「服务」是另一回事，各带限定词，不会单独出现；页内「这个服务没有提供任何工具」里的服务就是这一页的服务 |
| 守卫 | `glossary_scan.BANNED` 收了「连接器」，白名单只放给模型 / 开发者读的文件；`test_settings_rows.py` 锁模块显示名 |

### 15. 品牌名（Familiar，2026-12-04 由旧名更名为 Familiar）

2026-12-04 起产品名统一为 **Familiar**，旧名与旧标识符只存在一份数据里：`core/src/pam/data/pre_rename_identity.json`（迁移层与卸载清单生成器都从它读），不再抄进任何文档、注释或逻辑。仓库其他文件（含本表）一律只写新名：`python3 ops/ci/check_brand.py` 守这条，白名单是 `ops/ci/brand_whitelist.json` 里的**精确路径 + reason**（`CHANGELOG.md`、`third_party/**`、`.kiro/**`、`docs/reports/**`、`docs/archive/**`、几份历史标识符数据表与门禁自身），所以旧名一个字都不许写在这里。口径细则见 `docs/rename-mapping.md`。

| 项 | 内容 |
|---|---|
| 品牌名 | **Familiar**（不带空格、不缩写、不写成「Familiar 助手」这类复合词；中文文案里英文品牌两侧留一个空格：「Familiar 服务器」） |
| 写法一：文案 | `Familiar`：用户看得到的标题、按钮、提示、更新说明、官网页、App 名（「你的 Familiar」「这台电脑上的 Familiar」） |
| 写法二：标识 | `familiar` 全小写：标识符、路径、包名、域名、深链 scheme、文件名（`familiar.env`、`app.familiar.mac`、`familiar.yoliyoli.uk`、`familiar://join`、`familiar-official` 这类变体 scheme） |
| 写法三：常量 | `FAMILIAR` 全大写：环境变量、常量、口令前缀（`FAMILIAR_PROFILE`、`FAMILIAR_UPDATER_DIR`、`FAMILIAR-XXXX-XXXX-XXXX-XXXX`）。**例外**：发版附件用词首大写 `Familiar-zh-<tag>.app.zip` / `Familiar-en-<tag>.app.zip`（文件名要给人看） |
| 不改的部分 | `pam` 是内部代号，用户看不到，**不改**：`core/src/pam/`、`PAM_*` 环境变量、`dev.yoli.pam.*` bundle id 与钥匙串服务、`uk.yoliyoli.pam-*` launchd label、`pam-core.service`、`.pam-solo` / `.pam-gov` 等数据目录、`pam.db` |
| 守卫 | `python3 ops/ci/check_brand.py`（`ops/ci/check_brand.sh` 只是转发，不是实现）：扫已跟踪文件的**内容与路径名**，覆盖大小写 / 全角 / 同形字 / 字母间插分隔符 / 百分号与实体编码 / base64 各解一层，二进制另计一档；git、I/O、白名单或别名表读不了都非 0（fail-closed）。白名单每条是精确路径 + reason，目录必须写 `dir/**`，条目指向的文件被删或改名就得一起删。二进制与别名的债务记在 `ops/ci/brand_binary_baseline.json`，只减不增、只许 `--update` 收紧。已接 `.githooks/pre-push`：推 `main` 前全量跑，有命中就拒推。品牌名换写法时它和本表一起改 |

### 16. 算力链接（原 分享链接 / 邀请链接 / 一次性口令链接）

「算力链接」= 分享算力时生成的那**一条**链接（形如 `https://<地址>/s#FAMILIAR-XXXX-XXXX-XXXX-XXXX&from=…&amt=…`）。用户点它 / 粘它的整段文字都能兑换；`#` 后面的口令、署名、额度都不发给服务器（`proto/CONTRACT.md` 共享算力 v1 C7）。β.28 起界面只走这一条机制，旧代的「复制口令 / 附带一段话」已删（`web/src/pages/ShareCompute.tsx`、`docs/design/decisions/共享额度兑换.md`）。

| 项 | 内容 |
|---|---|
| 禁用（中） | 分享链接、邀请链接、口令链接、兑换链接（同一个东西四种叫法，端上别混用） |
| 禁用（英） | share link、invite link、redeem link |
| 推荐（中） | **「算力链接」**（「生成算力链接」「这条算力链接已经不能再兑换了」）；口语里那条短码本身仍叫**「算力口令」**（「填一个算力口令」），打印给别人念的时候用它 |
| 推荐（英） | **"compute link"**（"Create a compute link"、"This compute link has already been redeemed"）；短码本身是 "compute code" |
| 例句 | 「把这条算力链接发给朋友」「粘贴算力链接或算力口令都能识别」 / "Send this compute link to a friend" |
| 范围 | 只管界面上的字与文档措辞；接口字段（`code` / `link` / `from` / `amt`）不变，`s.html` 落地页文案一并按这条 |

## 白名单怎么用

只有两类才进白名单：①用户看不到（命令行/运维日志/配置模板/给模型的提示词/路径片段）；②必须逐字出现的原样输出（安装脚本里的「Core 已就绪」「Core 在运行」，AI 助手靠它找成功标志）。每条在 `core/tests/test_user_visible_glossary.py` 的 `ALLOWLIST` 里写明理由；条目命中不到了测试会要求删掉。能改词的一律改词。

## 固定文案（卡片 / 弹框上不由模型写字的按钮）

规矩（《审批卡》§2-2、《付款确认》、《主动提醒》）：审批 / 付款 / 主动卡和选项上的按钮字只来自 Core 下发（`options[].label`，模型写；`sentinel.slots` 定有哪几个选项），端上不写死。
下面三类**不算卡片按钮字**，端上固定，登记在 `core/tests/test_no_hardcoded_card_buttons.py` 的登记表里（每条带理由；新增写死按钮字且没登记会红）：

| 类别 | 例 | 为什么固定 |
|---|---|---|
| 界面操作控件 | 展开 / 收起 / 改写 / 完成 / 恢复原文 / 放大 / 放大层的「关闭」 / 查看过程 / 停止 / 历史主动卡的「查看最新内容」 | 操作的是这张卡的显示，不是对卡里那件事做决定 |
| 处理中状态词 | 正在处理… | 状态，不是按钮 |
| 系统级确认框 | 新设备登录的「允许 / 拒绝」、这台 Mac 本机文件夹授权框的「允许一次 / 拒绝 / 始终允许 / 始终拒绝」、删除确认框的「删除 / 取消」 | 不经过 Core 出卡（本机先于 Core、或安全关键），Core 没有字段可下发 |
| 用户指定固定字 | 卡上「不再提醒」、灵感「运行演示」 | 用户 11-17 15:56 ② 拍板 |

已改成 Core 下发的：「不用了」（`dismiss` 选项）、批量行「全部允许 / 全部拒绝」（取各卡自己 `allow_once` / `deny` 的字，字一致才显示）。

## 后续项（本次没做）

- 安装脚本和 `pam setup status` 输出里还有「Core 已就绪」「Core 在运行」：AI 助手文档逐字引用，要改须脚本、命令行、`site/agent-prompt` 三处一起改，另开一件。
- 已发出的历史更新说明里可能有禁用词，不追改。
