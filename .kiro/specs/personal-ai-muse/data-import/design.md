# 数据导入与用户画像 · 技术方案（预研，不上线）

> 2026-10-31。范围按用户已定（`research.md` §6）：别家 AI 记忆搬家、手机一次授权、Shizuku 高级选项；常用 App 做一次性读取，只走官方导出、用户当场翻看时读屏、Shizuku 外部目录。断开来源保留已学记忆。
> 代码基准：`origin/main` `167d4e68`。每条可行性标三档：**已核**（代码或官方文档确认）、**需真机**（原理成立，要在用户手机上跑一次确认）、**不可行**。

## 0 结论

- 处理层不用新建：导入的数据写进现有 `memory_items` 表（已有 `source` 列），由现有每小时整理管线 `Memory.consolidate()` 抽成 claim、写 `USER.md` / `MEMORY.md`。**已核**：`core/src/pam/memory.py:663 append()`、`:763` 读未整理的 items、`db.py:97/126` 两张表都有 `source`。
- 要新做的只有三块：每个来源的**解析器**（原始数据 → 摘要文本）、Android 端的**一次性读取命令**、导入页和来源管理的 **RPC 与界面**。
- 一次性读取的瓶颈在用户侧：官方导出要用户在对方 App 里点 4–6 步、等 24 小时内送达。Puse 能做的是用系统分享和邮件连接器把"交给 Puse"压到 1 步。
- 风险最大的一项是 Shizuku：Android 16 上部分机型读 `Android/data` 报权限拒绝，鸿蒙没有无线调试。只能做成高级选项，失败就提示改用别的方式。

## 1 总体链路

```
来源                     端上                      云主机 Core                         记忆
别家AI回答（粘贴）  ─┐
官方导出文件（分享/邮件）┼─► 上传 uploads ─► imports.parse ─► 解析器 ─► 聚合摘要 ─┐
手机系统数据         ─┤   (Android 节点命令)                                     ├─► memory_items(source=import:<来源>)
Shizuku 外部目录文件 ─┘                                                        │        │
                                                                              │   consolidate() 每小时/导入后立即
原件：workspace/imports/<来源>/<批次>/（只存云主机，可按来源整删）                  └─► claims(source) → USER.md / MEMORY.md
```

- 原件不进模型。模型只看解析器产出的**摘要文本**（例：「2026-05 外卖 23 次，常点 轻食、咖啡，常用地址 望京」），这样一份一年的账单也只有几十行。
- 每条 item 的 `source` 写 `import:<来源>:<批次id>`，整理管线抽出的 claim 沿用 `source`，按来源删除就能找到。

## 2 各来源方案

### 2.1 别家 AI 记忆搬家（三端）
- 做法：照 Claude / Muse。导入页给一段提示词，用户复制到 ChatGPT、豆包、Kimi 等，把回答粘回来，提交即 `imports.paste {provider, text}`。
- Core：文本按行切，每行一条 item（`source=import:ai:<provider>:<批次>`），立即触发一次 `consolidate("import")`，主对话发一条确认消息列出记下了什么（照 Muse "Confirm what you stored"）。
- 限制：`consolidate` 每轮最多抽 30 条 claim（`policies/memory.toml max_claims`），每轮读 200 条消息窗口。粘贴超过 30 条时分批跑，直到 items 处理完。
- 可行性：**已核**（只用现有表和管线；新增一个 RPC）。
- 已实现（11-07，`cursor/memory-import`）：`data.imports.paste` / `chatgpt` / `list` / `delete`（core `data_imports.py`），source 用 `import:paste:<批次>` / `import:chatgpt:<批次>`；批次记在工作区 `imports/<kind>/<批次>/batch.json`，没建 `imports` 表。未做：主对话确认消息、超过 30 条分批整理、claim 继承 item 的 source（撤销按出处“n序号 + 条目时间 + 原话”反查）。

### 2.2 手机一次授权（Android）

| 数据 | 权限 / 系统入口 | 读法 | 摘要成什么 | 现状 | 可行性 |
|---|---|---|---|---|---|
| 通讯录 | `READ_CONTACTS`（已声明） | 全量读联系人：姓名、分组、公司、备注，不读电话号码 | 「家人：妈妈、姐姐；同事 12 人（公司 X）」 | 节点已有 `contacts.search`，需加 `contacts.summary` | **已核** |
| 日历 | `READ_CALENDAR`（已声明） | 读过去 12 个月 + 未来 3 个月事件标题、时间、重复规则 | 作息、固定活动（「每周二晚 羽毛球」） | 已有 `calendar.list`，需加时间范围 | **已核** |
| 相册元数据 | `READ_MEDIA_IMAGES` + `ACCESS_MEDIA_LOCATION`（需新增） | MediaStore 读拍摄时间、GPS、相册名；不读像素、不上传原图 | 常去城市/地点、拍照高峰时段、相册名（「猫」「健身」） | 无 | **需真机**：Android 14+ 用户可能只给"部分照片"，此时只有被选的；国产相机是否写 GPS 要实测 |
| 使用时长 | `PACKAGE_USAGE_STATS`（跳"使用情况访问"设置页） | `queryUsageStats` 按月/年取各 App 使用时长 | 「每天抖音约 1.5 小时，晚 11 点后最活跃」 | 无 | **需真机**：系统只保留有限历史（官方文档写事件只留几天；按月/年汇总的保留时长文档未写，各 ROM 可能不同） |
| 通知（之后增量） | 通知使用权（跳设置页） | 复用 channel-hub `ChubListenerService` 的过滤与脱敏（验证码替换为 `[验证码]`） | 订单、快递、打车的事件摘要 | channel-hub 已有，未并入 Puse App | **已核**（代码在 `~/Documents/channel-hub/android/.../collect/`）；只能从授权那刻起累积，拿不到历史 |
| 短信、通话记录 | — | 不申请 | — | — | **不可行**（商店与金标联盟禁止画像用途，H3 §1） |

- 交互：一页列五项，每项一个开关，"全部开启"按顺序弹系统授权（照 vivo/小米逐项授权）。授权完成后后台跑一次读取，结果打包成摘要上传 `imports.device {kind, summary}`。
- 用户步数：通讯录、日历、相册各 1 次弹窗；使用时长、通知各跳一次设置页（2–3 步）。合计约 10 次点击。

### 2.3 常用 App 一次性读取（官方导出）

用户在对方 App 里申请副本，Puse 负责"接住"和解析。接住有两条路：
- **系统分享**：Puse 已注册 `ACTION_SEND */*`（`AndroidManifest.xml:51`），用户在微信里打开账单文件 → 分享 → Puse，1 步。**已核**。
- **邮件自动收**：导出发到邮箱的，现有 `imap_mail` 连接器按发件人和附件名识别，自动入库。**需验证**：只有用户连了邮箱才行；压缩包密码要用户输一次。

| App | 导出入口（已取证） | 格式 / 交付 | 解析难度 | 可行性 |
|---|---|---|---|---|
| 微信支付账单 | 我→服务→钱包→账单→…→下载账单→用于个人对账；刷脸验证；每次最长一年，24 小时内送达 | Excel；发服务号（无密码，7 天有效）或邮箱（解压码在服务号） | 低：开源解析器 double-entry-generator 可参考列名 | **已核**（[微信支付帮助](https://pay.weixin.qq.com/doc/user/4021834826)）；列名要拿一份样本确认 |
| 支付宝账单 | 交易流水证明「个人对账」→ 邮件 | CSV | 低 | **需样本**（H1） |
| 京东 | 钱包→账单→账单导出 | CSV | 低 | **需样本**（H1） |
| 抖音 | 设置→个人信息管理→下载，链接发邮箱 | zip，字段未公开 | 中：拿到样本才能写解析器 | **需样本** |
| B站、美团、淘宝、高德 | App 内「个人信息下载」（H1 §5） | 未公开 | 中 | **需样本** |
| 小红书、拼多多 | 无打包导出 | — | 走 §2.4 读屏 | — |

- 解析器：每个来源一个文件 `core/src/pam/imports/parsers/<来源>.py`，输入原件路径，输出按月聚合的摘要行。识别靠文件名、表头和发件人；认不出的文件交给模型判断类型后提示用户"这份文件我还不认识"。
- 每份样本到手后，写解析器 + 一个用脱敏样本跑的单测。没样本的来源原型里先只画入口和引导卡。

### 2.4 用户当场翻看、Puse 读屏（无导出的 App，二期候选）
- 做法：MediaProjection 录屏，每次单独授权（Android 14 起每次都要用户确认，前台服务类型 `mediaProjection`）。用户自己滑小红书收藏、拼多多订单，Puse 端上抽帧 OCR，只上传识别文字。不做点击、不做自动滚动。
- 可行性：**需真机**。原理成立，但有两点要实测：抽帧 OCR 在中端机上的耗电与速度；部分 App 页面设了 `FLAG_SECURE`，录屏是黑屏。
- 用户已定一期原型不画这条，列在这里供以后选。

### 2.5 Shizuku 读取（高级选项）
- 做法：用户装 Shizuku → 开发者选项 → 无线调试 → 配对码配对 → 授权 Puse（约 6 步，小米/ColorOS/魅族各多 1 个开关）。之后 Puse 经 Shizuku 的 shell 权限列出其他 App 外部目录 `Android/data/<包名>/` 里**用户收到或保存的文件**（文档、图片、导出的文件），用户勾选后上传，走 §2.3 解析器或作为附件归档。
- 读不到：私有目录 `/data/data/`，聊天记录和订单库都在这里。
- 可行性：**需真机，且可能失败**。[Shizuku #1574](https://github.com/RikkaApps/Shizuku/issues/1574)：Android 16（Galaxy Z Fold7）上读 `Android/data` 报 permission denied，至今未修，同一机型有人能读有人不能。另外重启后要重新启动 Shizuku；鸿蒙没有无线调试，只能连电脑 adb 激活（[CSDN 教程](https://blog.csdn.net/idaodan/article/details/137772986)）。
- 设计：先探测（列一个目录试读），失败就提示"这台手机不支持，换用导出文件"，不卡住流程。

## 3 Core 改动

| 改动 | 说明 |
|---|---|
| 新表 `imports` | `import_id, source, kind(paste/file/device/shizuku), status(parsing/queued/done/failed), items, claims, created_at, error`；一次导入一行 |
| RPC `imports.paste` / `imports.file {upload_id}` / `imports.device {kind, summary}` | 入库原件 → 解析 → 写 `memory_items(source=import:...)` → 触发 `consolidate("import")` |
| RPC `imports.list` / `imports.delete {source}` | 来源管理：条数、上次时间；删除 = 删原件 + 删该来源的 items 与 claims，并让整理管线从文件里删掉对应行 |
| 事件 `imports.updated` | 端上进度条 |
| `consolidate` 小改 | items 超过一轮上限时连续跑多轮；抽取提示里注明"这是导入的历史数据，状态类事实按原日期判断是否过期" |
| 断开 | 已定"保留"：断开只停止增量（通知监听），不删 claims |
| 隐私 | 原件只放 `workspace/imports/`，不进模型上下文、不进全文检索；摘要过 `looks_secret()`（`memory.py:106`）；金额只保留量级和类目，不保留单笔明细进记忆 |

## 4 Android 改动

- 新增权限：`READ_MEDIA_IMAGES`、`ACCESS_MEDIA_LOCATION`、`PACKAGE_USAGE_STATS`；通知监听服务从 channel-hub 搬入。
- 新节点命令：`contacts.summary`、`calendar.range`、`photos.meta_summary`、`usage.summary`、`shizuku.probe` / `shizuku.list` / `shizuku.read`。
- 分享接收：已有，补一个"作为导入数据"的分流（文件名或内容像账单/副本时，问一句"导入到记忆？"）。

## 5 落地前要做的验证

| # | 验证 | 怎么做 | 通过标准 |
|---|---|---|---|
| V1 | 导入数据能走通整理管线 | `spike/v1_import_consolidate.py`（临时数据目录 + heyi Qwen） | **2026-10-31 已跑通**，结果见 §5.1 |
| V2 | 使用时长能拿多久 | 用户手机上跑 `usage.summary` | 记录按月、按年各能拿到几个月 |
| V3 | 相册 GPS | 用户手机上跑 `photos.meta_summary` | 有 GPS 的照片占比；部分授权时的表现 |
| V4 | Shizuku | 用户手机上配对并 `shizuku.probe` | 能否列出、能否读取 `Android/data` 下文件 |
| V5 | 账单样本 | 用户导出一份微信、支付宝账单 | 解析器跑通、列名对上 |
| V6 | 抖音/B站/美团副本样本 | 用户申请并下载 | 拿到格式后决定是否写解析器 |

V2–V6 需要用户的手机或账号。

### 5.1 V1 结果（`origin/main` 167d4e68，模型 qwen3.8-flash）

6 条导入摘要 → 一轮 `consolidate` → 6 条 claim，`MEMORY.md` 改 4 处，12 步，`outcome=applied`。链路成立，但有 4 处要改，否则不能用：

| 问题 | 实际输出 | 改法 |
|---|---|---|
| 来源丢了 | claim 的 `source` 是 `n1 10-31 09:21`（items 在抽取提示里编号 n1…，写 claim 时用了编号），`import:wechat_bill:demo1` 没传下去 | `consolidate` 写 claim 时，ref 是 `n{j}` 的把对应 item 的 `source` 带上（`memory.py:971` 附近）。按来源删除依赖这一条 |
| 历史数据按今天算有效期 | 「每周二羽毛球」「每月健身月卡」被标成 `state`，有效期到 2026-11-14（导入日 +14 天） | item 带原始时间区间；抽取提示加一句：导入的是历史汇总，长期规律记 `preference`/`fact`，只有明确的近期状态才记 `state` |
| 类型判错 | 「每月给妈妈转账」记成 `commitment`（"他说要做的"） | 同上，提示里说明导入数据里没有承诺 |
| `USER.md` 没动 | 「家人 3 人」进了 `MEMORY.md` 长期事实，`USER.md` 0 处修改 | 画像由 `memory_portrait` 夜间生成，导入后要手动触发一次；或在导入提示里要求家人、作息写 `target=user` |

另外：每条 claim 都以「根据微信账单记录」开头，出处对用户可见，可以保留。

## 6 不做

短信、通话记录；无障碍自动翻页或代点击；从手机备份或别家 App 私有库提取数据；PC 聊天库解密；云浏览器代读（平台条款未取证）。
