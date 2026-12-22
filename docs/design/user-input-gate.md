# 统一收话口（user_input）

原则（UNIFY-SPEC §1）：用户本人的任何输入——打字、点卡 / 选项 / 按钮、语音、命令行、渠道消息——先变成**一条带结构化来源的用户消息**，再进同一条路：预处理（校验、打码、去重、排队、忙时处理）→ 主模型带着上下文调工具。点按钮 = 把按钮上的字当用户的话发出去，不另走一套规则，也不替用户另写一句。
代码：`core/src/pam/chat/user_input.py`。理解自然语言（是不是确认、是不是拒绝）不在这里，交给主模型。

## 1. 来源字段

存在用户消息的 `meta.input`（不碰 `meta.origin`：它记的是这一轮走哪条通道 chat / voice / idea / feed…，八处按它查历史、分档）：

```json
{"origin": "user", "via": "click", "ref": {"card": "wgt_…", "kind": "option", "index": 2}}
```

| 字段 | 取值 | 含义 |
|---|---|---|
| `origin` | `user` / `outside` | `user`＝用户本人发起；`outside`＝别人或外部内容（渠道里别人的话），永远不算「用户本人」，只当外来内容 |
| `via` | `typed` / `click` / `voice` / `cli` | 怎么发的：打字、点按钮（卡 / 选项 / 清单 / 点子 / 目标建议 / 动态页讨论）、语音、命令行 |
| `ref` | 对象，≤ 8 个字段，可空 | 点的是什么：`card`（presentation_id 或主动卡 item_id）、`kind`、`index` / `option_id` / `indices`、`idea`、`unit`、`retry` |

正文是用户和模型读取的唯一内容。主动卡、点子和选中的灵感用 `user_input.untrusted(label, text)` 包装后直接拼进正文，不再另存执行说明。

- 外部引用使用同一 id 的 `<<<外部内容 id="…">>>` / `<<<外部内容结束 id="…">>>` 标记。Web 和 Android 把完整引用默认折叠，显示来源，展开后可读全文；没有完整标记的旧正文原样显示。
- `meta.input.tainted` 根据正文是否包含完整引用重算。引用进入检索，不作为「关于你」类长期记忆材料。
- 编辑排队消息替换唯一正文；来源改为 `typed`，卡片定位保留，执行状态照常更新。删除引用就不再执行原引用内容。
- 只有主动卡、点子等需要独立结果的输入必须单独开轮。其他点击可插入当前回合。
- 点卡通用规则放在系统提示 `shared/input_actions`，点击对象以 `Input source` 结构化事实交给模型；点子执行流程在系统提示 `idea_execute`。
- 队列执行参数保存在 `hybrid_inputs.run`，不放消息 meta，不承载灵感正文。迁移时只给尚未开轮的排队消息补引用；已执行历史正文及已有隐藏运行记录保持原样。
- `credential_masked` 与 steer 的运行时说明保持原样。

## 2. 入口表

| 入口 | via | ref | 走哪 | 状态 |
|---|---|---|---|---|
| `chat.stream`（含旁聊、通知里回复、`brief.revise`、`chat.queue.to_side`） | typed | — | `take` | 已接 |
| `chat.option.select` / `chat.list.select` / `chat.image_picker.select`（普通卡） | click | card, kind, index… | `take`（不过手机分拣） | 已接 |
| `pam chat` | cli | — | `run` | 已接 |
| `pam options pick` | click | card, kind, index | `run` | 已接 |
| 群聊 `groups.user_message` | typed | — | `record`（只入库；开轮在各 Bot 的工作会话） | 已接 |
| 点子「就这么办」`ideas.do`（含目标建议接受） | click | idea, retry? | `run`（通道 `idea`） | 已接 |
| 动态页「讨论」`feed.discuss_turn` | click（命令行带话为 cli） | unit | `run`（通道 `feed`） | 已接 |
| 点主动卡主按钮 `proactive_exits._run_do` | click | card | `take`（带引用数据 tainted；忙时进排队列表，投递回合由入口撤下） | 已接（M49） |
| 手机任务卡按钮（`chat.option.select` 认 `data.phone`） | click | card, kind, index, phone{run_id, kind, ask_id}, action | `take`（和打字同一条路，过主模型）→ 主模型调 `phone.use`（`reply` / `stop`），工具以点击记录为准把动作送进任务，成功后才把卡标成已选；`phone_use.card_choice` 已删 | 已接（M49） |
| 手机 / 浏览器任务在跑时打字 | typed | — | 和平时一样交主模型，由它看在途任务清单转话（`task_steer.py`） | 已接（M46） |
| 主动卡拒绝类按钮 `proactive_exits.act` | — | — | 直接改状态（不是对 Familiar 说的话，不开回合） | 保留 |
| 审批卡按钮 `approval.decide`（M65） | click | approval_id, decision, scope?, lifetime?, keep?, body?, by | 不需要模型的校验后 `take`（`steer=False`，卡的选项文字作正文，规则见系统提示，决定已执行，不再调用审批工具）→ 主模型说明结果；会话有待批的卡时这句话（打字或点）标成并入当前这一轮，不看 `reply.busy_send`；主模型那一轮没成，卡仍是待批、可再点。「不用了」（`dismiss`）只收起留着的卡，不开回合 | 已接 |
| 登录请求 `access.decide` | — | — | 系统授权，按 UNIFY-SPEC §2 保留 | 保留 |
| 浏览器窗口插话 `browser_task.steer` | browser_steer | browser_task | `take`（`steer=False`）→ 主模型读取来源里的窗口 id，用 `browser.browse(task_id)` 接着做；窗口还在干活时由 `browse` 送进它的指令队列 | 已接 |
| 浏览器接管时输入法上屏 `browser_task.input_text` | — | — | 直接插到页面焦点处（用户握着控制权时的按键，不是对 Familiar 说的话） | 保留 |

`run` 与 `take` 共用入队流程；区别只在 `run` 按消息编号等待结果。忙时等待，不提前返回 queued。排队开轮参数通过 `run` 字典持久化，不再使用单独的 `turn` 参数。

## 3. 预处理顺序（固定）

1. **校验**：正文 ≤ 60000 字（`text_too_long`），文字和附件不能都没有（`bad_request`）。
2. **打码**：密码 / 验证码换成占位，`meta.credential_masked` 记类别。`scrub` 可被更早的入口调（旁聊标题、转云端之前），再进 `prepare` 是幂等的。
3. **盖来源章**：`meta.input`，按正文的外部引用重算 `tainted`。
4. **去重**：端上带的 `client_message_id` 已收过，原样回执 + `duplicate:true`。
5. **混合路由**（`route_hybrid`，只有 `chat.stream` 调，在斜杠命令、引用检查之前）：会话归云端 / 别的 Familiar，转过去。
6. **忙时处理**：主动投递回合在跑 → 先撤下；别的回合在跑或准备重启 → 按 `busy_mode`（`mode` 参数，缺省取设置 `reply.busy_send`）：`queue` 排队列表（默认）/ `steer` 标成待并入，下一个模型步之前交给正在跑的这一轮（不能并入的降成排队）/ `interrupt` 排到最前并停掉这一轮；闲着 → 马上开轮。回执带 `delivery`（`start` / `queue` / `steer` / `interrupt`），见 chat-queue.md「并入当前这一轮」。
7. **入库**：`queue_input`（同时做 key 换代号），回执之前同步落盘。
8. **开轮**：`kick`（`take`，回执立刻返回）或等这一轮跑完返回回合（`run`，语音 / 命令行 / 点子用；忙时返回 `{status:"queued"}`，这一句已入库排着；并进了正在跑的这一轮返回 `{status:"steered_into_turn"}`）。名单内斜杠命令不入库，直接执行。

函数：`take`（回执）、`run`（等回合）、`record`（只入库，群聊）、`prepare`（纯预处理，不碰库）。

## 4. 别的任务怎么接

- 回复理解（R1）、手机任务（R2）、选项预过滤（R3）要「用户说了一句话」就调 `user_input.take(app, sid, text, via=…, ref=…, busy_mode=…)`，不要自己 `run_turn` / `add_message`。
- 看「这条是不是用户本人发的」用 `user_input.of(meta)` / `user_input.is_user(src)`；工具里用 `tools.user_driven(ctx)`；不要再读 `meta.origin ∈ (chat, voice)` 或旧点击字段来判点还是打。
- 新增入口：选一个 `via`，没有合适的先加到 `VIAS` 并改本文和 `proto/CONTRACT.md`。

## 5. 已知缺口

- 点击类入口（卡片、语音、命令行）不过混合路由（会话归云端时点卡仍落本机），要先让云端 `chat.stream` 接 `via` / `ref`。
- `meta.origin ∈ (chat, voice)` 的历史查询（`forget`、`loops`、`work_graph`、`history_loop`、`phone_pay`）仍按通道取用户消息，点子 / 动态页的点击文字不在其中；要改成读 `meta.input` 需要 SQL 与回填一起改。
- `ideas.do` 在准备重启（drain）时只入库排着，之后由队列按默认通道开轮。
