# 设置页 Figma 原型报告（2026-10-30）

依据：`~/Documents/pam-muse-ref/specs/settings-re/figma-brief.md`、`settings-structure.md` §0'、`settings-re/muse-android.md`、`muse-desktop.md`、`grokbot-today.md`；添加云主机、模型、换主机完成页另参考 PRD（`prd-launch.html` O3.1、S4、S4-K、S7）。
脚本：`settings-run.sh` 执行；`settings-common.js`（共用画法、云主机 / 模型面板）、`settings-icons.js`（`settings-icons-gen.py` 生成）、`settings-android-{r,l,h,m,d}.js`、`settings-mac.js`、只读 probe `settings-probe.js`、`settings-probe2-probe.js`。每个脚本对应一个 Section，重跑时原地清空重画。

## 改动的已有 frame

| frame | node id | 改了什么 |
|---|---|---|
| A1 聊天 | 45:2 | 顶栏右上「设置按钮」45:13 设为隐藏（visible=false，可恢复） |
| A1b 侧边抽屉（选项卡 / 旁聊） | 121:1265 | 顶栏右上「设置按钮」121:1276 设为隐藏；抽屉底部原本就有设置按钮（I121:1295;121:380），未改 |
| macOS 侧边栏组件「导航 / 侧边栏 · 桌面」 | 121:274 | 底部已有设置按钮 121:322，未改 |

## 新增 frame（名字、node id、抄自哪里）

已画（区块 `settings · R 入口与账号` 200:1654，`2 Android` 页 y=21525）：

| frame | node id | 抄自 |
|---|---|---|
| settings/android/R1 设置根页 | 200:1655 | Muse Android HatchSettingsScreen（行与分组）；账号卡 Grok Bot；云主机、模型 Puse 新增 |
| settings/android/R2 账号 | 200:1872 | Today /settings/account；头像、邮箱、修改密码按 brief 加 |
| settings/android/R3 退出登录确认 | 200:1935 | Today 退出登录确认 |
| settings/android/R4 注销账号确认 | 200:2007 | Today 注销确认 |

脚本写好、还没执行（codex 上游 429，见下）：`settings-android-l.js`（连接器、凭证库、权限、消息频道、设备，列表 + 详情 10 张）、`settings-android-h.js`（云主机 9 张）、`settings-android-m.js`（模型、添加 key、通知、外观、声音和虚拟形象、应用锁、默认助手 7 张）、`settings-android-d.js`（数据控制、重置确认、导入记忆、报告问题、关于、开发者 6 张）、`settings-mac.js`（macOS 账号根页、云主机、模型 3 张）。每张的出处写在脚本里的标注文字中。

## 待用户定

1. 范围冲突：`pam-muse-ref/README.md` 和 `pam-typo-brief.md` 仍写“这一期不做消息频道、账号体系、钱包、凭证库”；`settings-structure.md` §0'（10-30）改成做账号、凭证库、消息频道。原型按 §0' 和 brief 画了，旧文字没有改。
2. 根页顶部：Muse 是订阅用量卡（不显示头像、昵称）；原型按 brief 画成 Grok Bot 式账号卡。用量（平台模型额度）要不要放、放哪。
3. 账号页：头像、邮箱、修改密码三家都没有现成画面（Today 只有昵称和注销，Muse 跳 Meta 账户中心）。修改密码的流程页没有画。退出登录确认用了 Today 的文案（“退出登录？你将在此设备上退出 Puse 账号。”），Muse 是“确定退出？”。
4. 根页行尾：settings-structure 规定行尾只有右箭头（关于行例外）；原型的云主机行加了“heyi + 在线点”。留还是去。
5. 云主机重置：brief 要“二次点击确认”。Grok Bot 实际是“更新”用二次点击、“重置”用确认弹窗。原型按 brief 画在重置上。
6. 换主机：迁移时长 Muse 写“最长 1 小时”，PRD S7 写“约 5–15 分钟”；迁移中能不能离开页面，Muse 要求保持 App 打开，PRD O3 说可以离开、装好会通知。原型按 Muse 画。完成页三家都没有，内容按 PRD S7。
7. 添加云主机页（H5）三家都没有，按 PRD O3.1 画；“用云账号添加”“改用密钥”两条分支没画。
8. 模型页（M1、M2）三家都没有现成页，版式按 Muse 单选行，内容按 PRD S4 / S4-K。“云主机上部署的模型”没有可用模型时、自带 key 测试失败时的状态没画。
9. 消息频道：Muse 只有 WhatsApp / Telegram / iMessage / Messenger；Puse 接 channel-hub（17 个平台），列表放哪些、怎么排，原型只放了 7 个示意。渠道和凭证站点没有品牌图标，暂用首字方块。
10. 外观主题色板、声音目录：Muse 都由服务端下发；原型的 6 个色块和“温柔女声”只是示意。
11. 报告问题：Muse 提交给 Meta；Puse 自托管，报告发给谁、底部声明怎么写要定。类别 chips 的顺序 Muse 未取证，原型用 Puse 自己的页面名。
12. macOS 左栏：Muse 桌面把通知、外观放在“通用”里，原型单列成两项；应用锁、设为默认助手不放（Muse 桌面没有）。macOS 打开设置默认落在“账号”（Muse 桌面默认落在“通用”）。
13. 开发者入口“连点版本 7 次”是 settings-structure 自定的，Muse 入口只知道受员工开关控制。
14. 页头样式：未合入的 settings-connectors 原型用“返回钮 + 居中标题”；本次子页统一用“返回钮一行 + 居左页面标题”（type-page-title，文本居左）。两者要统一成一种。
15. A10「新版本已就绪（顶栏设置钮旁小标记）」：顶栏齿轮已隐藏，小标记还挂在原位置，A10 归 ota-badge，没改。建议挪到抽屉底部设置按钮上。
16. 没动的旧设置 frame：`6 消息渠道与审批` 页的 C1 设置首页、C26 权限页（消息渠道工作流），`1 macOS` 页的 M10 设置·记忆、M10b Core 状态、M3b 云电脑（settings-structure 要求迁出设置）。是否删除或改指向新 frame 要定。
17. 图标：hand、key-round、server、cpu、smartphone、lock-keyhole、database 等是 Lucide 1.64.0，但还不在 `design/icons/manifest.tsv`，实现时要补进 manifest 再生成 web / Android 图标。

## 截图核对

还没有截图。14:20 起 `codex exec` 每次都返回 `429 Too Many Requests`（provider codex_local_access，model gpt-5.6-sol），每 5 分钟探一次，到 16:04 仍未恢复（记录在 /tmp/pam-settings-figma/wait.log）。恢复后按顺序执行：
`sh settings-run.sh settings-android-l shots`、`-h`、`-m`、`-d`、`settings-mac shots`，再 `SKIP_DRAW=1 sh settings-run.sh settings-android-r shots`；截图会下载成 `out/<脚本名>--NN.png`。

## 用户定（2026-10-30）

| # | 结论 |
|---|---|
| 1 | 以 settings-structure.md §0' 为准，README 与 typo-brief 的旧“这一期不做”改掉 |
| 2 | 根页顶部照 Muse 用量卡（平台模型额度）；账号另放一行 |
| 3 | 修改密码：旧密码 + 新密码两次，忘记时邮箱验证码重置；补画流程页 |
| 4 | 根页行尾只留箭头，云主机行去掉 heyi + 在线点 |
| 5 | 照 Grok Bot：更新用二次点击，重置用确认弹窗 |
| 6 | 迁移按 PRD：约 5–15 分钟，可离开 App，完成后通知 |
| 7 | 补画“用云账号添加”“改用密钥”两条分支 |
| 8 | 补画模型页空状态（云主机没有可用模型）和 key 测试失败状态 |
| 9 | 消息频道列 channel-hub 全部 17 个平台，按国内常用排序 |
| 10 | 色板、声音保持示意 |
| 11 | 报告问题存到用户自己的云主机，开发者页可查看导出，不发外部；底部声明按此改 |
| 12 | macOS 左栏维持原型，默认落在账号 |
| 13 | 连点版本 7 次保留（自定） |
| 14 | 子页页头统一：返回钮一行 + 居左标题；settings-connectors 原型跟着改 |
| 15 | OTA 小标记挪到抽屉底部设置按钮 |
| 16 | 删 C1、C26、M10b、M3b；M10 设置·记忆保留 |
| 17 | 实现时补 icons manifest |

## 按用户结论修改（2026-10-31）

- R1 顶部换成用量卡（平台模型今日 / 本周额度 + 管理），账号单独一行；行尾只留箭头。OTA 小圆点挂在 A1b 抽屉底部设置按钮右上角（A1b 顶层新增节点「OTA 小圆点」，没动别的）。
- 新增 R5 修改密码、R6 邮箱验证码重置密码。
- H2 改成重置确认弹窗；新增 H2b 更新二次点击；H7、H8 迁移文案改成「约 5–15 分钟，可以离开，完成后会通知你」；H8、H9 页头补返回钮。
- 新增 H5b 用密钥、H5c–H5f 用云账号添加（选云厂商 → 授权 → 选实例 → 安装）。PRD O3.4 写的是第一版只做腾讯云、阿里云 OAuth 没有执行命令权限；这里按用户要求两家都列成可选。
- 新增 M1b 云主机没有可用模型、M2b 添加 API key 测试失败。
- L7 列出 channel-hub 全部 17 个平台，国内常用的排在前面。
- D4 底部声明改成存在用户自己的云主机上。
- 删除 C1、C26、M10b、M3b；M10 保留。
- 子页页头：Android 全部是返回钮一行 + 居左标题；macOS 设置窗口右侧面板没有返回钮（属于窗口分区，不是子页）。settings-connectors 原型的居中标题没有改。

## 未验证项（10-31 用户定：搞不定、无法验证的保持可选，做好备注）

| 项 | 原型位置 | 缺什么验证 |
|---|---|---|
| 阿里云云账号添加 | H5c 选云厂商 | 阿里云 OAuth 无执行命令权限，改用 RAM 子用户密钥；列实例/执行命令/查结果未实测 |
| 腾讯云云账号添加 | H5c、H5d | 腾讯云 OAuth 是否对第三方开放未查清（PRD Q7） |
| 消息频道 17 个平台 | L7、L8 | channel-hub 适配器都没连过真实平台账号 |
