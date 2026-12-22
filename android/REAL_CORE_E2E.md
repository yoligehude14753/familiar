# Android 连真 Core 端到端（R21 第 1–5 条 + 审批 + 节点）

2026-10-28 16:15–17:13，Android 模拟器 `Medium_Phone_API_36.1`（API 36）装 `app/build/outputs/apk/debug/app-debug.apk`，登录 `<LAN_IP>:18841`。
Core：本机 `uv run pam serve --host 127.0.0.1 --port 18841`，临时 `PAM_HOME`（`mktemp -d /tmp/pam-android-XXXX`，测完已删），默认 config，模型全部走 主服务器 Qwen3.8-Flash（`127.0.0.1:18792` 隧道）。
截图在 `screenshots/real-core/`。adb 打不了中文，所以测试消息都用英文。

| # | 项 | 结果 | 截图 |
|---|---|---|---|
| 1 | 对话：流式、旁聊、停止 | 通过（停止后的显示见下文「Core 侧问题 B」） | 00-login、01a–01e |
| 2 | 定时任务：聊天里建 daily → 追踪区「立即运行」→ 结果进主聊天 → 运行记录定位 | 通过 | 02a–02f |
| 3 | 点子：CLI 生成 → App 可见（四维分数、依据）→「做」进会话有回复 | 通过（生成要绕过 Core 侧问题 A；修了 bug 1） | 03a–03d、07a |
| 4 | 动态：写 feed 指令 → 生成 → edition → Discuss 带上下文 | 通过（修了 bug 2） | 04a–04h、07b |
| 5 | 审批：发测试邮件 → 审批卡 + 通知 → 改写正文后允许 → outbox 是改写后的正文、未真发 | 通过 | 05b–05e |
| 6 | 节点：问手机电量 → device.invoke 往返 | 通过 | 06a |

## 逐条记录

1. **对话。** 主聊天发消息后有流式光标（01a），完整回复和「翻记忆」工具卡见 01b。旁聊用抽屉里的「＋ 新旁聊」开（01c）。在一个会跑多步工具的旁聊里点了停止（01d）：Core 在第 4 次 `pam.exec` 后停下，没有再调模型。
2. **定时任务。** 主聊天里让 agent 建 `morning-brief`，它调了 `cron.add`，`pam tasks list` 能看到 `daily@08:00`（02a）。目标页追踪区显示这个任务（02b），点「立即运行」2.0 s 成功（02c/02d）。结果作为「定时任务结果」消息进了主聊天，运行记录列表里点「查看消息」会跳到主聊天并高亮那条（02e/02f）。
3. **点子。** `pam ideas generate` 生成 3 条，每条都有 composite 分、R/N/F/V 四维分和依据。App 点子页能看到它们（03a）。点「做」会开一个点子会话，模型有回复：TCP 那条用完了 12 步工具上限才停（03c），海洋诗那条正常交付了诗和产物卡（03d）。
4. **动态。** Android 没有编辑 feed 指令的地方（只有 Web 有 `feed.prompt.update` 入口），所以在 App 聊天里让 agent 调 `feed.prompt_update` 写入指令，`feed.prompt.get` 确认已写入（04b）。在动态页点「生成一期」后出现「临时 · 2026-10-28」这一期，5 条 unit（04d）。点 Koog 那条的 Discuss，会进入 `kind=feed` 的会话，`units.discuss_count` +1，回复讲的就是 Koog（04g/04h）。04d 截图之后列表重排过一次，所以第一次点到的是 Jetpack Compose 那条（04e/04f）。查过代码，unit 和按钮的对应关系没有问题。
5. **审批。** 主聊天里让 agent 发邮件给 test@example.com，App 弹出高优先级通知「需要你批准：发送消息」（channel=approvals，带 2 个操作按钮，05b），聊天里出现审批卡（05c）。点「改写」把正文改成 `EDITED body from Android approval.`，卡片显示「已改写」，按钮变成「按改写后允许」（05d）。允许后 `pam outbox` 显示 `queued -> test@example.com [Hello] EDITED body from Android approval.`，outbox 表 status 是 `queued`，没有真发。approvals 表里 `payload` 还是原文，这符合预期：改写后的正文只进 outbox。
6. **节点。** agent 先调 `device.list` 再调 `device.invoke`，Android 节点返回 `{"level":100,"charging":false,"plugged":"none","power_save":false,"temperature_c":25.0}`，和 `dumpsys battery` 一致（06a）。

## 修了的 Android bug

1. **回复里漏出原样的 `[[widget:wgt_…]]`。** Core 发的 embed token 格式是 `[[widget:<id>]]`（`core/src/pam/chat/presentations.py:17` TOKEN），但 Android 剥 token 的正则只认 `[[wgt_…]]`。
   修复：`app/src/main/java/dev/yoli/pam/ui/Markdown.kt:52`，正则改成也认 `widget:` / `hatch_widget:` 前缀。复测截图 07a：正文只剩「也存成了产物卡片，随时可取：」，下方是卡片。
2. **Discuss / 点子「做」打开的新会话，标题一直是「旁聊」。** `openSession` 只在本地 sessions 列表里找标题，而 Core 刚建的会话还不在这个列表里。
   修复：`app/src/main/java/dev/yoli/pam/ui/ChatViewModel.kt:172` 起，找不到时拉一次 `sessions.list` 再补标题。复测截图 07b：标题栏显示「讨论：Jetpack Compose August 2026 re」。

修完后用 `./gradlew :app:assembleDebug :app:testDebugUnitTest` 编译，单元测试通过，用 `adb install -r` 覆盖安装后复测。注意：同一时间有别的会话在 android/ 里加 i18n（`L.kt`、`values-en/strings.xml` 等），这次编出的 APK 里也带着那些改动。

## Core 侧问题（未改，按任务约定不动 core/）

- **A. Ideas 生成稳定失败：`ideas/plan 输出不符合 schema：$.briefs: 缺少必填字段`。** 模型实际返回的 JSON 是完整的。问题出在 `core/src/pam/model/llm.py:150` 的 `MetaFilter`（第 455 行按 `strip_meta_preamble` 启用）：它把 json_schema 结构化输出也当聊天回复过滤，把开头带第一人称英文的片段（比如 brief 里引用的用户原话 "…tell me the date. Just create it…"）当元叙述删了，剩下的半截 JSON 解析出来只有一个 brief 对象。连续 7 次失败。绕法：临时把 PAM_HOME 的 `strip_meta_preamble` 设成 false 跑一次 `pam ideas generate`，跑完马上改回 true（`pam serve` 不受影响）。建议对带 `response_format` 或 tools 的调用不过 MetaFilter。
- **B. 停止后，这一轮的工具卡全部消失。** `core/src/pam/entry/rpc.py:174-181` 的 `chat.history` 把工具调用挂到后面第一条有文本的助手消息上。被 cancel 的一轮没有带文本的助手消息，所以挂不上，被丢掉了。App 用 history 合并后，这一轮只剩用户消息（01e）。
- **C.** CONTRACT 写的 discuss 会话 `kind` 是 `discuss`，Core 实际建的是 `feed`，所以 Android 抽屉里显示的是 kind 原文 "feed"，没有映射成「动态讨论」。

## 测试中遇到的其他情况

- **ANR 一次（05x）。** 发生在 16:57。同一时刻 system_server 也报了 watchdog「Blocked in handler on ui thread for 15s」，宿主机 load average 约 19。判断是宿主机过载，不是 App 卡住。没拿到 App 主线程堆栈（非 root，anr 文件里没有 trace）。
- 04x：有一次抽屉把「主聊天」标成了当前会话，实际在点子会话里。之后没复现，原因未确认。
- 改写审批正文时按返回键会退出 Activity，改写内容丢失（`rememberSaveable` 不跨 finish）。这是系统行为，不算 bug。
- 点子「做」执行 TCP 那条时用完了 12 步上限（模型反复调 `pam.exec` 数字数），属于模型行为。
