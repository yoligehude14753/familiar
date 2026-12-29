import type { PhoneCardData } from './phoneCard'
// 按 proto/CONTRACT.md 的数据形状；可选字段多是因为 Core 可能尚未全部填充
import type { ModelSource, PaidAsk } from './modelSource'
import type { GoalLoop } from './goalLoop'
import type { Reasoning } from './trace'
import type { ConnectorIssue } from './connectorIssue'
export type Role = 'user' | 'assistant' | 'system' | 'tool'

/** 服务端附在用户消息 / 排队项上的发言人（Participant 访客消息才有；字段是服务端落库值，不是客户端 meta） */
export interface MessageSender {
  role: 'participant'
  participant_id: string
  display_name: string
}

export interface Presentation {
  presentation_id?: string
  kind: 'idea' | 'option' | 'file' | 'letter' | 'generic_list' | 'external_link' | 'browser_task' | string
  data: any
  /** Core 声明的「…」菜单（lib/cardMenu.parseMenu 读）；没有这个字段 = 旧 Core */
  menu?: unknown
  state?: { selectedText?: string; selectedIndex?: number; selectedOptionId?: string; selectedAt?: number; openedAt?: number; lastOpenedAt?: number; lastOpenFailedAt?: number; lastOpenOk?: boolean } | null
}

export interface ToolCall {
  tool_call_id: string
  name: string
  args?: any
  status: 'running' | 'ok' | 'error' | 'denied' | 'cancelled' | string // cancelled：没跑完就被停下
  summary?: string
  web?: { kind: 'search' | 'open' | 'find'; query?: string; sources?: { title?: string; url: string }[]; url?: string; title?: string; error?: string } // 联网步骤（CONTRACT「联网步骤」）；sources = 搜索完成后的来源清单
  doing?: string // 命令类工具在哪台设备上跑什么、第几次（delta.tool_started.doing，Core 已按语言写好）
  phone?: PhoneCardData // phone.use：手机任务卡此刻的样子（delta.tool_progress / tool_completed 的 phone，CONTRACT「手机任务卡」）
  started_at?: number // 前端用 delta 事件 ts_ms 记录，算耗时
  ended_at?: number
  label?: string // Core 写好的一行人话摘要（开始时进行时、完成和历史里完成时，CONTRACT「思考过程与步骤」）
  step?: number // 第几步（从 0 起），和 reasoning[].step 对得上
}

/** 给在途的一轮 / 任务说话的状态（CONTRACT chat.steer.updated）：target 缺省 = 没并进去（rejected） */
export type SteerState = 'queued' | 'delivered' | 'queued_for_next_turn' | 'cancelled' | 'rejected'
export interface Steer { target?: { kind: 'turn' | 'phone' | 'browser' | 'subagent'; id: string }; as?: 'steer' | 'stop'; state: SteerState }

export interface Message {
  forked?: boolean // session.fork 从来源会话复制来的（sidechat S-13）
  /** 清空对话（chat.clear）之前的消息；kept = 清空前还没办完的事，清空后照样排在最上面 */
  cleared?: boolean
  kept?: boolean
  message_id: string
  role: Role
  text: string
  presentations: Presentation[]
  created_at: string | number
  task_id?: string | null
  task_title?: string | null // 定时任务结果消息：任务现在的名字（任务删了为 null）
  run_id?: string | null
  /** 目标推进时发来的消息（chat.history）：是哪个目标，标题是现在的；目标删了 title 为 null、gone 为 true */
  /** Familiar 自己发起的消息顶上的标签（Core msg_label.py）：文字由 Core 按语言拼好，端上只管画和点 */
  label?: MsgLabel | null
  tools?: ToolCall[]
  reasoning?: Reasoning[] // 模型的思考（stream.frame 的 reasoning:<id> 通道 / chat.history），只给人看（lib/trace）
  streaming?: boolean
  /** 这一步正文已写完（message_done status=tool_calls）、工具还在跑：活动行看它，不出流式光标；只在本地，chat.history 不带（lib/toolStep） */
  stepping?: boolean
  bot?: { title?: string; preview?: string }
  bot_id?: string // 群聊里发这条的 Bot（chat.history / delta.message_start.meta.bot_id，CONTRACT 群聊）
  source?: 'proactive' | 'task' | null // 主动推送 / 定时任务结果（只用于断开分组，不加标签）
  status?: 'interrupted' | 'failed' | null // 被停下 / 出错留下的半截（chat-messages 画说明）
  fail_reason?: string // 模型调用失败时 Core 给的说明（delta.turn_done.error_message），只在本次会话里有
  fail_detail?: string // 原始错误，收在「详情」里
  model_source?: ModelSource // 实际答这条的模型来源（delta.message_done / chat.history，lib/modelSource）
  paid_ask?: PaidAsk // 主力不可用、被拦在付费来源前：失败说明（或后台提示消息）旁给「换 / 不换」
  /** 用户消息上：这一轮模型调用失败的说明和「换 / 不换」（chat.history，刷新后照样挂出来，lib/modelSource turnErrorRestore） */
  turn_error?: { kind?: string | null; message?: string | null; detail?: string | null; paid_ask?: unknown }
  inspiration_ids?: string[]
  error?: string
  /** 本端发出时生成的 client_message_id（CONTRACT chat.stream）：ack 丢了重发同一个，Core 去重；推送 / 重拉按它认领本地气泡，不按文字 */
  cmid?: string
  /** 失败气泡 / 本地重发要原样带回首屏专用触发的身份（尤其年报一元入口），不能丢成普通消息 */
  first_screen_id?: string
  steer?: Steer // 这句话被并进正在跑的这一轮（target.kind=turn）或转给了在途手机 / 浏览器任务（chat.history / delta.message_start / chat.steer.updated），下面按状态写小字
  no_resend?: boolean // 发送失败且重发也没用（正文超长）：气泡下只显示 error，不接「重发」
  key?: string // 前端稳定 key：乐观消息换成 Core id 后不重挂载
  // 心情与引用（B:react-ui / B:react-core）：reactions 每方最多一个；reply_to 只认对象（旧 Core 的字符串是本轮对应的用户消息，不是引用）
  reactions?: Reaction[]
  reaction_summary?: ReactionSummary // Core 算好的每方表情和落地动画色组（CONTRACT messages.react）
  reply_to?: string | { message_id?: string; role?: string; excerpt?: string; text?: string; missing?: boolean; deleted?: boolean; presentation_id?: string; kind?: string } | null
  quote?: { message_id: string | null; role: 'user' | 'assistant' | null; text: string; presentation_id?: string } // 本地发出时的引用（乐观）；presentation_id = 引用的是那条消息上的一张卡
  reactLive?: number // 本地：实时到达的心情时间戳，只用于播落地动画
  // 用户附件（chat-composer §2.19）：chat.history 的 attachments；url 是 /v1/files/<file_id>
  attachments?: { file_id: string; name: string; mime: string; size: number; kind: 'image' | 'file'; url: string; width?: number; height?: number
    /** media-file-packages MF-10：类型分组、页数、预览页、缩略图、zip 条目数 */
    ext?: string; type?: string; mtime?: number; pages?: number; page_unit?: string; preview_url?: string; thumb_url?: string; files?: number }[]
  // 跨会话通信（session_comm，CONTRACT「跨会话通信」）：别的会话送来的用户消息带 origin 和 meta.comm
  origin?: string
  meta?: { comm?: { delivery_id?: string; from_session?: string; from_title?: string; from_address?: string; hop?: number; summary?: string; idle_of?: string } }
  /** 服务端给的发言人（Participant 访客消息才有；普通消息不带这个字段） */
  sender?: MessageSender
}
export type ReactionTone = 'red' | 'yellow' | 'blue' | 'accent'
export interface ReactionSummary { user: string | null; assistant: string | null }
export interface Reaction { by: 'user' | 'assistant'; emoji: string; tone?: ReactionTone | null }

export interface Session {
  session_id: string; title: string; kind: string; updated_at: string | number
  // 会话管理（sessions-rpc，proto/CONTRACT.md sessions.list）；数组顺序就是显示顺序（主聊天、置顶、最近更新）
  status?: 'idle' | 'working' | 'needs_approval'; background?: number; is_primary?: boolean; is_thread?: boolean; snippet?: string; created_at?: number
  archived?: boolean; pinned?: boolean; unread_count?: number
  // sidechat：parent_id、listed（是否在默认列表）、forked_from（分叉来源，分隔行用）
  parent_id?: string | null; listed?: boolean; forked_from?: { session_id: string; title: string; main: boolean }
}

export interface FeedUnit {
  unit_id: string; title: string; body: string; summary: string; source_names: string[]; points?: string[]; tags?: string[]; layer?: 'card' | 'body'; beat?: string; stake_type?: string; act_by?: string | null
  deletable?: boolean // 新 Core 恒为 true（有 feed.unit.delete）；老 Core 不带，端上不出删除
  sources: { title: string; url: string }[]; why_did_i_see_this?: string; verify_hint?: string
  reaction?: string | null; seen?: boolean // 任意一个表情（旧 Core 可能给 like/love/dislike，见 feedEmoji）
  origin?: 'generated' | 'harvest' | 'gen' | 'idea' | 'output' | string; attachment?: FeedAttachment | null // harvest = 无限流搜集卡（body 是导语）；gen = 无限流 AI 生成卡；output = 做好的结果同步来的
  card?: FeedOutputCard | null
}
/** 做好的结果同步到动态的那条对应的聊天卡（docs/design/cards.md）：打开全文看 artifact_id，回到对话跳 session_id + message_id */
export interface FeedOutputCard {
  kind: 'letter' | 'file' | string; presentation_id?: string | null; artifact_id: string
  source: 'chat' | 'task' | 'goal_loop' | 'proactive' | string; session_id?: string | null; message_id?: string | null; main: boolean
}
/** 搜集卡附件：image 漫画 / 每日图（点开看大图）；video 只有 B 站；hero 新闻头图 */
export interface FeedAttachment {
  kind: 'image' | 'video' | 'hero' | string; src?: string; full?: string; alt?: string; license?: string; author?: string; downloadable?: boolean
  provider?: 'bilibili' | string; bvid?: string; cover?: string; duration?: number; vertical?: boolean
  // kind=chart（数据卡）：每个点 Core 已核对过原文
  type?: 'line' | 'bar'; x_label?: string; y_label?: string; unit?: string; series?: { name: string; points: { x: string; y: number }[] }[]
}
/** feed.list 的 days：Core 按日期倒序分好组，同一天的几期合成一组 */
export interface FeedDay { day: string; edition_ids: string[] }
export interface Edition { edition_id: string; kind: string; day: string; units: FeedUnit[]; status?: string }

export interface Idea {
  catalog_id?: string | null; catalog_version?: string | null
  // ideas.list（specs/ideas-cards.md K1）：数组顺序即显示顺序；section=hero 的不画分区标题
  idea_id: string; icon?: string; title: string; summary?: string
  labels?: { source?: 'chat' | 'goal' | 'feed' | 'web' | null; date?: string }
  build_status?: 'not_started' | 'in_progress' | 'complete' | 'failed' | string
  section?: 'hero' | 'shopping' | 'productivity' | 'finance' | 'health_fitness' | 'relationships' | 'more' | string
}
export type IdeaBuildStatus = 'not_started' | 'in_progress' | 'complete' | 'failed'
/** ideas.get（CONTRACT.md）：点子详情，不含执行指令、契约、分数、lane */
export interface IdeaDetailData {
  catalog_id?: string | null; catalog_version?: string | null
  idea_id: string; title: string; summary: string; rationale: string; icon: string; category_label: string; date_label: string
  build_summary: string; outcome: string; items: { title: string; summary: string }[]; prerequisite_notes: string
  data_connections: { source: string; why: string; status: 'available' | 'not_connected' | string }[]
  goal: { goal_id: string; title: string } | null
  status: 'active' | 'done' | 'dismissed' | 'retired' | 'expired' | string; build_status: IdeaBuildStatus | string
  waiting_approval: boolean; session_id: string | null; feedback: 'up' | 'down' | null
  outputs: { session: { session_id: string; title: string } | null; artifacts: { artifact_id: string; title: string; kind: string; ext?: string }[]; tasks: { job_id: string; title: string }[] }
}

export interface Goal {
  goal_id: string; title: string; summary?: string; momentum?: string
  description?: string; source?: 'user_goal' | 'assistant_tracking' | 'system' | string; parent_id?: string | null; position?: number; updated_at?: number | null; completed_at?: number | null
  momentum_status?: 'on_track' | 'at_risk' | 'behind' | string; status?: string
  // goals-detail（CONTRACT goals.get）：讨论线程、子目标摘要、建议（带点子摘要）、绑定任务（不含心跳）；活动 updates 只有 goals.get 带（GoalDetail Detail）
  parent_goal_id?: string | null; sort_order?: number; session_id?: string; created_at?: number
  children?: string[]; sub_goals?: { goal_id: string; title: string; subtitle?: string; status?: string; sub_goal_count?: number }[]
  suggestions?: { suggestion_id: string; idea_id: string; title?: string; state: string; idea?: { title: string; summary?: string; rationale?: string; status?: string } | null }[]
  task_ids?: string[]
  // 持续推进（lib/goalLoop）：没开为 null；source='system' 的是系统预设目标，preset 是它的键（如 portrait），没有讨论线程
  loop?: GoalLoop | null; preset?: string | null
  /** Familiar 从哪接过来的：agent_history = 别的 AI 工具里做到一半的；用户自己的为 null */
  origin?: string | null
  /** 它属于哪个项目（从大到小的整条链，lib/goalGroups）；没归过不带。under_also：同时还属于的别的链 */
  under?: { node_id: string; name: string }[] | null
  under_also?: { node_id: string; name: string }[][] | null
}

export interface Task {
  job_id: string; name: string; schedule_key: string; next_run_at?: string | number | null
  enabled?: boolean; is_heartbeat?: boolean; state?: 'active' | 'paused' | 'running' | 'done'; paused_reason?: 'failures' | null; checklist_count?: number; checklist?: string[]
  last_run?: { run_id: string; status: string; reason_code?: string | null; at: string | number } | null; goal_id?: string | null
  // 结束条件（C4）：done_when 自然语言、until_at 截止；结束后 finished_reason = condition_met / deadline；created_by = user / assistant
  done_when?: string | null; until_at?: string | number | null; finished_reason?: 'condition_met' | 'deadline' | 'goal_done' | 'undone' | null; created_by?: 'user' | 'assistant'
}
// result / error 给 CLI 和诊断，界面不显示（tasks-tracking C5）
export interface TaskRun { run_id: string; status: string; reason_code?: string | null; trigger?: string; attempt?: number; scheduled_for?: string | number | null; started_at?: string | number; finished_at?: string | number | null; result?: string; error?: string | null; session_id?: string | null; message_id?: string | null }

export interface Artifact {
  artifact_id: string; title: string; kind: string; created_at: string | number; preview?: string; content?: string
  // 文件信息（artifacts.list / artifacts.get 的 file）；binary：pptx/pdf 等，content 为空，按文件卡显示 + 下载
  name?: string; ext?: string; mime?: string; size?: number; url?: string; viewer?: string; binary?: boolean; file?: import('../components/FileCard').FileInfo
  // artifacts.list（artifacts-list）：Core 给定的 8 类之一、置顶、更新时间 ms；列表已按 置顶 > 更新时间 排好
  type?: 'doc' | 'slides' | 'sheet' | 'web' | 'code' | 'image' | 'pdf' | 'audio' | 'video' | 'archive' | 'file'; pinned?: boolean; updated_at?: number; mtime?: number
  /** pptx / docx 首页缩略图（/v1/artifacts/{id}/thumb，artifact-builders）；网格卡用 */
  thumb_url?: string
  /** 已经转发出去（有只读分享链接）：菜单显示「已分享 · 停止分享」；share_url 是那条只读链接 */
  shared?: boolean; share_url?: string
  /** 可见内容版本（年报分享绑定）：当前文件 SHA-256 / 报告版本 */
  sha256?: string; version?: number | null; artifact_version?: number | null; annual_report?: boolean
  /** 出处（T-146）：来自哪个目标或哪段对话；gone=true 来源已删除，写明、不能点。没有出处为 null */
  session_id?: string | null; source?: ArtifactSource | null
}
export type ArtifactSource =
  | { kind: 'goal'; goal_id: string; title?: string | null; gone: boolean }
  | { kind: 'session'; session_id: string; session_kind?: string | null; title?: string | null; gone: boolean }

/** 审批卡规范视图（CONTRACT approvals.list）：send = 对外发送，payment = 付款 */
export interface ApprovalCardData {
  kind: 'send' | 'payment' | 'workflow' | 'danger' | 'module'  // module：助理替你开关功能的确认卡（T-325，components/ModuleSwitchCards）
  channel?: 'email' | 'sms' | 'message' | 'call' | 'web' | 'notification' | 'connector' | 'app' | 'device' | 'local_net'; recipient?: string; recipient_display?: string; subject?: string; body?: string
  attachments?: { name: string; kind?: string }[]; editable?: boolean; edited_body?: string
  headline?: string; category?: string  // Core 写好的标题一句话和类别（定时任务确认卡）：有就照用，不按渠道拼
  intent?: string; fields?: { label: string; value: string }[]  // 浏览器提交（channel=web）：要做的事、要提交的每一项
  parties?: { label: string; value: string }[]  // 收件人之外也会收到的：抄送、密送、回复的哪条通知（Core sentinel._parties），紧跟收件人一行一行列
  merchant?: string; domain?: string; url?: string; amount_minor?: number | null; currency?: string; amount?: number | null; items?: string[]; summary?: string; screenshot_url?: string | null
  /** 手机操作器付款卡的逐样商品行（lib/payLines.ts）；amount_minor 是按默认勾选算好的要付金额，page_total_minor 是页面合计。老 Core / 网页付款卡没有 */
  lines?: PayLine[]; lines_editable?: boolean; page_total_minor?: number | null
  /** 手机付款卡这一下实际做什么：review = 进结算页核对，order = 下单，pay = 付款；没有时（网页结账 / 老 Core）按下单说。items_partial：商品只读到这些 */
  stage?: 'review' | 'order' | 'pay'; items_partial?: boolean
  /** 付款卡要显示的每一行（Core pay_card.py 拼好）：两端照排，不各自挑字段；review_on：顶上那句提示在手机上（phone）还是商户页面（site）核对 */
  rows?: PayRow[]; review_on?: 'phone' | 'site'; amount_missing?: boolean
  /** 手机 App 卡（channel=app）：outbound = 发送，destructive = 删除 */
  phone_risk?: string
  /** 危险命令卡（kind=danger，T-041）：完整命令、shell / applescript、目录、在哪台设备（device_id 为空 = Core 自己的工作区）、命中的类 */
  command?: string; lang?: 'shell' | 'applescript'; cwd?: string; device_id?: string; device_display?: string
  classes?: { key: string; label: string; reason: string }[]
  /** 子任务 / 工作流步骤碰到要批准的动作：卡出在发起它的对话里，via 写明是哪件后台的事在等（Core sentinel.shown_in） */
  via?: { kind: 'subagent' | 'workflow'; title: string; session_id: string; workflow_run?: string }
  /** 规则确认卡（Core 的 permissions.grant 不再直接写授权：先出这张卡，用户点了才记下）：要记下的这条规则的方向、范围、一句话。
   *  有它就是「以后……不用问 / 以后都不做」的卡，端上按规则说，不按渠道拼「发送给…」（lib/ruleCard） */
  rule?: { effect: 'allow' | 'deny'; scope_kind: string; scope_value?: string; what?: string } | null
  /** 同 rule.effect（Core 另带）：卡上只给某一档规则时用；规则那句话另带在 subject / rule.what 里 */
  rule_effect?: 'allow' | 'deny' | null
}

/** keep:false 的默认不勾，note 写原因；subtotal_minor 为 null 的行不能去掉、不能改数量 */
export interface PayLine { name: string; spec: string | null; qty: number | null; subtotal_minor: number | null; keep: boolean; note: string | null }
/** 付款卡一行：key = items / amount / address / eta / charge / page_total / shop / count / field；tone=warn：没读到，要用户在手机上核对；note：行下的小字 */
export interface PayRow { key: string; label: string; value: string; tone?: 'warn'; note?: string }

/** 待批卡上的选项：label 只来自模型，没给的 Core 不下发 */
export interface ApprovalOption { id: string; decision: string; label: string; scope?: string; value?: string }
export interface Approval {
  options?: ApprovalOption[]
  approval_id: string; kind: 'send' | 'payment' | 'danger'; card: ApprovalCardData
  status: 'pending' | 'approved' | 'denied' | 'timed_out'; decision?: string | null; edited?: boolean
  origin?: string; source?: { kind: 'chat' | 'schedule' | 'idea' | 'feed' | 'proactive'; title?: string }
  session_id?: string | null; message_id?: string | null; created_at?: number; decided_at?: number | null; payment?: boolean; auto?: boolean
  /** 这张卡记下的常设授权（allow_always / deny_always 生成了才有） */
  granted?: { scope: string; value: string; effect: 'allow' | 'deny'; labels?: string[]; text?: string | null } | null
  /** 已决定的卡上那一句（「在 Mac 上批准」「自动批准，没有问你」），Core 按 decided_by 拼好；过期、旧卡没有 */
  decided_where?: string | null
  /** 批准后的结果（已发出 / 已付 / 没付成：原因 / 结果不明）或没批就作废（喊停 / 归档 / 任务结束）；label 是 Core 拼好的那一句，老 Core 没有 */
  outcome?: { state: 'sent' | 'paid' | 'unsent' | 'unpaid' | 'failed' | 'unknown' | 'voided' | 'ran' | 'ran_failed' | 'offline'; note?: string; via?: string; label: string } | null
  /** 关掉功能时作废的卡：Core 写好的原因（「因功能关闭停止」），卡上代替「已过期」 */
  stop_reason?: string | null
  /** 定时任务到点时你不在、等了一阵没人批的卡：仍是待批（status=pending），之后批准会接着做；later_label 是 Core 拼好的那一句；点「不用了」= approval.decide{decision:'dismiss'} */
  later?: boolean; later_label?: string
  /** Core 声明的「…」菜单（待批的没有删除项）；没有这个字段 = 旧 Core */
  menu?: unknown
}

export interface DeviceHardware {
  ram_total_gb?: number | null
  ram_avail_gb?: number | null
  disk_total_gb?: number | null
  disk_free_gb?: number | null
  chip?: string | null
  cpu_cores?: number | null
  gpus?: Array<{ name: string; vram_total_gb?: number | null; vram_used_gb?: number | null }>
  unified_memory?: boolean | null
}
export interface DeviceAgentTask {
  task_id: string
  title: string
  status: string
  started_at?: number | null
}
export interface DeviceAgentInfo {
  id: string
  name: string
  kind: string
  status: 'ready' | 'busy' | 'running' | 'offline'
  max_concurrency?: number | null
  active?: number
  available?: number | null
  tasks?: DeviceAgentTask[]
}
/** devices.list 的一项（settings-devices §8.3）：名称为空时界面显示「未命名设备」。 */
export interface Device { node_id: string; name?: string; device_family?: 'phone' | 'computer'; platform?: string; online?: boolean; last_seen_at?: string | number | null; permissions?: Record<string, string>
  hardware?: DeviceHardware | null; agents?: DeviceAgentInfo[]; active_tasks?: DeviceAgentTask[]
  running_tasks_count?: number; queued_tasks_count?: number
  /** 最近一次 hello 上报的构建号 / 端判断的路线 / Core 看到的路线 / 连接时间（老客户端为 null） */
  build?: string | null; route?: string | null; seen_route?: string | null; connected_at?: number | null
  /** 比现在发布的最新版旧（true）、已是最新（false）、比不了（null：没报 build、Core 不知道这个平台的最新版）；latest_version 只在 behind 时有 */
  behind?: boolean | null; latest_version?: string | null
  /** 谁在什么时候允许它登录的（新设备确认）；口令 / 加入链接 / 局域网自动登录进来的、老 Core 为 null */
  approved?: { by_node_id: string; by_name?: string | null; at: number; route?: string | null } | null }
/** devices.list 顶层的 Agent Computer 状态。D3 字段均可选，旧服务端仍可正常显示设备列表。 */
export interface DeviceHostInfo {
  name?: string
  online?: boolean
  status?: string
  route?: string | null
  last_seen_at?: string | number | null
  hardware?: DeviceHardware | null
  agents?: DeviceAgentInfo[]
  active_tasks?: DeviceAgentTask[]
  running_tasks_count?: number
  queued_tasks_count?: number
}
/** proto/CONTRACT.md BrowserTaskRecord（卡片与浏览器页共用） */
export interface BrowserTaskRecord {
  browser_task_id: string; session_id: string; title: string; activity_title?: string | null; status: string; display_status?: string
  preview_available?: boolean; vnc_available?: boolean; current_site?: { domain?: string } | null
  /** 实时画面走哪种流（vnc 页按 browser_stream.attach 自动选查看器）：Linux 服务器 noVNC / 本机核 CDP 画面流 */
  stream_protocol?: 'websockify/rfb' | 'cdp-screencast' | null
  latest_screenshot?: { url: string; width?: number; height?: number; updated_at_ms?: number } | null
  /** 一个窗口的全部 tab（specs/browser-ui.md §1-8）：运行时每步刷新，没运行时为空。给查看器 tab 条用 */
  tabs?: { tab: string; title?: string; url?: string; active?: boolean }[]
  updated_at_ms?: number | null; control_owner?: string; takeover_id?: string | null; owner_kind?: string; takeover_allowed?: boolean
  /** 网页在等文件：接管时 {multiple, accept}（browser_task.set_files）；Familiar 操作时专家调 ask_files 后带 agent_initiated 和模型写的 card（browser.set_upload_files），卡上的字只来自 card */
  file_chooser?: { multiple: boolean; accept: string; agent_initiated?: boolean
    card?: { text: string; options: { source: 'artifact' | 'upload' | 'device'; label: string }[]; cancel?: { label: string } } } | null
  downloads?: Array<{ name: string; workspace_path: string }> // 已下载文件列表
  /** 窗口没有执行能力：browser_unavailable（云电脑 / 手机浏览器没起来）或 restarted（Core 重启丢了窗口）；文案由 Core 按语言给 */
  /** kind：preparing = 浏览器第一次用还在下载（不是坏了）；cloud / phone / disk / restarted；旧 Core 没有 */
  unavailable?: { reason: 'browser_unavailable' | 'restarted' | string; kind?: 'preparing' | 'cloud' | 'phone' | 'disk' | 'restarted' | string; message: string; cause?: string | null; hint: string } | null
}

export interface LoginResult {
  access_token: string; refresh_token: string; expires_in: number; owner_id: string
  /** kind：lan / tailscale / public / relay / local（老 Core 没有） */
  roster: { core_id: string; url: string; priority: number; kind?: string }[]
  core_pub?: string // Core 的 Noise 静态公钥（base64url），连 /v1/noise 时钉住
  host_id?: string
  /** 设备长期凭据（lib/deviceSecret.ts，docs/design/device-secret.md）：登录/加入成功时只给一次；用于丢了令牌后自己回来 */
  device_secret?: string
  /** /v1/auth/device 回的 node_id（以凭据里记的为准，端上跟着改） */
  node_id?: string
}

/** 日记（diaries.*，字段照 Today） */
/** summary：给卡片看的一句话（新 Core 才有；没有时界面取正文开头一句，见 lib/diaryPage.ts） */
/** card：Core 算好的卡片层（diaries.list / diaries.get）；title 为空只在连正文都没有时 */
export interface Diary { date: string; title: string; diary: string; generatedAt: string; summary?: string; card: { date: string; month: string; title: string; summary: string } }

export interface EventFrame { type: 'event'; event: string; payload: any; seq: number; ts_ms: number }

// 设置 > 服务（settings-connectors，CONTRACT connectors.*）
export type ConnectorStatus = 'connected' | 'disconnected' | 'not_configured'
export interface Connector {
  id: string; name: string; summary: string; icon: string; status: ConnectorStatus
  /** 检索用别名（只给本地搜索匹配，不显示） */
  aliases?: string[]
  check?: { status: 'connected' | 'not_configured' | 'reauth_required' | 'unreachable' | 'error' | 'unconfirmed'; account?: string }
  /** 只有 MCP 服务有：没启动 / 断开的原因、没加载的工具（lib/connectorIssue.ts 合成一句话） */
  issues?: ConnectorIssue[]
  /** 没设置好时 Core 给的「在哪配置」（内置邮箱 / 日历，所属模块开着才有） */
  setup?: string
  /** MCP 服务能做什么：connect / disconnect 是启停，login / logout 是远程服务的浏览器授权（只有 OAuth 服务为 true） */
  capabilities?: { connect: boolean; disconnect: boolean; check: boolean; login?: boolean; logout?: boolean }
  /** 远程服务用 OAuth 登录时是 "oauth"，其余为空串 */
  auth?: string
  /** 远程服务已经登录过（存着可用令牌） */
  /** 内置连接器的登录方式（'feishu_one_click'）：点连接走 connectors.login_begin / connectors 侧的 poll 方法，不是浏览器回环那套 */
  login?: string
  logged_in?: boolean
  /** 这次起不来是因为还没登录（点「登录」就能过去） */
  needs_login?: boolean
  /** 远程 OAuth 服务的 MCP 地址：端上从它开始做授权发现 */
  url?: string
}

/** 壳里走完浏览器授权（mcp.oauth.login）的结果，原样交 Core 的 connectors.login_save */
export interface McpLoginResult {
  ok: boolean
  reason?: 'unsupported' | 'registration' | 'unreachable' | 'denied' | 'timeout' | 'other'
  login?: { tokens: Record<string, unknown>; client: Record<string, unknown>; metadata: Record<string, unknown>; resource_metadata?: Record<string, unknown> }
}
export type LoginStatus = 'pending' | 'done' | 'failed'

/** 聊天里 Familiar 自己发起的消息顶上的标签（CONTRACT chat.history label） */
export type MsgLabel = {
  kind: 'goal' | 'proactive' | 'task' | 'follow' | 'reminder'
  cat: string; title?: string; status?: string; tone?: '' | 'ok' | 'warn' | 'bad' | 'accent'; from?: string
  /** 这件事上面的整条链，从大到小、不含它自己：归出来的大事带 node_id（点了去目标页那一组），任务挂着的目标带 goal_id；没归过不带 */
  chain?: { name: string; node_id?: string; goal_id?: string }[]
  open?: { type: 'goal' | 'task' | 'goals' | 'discovery'; id?: string; run_id?: string }
  /** 「这类事以后不用管」：Familiar 自己发起的消息（不是卡）才有；done = 他点过、现在还生效 */
  mute?: { label: string; done: boolean }
  text: string
}
