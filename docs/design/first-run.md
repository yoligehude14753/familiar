# 首次打开体验（first-run）

目标：「用户进入 app 应该是非常丝滑的体验，而不能是有任何长时间的等待，等待都要拉到后台去」。

硬标准：前台任何一步等待超过 2 秒就改成后台或可跳过；已有服务器的用户点开到能发第一条消息 ≤15 秒（全跳过 ≤5 秒），首字 ≤3 秒；引导最多一屏；四端分别量、分别达标。改前时间线与逐步秒数在 内部规格文档（未随仓库发布）。

## 1. 先进聊天，手续后补（Web / Android / macOS / Windows 共用的页面）

- 会话没建好时不再整屏遮罩：400 ms 宽限后给能打字的聊天页（`web/src/components/PreChat.tsx`），连接状态 / 6 位确认码放在输入框上方，先打的话连上后自动发出（`lib/firstSend.ts`）。
- 确认码等批准走长轮询（`POST /v1/auth/login_poll` 带 `wait_s`，最多 25 s，`proto/CONTRACT.md`）：别的设备一点「允许」这边马上进。
- 能力告知并进称呼那一屏（`hello_ok.naming_asked` / `/v1/health`）。
- 首屏「正在做的事」：`home.first_screen.doing` 让第一期动态在后台开写，写好前几条标题列在聊天页里。

## 2. 后台活让着用户（Core）

实测：第一期动态在后台写的时候，第一句话的首字 31.9 s（不写时 4.8 s）。原因是同一块 GPU 上两路请求抢预填。

- `pipeline.Workflow(polite=True)`：每个模型步骤开始前，有用户看得见的回合在跑（`Agent.user_turn_active`，定时 / 主动 / 投递这类安静回合不算）就等；步骤进行中用户开口，就取消这一步，等回合结束后重做。最多累计让 600 s，之后照常跑，后台活不会永远饿着。
- 目前只有动态（`feed._generate_one`）用 polite，其余流水线行为不变。
- 复测（备用服务器 本机 Qwen，临时 Core + `e2e/first_run/llm_tap.py` 记录每个模型请求的起止）：带 `--feed`、polite 关时用户这一轮和动态步骤重叠，首字 7.0 s；polite 开时动态步骤都排在这一轮之后，首字 3.9 s，和后台没活时（3.9 s）一样。

## 3. 首字慢的另一半：每轮都把 2 万 token 从头读一遍（已按下面的根治办法改掉，见 prompt-prefix.md；以下是当时的测量）

`llm_tap.py` 核对到：第一轮 prompt 约 2.0 万 token（系统提示约 1.2 万、工具定义约 0.8 万）。本机推理服务的前缀缓存按约 1.6 万 token 一段复用（混合注意力模型只在段边界存状态）。而系统提示前部有随每轮变化的内容：

- 灵感库「还没装的」那一行（Core 刚起、目录还没算好时没有）；
- 记忆预取结果（「这轮不用预取」/「无命中」/ 命中条目随用户这句话变）；
- 时间标签示例（精确到分钟）；
- 回合指令（如 recollection_reminder，按这句话是否实质性加）。

这些都在第一个 1.6 万 token 边界之前，所以每一轮的缓存命中都是 0：首字时间基本等于整段预填时间，空闲时约 3–4 s，GPU 被别的会话占着时 10 s 以上。

试过在端连上时用 `max_tokens=1` 预热同一前缀：因为系统提示随这句话变，预热和真实请求从第 3 千 token 左右就分叉，命中仍是 0。四轮交替 A/B 也看不出差别，所以没有保留。

根治办法：把随轮变化的块（记忆预取、回合指令、时间示例）挪到工具定义之后，例如本轮用户消息前的一条附加消息，让「系统提示 + 工具」整段跨轮稳定。这样每轮只需预填新增部分。这改的是 Core 拼 prompt 的结构。现状：系统提示只含长期不变的块，每轮都变的内容进本轮上下文（`turn/turn_prompt.py` 的系统提示函数注释、`docs/design/prompt-prefix.md`）。

## 4. 每端不再困在某一页

### Windows

出厂入口是线上 Core，新用户打开就停在「在你的其他设备上确认」，没有出口。

- 确认卡和「暂时连不上」那一行多一个「换一个入口」，经壳桥 `firstopen.show` 回到包内分流页（`app://familiar`）。已经有会话时壳拒绝（`has_session`）。
- 分流页记进 `entry.json`，下次打开仍在分流页，直到登上任何入口（`windows/src/entry.ts startUrl`）。
- 分流页在壳里能用：
  - 填入口地址交给壳（`firstopen.entry`）。壳先探 `<入口>/v1/health`：https 5 s、其余 3 s，网络不通就当场返回 `unreachable`，页面说明原因，不换过去干等。
  - 配对完成后交给壳换到会话入口（`firstopen.done`）。
  - 壳带本机核时，「我没有服务器」多一个「在这台电脑上运行」（`localcore.install`）。装的几分钟可以离开这一页，装好壳自己换过去。

### macOS

- 填错入口：以前要等约 15 秒，而且回不去。现在先乐观地连，同时探 `/v1/health`（https 5 s、其余 3 s）。探不通、且这次还没连上过任何 Core 时，退回分流页的填地址页，带着原地址和一句原因（`AppState.returnToFirstOpen`、`Store.firstOpenPending`）。
- 原生连接页 / 确认码页：分流页填的入口还没连上过时，多一个「换一个入口」（fallback.html `{action: firstopen}`）。
- 把 Familiar 装到服务器的那几分钟可以离开安装页：
  - 选择页顶上有一行进度，点了回来；
  - 装完（或卡在要密码、出错）自动切回；App 不在前台时发系统通知。
  - 目前只覆盖首次打开流程；设置里的同一流程仍是整页。

### Android

冷启动与配对由 perm-zero / portrait-deep 负责，本文件只记测量。

## 5. 测量工具（`e2e/first_run/`）

| 脚本 | 用途 |
|---|---|
| `core_tmp.sh up/down <名字> <端口>` | 空库临时 Core。`FR_REPO` 换仓库副本，`FR_LLM` 换模型地址 |
| `turn_probe.mjs <入口> [--feed] [--wait=N]` | 连上后发一句，打印首字等时刻 |
| `llm_tap.py <端口>` | 夹在 Core 和模型服务之间，记每个请求的 system / tools 摘要、`cached_tokens`、耗时。`TAP_DUMP` 另存 system 原文 |
| `web_timing.mjs` / `run_web.sh` | 网页首次打开逐步时刻 |
