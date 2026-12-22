# 后台没授权不出卡

没人在场的时候 Familiar 做事怎么批：有长期授权照授权做，没有的不出审批卡，做到差一步交给用户。依据：原则 23、R3-21、DEC-03、DEC-10、DEC-43（改写）、DEC-47。

## 1. 发起方表（`core/src/pam/jobs/origins.py`）

一轮回合 / 一件手机任务是谁发起的，只在这里写一次。下面几处都读它，不再各自列来源：

- 模型门排队：`model_gate.turn_priority`
- 手机任务让路：`phone_tasks.background`
- 审批出不出卡：`sentinel.gate`
- 主聊天收哪些来源的卡：`sentinel.for_session` / `view`
- 运行中心的档位：`run_center`

| 档位 | 来源 |
| --- | --- |
| 当面 USER | chat、voice、feed、user、upload、artifact、inspiration |
| 交办 DELEGATED | handoff、todo（以及子任务的下限） |
| 定时 SCHEDULED | schedule、hook、workflow、workflow_done、comm；表里没有的也按这一档 |
| 后台 BACKGROUND | proactive、proactive_work、idea |

`subagent` 跟着发起它的那一轮：档位不低于交办，在不在场继承 `origins.UNATTENDED`。

## 2. 没人在场（`origins.unattended`）

以下算没人在场：

- `schedule`：目标持续推进，以及 Familiar 自建的跟进作业。
- `hook`：事件触发。
- `proactive`：主动投递。
- `proactive_work`：主动核实和动手。
- 上面这些派出去的子任务和工作流步骤：`Agent.run_turn` 把 `ctx.unattended` 设进 contextvar，子任务从中继承。

例外是用户自己建的定时任务（`tasks.created_by = user`），照常出卡，卡在建它的会话（DEC-10）。

审批闸的顺序：已拒 → 长期授权 → 同会话刚批过 → 验收规则 → **没人在场就停** → 出卡。

- 有长期授权的照授权放行（R3-21），不因为是后台就拦。
- 没有长期授权的：不建卡、不推送，审批历史留一条 `held_unattended`（audit=1）。工具回给模型 `HELD_HINT`：不要再试，也不要换工具或换说法绕过；把能做的做完，写清备好了什么、还差哪一步、用户点头后会发生什么。

## 3. 各处怎么落

- **一般工具**（发消息、MCP 要批的工具、付款等）：都经 `sentinel.gate`，按上面一条规则判。
- **主动产出**：`proactive_work` 自成一个来源，属于后台档。工具都按白名单给：
  - 核实、调研只给读的工具（另加手机，看 App 里的事）；
  - 动手只给在自己工作区新建产物的工具（DEC-47：新增可以，改删已有的要确认）；
  - 都不给装技能。
- **浏览器**：没人在场的任务不弹接管卡、不弹选文件；审批照上面的规则判。
- **手机**：
  - 后台任务到了付款 / 发送按钮，没有长期授权就不出卡。phone.task.approve 回 `decision: hold, stop: true`，手机停在这一步（备好的都留着），Core 发 phone.task.cancel 把手机让出来。结果里带 `held_at`，说清停在哪个 App 的哪个按钮。
  - 后台任务停在等批 / 等人时，用户的任务来了也让路（暂停）。这期间用户批了、答了也先不交回手机，等让完续上再接着做；续上后照旧在等。
  - App 巡视把用户在 Familiar 里点、长按、打字、摸屏也算「在用手机」（`WatchGate.userEvent`）。Familiar 自己流式出字、自动滚动不算。

## 4. 后台动用户的机器（`core/src/pam/tasking/bg_guard.py`）

这些规则在工具执行前由 `Agent._pre_block` 调 `bg_guard.check` 判。拦下的不执行、不出卡，回给模型的话和 `HELD_HINT` 一样。

- **本机和局域网（T-047）**：只管目标 loop、主动产出这类 Familiar 自己起的回合。用户自己建的定时任务不算，比如他让每晚备份到 NAS，照做。
  - 命令里带局域网或本机地址（私有 IP、`.local`、localhost），而且是写，就拦。写包括 ssh / scp / rsync / adb / mosquitto_pub，以及 curl 带 POST、PUT、DELETE 或 -d。只读的 curl、ping 放行。
  - 本机上会改东西的命令只能落在 Familiar 自己的工作区。cwd 是绝对路径或 `..`、写到工作区外，都拦。
  - device.invoke 不是只读的命令（比如 alarm.set）拦。
  - 这一轮读过网页、邮件等外部内容（`ctx.turn["external_seen"]`，在 `exec_tool` 给结果包外部标记时记）之后，用户的设备一律不动：Mac 上新建文件、手机任务都停。网页里夹带的话不算用户的话（原则 25）。
- **用户的 Mac（T-049）**：所有没人在场的回合都管，用户自己建的定时任务也算。
  - 读和新建可以：`file.write` 到 Mac 前先 `fs.read` 探一下，已经有的不覆盖。`mkdir`、`touch` 算新建。
  - 改、删已有的停下：`file.edit`、追加写、会改东西的命令、AppleScript。只读命令有白名单（`READ_CMDS`），另外会改东西的用法另列（`find -delete`、`defaults write`、`git commit`、`brew install` …）。
  - computer 的点按、输入、拖动、切窗口算占屏幕，要先问过用户（DEC-48）。截图、读屏放行。
- **「跟上你在做的事」拉进来的目标（T-053）**：goals.loop_cfg.origin = agent_history。原来写在 loop_round_handoff.md 的三条，提示词照留，现在代码也管。
  - 对外的工具不给：发消息、邮件、短信、群、手机任务、云浏览器、工作流、连接器 / MCP 的写。只读的动作（search / list / read）照常。
  - 写文件只在这个目标的工作区 `goals/<slug>/`。会改东西的命令 cwd 必须在里面，写到的地方也在里面。原项目只读：读、从外面复制进来可以。mac-solo 时 Core 就在用户的 Mac 上，同样只在工作区里。
  - 转去 Mac 节点的写入和命令每次都停下交给用户。
  - 长期「不再问」不放行：`sentinel.gate` 遇到这类目标的回合，跳过允许类的长期授权，走没人在场的停下。

## 4.1 登录口令（T-111，`core/src/pam/identity/passphrase.py`）

- 设置 › 设备 最上面一行「登录口令  已设 / 还没设」，点开设口令 / 改口令（`auth.passphrase.get` / `set`，`proto/CONTRACT.md`）。只有本人的设备能设。
- 还没设：直接设，已登录的设备不受影响。已设：网页 / Windows 输当前口令，Mac / Android 壳先弹一次系统验证（`verify.device`）；改完别的设备的令牌全部作废、要用新口令或已登录设备允许重新登录，改的这台不用。
- 进门一屏最上面也能当场设（可留空）。
- 确认码页（web 聊天页上方的确认卡、整页确认码、Android 确认码页、Mac 原生兜底页）下面有「用口令登录」：口令对了直接进，不用等别的设备允许；不对说「口令不对，还能再试 N 次」（login 401 带 `left`），锁上说「试太多次了，N 分钟后再试」（429 带 `retry_after_s`，输入框停用到时间）；「忘了口令」只给一条路：在已经登录的设备上打开 设置 › 设备 › 登录口令 改。
- 哪些情况免口令（`auto_login`、局域网是否也要凭证）由 hotfix-lan-login 那一包定，这里只用它的信号（health `auto_login`、login 401 / 503）。

## 5. 没做 / 交给别的包

- 子任务、工作流的卡回到发起它的那段对话：交给【subtask】T-024。本包只保证子任务继承「没人在场」。
- 用户自己建的定时任务（DEC-10 照常出卡）里要改 Mac 上已有的东西，现在是停下交回，没有出卡。要不要改成出卡，待用户定。
