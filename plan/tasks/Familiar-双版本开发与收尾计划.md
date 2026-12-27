# Familiar 双版本开发与收尾计划

2026 年 12 月 14 日 · `feat/dual-edition` · 接手基线 `fd420290` · 测试候选 `e710d7bc` · `0.6.1-beta.28`，构建号 `499203`

**交付判断**　可以交给开发人员接续和安排联调。Core 源码包和两种版本的中英文 Web 已构建，Android 只有源码。本轮按要求暂停测试，无法据此判断整条用户旅程已经跑通。没有改线上服务、推送主线或发布 OTA。

[本地测试包清单](/Users/yoligehude/Documents/dist/test-0.6.1-beta.28-e710d7bc/manifest.json) · [架构图](../../docs/architecture/team-project.html) · [接口约定](../../proto/CONTRACT.md) · [项目总览](../../ARCHITECTURE_FEATURE_LEDGER.md)

## 1　这轮产品要让谁完成什么

项目拥有者把一个文件夹变成团队项目，交给模型处理材料。接手者应能在 30 秒内读懂当前交付、找到来源会话和检视结论，再决定是否从某一版另开一条线。可写成员在项目里继续工作，只读成员查看进度，访客用可撤销的链接查阅获准分享的内容。企业版增加独立治理，本轮没有把企业治理功能加入标准版。

历史争议中影响交付的决定如下。

- 按 [12 月 12 日双版本规格](/Users/yoligehude/Downloads/familiar_20261212.md) 修订 [12 月 10 日 Team 规格](/Users/yoligehude/Downloads/_pm_deliverable_assets/Familiar-Team版-产品与开发规格-20261210.md)。共享项目中的版本和会话对项目成员共享，原 Private 标记不再隔离内容。现有提示不能替代旧数据升级验收。**完成旧数据检查前，只用合成材料试用，避免把原有目录直接开放给成员或访客。**
- 保留个人使用路径。团队项目功能默认关闭，Web 从「设置 → 团队项目」进入。项目、团队和迭代记录三项一起开启后才能发起项目任务。检视、只读分享与同步按需开启。邀请收件人须先连接同一台 Familiar，确认后当前设备的成员身份会变化。
- 把交付和检视分开。实际文件变化进入 `.familiar/iterations.jsonl`，独立检视任务进入 `.familiar/reviews/jobs.jsonl`。模型不可用时可以显示规则结论，必须明示降级。同步包入队只表示本地完成了打包并登记任务。

## 2　接手时的断点与已完成开发

下表的完成状态均指代码已提交。已构建范围见第 4 节。

| 用户任务 | 接手时的问题 | 本次落地及入口 |
|---|---|---|
| 第一次打开，试发一句 | 端上可能跳过模型失败，旧历史也可能被当成本次回复 | [Web](../../web/src/components/FirstRunGuide.tsx) 与 [Android](../../android/app/src/main/java/dev/yoli/pam/ui/FirstRunGuide.kt) 读取模型可用状态，失败可重试或主动跳过，按本轮消息标识识别回复。Android 保留无效配对反馈，失效码不再自动重试。 |
| 从空库建项目并邀请 | 过去靠脚本预建项目，邀请只发不收，难以把邀请对应到项目中的人 | [项目列表](../../web/src/pages/Projects.tsx) 支持创建和加入。[邀请流程](../../web/src/lib/teamInvite.ts) 用 Core 返回的 `member_id` 绑定项目和角色，成功才显示链接。收件人确认后刷新，加入事件通知项目页。 |
| 让模型处理真实项目文件 | 普通聊天缺少明确项目归属，项目页没有发起入口 | [项目首页](../../web/src/pages/ProjectHome.tsx) 发送 `chat.stream` 新旁聊。 [Core](../../core/src/pam/project/chat.py) 在创建和执行时核对身份与目录，限定项目内文件读取、写入、编辑，按本轮实际写入提交采集。默认使用当前聊天模型。混合转发场景需直连项目主机。 |
| 找到交付物并核对来源 | 检视已分流，列表仍可能沿用过期字段。Android 缺少团队项目页 | [迭代接口](../../core/src/pam/iteration/rpc.py) 关联独立检视结果。[Android 团队项目页](../../android/app/src/main/java/dev/yoli/pam/ui/TeamProjects.kt) 支持邀请确认、读项目、看交付物来源版本和检视结论。手机端此次没有增加交付物下载、编辑或完整重跑工作台。 |
| 检视并决定是否采信 | 云端继承值与开关显示不一致，模型坏输出可能显示零问题，取消后迟到结果可覆盖 | [检视设置](../../web/src/pages/ProjectSettings.tsx) 可选来源及恢复继承。 [任务流](../../core/src/pam/review/job_store.py) 保留第一次终态，报告区分未开始、执行、失败、取消和超时。[模型结果](../../core/src/pam/review/model_axis.py) 校验输出，避免总用量重复计数。列表取最近有效结果，报告页区分本次尝试。 |
| 换输入或模型重新执行 | 旧工作台只做分叉和预填，最新输入只改记录，任务未真正发起 | [分叉](../../core/src/pam/iteration/fork.py) 在派生目录写入所选输入，无法还原则停止。原项目在派生成功后冻结。用户在[工作台](../../web/src/pages/IterationDetail.tsx) 另行确认才发送指令，首轮可指定模型来源，回执指向新会话。 |
| 给外部人员查阅或同步 | 只读链接缺少端上管理，打包没有脱敏摘要。旧进度计算按每个字节创建对象 | [只读链接](../../web/src/pages/ProjectShareLinks.tsx) 需可供访客访问的直连站点，创建前明示分享范围，支持刷新后撤销。[同步包](../../web/src/pages/ProjectExport.tsx) 确认后入队，显示副本脱敏统计。显式或企业强制拦截优先。进度改为按字节比例计算。 |

## 3　历史证据能证明到哪里

| 证据归属 | 已记录事实 | 不能外推的结论 |
|---|---|---|
| `36c6be6a`，旧包 `498831` | [两轮 Web 验收](/Users/yoligehude/Documents/fg-verify/wave11/accept-prep/rounds/diff-r5-r6.json) 28 项判定一致。[K20 记录](/Users/yoligehude/Documents/fg-verify/wave11/device-journey/report.md) 17 步只有 2 步可信通过，另有 7 项报错、4 项判据不可信、4 项环境阻断 | 7 项中包含工具异常。后续真机记录取代了早期「全天离线」判断。没有三端同版通过证据。 |
| `3ad430d9`，旧 Core 全量 | [全量记录](/Users/yoligehude/Documents/fg-verify/wave11/merge/report.md) 13,557 通过、26 失败、5 错误、53 跳过。报告归因 30 个基线同红、1 个疑似时序问题 | 不应将旧基线问题标成已修。恢复备份、旧版本预览、历史读取相关失败需按影响复核。 |
| `e009cb57`，中间集成线 | [合流记录](/Users/yoligehude/Documents/fg-verify/wave12/merge5/report.md) Group 807 通过，企业及契约 110 通过、1 跳过，Golden 52 通过、1 跳过，Web 199 文件无失败，Android 2,295 项无失败。真实成员拒写后仍能读取 | 证明接口可区分成员，不能替代从 UI 接收邀请。[检视记录](/Users/yoligehude/Documents/fg-verify/wave12/fix-review-model/report.md) 使用固定返回的模型服务。 |
| 设备与容量 | [引导复测](/Users/yoligehude/Documents/fg-verify/wave12/fix-android-guide/report.md) 模拟器出现 4 屏，但首条真回复前人工接了引擎。[修复后容量](/Users/yoligehude/Documents/fg-verify/wave12/capacity/report.md) 干净核 160 连接、6,400 次普通 RPC 无错。[旧版混合负载](/Users/yoligehude/Documents/fg-verify/wave12/daheng/report.md) 8 端正常，24 端出现排队 | 普通请求吞吐量不能代表模型并发。旧版 [多端编排](/Users/yoligehude/Documents/fg-verify/wave12/orchestra/report.md) 也没有证明 K20 与两台模拟器在同一核上走完协作。 |

## 4　打包与恢复顺序

包内 `web-zh` 和 `web-en` 是标准版，`enterprise-web-zh` 和 `enterprise-web-en` 是企业版。四份 Web 的 `version.json` 都为 `0.6.1-beta.28 / e710d7bc`。Core 用 [原打包脚本](../../ops/package_core_src.sh) 导出 `core-src.zip`，包含 `diary` 和版本信息。`FAMILIAR_EDITION` 默认 `standard`，企业版需与 `enterprise` 对应。`android-source.zip` 是源码，不能安装。构建时 Vite 提示部分 JS 分块在压缩代码后仍超过 500 kB，此次未做性能测试。

| 顺序 | 负责端与依赖 | 具体行动与退出条件 |
|---|---|---|
| P0 · 1 | 构建，daheng 恢复后 | 固定 `e710d7bc`、`open` 档与 `499203` 构建号。执行下方 Android 构建，用原测试签名确认可覆盖安装。保留新包版本、来源提交和散列。不要用旧 APK 补位。 |
| P0 · 2 | Core 与 Web，可与 Android 构建并行 | 先以旧格式数据副本核对原 Private、撤销记录和旧索引的升级可见范围，确认原始账本未被改写。恢复 Group、企业、契约与 Core 回归。旧 [Fork 断言](../../core/tests/group/test_fork.py#L205) 仍要求最新输入保留旧文件，需要按所选输入的文件字节和摘要一起核对。保留既有失败编号与归因。 |
| P0 · 3 | 应用与模型，需要隔离 Core、合成项目、可用模型 | 从空库走引导到首发，分开统计引导步骤和系统弹窗。模型不可用要能跳过或重试。接入后让模型读取含唯一标记的文件，生成 `交付物/结果.md`。核对回执、落盘字节、账本版本与来源会话。只读和无内容变化不新增版本。禁止脚本代写交付物或人工补账。 |
| P0 · 4 | 多端，需要同版同核和可操作设备 | 按 [原场景表](/Users/yoligehude/Documents/fg-verify/wave12/MATRIX.csv) 补上真实 UI 创建、发邀请与兑换。核对 owner、write、read、访客四身份。拒写后仍可读，设备移除和登录失效分别展示。补 K20 首开、失效链接、发图、权限、断网恢复，确认访客链接撤销即时生效。 |
| P0 · 5 | 检视与分叉，依赖真实交付 | 正常样例和带已知错误样例各做一次真实检视，要求有可核对的证据。关闭云端时不得调用云模型。取消、超时与坏输出不能误报成功。分叉分别选历史和最新输入，核对原线冻结、新线文件和模型来源，确认只执行一次、结果能比较。 |
| P1 · 6 | 同步、容量与桌面，依赖前述链路 | 验证导出副本脱敏、原文不变、强制拦截、任务入队及真实收件回执。分别复跑空闲连接和带模型负载，按现有 8、24、48、96 档记录成功、超时和排队。Windows 与 macOS 单列安装和任务验收，不沿用浏览器结论。 |

在 daheng 的对应源码根目录执行以下构建命令。本轮未执行，构建成功后仍需另外验收。

```bash
cd android
./gradlew :app:assembleCnDebug -PpamProfile=open -PpamDisplayVersion=0.6.1-beta.28 -PpamBuild=499203
```

只有同一提交的结果才能合并统计。未执行、环境阻断、脚本错误和产品失败分开列，存在未解决的 P0 时暂停推广。当前授权限于本地测试版，远端发布、OTA 和主线合并另行决策。

## 5　需求来源

- `79219abf-3c6d-44ae-91bc-6f823840a2b5`，用户消息 8、366。目录共享、接手体验、回溯原始会话、独立检视和从检查点重跑。
- `d0861677-551a-4d5e-934c-4a09a9b6d31b`，用户消息 3075、3179、3310、4095、4256、4313、5884、6548。手机发图和权限、各端同版、Core 更新与 OTA 分离、双版本规格及设备范围。
- `1287d406-757d-4557-a927-b2dfaaf17476`，用户消息 484、633。完整用户旅程、首开不超过五步、设备优先。
- `79308165-f109-42f2-8f40-044fb0429131`，用户消息 1557、1598。多设备同核协作和减轻本机负载。当前接手指令已暂停测试、设备操作与 daheng 相关步骤。
