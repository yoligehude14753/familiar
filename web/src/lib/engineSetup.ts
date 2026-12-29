// 模型引擎自动接入（docs/design/onboarding.md §3.1）：引擎由 Core 自己探、自己登记、自己自检，网页只显示结果。
// RPC 一览：models.discover（只看，含没在跑的）、models.adopt（点「接上」登记一个）、models.engine_start（点「启动」把停着的拉起来）、
// models.engine_plan / engine_install / engine_progress（本机装 Strata，见文件下半段）。旧的 models.autosetup 只剩「让 Familiar 帮我配」用，进聊闸门不用它。
// 一次真实请求 5–60 秒，调用超时 ENGINE_MS。旧 Core 没有这些方法：models.list 里没有 autosetup 一项，界面不出现这些入口（hasEngineSetup）。
// 这里只放类型和纯逻辑，web/test/engineSetup.test.ts 直接测；组件在 components/NoModelEntry.tsx、pages/Models.tsx、components/FirstOpen.tsx。
import { lang, t } from './i18n'
import { installFailure } from './installFail'
import { findJoinLink, parseJoinLink } from './join'
import { BODY_LEN } from './codes.generated'
import { findCode, formatCode, normalizeCode } from './shareCode'
import { availabilityText, displayReason, hasPreciseRecovery, type ModelRecoveryView } from './modelRecovery'

export type Engine = {
  kind: string; name: string; base_url: string; where: 'local' | 'lan'; host: string; state: EngineState
  models: string[]; model: string | null; registered: boolean; source_id: string | null; n_ctx: number | null; note: string
  /** 停着的引擎才有（detect_engines 的 auto_start / auto_start_reason）：Core 算过「资源够、没别的在跑」才给启动入口。
   *  老 Core 没有这两个字段（也没有 models.engine_start），端上就不出现「启动」 */
  auto_start?: boolean; auto_start_reason?: string | null
  /** 「用户手动点启动」这条路的判定（Core 的 start_verdict），和 auto_start（自动拉起，更严）是两条独立的路：
   *  停着但还没扫到权重的引擎会自动那条 false、手动这条 true——这种引擎照样要有「启动」按钮。
   *  start_blocked 只有 busy（别的引擎在跑）/ vram（实测放不下）两种码，放行时是 null。
   *  老 Core 两个都不给（undefined）：行为与没有它们时完全一致（canStart / startBlocked 都按老口径走）。 */
  start_allowed?: boolean; start_blocked?: 'busy' | 'vram' | string | null
  /** P11 / 契约第 4 条：最近一次启动失败的原因（提炼过的一句话 + 原始尾部日志），state="failed" 时给。
   *  老 Core 没有（undefined）——界面就当没有失败信息，不猜。 */
  start_error?: EngineStartError | string | null
  /** 新契约（设计 C）：稳定实例 ID、安装记录来源、来源状态、是否具备聊天候选、Core 建议的下一步。
   *  旧 Core 缺这些字段；客户端不得再从 models[0] 自行补出聊天模型。 */
  engine_id?: string
  installation?: 'managed' | 'external' | string
  source_enabled?: boolean | null
  availability?: string | null
  chat_capable?: boolean | null
  actions?: string[]
  progress?: InstallProgress | null
}

/** 引擎状态（契约第 4 条）：running 在跑 / starting 正在起（容器 Up 但端口没就绪、模型还在加载）/ stopped 停着 / failed 起失败了。
 *  starting 是新增挡位——以前「正在起」被写成 stopped，界面只能傻等 3 分钟轮询。 */
export type EngineState = 'running' | 'starting' | 'stopped' | 'failed' | 'installing' | 'no_chat_model' | 'unknown' | 'not_ready'

/** start_error 的两种形状都认：字符串（老一点直接给一句）或对象（code / text 提炼原因，log 原始尾部日志） */
export type EngineStartError = {
  code?: string | null; text?: string | null; log?: string | null; at?: number | null
  /** W03 的服务端形状：先按同套关键词分好类（vram|port|docker|missing|permission|timeout|unknown），
   *  另给 fail_code / fail_text / error / tail 几个别名（旧端 / 脚本原样字段）。两边都认，认得出就不猜。 */
  fail_code?: string | null; fail_text?: string | null; error?: string | null; tail?: string | null
}
export type Machine = { os?: string; cpu_cores?: number; mem_gb?: number; gpu_info?: string; has_nvidia?: boolean; has_gpu?: boolean; gpu_vendor?: string; unified_memory?: boolean }
/** 这台机器有没有能跑本机模型的显卡：新 Core 给 has_gpu（NVIDIA / AMD / Intel Arc / Apple 芯片），旧 Core 只有 has_nvidia */
export const hasGpu = (m: Machine | null | undefined) => !!(m && (m.has_gpu ?? m.has_nvidia))
export type DiscoverResult = { engines: Engine[]; machine: Machine; scanned_lan: boolean; ms: number }
export type AdoptCheck = { id: string; ok: boolean; ms?: number; error?: string | null }
/** saved=false 时 error 是给人看的原因；另带 models.list 的全部字段（这里用不到） */
export type AdoptResult = { saved: boolean; id?: string; name?: string; model?: string; engine_id?: string | null; checks?: AdoptCheck[]; error?: string | null }
/** models.engine_start：把 detect_engines 探到的一个停着的引擎拉起来。异步拉起、立即返回，起来后 Core 发 models.updated。
 *  新契约：好了回 {ok: true, starting: true}；被拒只给两种 reason —— busy（已经有别的引擎在跑）、vram（实测这个权重明显超显存）。
 *  其余字符串也算拒绝，原样当 Core 写的说明用（见 startLine）。
 *  旧的 started / state / auto_start_reason 仍然保留：老 Core 回的还是那个形状，端上两种都要认（canStart / startError 没动）。 */
export type EngineStartResult = { ok?: boolean; starting?: boolean; started?: boolean; state?: Engine['state']; reason?: string | null; auto_start_reason?: string | null }
export type AutosetupStatus = 'already' | 'ok' | 'choose' | 'none' | 'failed'
export type AutosetupResult = { status: AutosetupStatus; adopted?: { id: string; name: string; model: string; base_url: string }; candidates?: Engine[]; reason?: string }
/** models.list 多出来的一项 */
export type AutosetupState = { state: 'running' | 'idle'; last?: { status: AutosetupStatus; reason: string; at: number } }

export const ENGINE_MS = 120_000

/** Core 有没有自动接入 / 统一恢复这套能力：新 Core 的 models.list 带 autosetup 或 recovery 契约。 */
export const hasEngineSetup = (v: { autosetup?: AutosetupState | null; chat_state?: string; recovery?: unknown } | null | undefined) =>
  !!v && (!!v.autosetup || typeof v.chat_state === 'string' || (!!v.recovery && typeof v.recovery === 'object'))

/** 旧 Core / 模块关着回的错误：当「没有这个能力」，不提示 */
const NO_CAP = new Set(['unknown_method', 'method_not_found', 'not_implemented', 'not_supported', 'module_disabled'])
export const noEngineSetup = (e: unknown) => NO_CAP.has((e as { code?: string } | null)?.code ?? '')

/** 五大本机引擎的规范显示名（Core 偶尔只给 kind 或名字为空）：Strata / llama.cpp / Ollama / vLLM / SGLang。 */
const ENGINE_KIND_NAMES: Record<string, string> = {
  strata: 'Strata', llamacpp: 'llama.cpp', llama_cpp: 'llama.cpp', ollama: 'Ollama', vllm: 'vLLM', sglang: 'SGLang',
  lmstudio: 'LM Studio', tgi: 'TGI',
}
export const engineKindLabel = (kind: string) => {
  const key = String(kind || '').toLowerCase().replace(/[^a-z0-9]/g, '')
  return ENGINE_KIND_NAMES[key] || kind
}
/** 「Ollama · 本机」/「vLLM · 192.0.2.20」。本机 = Core 所在的那台机器 */
export const engineLabel = (e: Pick<Engine, 'name' | 'kind' | 'where' | 'host'>) => `${e.name || engineKindLabel(e.kind)} · ${e.where === 'local' ? t('本机@@engine') : e.host}`

/** 只投影到本次操作对应的引擎，不能用同机的另一行替它显示进度。 */
export function engineInRecovery(e: Engine, view?: ModelRecoveryView | null) {
  const r = view?.recovery
  if (r?.state !== 'running') return false
  return r.engine_id ? r.engine_id === e.engine_id : !!r.source_id && r.source_id === e.source_id
}

/** 引擎下面那行小字：在跑且有 Core 认可的聊天模型才写模型名。
 *  不再退回 models[0]——Core 可能只返回 embedding / rerank / 语音等非聊天模型，或明确 chat_capable=false。 */
export function engineSub(e: Pick<Engine, 'state' | 'models' | 'model' | 'note'> & Pick<Partial<Engine>, 'chat_capable'>): string {
  const model = e.model || ''
  if (e.state === 'running' && model) return model
  if (e.state === 'running' && e.chat_capable === false) return t('引擎运行中，但缺少可聊天的模型')
  if (e.state === 'running') return modelMessage(e.note) || t('引擎运行中，尚未确认可聊天的模型')
  if (e.state === 'starting') return t('正在启动，加载模型要一两分钟…')
  if (e.state === 'installing') return t('正在安装引擎和模型…')
  if (e.state === 'no_chat_model') return t('引擎运行中，但缺少可聊天的模型')
  if (e.state === 'unknown' || e.state === 'not_ready') return t('暂时无法确认引擎状态')
  // stopped.note 在旧 Core 里混有 systemctl/docker 命令和显存探针原文；停机行只展示稳定状态。
  if (e.state === 'stopped') return t('已安装，未启动')
  return e.state === 'failed' ? t('启动失败') : t('暂时无法确认引擎状态')
}

/** 正在起（P11）：容器已经 Up、端口还没就绪，或者模型还在加载。这个挡位下不给「启动」按钮，也不催——Core 会发 models.updated。 */
export const engineStarting = (e: Pick<Engine, 'state'>) => e.state === 'starting'

/** 新 Core 的 actions 是权威；旧 Core 没有 actions 时才按旧字段保守判断。 */
export const engineHasAction = (e: Pick<Engine, 'actions'>, a: string) => Array.isArray(e.actions) && e.actions.includes(a)

/** 能不能点「接上」：只信 Core 认可的聊天候选 e.model；有 actions 时还要求 Core 给出 adopt。
 *  非聊天模型（embedding 等）即使出现在 models[] 也绝不拿来尝试。 */
export const canAdopt = (e: Pick<Engine, 'state' | 'models' | 'model' | 'registered'> & Pick<Partial<Engine>, 'actions' | 'chat_capable'>) => {
  if (e.state !== 'running' || e.chat_capable === false) return false
  if (Array.isArray(e.actions)) return e.actions.includes('adopt') && (e.chat_capable === true || !!e.model)
  return !e.registered && !!e.model
}

/** 能不能点「启动」：停着，而且 Core 说能拉起来——自动那条（auto_start，资源够且没别的在跑）或者手动那条（start_allowed，
 *  只要没实测出放不下就放行，见 Core 的 start_verdict）。两条任一为真就给按钮：只认 auto_start 会把「权重还没扫到」的引擎
 *  永远锁在「没有启动入口」里。
 *  老 Core 没有 start_allowed（也没有 models.engine_start）：退回只看 auto_start，免得点了必失败 */
export const canStart = (e: Pick<Engine, 'state' | 'auto_start' | 'start_allowed'> & Pick<Partial<Engine>, 'actions' | 'chat_capable' | 'engine_id'>) => {
  // 新 Core 显式给 start_and_use 走恢复；外部 systemctl / docker 的合法手动启动给 actions:["start"]，转原启动 RPC。
  // Core 明确判过手动启动这条路（start_allowed=false，例如忙/显存不够）时，即使动作表里残留 start 也不放行。
  if (Array.isArray(e.actions)) return e.start_allowed !== false && (e.actions.includes('start_and_use') || e.actions.includes('start')) && e.chat_capable !== false
  return (e.state === 'stopped' || e.state === 'failed') && (e.auto_start === true || e.start_allowed === true)
}

/** Core 的拒绝码换成一句话：busy / vram 这两个枚举码走 i18n 键（英文构建也要有话说），
 *  其余字符串是 Core 自己写的说明，原样用（不翻译、不改写）。空串 / 没给 → 空串。 */
export function reasonLine(code: string | null | undefined): string {
  const c = typeof code === 'string' ? code.trim() : ''
  if (c === 'busy') return t('已经有别的引擎在运行，等它停下来再试')
  if (c === 'vram') return t('显存不够跑这个模型，换个小一点的')
  if (c === 'port_conflict') return t('这个端口被别的服务占用，先关掉占用端口的程序再试')
  return modelMessage(c)
}

/** Core 的启动诊断只用于判定，界面只保留用户能采取行动的短原因。 */
export function conciseStartReason(raw: string | null | undefined): string {
  const s = typeof raw === 'string' ? raw.trim() : ''
  if (!s) return ''
  const stable = reasonLine(s)
  if (stable !== s) return stable
  if (/\b(?:sudo\s+(?:-n\s+)?)?systemctl\b|\bdocker\s+start\b|暂未测到模型显存占用/i.test(s)) return ''
  if (/不自动再启动|已经有.+(?:在运行|正在加载)|已有.+(?:在运行|正在加载)/.test(s)) return reasonLine('busy')
  if (/放不下|显存不够|显存不足|需要约.+显存|实测空闲显存|out of memory|\boom\b/i.test(s)) return reasonLine('vram')
  return modelMessage(s)
}

/** 停着、而且 Core 说这台机器现在起不来：把原因写在那一行下面（显存不够 / 已经有别的在跑 / 得先挑权重）。在跑的返回空串。
 *  新 Core 判过手动启动这条路（start_allowed）：放行就不写「起不来」；拒绝优先按 start_blocked 稳定码说。
 *  老 Core 没有稳定码时从 auto_start_reason 只提取 busy / vram，执行命令和探针数字不上屏。 */
export function startBlocked(e: Pick<Engine, 'state' | 'auto_start' | 'auto_start_reason' | 'start_allowed' | 'start_blocked'>): string {
  // failed 也算「没在跑」：上次起失败了，能不能再试还是 Core 说了算（下次点「启动」它自己会重新判资源）
  if (e.state !== 'stopped' && e.state !== 'failed') return ''
  const detail = (e.auto_start_reason ?? '').trim()
  const code = typeof e.start_blocked === 'string' ? e.start_blocked : ''
  const acts = (e as Pick<Partial<Engine>, 'actions'>).actions
  // start_allowed=false 是 Core 实测后拦下来的结论；哪怕 actions 里还留着旧的 ["start"]，也要把原因说出来。
  if (e.start_allowed === false) return reasonLine(code) || conciseStartReason(detail)
  // 新 Core 若已经明确给出动作列表，有 start_and_use 就是放行，没有就按 Core 的原因/阻塞码说
  if (Array.isArray(acts)) {
    if (acts.includes('start_and_use') || acts.includes('start')) return ''
    return reasonLine(code) || conciseStartReason(detail)
  }
  if (e.start_allowed === true) return ''
  return e.auto_start !== true ? reasonLine(code) || conciseStartReason(detail) : ''
}

/** 点「启动」没起来时给人看的原因：auto_start_reason / reason 都经过同一层用户文案收敛。 */
export const startError = (r: EngineStartResult | null | undefined) => conciseStartReason(r?.auto_start_reason) || conciseStartReason(r?.reason)

/** 点「启动」的结果变成一句话（EngineList 的「启动」按钮下面那行）。新契约的 reason 是枚举码、不是句子，所以按码换文案：
 *  busy / vram 各一句（这两条用户能自己做点什么），其余字符串是 Core 自己写的说明，原样用（不翻译、不改写）。
 *  起来了回「正在启动…」：拉起是异步的，真正在跑由 Core 发 models.updated 后重问 discover 才知道。
 *  老 Core 没有 ok / starting，release 前的老形状（started / state / auto_start_reason）也走同一层收敛。 */
export function startLine(r: EngineStartResult | null | undefined): string {
  if (!r) return t('没启动，再试一次')
  if (r.ok === true && r.starting !== false) return t('正在启动…')
  const code = conciseStartReason(r.reason) // busy / vram 换成人话；执行命令和探针原文不上屏
  if (code) return code
  if (r.ok === true) return t('正在启动…') // 只回 ok、没回 starting 的 Core：按起来了算
  return startError(r) || t('没启动，再试一次')
}

/** 列表顺序：本机的排前面，在跑的排前面，其余照 Core 给的顺序 */
export function sortEngines<T extends Pick<Engine, 'where' | 'state'>>(list: T[]): T[] {
  const rank = (e: T) => (e.where === 'local' ? 0 : 2) + (e.state === 'running' ? 0 : 1)
  return list.map((e, i) => ({ e, i })).sort((a, b) => rank(a.e) - rank(b.e) || a.i - b.i).map((x) => x.e)
}

/** 来源列表里的“本机”只指独立用户来源；platform 是逻辑分组，即使它恰好绑定本机 Provider 也不叫“切回本机”。 */
export function localActionSourceIds(discover: Pick<DiscoverResult, 'engines'> | null | undefined): Set<string> {
  const out = new Set<string>()
  for (const e of discover?.engines ?? []) {
    if (e.where === 'local' && e.source_id && e.source_id !== 'platform') out.add(e.source_id)
  }
  return out
}

/** 发现行操作的是精确 engine_id。未在用的本机 platform Provider 用“接入并使用”，不把逻辑分组误写成物理“切回本机”。 */
export function engineForDiscoveryAction(e: Engine, activeId: string | null | undefined, platformModel?: string): Engine {
  if (e.where !== 'local' || e.source_id !== 'platform') return e
  const active = activeId === 'platform' && (!platformModel || platformModel === e.model)
  return active ? e : { ...e, source_id: null }
}

/** autosetup 的结果变成一句话。lan：这次有没有把局域网也找一遍（只影响「没找到」那句） */
export function autosetupLine(r: AutosetupResult, lan = false): string {
  const n = r.candidates?.length ?? 0
  switch (r.status) {
    case 'ok': return r.adopted ? t('接上了「{0}」', [r.adopted.name, r.adopted.model].filter(Boolean).join(' · ')) : t('接上了一个模型引擎')
    case 'already': return t('已经有可用的模型')
    case 'choose': return n === 1 ? t('局域网里找到 {0} 个模型引擎，点一下接上@@one', n) : t('局域网里找到 {0} 个模型引擎，点一下接上', n)
    case 'failed': {
      const why = displayReason(modelMessage(r.reason)) || displayReason(modelMessage(r.candidates?.find((c) => c.note)?.note))
      if (/^(找到了|Found )/.test(why)) return why
      return why ? t('找到了但没通过检查：{0}', why) : t('找到了模型引擎，但没通过检查')
    }
    default: return displayReason(modelMessage(r.reason)) || (lan
      ? lang === 'en' ? 'No running model engine found on the Agent Computer or local network.' : 'Agent Computer 和局域网里都没找到在运行的模型引擎'
      : lang === 'en' ? 'No running model engine found on the Agent Computer.' : 'Agent Computer 上没找到在运行的模型引擎')
  }
}

/** 进行中的那句 */
export const searchingLine = (lan: boolean) => lan
  ? lang === 'en' ? 'Searching the Agent Computer and local network…' : '正在查找 Agent Computer 和局域网里的模型引擎…'
  : lang === 'en' ? 'Searching the Agent Computer for model engines…' : '正在查找 Agent Computer 上的模型引擎…'

/** adopt 没存上时给人看的原因：Core 的 error，没有就取第一项没过的检查 */
export const adoptError = (r: AdoptResult) => displayReason(modelMessage(r.error)) || displayReason(modelMessage(r.checks?.find((c) => !c.ok && c.error)?.error)) || t('没接上，再试一次')

/** 机器一行：显卡 · 核数 · 内存（有什么写什么） */
export const machineLine = (m: Machine | null | undefined) => (!m ? '' : [m.gpu_info, m.cpu_cores ? t('{0} 核', m.cpu_cores) : '', m.mem_gb ? t('{0} GB 内存', Math.round(m.mem_gb)) : ''].filter(Boolean).join(' · '))

export type EntryInput = { kind: 'share'; code: string } | { kind: 'join'; link: string } | { kind: 'url'; base: string } | { kind: 'unknown' }
/** 16 位裸口令本体（契约 4 第 4 步 / D11）：整段文本去空白 / - / _ 后恰好 BODY_LEN 位，
 *  再过得去 Crockford 归一化（I / L 折 1、O 折 0，字符都在 32 位字母表里），而且**折完**的本体不是 16 位纯数字（银行卡、运单号不误判）
 *  → 规范成 FAMILIAR-XXXX-XXXX-XXXX-XXXX。
 *  只认「整个输入框就是这一串」：findCode 的自由文本 / 剪贴板扫描一个字都不动——转发的邀请话里找口令仍只认带前缀的（契约 4 明令严禁放宽）。 */
export function bareCode(text: string | null | undefined): string | null {
  // 分隔符与 codes.generated 的归一化同一套（含全角 － 与不断行连字符 U+2011），另加下划线
  const s = (text ?? '').replace(/[\s\-_\u2010-\u2013\u2212\uFF0D]/g, '')
  // 整段就是 16 位本体：折叠是一对一替换、不改位数，所以这条放在折叠前和放在折叠后等价；
  // 放在前面另外挡住一件事——normalizeCode 会剥一次已知前缀，超长的「前缀 + 本体」不该从裸口令这条路进来。
  if (s.length !== BODY_LEN) return null
  // 折叠在前、判纯数字在后（顺序同 macos/Sources/PamMac/FirstOpen.swift 的 bareCode 与 Android ShareCode.bare）：
  // 反过来（先判纯数字、后折叠）会让 `OOOOOOOOOOOOOOOO`、`123456789012345o` 这类「折完就是 16 位纯数字」的输入
  // 从长度那行漏过去，把银行卡号 / 运单号当口令去兑换。折叠幂等，先折不会把真口令判坏。
  const body = normalizeCode(s)
  return body && !/^\d+$/.test(body) ? formatCode(body) : null
}

/** 入口框里粘贴的一行是什么（契约 4 的识别顺序，逐条照抄）：
 *  ① familiar://join#… 加入链接（整条或夹在别的字里）→ ② 带前缀的分享口令（裸口令 / 分享链接 / 邀请文字）
 *  → ③ http(s):// 开头或「域名/h/xxx」的入口地址 → ④ 整段去分隔符恰 16 位的裸口令本体 → 其他。
 *  加入链接先认：它的令牌段里理论上可能恰好出现像口令的片段，不能被当成分享口令；裸口令最后认，免得把地址当成口令。 */
export function parseEntryInput(text: string | null | undefined): EntryInput {
  const s = (text ?? '').trim()
  const link = findJoinLink(s)
  if (link) return parseJoinLink(link) ? { kind: 'join', link } : { kind: 'unknown' }
  const code = findCode(s)
  if (code) return { kind: 'share', code }
  // ③ 地址要「一整条」：夹着空白的不当成地址（和老行为一致）；裸口令那一步自己去分隔符，见 ④
  const url = /\s/.test(s) ? '' : /^https?:\/\//i.test(s) ? s : /^[a-z0-9]([a-z0-9.-]*[a-z0-9])?(:\d+)?\/h\/[a-z0-9]+\/?$/i.test(s) ? 'https://' + s : ''
  if (url) {
    try { if (!new URL(url).hostname || new URL(url).username || new URL(url).password) return { kind: 'unknown' } } catch { return { kind: 'unknown' } }
    return { kind: 'url', base: url.replace(/\/+$/, '') }
  }
  // ④ 16 位裸口令（契约 4 第 4 步）：放在 URL 之后——地址先认，剩下的整段才有资格当口令本体
  const bare = bareCode(s)
  return bare ? { kind: 'share', code: bare } : { kind: 'unknown' }
}

// ---- 引擎启动失败（P11 第一段）：Core 在容器退出 / 启动失败时立刻 docker logs --tail 30 提炼一句原因，
// 随 models.updated 把 state="failed" + start_error{code?, text, log} 推上来。这里只做**分类**，原始日志收进「查看详情」，
// 不在主界面上把一段 OOM 堆栈糊给用户（但一个字都不丢，用户想看随时能看）。

/** 启动失败的类别：vram（显存不够）/ port（端口被占）/ model（权重缺失或路径不对）/ docker（守护进程连不上）/
 *  permission（权限）/ timeout（超时没起来）/ crashed（容器起来又退出）/ unknown。顺序 = 匹配优先级。 */
export type StartFailClass = 'vram' | 'port' | 'model' | 'docker' | 'permission' | 'timeout' | 'crashed' | 'unknown'

const START_FAIL_RULES: [StartFailClass, RegExp][] = [
  ['vram', /out of memory|\boom\b|insufficient (gpu )?memory|not enough (gpu )?memory|CUDA error: out of memory|ValueError.*memory|显存/i],
  ['port', /address already in use|port is already allocated|bind.*failed|EADDRINUSE|端口/i],
  ['docker', /cannot connect to the docker daemon|docker: (error|not found)|permission denied while trying to connect to the docker|nvidia-container|runtime.*not found/i],
  ['permission', /permission denied|operation not permitted|EACCES|read-only file system/i],
  ['model', /no such file|not found.*(weight|model)|failed to load (the )?model|config\.json|safetensors|权重/i],
  ['timeout', /timed out|timeout|deadline exceeded|没在预期时间内/i],
  ['crashed', /exited with code|container .* is not running|terminated|killed|restart/i],
]

/** Core 自己分好的码 → 同一套类别（W03 的 start_error.code：missing 就是我们这里的 model） */
const CORE_START_CODES: Record<string, StartFailClass> = {
  vram: 'vram', port: 'port', docker: 'docker', missing: 'model', permission: 'permission', timeout: 'timeout',
}

/** 从原始报错里认出类别：**先认 Core 分好的码**（它已经按同一套关键词分过一遍，我们不重复猜），
 *  没有码再看文本——只看前 4 KB（日志尾部可能很长，正则别在一整段堆栈上跑）；认不出就是 unknown。 */
export function startFailClass(raw: string | null | undefined, code?: string | null): StartFailClass {
  const c = typeof code === 'string' ? CORE_START_CODES[code.trim().toLowerCase()] : undefined
  if (c) return c
  const s = typeof raw === 'string' ? raw.slice(0, 4096) : ''
  if (!s) return 'unknown'
  for (const [cls, re] of START_FAIL_RULES) if (re.test(s)) return cls
  return 'unknown'
}

/** 类别 → 用户看得懂的一句（说清是什么，不说「请联系管理员」这种废话） */
export function startFailCause(cls: StartFailClass): string {
  switch (cls) {
    case 'vram': return t('显存不够放下这个模型。')
    case 'port': return t('这个端口被别的程序占着。')
    case 'model': return t('模型文件没找到，或者路径不对。')
    case 'docker': return t('容器服务没就绪（Docker 连不上或显卡运行时缺失）。')
    case 'permission': return t('没有权限启动这个引擎。')
    case 'timeout': return t('等太久没起来。')
    case 'crashed': return t('引擎起来以后又退出了。')
    default: return t('引擎没启动起来。')
  }
}

/** start_error 的两种形状（字符串 / 对象）摊平：text = 提炼原因，log = 原始尾部日志 */
function startErrParts(e: { start_error?: EngineStartError | string | null }): { text: string; log: string; code: string } {
  const v = e?.start_error
  if (typeof v === 'string') return { text: v.trim(), log: '', code: '' }
  if (v && typeof v === 'object') {
    const pick = (...xs: (string | null | undefined)[]) => xs.find((x): x is string => typeof x === 'string' && !!x.trim())?.trim() ?? ''
    return {
      text: pick(v.text, v.error, v.fail_text), // text 优先；error / fail_text 是脚本原样字段的别名
      log: pick(v.log, v.tail), // log 优先；tail 是旧别名
      code: pick(v.code, v.fail_code),
    }
  }
  return { text: '', log: '', code: '' }
}

/** 启动失败卡的两部分（P11：几秒内看到真原因，而不是盲等 3 分钟）：
 *  line = 分类好的用户文案，detail = Core 原文与日志（只放进「查看详情」）。
 *  没有 start_error 返回 null——state 是 failed 但 Core 没给原因时，界面只说「没启动起来」，不编。 */
export function startFailure(e: Pick<Engine, 'state' | 'start_error'> | null | undefined): { line: string; detail: string | null } | null {
  if (!e) return null
  const { text, log, code } = startErrParts(e)
  // W03 的 discover **不发** state="failed"：起崩了仍是 stopped + start_error（failed 只有安装侧发）。
  // 所以判据是「没在跑 / 起失败了，而且 Core 给了 start_error」，不是死认 state === 'failed'。
  const notUp = e.state === 'failed' || e.state === 'stopped'
  if (!notUp) return null
  if (!text && !log && !code) return null
  const cls = startFailClass([text, log].filter(Boolean).join('\n'), code)
  const cause = startFailCause(cls)
  return { line: cause, detail: modelMessage(log || text) || null }
}

/** 从 models.updated 的 payload 里抠出安装进度（P11 第二段）：Core 可能把进度放在 payload 本身、payload.progress、
 *  payload.install 或 payload.engine_progress 下。认不出返回 null——调用方这时照常轮询，不因为一次事件形状不认识就停。
 *  顺带认「引擎状态」：payload.state 或 payload.engine.state 是 failed 时也算（启动失败也走同一条事件）。 */
export function progressFromEvent(payload: unknown): InstallProgress | null {
  if (!payload || typeof payload !== 'object') return null
  const o = payload as Record<string, unknown>
  const STATES = ['idle', 'running', 'done', 'failed'] as string[]
  for (const cand of [o, o.progress, o.install, o.engine_progress, o.engine]) {
    if (!cand || typeof cand !== 'object') continue
    const c = cand as Record<string, unknown>
    if (typeof c.state === 'string' && STATES.includes(c.state)) return normalizeProgress(c)
  }
  // Core 的推送是 {"engine_install": "failed", "engine_progress": {…}}：进度对象可能缺席，只剩一个状态字，
  // 那也要当结论（failed 一到就切失败卡，别等下一拍轮询）
  for (const k of ['engine_install', 'install_state', 'engine_install_state']) {
    const v = o[k]
    if (typeof v === 'string' && STATES.includes(v)) return normalizeProgress({ state: v })
  }
  return null
}

// ---- 在 Core 所在的 GPU 机器上装 Strata（proto/CONTRACT.md「装推理引擎」）：models.engine_plan / engine_install / engine_progress。
// 估算和进度的话都由 Core（install_engine.sh）写好，这里只显示 text，不自己算 ----
export type InstallState = 'idle' | 'running' | 'done' | 'failed'
/** 失败原因的分类（install_engine.sh / engine_win.py 的 FAILURE 行）：决定给用户的下一步 */
export type FailClass = 'network' | 'disk' | 'permission' | 'gpu_unsupported' | 'os_version' | 'memory' | 'memory_untested' | 'manual_model' | 'startup' | 'cancelled' | 'unknown'
/** 枚举也留一份数组：规整原始 dict 时要按白名单认（Core 的 JSON 可能被写坏，认不出的值一律当没给） */
const FAIL_CLASSES: readonly FailClass[] = ['network', 'disk', 'permission', 'gpu_unsupported', 'os_version', 'memory', 'memory_untested', 'manual_model', 'startup', 'cancelled', 'unknown']
/** install_progress 的 stage：脚本正走到哪一段（detect 探机器 / plan 定方案 / download 下引擎 / model 下权重 / unit 装配 / wait 等就绪 / done 完）。
 *  只认这 7 个，认不出的一律当没给——端上不原样透传脚本里的任意字符串。 */
export type InstallStage = 'detect' | 'plan' | 'download' | 'model' | 'unit' | 'wait' | 'done'
const STAGES: readonly InstallStage[] = ['detect', 'plan', 'download', 'model', 'unit', 'wait', 'done']
/** 装推理引擎的进度。前 6 项是老 Core 就有的话术（state / step / text / 失败分类）；后面 8 项是新 Core 在 text 之外补的量化进度，
 *  缺就是 None → 这里 null | undefined 都收。**全都可空**：老 Core 一个都不给时端上走流动条（progressPercent 回 undefined），
 *  绝不拿 0 假装「真的没开始」。 */
export type InstallProgress = {
  state: InstallState; step: string; step_label?: string; text: string; error?: string | null; fail_code?: FailClass | null; fail_text?: string | null
  percent?: number | null // 0–100
  done_gb?: number | null; total_gb?: number | null // 已下 / 要下（GB）
  mbps?: number | null // 当前下载速率
  eta_min?: number | null // 还要几分钟
  step_index?: number | null; step_total?: number | null // 第几步 / 共几步
  stage?: InstallStage | null
}
/** 什么都没有的进度：规整函数对 null / 非对象回它（state=idle，一句说明也不编） */
export const EMPTY_PROGRESS: InstallProgress = { state: 'idle', step: '', text: '' }
export type EnginePlan = {
  ok: boolean; label?: string; download_gb?: number; minutes?: number; disk_need_gb?: number; gpu?: string; vram_gb?: number; mem_gb?: number
  vram_need_gb?: number | null; vram_used_gb?: number | null; vram_free_gb?: number | null
  vram_busy?: boolean; vram_warning?: string
  already_running?: boolean; text?: string; reason?: string; progress?: InstallProgress
  /** 推荐模型（安装确认与 models.recover install_and_use 使用）；旧 Core / 旧计划可能没有。 */
  model?: string; model_id?: string
  /** 哪个平台怎么装：linux-x86_64 / linux-arm64 / macos-arm64 / windows-x86_64；backend：cuda / hip / sycl / metal；service：systemd / launchd / runkey / runtime */
  platform?: string; backend?: string; gpu_vendor?: string; unified_memory?: boolean; service?: string; context?: number; low_ram?: boolean
  /** ok=false 时：原因分类（fail_code）和脚本给的下一步（fail_text） */
  fail_code?: FailClass | null; fail_text?: string | null
}
/** 有限数字当数：数字，或数字字符串（Core 走 JSON，个别脚本会把数字写成 "12.5"）。
 *  NaN / Infinity / 空串 / 布尔 / 对象一律 undefined——进度条上宁可没有这一项，也不要把 NaN% 画出来 */
function toNum(v: unknown): number | undefined {
  if (typeof v === 'number') return Number.isFinite(v) ? v : undefined
  if (typeof v === 'string') {
    const s = v.trim()
    if (!s) return undefined
    const n = Number(s)
    return Number.isFinite(n) ? n : undefined
  }
  return undefined
}
/** 大小 / 速率 / 分钟数 / 步序号：负数没有意义（脚本算差、日志回绕），当没给 */
function toCount(v: unknown): number | undefined {
  const n = toNum(v)
  return n !== undefined && n >= 0 ? n : undefined
}
const pct = (n: number) => Math.min(100, Math.max(0, n))

/** 把 Core 给的那份原始 dict（models.engine_progress / engine_install / engine_plan.progress）规整成 InstallProgress。
 *  为什么要它：进度是脚本往日志里写的 JSON，字段可能缺、可能是字符串、也可能被写坏（percent=130、done 比 total 大）。
 *  口径在这里一次定死，组件只消费：缺失 → undefined（不是 0，0 是「真没开始」），字符串数字 → 数字，
 *  percent 夹到 0–100，done_gb 超过 total_gb 按 total 封顶，NaN / Infinity 丢掉，认不出的 stage 丢掉。
 *  **绝不抛**：读进度失败不该把「安装推理引擎」整块拖崩，原始值是 null / 字符串 / 数组时回 EMPTY_PROGRESS。 */
export function normalizeProgress(raw: unknown): InstallProgress {
  const o: Record<string, unknown> = raw && typeof raw === 'object' && !Array.isArray(raw) ? (raw as Record<string, unknown>) : {}
  const stRaw = typeof o.state === 'string' ? o.state : ''
  const state = (['idle', 'running', 'done', 'failed'] as readonly InstallState[]).find((s) => s === stRaw) ?? 'idle'
  const fcRaw = typeof o.fail_code === 'string' ? o.fail_code : ''
  const sgRaw = typeof o.stage === 'string' ? o.stage : ''
  const percent = toNum(o.percent)
  const total = toCount(o.total_gb)
  const done0 = toCount(o.done_gb)
  // done > total：要么脚本把两段的量加错了，要么 total 估小了。按 total 封顶——进度条不出 130%，也别让人以为还要再下一大截
  const done = done0 !== undefined && total !== undefined && done0 > total ? total : done0
  const idx = toCount(o.step_index)
  const steps = toCount(o.step_total)
  return {
    state,
    step: typeof o.step === 'string' ? o.step : '',
    text: typeof o.text === 'string' ? o.text : '',
    step_label: typeof o.step_label === 'string' ? o.step_label : undefined,
    error: typeof o.error === 'string' ? o.error : null,
    fail_code: FAIL_CLASSES.find((c) => c === fcRaw) ?? null,
    fail_text: typeof o.fail_text === 'string' ? o.fail_text : null,
    percent: percent === undefined ? undefined : pct(percent),
    done_gb: done,
    total_gb: total,
    mbps: toCount(o.mbps),
    eta_min: toCount(o.eta_min),
    step_index: idx === undefined ? undefined : Math.round(idx),
    step_total: steps === undefined ? undefined : Math.round(steps),
    stage: STAGES.find((s) => s === sgRaw),
  }
}

/** stage 变成用户看得懂的阶段名（页面上那行「正在…」的抬头）。7 个 stage 归成 4 段 + 完成：
 *  detect / plan 都还在准备（还没开始下载，用户等的是「它在看机器」）；download / model 都是在下东西（引擎和权重对用户是同一件事）；
 *  unit 是装配（装服务、写配置）；wait 是等就绪（拉起来、自检）。认不出的 stage 回空串——宁可这行不显示，也不显示英文码。 */
export function stageLabel(stage: InstallStage | string | null | undefined): string {
  switch (stage) {
    case 'detect':
    case 'plan': return t('准备')
    case 'download':
    case 'model': return t('下载引擎与模型')
    case 'unit': return t('装配')
    case 'wait': return t('等待就绪')
    case 'done': return t('完成')
    default: return ''
  }
}

/** 进度条该画到几（整数百分比）。有 percent 就用它（规整时已夹好，这里再夹一次防止调用方直接塞对象）；
 *  没有 percent 但知道 done/total 就换算（只有 total=0 时才不换算）；两样都没有 → undefined。
 *  为什么要区分 0 和 undefined：undefined 表示「不知道进度」，界面画流动条；0 是「真的还没开始下」，那是实打实的 0%。 */
export function progressPercent(p: Pick<InstallProgress, 'percent' | 'done_gb' | 'total_gb'> | null | undefined): number | undefined {
  if (!p) return undefined
  if (p.percent != null && Number.isFinite(p.percent)) return pct(p.percent)
  const d = p.done_gb
  const total = p.total_gb
  if (d != null && total != null && Number.isFinite(d) && Number.isFinite(total) && total > 0) return pct(Math.round((d / total) * 100))
  return undefined
}

/** 装引擎的进度轮询间隔（毫秒）。原来的 5000ms 让下载卡住时半分钟才动一格，观感像死了；
 *  2–3 秒既跟得上脚本写日志的节奏，也不至于把请求打满（Core 那边每秒只落一行 PROGRESS）。
 *  别的地方要更密 / 更疏就传自己的毫秒数（installPollMs(ms)），不传就是它。 */
export const INSTALL_POLL_MS = 2500
/** 取一次轮询间隔：调用方（EngineInstall）保持 INSTALL_POLL_MS 的调用形状就能拿到新默认值；
 *  想按场景覆盖就传参。小于 0.5 秒的、NaN、负数当没传——那几种只会把请求打爆或让 setInterval 打转。 */
export function installPollMs(ms?: number | null): number {
  return ms != null && Number.isFinite(ms) && ms >= 500 ? Math.round(ms) : INSTALL_POLL_MS
}

/** 要不要显示「安装推理引擎」：在装 / 装失败要显示（给进度或重试）；没装过的，计划可行且引擎没在跑才显示 */
export function showInstall(p: EnginePlan | null | undefined): boolean {
  if (!p) return false
  const st = p.progress?.state
  if (p.already_running) return false
  // running / failed 要展示进度或重试；历史 done 只代表上次任务结束，不等于现在仍可聊天。
  // 保留入口（「确认安装并使用」/重新检查），不再返回 false 把按钮和空状态一起藏掉。
  if (st === 'running' || st === 'failed' || st === 'done') return true
  return p.ok
}

/** 安装卡接管本次安装的进度及重试。保留需要用户挑选的真实模型。 */
export function installInFocus(plan: EnginePlan | null, view?: ModelRecoveryView | null): boolean {
  if (!showInstall(plan) && !canForceInstall(plan)) return false
  const r = view?.recovery
  if (r?.state === 'running') return r.action === 'install_and_use' || r.stage === 'installing'
  if (r?.choices?.some((ch) => ch.model && ch.action === 'verify_and_use')) return false
  return plan?.progress?.state === 'running' || plan?.progress?.state === 'failed'
    || (r?.action === 'install_and_use' && (r.state === 'failed' || r.state === 'cancelled'))
}

export function installEngineRows(rows: Engine[], focused: boolean): Engine[] {
  return sortEngines(rows).filter((e) => !focused || !!e.model || !!e.source_id)
}

/** 能直接接入的本机引擎优先。没有聊天模型、未获准接入的行不能挡住安装。 */
export function localEngineToConnect(rows: Engine[], view?: ModelRecoveryView | null) {
  return rows.find((e) => {
    if (e.where !== 'local' || e.state !== 'running' || e.chat_capable === false) return false
    const mode = engineConnectMode(e, view)
    return mode === 'adopt' || (mode === 'verify_and_use' && !!(e.engine_id || e.source_id))
  })
}

export function installPlanLine(p: EnginePlan): string {
  const name = p.label || enginePlanModel(p)
  const free = toCount(p.vram_free_gb)
  const need = toCount(p.vram_need_gb)
  const busy = !p.unified_memory && (p.vram_busy || (free != null && need != null && free < need))
  // 旧计划的警告把下载量当成了显存，使用独立的容量字段重新排版。
  if (busy || p.vram_warning || (lang === 'en' && !modelMessage(p.text))) {
    const en = lang === 'en'
    const amounts = [
      name,
      p.download_gb && (en ? `Download ~${p.download_gb} GB` : `下载约 ${p.download_gb} GB`),
      p.disk_need_gb && (en ? `Disk ${p.disk_need_gb} GB` : `磁盘需 ${p.disk_need_gb} GB`),
      p.minutes && t('约 {0} 分钟', p.minutes),
    ].filter(Boolean).join(' · ')
    const short = p.vram_gb != null && need != null && p.vram_gb < need
    if (!busy && !p.vram_warning) return amounts || installTitle(p, p.progress?.state)
    const warning = short ? t('显存不够跑这个模型，换个小一点的')
      : en ? 'GPU memory is in use. Free some before installing.' : '显存当前被占用，请先释放显存再安装。'
    const numbers = [free != null && (en ? `${free} GB free` : `空闲 ${free} GB`),
      need != null && (en ? `~${need} GB needed` : `预计需 ${need} GB`)].filter(Boolean).join(' · ')
    return [amounts, numbers, warning].filter(Boolean).join(' · ')
  }
  const text = installMessage(p.text) || installTitle(p, p.progress?.state)
  return name && !text.includes(name) ? `${name} · ${text}` : text
}

/** 旧版 Core 曾把异常、响应体和配置说明拼进面向用户的字段。 */
export function modelMessage(value?: string | null): string {
  const text = typeof value === 'string' ? value.trim() : ''
  if (lang === 'en' && /[\u3400-\u9fff]/.test(text)) return ''
  if (/[\r\n{}]|\b(?:\w+(?:Error|Exception)|Traceback)\b|\berror\s*:|Expecting value: line|database is locked|\[Errno \d+\]|Incorrect API key provided|\bsk-[\w-]+|\bHTTP\s+\d{3}\b|所有模型\/provider/i.test(text)) return ''
  if (/(?:^|\s)at \S+ \(|(?:^|[\s（:："'])(?:\/(?:[^/\s]+\/)+|[a-z]:[\\/])|\.toml\b|familiar\.env|token_file|finish_reason|max_tokens|keep_alive|PAM_CONTEXT_TIER|first_token_timeout_s|JSON Schema/i.test(text)) return ''
  if (/引擎自报 未知|资源租约|资源协调器|凭据文件|shared resource lease|credential file|resource authority/i.test(text)) return ''
  return text
}

/** 安装器旧日志中可能包含命令、环境变量和下载地址，不能用作界面文案。 */
export function installMessage(value?: string | null): string {
  const text = modelMessage(value)
  return /install_engine[.]sh|--allow-untested|[a-z][a-z0-9+.-]*:\/\/|www\./i.test(text) || /\b(?:STRATA|ENGINE|HF|XDG|MODELSCOPE|HTTPS?|ALL|NO)_[A-Z0-9_]+\b/i.test(text) ? '' : text
}

/** 装不了、但值得告诉用户为什么：机器上有显卡 / 是 Mac / 是系统太旧等有明确原因的。
 *  一块显卡都没有的机器（普通云主机）不显示——那里本来就不是跑本机模型的地方，只留填 API key / 口令 */
export function showUnavailable(p: EnginePlan | null | undefined): boolean {
  if (!p || p.ok || p.already_running || showInstall(p)) return false
  if (!p.reason || !p.fail_code || p.fail_code === 'unknown') return false
  if (p.fail_code === 'gpu_unsupported' && !p.gpu && p.platform !== 'macos-arm64') return false
  return true
}

/** 进聊闸门的三个相位（BUG-45 / D4）：进屏同时问「这台机器能装什么」（engine_plan）和「已经装好什么」（discover，含没在跑的）。
 *  - checking：还没问完。只摆标题和两个常驻次级入口，不下结论（老 Core 没有 engine_plan 时也停在这里，闸门不因此卡死）；
 *  - choose：有得选——已经装好的引擎（在跑的点「接上」、停着的点「启动」）或「帮我装一个」（engine_install）；
 *  - unsupported：这台机器跑不了本机模型（显卡 / 系统 / 内存）：直出 Core 写的原因，直达填 API Key。 */
export type GatePhase = 'checking' | 'unsupported' | 'choose'
export function gatePhase(plan: EnginePlan | null | undefined, found: Pick<DiscoverResult, 'engines'> | null | undefined): GatePhase {
  if (found?.engines.length) return 'choose' // 已经探到引擎（在跑 / 停着）：先让人接上或启动，装机的事往后放
  if (!plan) return 'checking' // 计划还没回来：什么结论都别说
  if (showInstall(plan) || plan.already_running || plan.progress?.state === 'done') return 'choose'
  if (found) return 'unsupported' // 计划说这台机器装不了、也没有现成的引擎
  return showUnavailable(plan) ? 'unsupported' : 'checking' // 有明确原因就先说；没有（云主机）等 discover 回来再定
}

/** 内存比上游实测过的小：默认不装，用户明确点「仍然安装」才带 allow_untested */
export const canForceInstall = (p: EnginePlan | null | undefined) => !!p && !p.ok && p.fail_code === 'memory_untested'

/** 装失败时给人看的：原因，加上「接下来怎么办」（Core 按失败分类写好） */
export function failureLine(p: Pick<InstallProgress, 'text' | 'error' | 'fail_text'> | null | undefined): string {
  if (!p) return ''
  const why = installMessage(p.error || p.text)
  const next = installMessage(p.fail_text)
  return next && !why.includes(next) ? `${why} ${next}`.trim() : why
}

/** 失败分类对应的「原因」半句（下一步由 Core 按分类写好，见 install_engine.sh next_for） */
export function failCause(cls: FailClass | null | undefined): string {
  switch (cls) {
    case 'network': return t('下载没完成。')
    case 'disk': return t('磁盘空间不够。')
    case 'permission': return t('没有权限写安装位置。')
    case 'gpu_unsupported': return lang === 'en' ? 'The Agent Computer cannot run this engine.' : 'Agent Computer 无法运行这个引擎。'
    case 'os_version': return t('系统版本太旧。')
    case 'memory': return t('内存不够放下这个模型。')
    case 'memory_untested': return t('内存比官方测过的小。')
    case 'manual_model': return t('这块显卡要先自己准备模型文件。')
    case 'startup': return t('引擎装好了，但没能启动。')
    case 'cancelled': return t('已取消安装。')
    default: return ''
  }
}

/** 装失败时页面上的两部分：line = 分类原因 + 下一步；detail = 脚本 / 引擎给的原始报错（多半是英文），只放进「查看详情」。
 *  分类只认 Core 给的 fail_code、下一步只认 fail_text；Core 没分出类别（unknown / 没给）时 line 是通用一句，端上不按原文猜 */
export function failureView(p: Pick<InstallProgress, 'text' | 'error' | 'fail_text' | 'fail_code'> | null | undefined): { line: string; detail: string | null } {
  if (!p) return { line: '', detail: null }
  const raw = installMessage(p.error || p.text)
  const next = installMessage(p.fail_text)
  if (p.fail_code === 'cancelled') return { line: '', detail: null }
  if (p.fail_code && p.fail_code !== 'unknown') {
    const cause = failCause(p.fail_code)
    const line = next.includes(cause) ? next : [cause, next].filter(Boolean).join(' ')
    const detail = raw && !line.includes(raw) && !raw.includes(line) && (!next || !raw.includes(next)) ? raw : null
    return { line, detail }
  }
  const f = installFailure(raw)
  return { line: next && !f.line.includes(next) ? `${f.line} ${next}`.trim() : f.line, detail: f.detail }
}

/** 装不了那一行的小字：原因 + 下一步。
 *  WP-2（修 D5 / D10 的重复句）：Core 的 reason（硬件事实）和 fail_text（下一步）有时说的是同一件事，
 *  直接拼会出「这台机器跑不动 Strata 这台机器跑不了 Strata」——两段互相包含时只说一次。 */
export function unavailableLine(p: EnginePlan): string {
  const why = installMessage(p.reason)
  const next = installMessage(p.fail_text)
  if (!why || !next) return why || next
  return why.includes(next) || next.includes(why) ? why : `${why} ${next}`
}

/** 按钮上的字：「安装推理引擎（约 N 分钟、占 X GB）」，N 和 X 来自计划；装失败是「重试安装」 */
export function installTitle(p: EnginePlan, st: InstallState | undefined): string {
  if (st === 'failed') return t('重试安装（接着已下好的继续）')
  if (st === 'running') return t('正在安装推理引擎')
  const gb = p.disk_need_gb ?? p.download_gb
  return p.minutes && gb ? t('安装推理引擎（约 {0} 分钟、占 {1} GB）', p.minutes, gb) : t('安装推理引擎')
}

/** 新契约的引擎状态标签：Core 说明它是运行中、缺聊天模型、已安装未启动还是加载中，页面不再按 kind 猜。 */
export function engineStatus(e: Pick<Engine, 'state' | 'chat_capable' | 'installation' | 'model'>): { label: string; tone: 'ok' | 'warn' | 'bad' | '' } {
  if (e.state === 'installing') return { label: t('正在安装引擎和模型'), tone: 'warn' }
  if (e.state === 'starting') return { label: t('正在加载模型'), tone: 'warn' }
  if (e.state === 'stopped') return { label: e.installation === 'managed' ? t('已安装，未启动') : t('已停止'), tone: 'warn' }
  if (e.state === 'failed') return { label: t('启动失败'), tone: 'bad' }
  if (e.state === 'no_chat_model' || (e.state === 'running' && e.chat_capable === false)) return { label: t('缺少可聊天的模型'), tone: 'bad' }
  const rawAv = (e as Pick<Partial<Engine>, 'availability'>).availability
  const av = typeof rawAv === 'string' ? rawAv : null
  if (e.state === 'running' && av && av !== 'ready') {
    const label = availabilityText({ id: '', availability: av })
    return { label: label || t('暂时不可用'), tone: av === 'offline' || av === 'unverified' || av === 'limited' ? 'warn' : 'bad' }
  }
  if (e.state === 'running' && e.chat_capable !== false && e.model) return { label: t('引擎运行中'), tone: 'ok' }
  if (e.state === 'running') return { label: t('引擎运行中，尚未确认'), tone: 'warn' }
  return { label: t('暂时无法确认引擎状态'), tone: 'warn' }
}

/** 新 Core 给 actions 时只按 actions；旧 Core 没有 actions 时不冒充新动作。 */
export function engineCanStartAndUse(e: Engine): boolean {
  if (e.start_allowed === false) return false
  if (Array.isArray(e.actions)) return e.actions.includes('start_and_use') && e.chat_capable !== false
  return false // 旧 Core 没有 start_and_use 恢复动作：走普通 models.engine_start（canStart 那一路）
}

/** 外部引擎的普通启动：Core 显式给 actions:["start"] 时转到原 models.engine_start({kind})。 */
export function engineCanPlainStart(e: Engine): boolean {
  if (e.start_allowed === false) return false
  return Array.isArray(e.actions) && e.actions.includes('start') && e.chat_capable !== false
}

export function engineCanVerifyAndUse(e: Engine): boolean {
  return Array.isArray(e.actions) && e.actions.includes('verify_and_use') && e.chat_capable !== false
}

/** 一台引擎当前该走哪条连接动作。新版统一恢复契约下，运行中的本机引擎（即使 discover 仍为兼容给出 adopt）
 *  也走精确 verify_and_use，由 Core 的 recovery operation 持续推进 stage / 终态；旧 Core 才保留 models.adopt。 */
export type EngineConnectMode = 'start_and_use' | 'verify_and_use' | 'adopt' | 'install_and_use' | 'start'
export function engineConnectMode(e: Engine, view?: ModelRecoveryView | null): EngineConnectMode | null {
  if (engineCanStartAndUse(e)) return 'start_and_use'
  if (engineCanVerifyAndUse(e)) return 'verify_and_use'
  // 精确恢复只针对本机实例（engine_id 只在本机发现里有意义）；局域网引擎保持显式 adopt，
  // 否则 Core 会按本机实例查不到而报「没有找到这个本机引擎实例」。
  if (hasPreciseRecovery(view) && e.where === 'local' && canAdopt(e) && !!e.engine_id) return 'verify_and_use'
  if (Array.isArray(e.actions) && e.actions.includes('install_and_use')) return 'install_and_use'
  if (canAdopt(e)) return 'adopt'
  if (engineCanPlainStart(e)) return 'start'
  if (!Array.isArray(e.actions) && canStart(e)) return 'start'
  return null
}

/** 等待类状态：不做启动/接入按钮，交给 Core 的 recovery 进度与刷新。 */
export function engineWaiting(e: Engine): boolean {
  return e.state === 'installing' || e.state === 'starting' || (Array.isArray(e.actions) && e.actions.includes('wait') && !e.actions.includes('start_and_use'))
}

export function engineStartButtonLabel(e: Engine): string {
  if (Array.isArray(e.actions) && e.actions.includes('start_and_use')) return t('启动并使用')
  return e.state === 'failed' ? t('重新启动') : t('启动')
}

export function enginePlanModel(p: EnginePlan | null | undefined): string {
  return (p?.model || p?.model_id || '').trim()
}
