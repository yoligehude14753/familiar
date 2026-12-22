# 聊天里的手机任务卡

Familiar 用手机办事时，聊天里原来只有一行「正在处理…」，看不出它在做什么。现在一件手机任务在聊天里只有一张卡，原地更新，卡面沿用 Mika 的胶囊里的任务卡（出处与改动见 `third_party/mika/phone-card.md`）。建立在每步进展（`docs/design/phone-speed.md`）和排队 / 提问 / 交给用户 / 停止（`docs/design/phone-tasks.md`）之上。

## 卡面

- **标题**：这件事，「美团 · 复购桶装水」。模型调 `phone.use run` 时给 `title`（6–12 字）；没给从 `goal` 里截一段，前面拼前台 App 名。
- **副标题**：状态 + 用时。进行中 / 等你选 / 等你批 / 要你来 / 排队中 · 第 N 个 / 正在停下 / 已完成 / 没做成。
- **小画面**：左边一块手机比例的后台屏最新一帧，点开放大。没帧时是占位（手机图标 +「打开中…」），不留白。排队和结束时不显示。
- **步骤**：每步一句人话，取操作器这一步的 thought（「看到了什么、为什么这么做」），去掉元素编号和坐标；没有 thought 用动作的说法，每步最多 80 字（Core plain()，进度里自带的 line 也一样截）。收着时只显示最后 3 步、每步最多 2 行，和小画面差不多高，当前一步带闪动的点。更早的点「前面还有 N 步」展开，不到 3 步但有一步被截时出「展开」。展开后步骤栏限高（web 144px、Android 144dp），在卡里滚，卡不再变长。停在最底时新步骤会跟着滚到底，往上翻着看时不会被拽回去。「收起」回到收着。
- **放大看画面**：点小画面打开。画面按自己的宽高比缩放（横屏也照实），旁边（窄屏在下面）是全部步骤，任务在走时会跟着更新。web 挂在页面最外层，Esc、右上角关闭钮、点画面或画面外都能关，焦点圈在里面，关了回到原处。Android 是全屏 Dialog，返回键、点画面或画面外关，在步骤栏里点按和滑动不会关掉它。
- **长说明**：问题、要你做什么、结果先显示 3 行，放不下才出「展开」。
- **按状态的那一块**：
  - 等你选：问题 + 选项按钮，点一下就答。
  - 等你批：审批卡嵌在任务卡里（商品、金额、店铺、收货地址等 Core 给的字段），批准 / 拒绝走原来的审批。聊天里不再另出一张审批卡。
  - 要你来：要你做什么（输验证码、扫脸……）；那一页已挪到主屏时，Android 上「我来处理」直接把 Familiar 退到后台露出那一页。「好了」交还给 Familiar。
  - 排队中：前面是哪个对话、在做什么，「先做这件 / 排队等 / 不做了」三个按钮。
  - 结束：收成一行结果（做完的回答 / 没做成的原因），「查看过程」展开全部步骤。
- 右上角「停止」：进行中、等你选 / 批 / 来的时候都有，排队中用「不做了」。

## 数据怎么走

- Core `phone_card.view(app, run)` 出卡片数据（平铺：`run_id, title, app, state, started_ms, ended_ms?, steps[{n,text,ts_ms,kind?}], frame_ts?, question?, options?, option_card?, card_options?, reason?, foreground?, approval_id?, label?, position?, ahead?, line?, outcome?`）。
- 状态一变（走了一步、要你选 / 批 / 来、排上了、结束了、来了新帧），随 `delta.tool_progress` 的 `phone` 字段推给发起这次 `phone.use` 的工具卡（只推在线端）。工具结束时卡片进 tool 消息 meta，`chat.history` 带出；任务还在的换成此刻的样子。结束时落工作区 `phone/<run_id>/card.json`，留作排查（哪块屏上做、结束时有没有挪回主屏）；重开页面、Core 重启后「查看过程」从 tool 消息 meta 里的卡展开。
- 同一件任务模型可能多次调 `phone.use`（run → reply → reply），端上只在最新那次调用上画卡，前面几次不画；这件任务的选项卡、审批卡被卡片吸收，不另外显示。
- 选项按钮走原来的 `chat.option.select`（同一张选项卡），审批按钮走原来的 `approval.decide`。

## 小画面：每步一帧，有人看时连着传

- 卡片在屏上（web 卡在视口里且页面可见，不要求窗口有焦点；Android 页面 RESUMED）时每 8 秒调一次 `phone.tasks.watch`，过了 20 秒没续就当没人看。
- 有人看时手机报进展的回包带 `frame:true`，手机每 1.5 秒取一帧后台屏（短边 360、JPEG 质量 60），和上一帧一样就不传（每 8 轮补一次），经 `phone.task.frame` 上传；回包 `watch:false` 就停。
- 没人看时按 policy `tools.phone_frames`：Wi-Fi 每步传一帧，按流量计费只在第一步、最后一步、等用户时传（Core 只留最新一帧）；截图模式每步交给模型的截图 Core 直接当画面。没画面时卡上写原因（`frame_note`），画面落后不止一步时角上写「N 步前」（详见 `phone-speed.md`「缩略图跟着步骤走」）。
- 端上看到 `frame_ts` 变了才调 `phone.tasks.frame` 取图。帧只在 Core 内存里，不落库。

## 还没做

- 订单卡的「时效」（预计送达）：卡上照付款卡的 `fields` 逐行画，时效由 pay-once 分支的 `phone_pay.card_args` 给出；本分支的 Core 还没有这一项，要等 pay-once 合入。
- 没在真机上看过：卡片的实时帧、「我来处理」把那一页露出来、手机端传帧的耗电和流量。

## 转给任务的话（task_steer，M46）

手机任务在途时，用户在聊天里发的话照常交主模型；主模型看在途任务清单，要转给这件就调 `phone.use reply`（经 `phone_use.steer_in` 进收件箱，操作器下一次调模型就带着，`steer_block` 以最新这句为准），要停就调 `phone.use stop`，不是给任务的就当普通聊天。卡上在当时那一步后面插一行 `kind:"steer"`（带 `as`、`state`，字由端上按状态写）；消息 meta 记 `steer:{target:{kind:"phone", id}, as, state}`；任务被停时没交出去的话作废（`cancelled`）。`phone.use` 的结果带 `steered_from_chat` 和 `steered_note`，模型不再另开一件重做。
