// 语音输入（voice_input 模块，docs/design/voice-input.md）：点麦克风 → 识别 → 文字流式填进输入框 → 用户改完再发。
// 三个引擎，按端排顺序（pickEngine）：
//   native：Mac 壳（__PAM_NATIVE__.capabilities 含 dictation），桥消息 dictation.status/start/stop/cancel，结果经 pamNative.dictation 推回（macos Dictation.swift）
//   web：浏览器 SpeechRecognition 且支持 processLocally（Chrome 新版）；available() 不是 available/downloadable/downloading 就当没有
//   core：交给 Core 识别——getUserMedia + AudioWorklet 取样、重采样 16 kHz、0x56 二进制帧经当前连接发出，收 voice.transcript（整句）
// 顺序：Mac 壳 native → core；Windows 壳（没有系统识别）直接 core，不试浏览器内核自带识别；独立浏览器 web → core；都不行 none，麦克风不出现。
// core 的前提：hello_ok.voice.server.available，或 reason=no_model（有引擎、模型还没下，点了就开始下）；壳里还要壳声明 mic 能力；页面是安全上下文。
// 桌面壳不内置识别引擎。状态和 Android（voice/VoiceInput.kt、ui/Dictation.kt）对齐：启动途中取消就不开录音；停止后最终结果最多等 FINAL_WAIT_MS，到点按已写进框的字收尾；
// 一次最长 MAX_MS；页面切到后台（标签页隐藏、窗口最小化）就停，已识别的字留在框里。
import { useSyncExternalStore } from 'react'
import { isNative, nativeCall, nativePost } from './bridge'
import { locale, t as tr } from './i18n'
import { RATE, Resampler, frames, toPcm16 } from './pcm'
import { openMic, type MicHandle } from './micCapture'

export type Engine = 'native' | 'web' | 'core' | 'none'
/** idle 可以开始；starting 在要权限 / 开录音 / 等 Core 回话（没模型时是下载中，见 progress）；preparing 浏览器在装这种语言的本机识别包；listening 在听；stopping 已停录音、等最后一段 */
export type Phase = 'idle' | 'starting' | 'preparing' | 'listening' | 'stopping'
export type Reason = 'unsupported_browser' | 'unsupported_locale' | 'no_on_device' | 'denied' | 'speech_denied' | 'restricted' | 'no_mic' | 'mic_busy' | 'failed' | 'no_speech' | 'install_failed'
  | 'no_engine' | 'server_busy' | 'server_down' | 'insecure_context' | 'model_ask'

/** 原因码 → 这一次怎么办（每个码必须有一项，漏写编不过）：
 *  core = 引擎不可用类：这一次自动改用 core（core 可用时）；show = 用户或硬件类 / 其余：不回落，直接显示。 */
export const FALLBACK: Record<Reason, 'core' | 'show'> = {
  no_on_device: 'core', unsupported_locale: 'core', install_failed: 'core', failed: 'core', no_engine: 'core',
  denied: 'show', mic_busy: 'show', no_mic: 'show', no_speech: 'show',
  unsupported_browser: 'show', speech_denied: 'show', restricted: 'show', server_busy: 'show', server_down: 'show', insecure_context: 'show', model_ask: 'show',
}
/** 壳回的码和这里的 Reason 同名（Mac Dictation.swift）；不认识的当 failed */
const REASONS = Object.keys(FALLBACK) as Reason[]
const wire = (r: unknown, dflt: Reason = 'failed'): Reason => typeof r === 'string' && REASONS.includes(r as Reason) ? (r as Reason) : dflt

/** 停止后最多等最终结果多久（契约「听写收尾」：8 秒，同 Android ServerDictationEngine 的 finish 超时；Core 收尾要跑最后一段解码） */
export const FINAL_WAIT_MS = 8000
/** 一次最长（同 Mac Dictation.maxSeconds）：忘了点停也会自己停，文字留在输入框 */
export const MAX_MS = 120_000
/** core 引擎：start 返回前采到的音频最多先攒这么多字节（约 10 秒），返回后补发 */
const QUEUE_MAX = RATE * 2 * 10
export interface DictationState { engine: Engine; phase: Phase; reason: Reason | null; checked: boolean
  /** Core 在下识别模型时的进度（have / size 字节）；没在下是 null */
  progress: { have: number; size: number } | null }

/** 不可用 / 出错原因 → 给用户看的一句话（按钮 title 和点了以后的提示）；server_busy / server_down 同 Android vs_why_busy / vs_why_error */
export function reasonText(r: Reason | null): string {
  switch (r) {
    case null: return ''
    case 'unsupported_browser': return tr('这个浏览器不支持本机语音识别，可以用 Familiar Mac 版或新版 Chrome')
    case 'unsupported_locale': case 'no_on_device': return tr('这台设备不支持本机识别这种语言')
    case 'denied': return tr('没有麦克风权限，可以在系统设置 › 隐私与安全性 › 麦克风里打开')
    case 'speech_denied': return tr('没有语音识别权限，可以在系统设置 › 隐私与安全性 › 语音识别里打开')
    case 'restricted': return tr('这台设备限制了麦克风或语音识别')
    case 'no_mic': return tr('没有找到麦克风')
    case 'mic_busy': return tr('麦克风正被别的 App 占用')
    case 'no_speech': return tr('没听到声音，再试一次')
    case 'failed': case 'no_engine': return tr('识别没成功，再试一次')
    case 'install_failed': return tr('本机识别的语言包没下载成功，检查网络后再试')
    case 'server_busy': return tr('服务器识别正忙，稍后再试')
    case 'server_down': return tr('服务器识别出错了，稍后再试')
    case 'model_ask': return tr('服务器识别要先下载约 {0} MB 的语音模型。再点一次麦克风表示同意下载', modelMb)
    case 'insecure_context': return '' // 只用于内部判断（麦克风不出现），不显示文字
  }
}
/** 这些原因换个时机还能好（点了以后才知道），不让按钮一直灰着 */
const TRANSIENT: Reason[] = ['model_ask', 'no_speech', 'failed', 'mic_busy', 'install_failed', 'server_busy', 'server_down']
/** 按钮常驻灰掉的原因（不可用）；transient 的只提示一次 */
export const blocking = (s: DictationState) => s.engine === 'none' || (!!s.reason && !TRANSIENT.includes(s.reason))

/** 已有文字 + 本次识别文字：中文直接接上，英文 / 数字之间补一个空格 */
export function joinText(base: string, said: string): string {
  if (!said) return base
  if (!base) return said
  const a = base[base.length - 1], b = said[0]
  return /\s/.test(a) || /\s/.test(b) || !(/[A-Za-z0-9.,!?;:]/.test(a) && /[A-Za-z0-9]/.test(b)) ? base + said : base + ' ' + said
}

/** hello_ok.voice.server / voice.model 维护的 Core 识别状态（旧 Core 没有这个字段 = 不可用） */
export interface ServerVoice { available: boolean; reason: string | null; model?: { state: string; have: number; size: number; error?: string; ask?: boolean } }
/** Core 能识别 = available，或 no_model（有引擎、模型还没下，点了就开始下）；off / no_engine / engine_failed 不算 */
export const coreUsable = (v: ServerVoice | null) => !!v && (v.available === true || v.reason === 'no_model')

export interface PickEnv { native: boolean; nativeCaps: unknown; SR: unknown; secure: boolean; core: boolean
  /** 系统自带识别（native / web）这次探测报了「引擎不可用」类原因：改用 core */
  down?: boolean }
/** 这台设备用哪种引擎（只看能力，不看权限）：Mac 壳 native → core；其余壳（Windows）直接 core；浏览器 web → core；安全上下文才有 web / core */
export function pickEngine(env: PickEnv): Engine {
  const caps = Array.isArray(env.nativeCaps) ? env.nativeCaps : []
  const SR = env.SR as { available?: unknown; prototype?: object } | undefined
  const coreOk = env.secure && env.core && (!env.native || caps.includes('mic'))
  let base: Engine
  if (env.native) base = caps.includes('dictation') ? 'native' : (coreOk ? 'core' : 'none')
  else if (env.secure && SR && typeof SR.available === 'function' && SR.prototype && 'processLocally' in SR.prototype) base = 'web'
  else base = coreOk ? 'core' : 'none'
  if (env.down && (base === 'native' || base === 'web')) return coreOk ? 'core' : (base === 'web' ? 'none' : base)
  return base
}

type Listener = (kind: 'partial' | 'final', text: string) => void
const subs = new Set<() => void>()
const SRCtor = () => (window as any).SpeechRecognition as any
const secure = () => { try { return !!window.isSecureContext } catch { return false } }
const caps = () => (window as any).__PAM_NATIVE__?.capabilities
const env = (down = false): PickEnv => ({ native: isNative(), nativeCaps: caps(), SR: SRCtor(), secure: secure(), core: coreUsable(server), down })
let server: ServerVoice | null = null
let modelAsked = false // 已提示过「要下载模型」：下一次点麦克风才算同意
let modelMb = 76 // 提示里写的体积（取 Core 回的 model.size）
let state: DictationState = { engine: 'none', phase: 'idle', reason: null, checked: false, progress: null }
let onText: Listener | null = null
let nativeSession = 0
let rec: any = null
/** 这一次实际用的引擎（系统识别起不来时这一次改用 core，和 state.engine 可能不同） */
let runEngine: Engine = 'none'
/** 每次开始 / 取消加一：启动途中（等权限框、装语言包）被取消或顶掉的那一次，等完了不再开录音 */
let epoch = 0
let finalTimer: ReturnType<typeof setTimeout> | null = null
let capTimer: ReturnType<typeof setTimeout> | null = null
const set = (p: Partial<DictationState>) => { state = { ...state, ...p }; subs.forEach((f) => f()) }
const clearTimers = () => { if (finalTimer) clearTimeout(finalTimer); if (capTimer) clearTimeout(capTimer); finalTimer = capTimer = null }
/** 这一次结束：回到 idle，之后来的结果不再往框里写 */
const finish = (p: Partial<DictationState> = {}) => {
  clearTimers(); if (cs) closeSession(cs); rec = null; onText = null; waitingModel = false
  set({ phase: 'idle', progress: null, ...p })
  if (dirty) { dirty = false; void refresh() }
}
let dirty = false

try {
  state.engine = pickEngine(env())
  if (state.engine === 'none') state.reason = !secure() ? 'insecure_context' : isNative() ? 'no_on_device' : 'unsupported_browser'
} catch { /* 非浏览器环境（单测） */ }

// ---- core 引擎：一次听写 = 一个 CoreSession ----
/** Core 连接里听写用到的部分（CoreClient 满足它；单测用假的） */
export interface CoreLink {
  request(method: string, params?: Record<string, unknown>, timeoutMs?: number): Promise<any>
  sendBinary(b: Uint8Array): boolean
  on(l: (e: { event: string; payload?: any }) => void): () => void
}
interface CoreSession { mic: MicHandle | null; rs: Resampler | null; id: string | null; streamNo: number; ready: boolean; queue: Uint8Array[]; queued: number; heard: string }
let link: CoreLink | null = null
let cs: CoreSession | null = null
/** 点了麦克风、Core 回「模型还没下好」：阶段留在 starting 显示进度，等 voice.model */
let waitingModel = false
/** 测试缝：换掉真麦克风（getUserMedia + AudioWorklet） */
let micOpener: (cb: (x: Float32Array) => void) => Promise<MicHandle> = openMic
export const setMicOpener = (f: typeof micOpener | null) => { micOpener = f ?? openMic }

/** getUserMedia 的错误 → 原因码（F3） */
export function micReason(e: unknown): Reason {
  switch ((e as { name?: string } | null)?.name) {
    case 'NotAllowedError': case 'SecurityError': return 'denied'
    case 'NotFoundError': case 'OverconstrainedError': return 'no_mic'
    case 'NotReadableError': case 'AbortError': return 'mic_busy'
    default: return 'failed'
  }
}
/** Core 的错误码 → 原因码：busy → server_busy；idle_timeout → no_speech；其余（engine_failed / bad_frame / not_available / 没连上 / 超时）→ server_down */
export const serverReason = (code: unknown): Reason => code === 'busy' ? 'server_busy' : code === 'idle_timeout' ? 'no_speech' : 'server_down'

/** 收掉某一次听写自己的麦克风和缓冲；只有它仍是当前这一次时才清 cs——迟到的旧回包不能关掉新会话 */
function closeSession(s: CoreSession) {
  if (cs === s) cs = null
  s.queue = []; s.queued = 0
  try { s.mic?.stop() } catch { /* 已停 */ }
}
function cancelRemote(id: string | null | undefined) {
  if (id) void link?.request('voice.dictation.cancel', { dictation_id: id }, 5000).catch(() => {})
}
function feed(s: CoreSession, x: Float32Array) {
  if (cs !== s || !s.mic) return
  const pcm = toPcm16((s.rs ??= new Resampler(s.mic.rate)).push(x))
  if (!pcm.length) return
  if (!s.ready) { // start 还没返回：先攒着，不发
    s.queue.push(pcm); s.queued += pcm.length
    while (s.queued > QUEUE_MAX && s.queue.length) s.queued -= s.queue.shift()!.length
    return
  }
  send(s, pcm)
}
function send(s: CoreSession, pcm: Uint8Array) {
  for (const f of frames(s.streamNo, pcm)) if (!link?.sendBinary(f)) { lose(s); return }
}
/** 发不出去（连接没了）：停麦克风，已识别的字留在框里 */
function lose(s: CoreSession) {
  if (cs !== s) return
  finish({ reason: 'server_down' })
}

async function startCore(my: number) {
  const gone = () => my !== epoch
  const c = link
  if (!c) { finish({ reason: 'server_down' }); return }
  const s: CoreSession = { mic: null, rs: null, id: null, streamNo: 0, ready: false, queue: [], queued: 0, heard: '' }
  cs = s
  try { s.mic = await micOpener((x) => feed(s, x)) } catch (e) { if (!gone()) finish({ reason: micReason(e) }); return }
  if (gone()) { try { s.mic.stop() } catch { /* 已停 */ } return }
  let r: any
  try { r = await c.request('voice.dictation.start', { sample_rate_hz: RATE }, 8000) } catch (e: any) {
    if (gone()) { closeSession(s); return }
    const m = e?.code === 'not_available' ? e?.data?.model : null
    if (m && typeof m === 'object' && m.ask === true) { // 新装还没问过：第一次点只说明要下载，再点一次才算同意（D-PRO-11）
      closeSession(s); modelSeen(m)
      if (!modelAsked) { modelAsked = true; modelMb = Math.max(1, Math.round((Number(m.size) || 0) / 1048576)); finish({ reason: 'model_ask' }); return }
      try { await c.request('voice.model.download', {}, 8000) } catch { finish({ reason: 'server_down' }); return }
      modelAsked = false
      waitingModel = true
      set({ phase: 'starting', progress: progressOf(m) })
      return
    }
    if (m && typeof m === 'object') { // 模型还没下好：Core 已开始下；这一次显示进度，下好后用户再点
      closeSession(s); modelSeen(m); waitingModel = true
      set({ phase: 'starting', progress: progressOf(m) })
      return
    }
    finish({ reason: serverReason(e?.code) }); return
  }
  if (gone()) { closeSession(s); cancelRemote(r?.dictation_id); return }
  if (typeof r?.dictation_id !== 'string' || typeof r?.stream_no !== 'number') { closeSession(s); cancelRemote(r?.dictation_id); finish({ reason: 'server_down' }); return }
  s.id = r.dictation_id; s.streamNo = r.stream_no; s.ready = true
  set({ phase: 'listening' }) // start 返回之后才是 listening
  capTimer = setTimeout(stop, MAX_MS)
  const q = s.queue; s.queue = []; s.queued = 0
  for (const b of q) { if (cs !== s) return; send(s, b) }
}

const progressOf = (m: { have?: number; size?: number }) => ({ have: Number(m.have) || 0, size: Number(m.size) || 0 })
/** 记下 Core 模型状态（hello_ok / voice.model / not_available 都走这里）；ready = 可用了 */
function modelSeen(m: NonNullable<ServerVoice['model']>) {
  const ready = m.state === 'ready'
  server = { available: ready, reason: ready ? null : 'no_model', model: m }
}

/** 挂到连接上（main.tsx 里和 attachModules 一起）：hello_ok 读 voice.server，voice.model 更新进度，听写的下行帧按 id 认 */
export function attachDictation(c: CoreLink) {
  if (attached.has(c)) return
  attached.add(c)
  link = c
  c.on((e) => {
    if (link !== c) return
    const f = e.payload
    switch (e.event) {
      case '_connected': link = c; server = serverOf(f); void refresh(); break
      case '_disconnected': server = null; if (cs) finish({ reason: 'server_down' }); else if (waitingModel) finish(); void refresh(); break
      case 'voice.model': {
        if (!f || typeof f.state !== 'string') break
        modelSeen({ state: f.state, have: Number(f.have) || 0, size: Number(f.size) || 0, ...(f.error ? { error: String(f.error) } : {}) })
        if (waitingModel) {
          if (f.error) finish({ reason: 'server_down' })
          else if (f.state === 'ready') finish() // 回到空闲、麦克风可用；不自动开麦，用户再点一次
          else set({ progress: progressOf(f) })
        }
        void refresh(); break
      }
      case 'voice.transcript': {
        if (!cs || !f || f.id !== cs.id || f.role === 'assistant' || typeof f.text !== 'string') break
        const text = f.text.trim()
        if (text && text !== cs.heard) { cs.heard = text; onText?.(f.endpoint ? 'final' : 'partial', text) }
        if (f.endpoint && state.phase === 'listening') stop() // Core 判出说完了
        break
      }
      case 'voice.error':
        if (cs && f && f.id === cs.id) finish({ reason: serverReason(f.error?.code) })
        break
    }
  })
}
const attached = new WeakSet<object>()
function serverOf(hello: any): ServerVoice | null {
  const v = hello?.voice?.server
  if (!v || typeof v !== 'object') return null
  const m = v.model
  return { available: v.available === true, reason: typeof v.reason === 'string' ? v.reason : null,
    ...(m && typeof m === 'object' ? { model: { state: String(m.state), have: Number(m.have) || 0, size: Number(m.size) || 0, ...(m.error ? { error: String(m.error) } : {}) } } : {}) }
}

// 原生推来的识别结果；只认当前这一次
const pn = (globalThis as any).window?.pamNative
if (pn) pn.dictation = (e: { session: number; kind: string; text?: string; reason?: string; os_code?: number }) => {
  if (!e || e.session !== nativeSession || runEngine !== 'native' || (state.phase !== 'listening' && state.phase !== 'stopping')) return
  if ((e.kind === 'partial' || e.kind === 'final') && e.text != null) onText?.(e.kind, e.text)
  else if (e.kind === 'error') {
    if (typeof e.os_code === 'number') console.warn('dictation: speech recognition failed, os_code=' + e.os_code) // 只进日志 / 诊断，不显示
    set({ reason: wire(e.reason) })
  }
  else if (e.kind === 'end') finish()
}

// 切到后台（标签页隐藏、窗口最小化、Mac 壳窗口收起）：停，已识别的字留在框里。Mac 壳切走 App、锁屏、睡眠由原生停（Dictation.swift）
try { document.addEventListener('visibilitychange', () => { if (document.hidden) stop() }) } catch { /* 非浏览器环境 */ }

/** 查一次能不能用（不弹权限框）：页面打开、窗口回到前台、握手到达 / 断线 / 模型下好时调，权限改了能跟上 */
export async function refresh() {
  if (state.phase !== 'idle') { dirty = true; return }
  const base = pickEngine(env())
  let reason: Reason | null = null, gone = false
  if (base === 'native') {
    const r = await nativeCall<{ available: boolean; reason?: string }>({ type: 'dictation.status', lang: locale })
    if (r) reason = r.available ? null : wire(r.reason)
    else { reason = 'no_on_device'; gone = true } // 旧版原生不认识这条
  } else if (base === 'web') {
    try {
      const a = await SRCtor().available({ langs: [locale], processLocally: true })
      if (a === 'unavailable') reason = 'unsupported_locale'
    } catch { reason = 'unsupported_browser' }
  }
  if (state.phase !== 'idle') { dirty = true; return }
  const engine = pickEngine(env(!!reason && FALLBACK[reason] === 'core')) // 系统自带识别报了「引擎不可用」类原因：改用 core
  if (engine === 'core') set({ engine, reason: state.reason && TRANSIENT.includes(state.reason) ? state.reason : null, checked: true }) // 刚报过的「再试一次」类提示留给输入栏取走
  else if (engine === 'none') set({ engine, reason: reason ?? (state.reason && TRANSIENT.includes(state.reason) ? state.reason : !secure() ? 'insecure_context' : isNative() ? 'no_on_device' : 'unsupported_browser'), checked: true })
  else if (gone) set({ engine: 'none', reason, checked: true })
  else set({ engine, reason, checked: true })
}

/** 这一次系统识别起不来、原因是「引擎不可用」类：能改用 core 就改（返回 true，已接手） */
async function fallbackToCore(my: number, reason: Reason): Promise<boolean> {
  if (FALLBACK[reason] !== 'core' || pickEngine(env(true)) !== 'core') return false
  runEngine = 'core'
  await startCore(my)
  return true
}

/** 开始听；文字经 listener 回来（partial 会被后一条替换，final 是这一段的定稿） */
export async function start(listener: Listener) {
  if (state.phase !== 'idle' || state.engine === 'none') return
  const my = ++epoch
  const gone = () => my !== epoch
  onText = listener
  runEngine = state.engine
  set({ phase: 'starting', reason: null, progress: null })
  if (state.engine === 'core') { await startCore(my); return }
  if (state.engine === 'native') {
    const r = await nativeCall<{ session?: number; error?: string }>({ type: 'dictation.start', lang: locale })
    if (gone()) { if (r?.session && state.phase === 'idle') nativePost({ type: 'dictation.cancel' }); return } // 旧壳不认取消：开起来了也收掉
    if (!r || r.error || !r.session) {
      if (r?.error === 'cancelled') { finish(); return }
      const why = wire(r?.error)
      if (await fallbackToCore(my, why)) return
      finish({ reason: why }); return
    }
    nativeSession = r.session
    set({ phase: 'listening' })
    return
  }
  const SR = SRCtor()
  try {
    const a = await SR.available({ langs: [locale], processLocally: true })
    if (gone()) return
    if (a === 'unavailable') { if (await fallbackToCore(my, 'unsupported_locale')) return; finish({ engine: 'none', reason: 'unsupported_locale' }); return }
    if (a !== 'available') {
      set({ phase: 'preparing' })
      const ok = await SR.install({ langs: [locale], processLocally: true })
      if (gone()) return
      if (!ok) { if (await fallbackToCore(my, 'install_failed')) return; finish({ reason: 'install_failed' }); return }
    }
  } catch { if (!gone()) { if (await fallbackToCore(my, 'failed')) return; finish({ reason: 'failed' }) } return }
  const r = new SR()
  r.lang = locale; r.processLocally = true; r.interimResults = true; r.continuous = true
  let done = ''
  r.onresult = (ev: any) => {
    if (rec !== r) return
    let interim = ''
    for (let i = ev.resultIndex; i < ev.results.length; i++) {
      const res = ev.results[i]
      if (res.isFinal) done += res[0].transcript; else interim += res[0].transcript
    }
    onText?.(interim ? 'partial' : 'final', done + interim)
  }
  r.onerror = (ev: any) => {
    if (rec !== r) return
    const m: Record<string, Reason> = { 'not-allowed': 'denied', 'service-not-allowed': 'speech_denied', 'audio-capture': 'no_mic', 'no-speech': 'no_speech', 'language-not-supported': 'unsupported_locale' }
    if (ev.error !== 'aborted') set({ reason: m[ev.error] ?? 'failed' })
  }
  r.onend = () => { if (rec === r) finish() }
  rec = r
  try { r.start() } catch { rec = null; if (await fallbackToCore(my, 'failed')) return; finish({ reason: 'failed' }); return }
  set({ phase: 'listening' })
  capTimer = setTimeout(stop, MAX_MS)
}

/** 停录音，等最后一段识别完（phase 回到 idle 时文字已经定了）；最多等 FINAL_WAIT_MS，到点按已写进框的字收尾。
 *  还没开始录音（等权限框、装语言包、等模型下载）时等于取消 */
export function stop() {
  if (state.phase === 'starting' || state.phase === 'preparing') { cancel(); return }
  if (state.phase !== 'listening') return
  const my = epoch
  if (capTimer) { clearTimeout(capTimer); capTimer = null }
  set({ phase: 'stopping' })
  if (runEngine === 'native') nativePost({ type: 'dictation.stop' })
  else if (runEngine === 'core') { stopCore(); return } // core 的上限就是 finish 请求自己的超时，不另设计时器去先发 cancel 打掉在途的 finish
  else rec?.stop()
  finalTimer = setTimeout(() => {
    if (my !== epoch || state.phase !== 'stopping') return
    if (runEngine === 'native') nativePost({ type: 'dictation.cancel' })
    else rec?.abort()
    finish()
  }, FINAL_WAIT_MS)
}
/** core：停麦克风，请 Core 给最终整句，最多等 FINAL_WAIT_MS；等超时就让 Core 作废这一路、按已识别的收尾；Core 回的错误码原样映射 */
function stopCore() {
  const s = cs
  if (!s?.id) { finish(); return }
  try { s.mic?.stop() } catch { /* 已停 */ }
  const c = link
  if (!c) { finish(); return }
  c.request('voice.dictation.finish', { dictation_id: s.id }, FINAL_WAIT_MS).then((res) => {
    if (cs !== s || state.phase !== 'stopping') return
    const text = (typeof res?.text === 'string' ? res.text.trim() : '') || s.heard
    if (text) onText?.('final', text)
    finish(text ? {} : { reason: 'no_speech' })
  }).catch((e) => {
    if (cs !== s || state.phase !== 'stopping') return
    if (e?.code === 'timeout') { cancelRemote(s.id); finish(); return }
    finish({ reason: serverReason(e?.code) })
  })
}
/** 作废这一次（离开页面、切会话、发送）：之后的结果不再写，已写进框的字留着 */
export function cancel() {
  if (state.phase === 'idle') return
  epoch++
  const r = rec
  if (runEngine === 'native') nativePost({ type: 'dictation.cancel' })
  else if (runEngine === 'core') cancelRemote(cs?.id)
  else r?.abort()
  finish()
}
export const clearReason = () => { if (state.reason && TRANSIENT.includes(state.reason)) set({ reason: null }) }

const subscribe = (f: () => void) => { subs.add(f); return () => { subs.delete(f) } }
export const dictationState = (): DictationState => state
export function useDictation(): DictationState { return useSyncExternalStore(subscribe, dictationState) }
