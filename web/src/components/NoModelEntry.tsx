// 「还没有可用的模型」入口（user journey 4.1，lib/modelSetup.ts）：models.list.usable 为 false 时出现。
// variant="gate"（ModelGate）：进聊前的硬闸门（pages/Chat.tsx 用它换掉输入框，不再把人放进空聊天）。进屏并发问 models.engine_plan（能装什么）
//   与 models.discover（已经装好什么，含没在跑的），拆成 checking → unsupported | choose 三个相位（lib/engineSetup.gatePhase）：
//   unsupported 直出显卡原因 + 直达 API Key；choose 给已装引擎的「接上」（models.adopt）/「启动」（models.engine_start，Core 说 auto_start=false
//   就把 auto_start_reason 写在行下）和「帮我装一个」（models.engine_install）。**无论能不能装**，「使用自己的 API Key」与「粘贴朋友的算力链接」
//   两个次级入口都常驻（D4）；已有待确认的算力口令时先弹 ShareAccept。闸门不调 models.autosetup，更不调 onboarding.complete。
// variant="ready"：就绪页里的一组设置行；variant="chat"：主聊天输入框上方的提示条（同 ClipShare 的样式）。读不到 models.list（模块关了、没连上）就不显示。
// 帮配统一走 Core 原生 models.recover({action:"inspect"})（RecoveryPanel）；不依赖任何已可用的聊天模型，也不写主聊天草稿。
// 引擎启动/安装按 Core actions 走 start_and_use / install_and_use / verify_and_use；旧 Core 没有 recovery 契约时明确提示并保留原有单步入口。
// 就绪页另有「安装推理引擎」（EngineInstall）：Core 所在机器（Linux / Mac / Windows，NVIDIA、AMD、Intel Arc、Apple 芯片）能装、没有引擎时由 models.engine_plan 给出；装不了的给分类好的原因和下一步；估算和进度的话由 Core 写好，这里只显示。
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { go, refreshModelsList, useConn, useCore, useEvents, useQuery } from '../lib/core'
import type { CoreClient } from '../lib/client'
import { Icon } from './Icon'
import { FailDetails, clearErrorToasts } from './ui'
import { lang, t } from '../lib/i18n'
import { userMessage } from '../lib/errors'
import { SETUP_ROUTE, needsModel, type ModelsView } from '../lib/modelSetup'
import { markAsked, pendingToAsk } from '../lib/shareCode'
import { ShareAccept } from './ShareAccept'
import { buildHash } from '../lib/router'
import { ENGINE_MS, INSTALL_POLL_MS, adoptError, canAdopt, canForceInstall, canStart, engineLabel, engineSub, failureView, gatePhase, installTitle, noEngineSetup, normalizeProgress, parseEntryInput, progressPercent, showInstall, showUnavailable, stageLabel, startBlocked, startError, startLine, unavailableLine,
  engineInRecovery, localActionSourceIds, localEngineToConnect, modelMessage, installEngineRows, installInFocus, installMessage, installPlanLine, engineStarting, progressFromEvent, startFailure, engineCanStartAndUse, engineCanVerifyAndUse, engineCanPlainStart, engineConnectMode, engineForDiscoveryAction, enginePlanModel, engineStartButtonLabel, engineStatus, engineWaiting, searchingLine,
  type AdoptResult, type AutosetupResult, type AutosetupState, type DiscoverResult, type Engine, type EnginePlan, type EngineStartResult, type InstallProgress } from '../lib/engineSetup'
import { usePoll } from '../lib/poll'
import { RecoveryPanel, recoveryStageRef, recoveryToast, useHealthExpiry, useRecoveryPending } from './ModelRecovery'
import {
  RECOVER_MS, availabilityOf, availabilityText, hasPreciseRecovery, hasRecoveryContract, inspectRecovery, installAndUse, installRequest, localSwitchLabel,
  isToolsCapabilityFailure, pendingFromResponse, pendingMatchesEngine, reasonText, recoverModels, recoveryErrorText, recoveryRevision,
  recoveryRunning, recoveryStageText, recoverySummary, sourceIsActive, startAndUse, targetVerifyRequest, toolsCapabilityNextStep,
  type ModelRecoveryState, type ModelRecoveryView, type PendingRecovery, type RecoveryOutcome,
} from '../lib/modelRecovery'

// ---- 自动找引擎的状态：每个 Core 连接一份，整个页面会话共用（主聊天的条、就绪页、设置 › 模型 是同一件事）。
// 自动找只发一次（tried），切页回来结果还在；换了 Core（接上自己的机器后）是新的一份 ----
type Setup = { busy: boolean; lan: boolean; res: AutosetupResult | null; off: boolean; err: string; tried: boolean }
const INIT: Setup = { busy: false, lan: false, res: null, off: false, err: '', tried: false }
const setups = new WeakMap<CoreClient, Setup>()
const subs = new Set<() => void>()
const get = (c: CoreClient) => setups.get(c) ?? INIT
const put = (c: CoreClient, p: Partial<Setup>) => { setups.set(c, { ...get(c), ...p }); subs.forEach((f) => f()) }
const subscribe = (f: () => void) => { subs.add(f); return () => { subs.delete(f) } }
export const useEngineSetup = (c: CoreClient) => useSyncExternalStore(subscribe, () => get(c))

/** 手动帮配：调用 Core 原生 models.recover({action:"inspect"})，不依赖任何聊天模型，也不发 chat.stream。
 *  兼容旧调用名 runEngineSetup；旧 Core 没有 models.recover 时明确记录不支持，不静默伪造成功。 */
export async function runEngineSetup(c: CoreClient, lan: boolean): Promise<RecoveryOutcome> {
  if (get(c).busy) return { kind: 'running', ok: false, message: t('正在检查模型配置，请稍候。') }
  put(c, { busy: true, lan, err: '', tried: true })
  const out = await inspectRecovery(c)
  put(c, { busy: false, res: null, err: out.kind === 'success' ? '' : out.message, off: out.kind === 'unsupported' })
  if (out.kind === 'success') { clearErrorToasts(); recoveryToast(out.message, 'ok') }
  else if (out.kind === 'running' || out.kind === 'awaiting') recoveryToast(out.message)
  return out
}

/** 点「接上」：models.adopt（Core 真实请求通过才保存）。只使用 Core 认可的聊天模型 e.model，绝不退回 embedding 等 models[0]。 */
export async function adoptEngine(c: CoreClient, e: Engine): Promise<string> {
  if (e.chat_capable === false) return t('这个引擎没有可聊天的模型，不能接入。')
  const model = e.model || ''
  if (!model) return t('这个引擎没有可聊天的模型，不能接入。')
  try {
    // 有新版实例身份时把 engine_id 一并交给 Core，并核对返回的实例身份，避免接错同地址的另一台。
    const r = await c.request<AdoptResult>('models.adopt', {
      base_url: e.base_url,
      ...(model ? { model } : {}),
      ...(e.engine_id ? { engine_id: e.engine_id } : {}),
    }, ENGINE_MS)
    if (!r.saved) return adoptError(r)
    if (e.engine_id && typeof r.engine_id === 'string' && r.engine_id && r.engine_id !== e.engine_id) {
      return t('接上的引擎实例与指定目标不一致，请重新查找本机引擎。')
    }
    recoveryToast(t('接上了「{0}」', [r.name || e.name, r.model || model].filter(Boolean).join(' · ')), 'ok')
    return ''
  } catch (x) { return userMessage(x) }
}

/** Core 拒绝启动时给人看的一句：busy / vram 这两个枚举码换成用户能动手的话（engineSetup.startLine），
 *  后面再补 Core 自己写的具体原因（auto_start_reason，比如「实测这个权重要 24 GB，这张卡 12 GB」）。
 *  同一句只说一次：老 Core 只有 auto_start_reason、startLine 拿到的就是它，这时不能再拼一遍。 */
export function startRefusal(r: EngineStartResult | null | undefined): string {
  const line = startLine(r)
  const detail = (startError(r) || '').trim()
  const code = typeof r?.reason === 'string' ? r.reason.trim() : ''
  if (!detail || detail === code || line.includes(detail)) return line || t('没启动，再试一次')
  return `${line}${t('：')}${detail}`
}

/** 工具能力失败提示收口：Core / 恢复结论可能已经写了「请换一个支持工具调用的模型」，只在原文没有换模型建议时补下一步，
 *  并把已拼过一遍的下一步句去掉，避免「请换一个支持工具调用的模型。请换一个支持工具调用的模型或引擎，再接入。」这种重复。 */
export function toolsHintText(msg: string): string {
  const raw = String(msg ?? '').trim()
  if (!raw || !isToolsCapabilityFailure(raw)) return raw
  const next = toolsCapabilityNextStep()
  let out = raw
  if (out.includes(next)) out = out.replace(next, '').trim()
  out = out.replace(/\s+/g, ' ').trim()
  if (/(?:换一个|换用)[^。；]*支持工具调用|choose a model that supports tool calls/i.test(out)) return out
  return out ? `${out} ${next}` : next
}

/** 旧 Core 的点「启动」：models.engine_start（BUG-41 / D4）。前端只说「哪一台」，Core 只按自己 detect_engines 的白名单组装启动命令、
 *  并在拉起前判一次资源（busy / vram 就回一句拒绝，不硬起防 OOM）；拉起是异步的，模型加载要 1–3 分钟，所以这里只回
 *  「被拒绝了什么」，等它真起来的是 EngineList 里的 discover 轮询。返回给人看的失败原因，收下了返回空串 */
export async function startEngine(c: CoreClient, e: Engine, view?: ModelRecoveryView | null, inline = false): Promise<string> {
  try {
    // engine_id 只有新版恢复契约（recovery version >= 2 / precise_targets）的 Core 才收；
    // 旧 Core 是严格参数 schema，多发未知字段会被拒，所以退回只报 kind。
    const params = hasPreciseRecovery(view)
      ? { kind: e.kind, ...(e.engine_id ? { engine_id: e.engine_id } : {}) }
      : { kind: e.kind }
    const r = await c.request<EngineStartResult>('models.engine_start', params, ENGINE_MS)
    // 两种形状都认：新 Core 回 ok / starting / reason（reason 是枚举码），老 Core 回 started / state / auto_start_reason
    const refused = r.ok === false || r.started === false || r.state === 'stopped'
    if (refused) return startRefusal(r)
    if (!inline) recoveryToast(t('正在启动「{0}」', engineLabel(e)), 'ok')
    return ''
  } catch (x) { return noEngineSetup(x) ? t('这个版本还不能直接启动引擎，先在系统里手动起一下') : userMessage(x) }
}

/** models.discover 对停着的本机引擎多给两条「用户手动点一下启动」的判定（engines.py 的 start_verdict → _public）：
 *  start_allowed（放不放行）+ start_blocked（busy / vram，放行时是 null）。它和 auto_start（更严的自动拉起）是两条独立的路：
 *  权重没扫到、或是用户自己想试的引擎，auto_start 是 false，但手动启动一样放行。engineSetup.Engine 还没收这两个字段，
 *  这里窄化读一次，缺了（老 Core）就当没有。启动命令本身一律不读：怎么拉起由 Core 按白名单自己拼（BUG-41）。 */
/** 等引擎起来时的 discover 轮询间隔：Core 拉起 systemctl / docker 只要一秒，加载模型要 1–3 分钟，2.5 秒看一眼
 *  既不漏掉「已经起来了」的那一刻，也不至于把探测（本机 + 端口扫描，一次几百毫秒）打成连发。 */
const START_POLL_MS = 2500

/** 引擎行的精确验证请求：已登记的局域网来源只报 source_id（Core 的 engine_id 查找只认本机实例），
 *  本机引擎 / 未登记引擎才带发现结果里的 engine_id 与 model。 */
export function engineVerifyRequest(e: Engine, view?: ModelRecoveryView | null): Record<string, unknown> | null {
  if (e.where !== 'local' && e.source_id) {
    return targetVerifyRequest({ sourceId: e.source_id, rev: recoveryRevision(view) })
  }
  return targetVerifyRequest({
    sourceId: e.source_id,
    engineId: e.engine_id,
    model: e.model,
    rev: recoveryRevision(view),
  })
}

// 与 Core 的端点匹配一致：回环别名、尾斜线和 /v1 不影响身份，端口与反代路径必须相同。
function engineEndpoint(base?: string) {
  if (!base) return ''
  try {
    const u = new URL(base)
    if (['localhost', '[::1]', '0.0.0.0'].includes(u.hostname)) u.hostname = '127.0.0.1'
    return u.origin + u.pathname.replace(/\/+/g, '/').replace(/\/$/, '').replace(/\/v1$/, '')
  } catch { return '' }
}

/** 引擎一行一个：名字 + 模型（或 Core 给的说明），右边「接入并使用」/「启动并使用」/「验证并使用」；起不来和没接上的原因写在那一行下面。
 *  新 Core 的 actions 是权威：有 start_and_use 走 models.recover 原子启动→验证→接入→首选；旧 Core 没有 actions 时保留已有单步入口。
 *  Core 统一判断启动/加载是否结束；本地轮询只用来同步状态，不再按 72 拍本地宣布超时失败。 */
export function EngineList({ engines, onAdopted, onStarted, onChanged, view }: {
  engines: Engine[]; onAdopted?: (e: Engine) => void; onStarted?: (e: Engine) => void; onChanged?: () => void; view?: ModelRecoveryView | null
}) {
  const c = useCore()
  const [busy, setBusy] = useState('')
  const [errs, setErrs] = useState<Record<string, string>>({})
  type StartingRef = { key: string; kind: string; where: Engine['where']; host: string; engine_id?: string; base_url?: string }
  const [starting, setStarting] = useState<StartingRef | null>(null)
  const [nudge, setNudge] = useState(0)
  const rowKey = (e: Engine) => e.engine_id || e.base_url || `${e.kind}@${e.host}`
  /** 探活确认已经不在起 / 消失的行：父级 props 还没刷新时不能又被 starting 状态重新拉起轮询。 */
  const clearedStartRef = useRef<Record<string, boolean>>({})
  const onChangedRef = useRef(onChanged); onChangedRef.current = onChanged
  const onStartedRef = useRef(onStarted); onStartedRef.current = onStarted
  const pendingEngineRef = useRef<Engine | null>(null)
  const onAdoptedRef = useRef(onAdopted); onAdoptedRef.current = onAdopted
  const finishStarted = useCallback((e: Engine) => {
    const changed = onChangedRef.current
    const started = onStartedRef.current
    if (changed && changed !== started) changed()
    started?.(e)
  }, [])
  const finishAdopted = useCallback((e: Engine) => {
    const changed = onChangedRef.current
    const adopted = onAdoptedRef.current
    if (changed && changed !== adopted) changed()
    adopted?.(e)
  }, [])
  const withToolsHint = toolsHintText
  // 等待按 operation_id 绑定；终态（failed/cancelled/ready 等）优先于任何进程 running 发现结果。
  const pendingState = useRecoveryPending(view, (o, p) => {
    const target = engines.find((x) => pendingMatchesEngine(p, x)) || pendingEngineRef.current
    if (o.kind === 'ready') {
      clearErrorToasts()
      recoveryToast(o.message, 'ok')
      pendingEngineRef.current = null
      if (target) finishStarted(target)
      else onChangedRef.current?.()
      return
    }
    if (o.kind === 'replaced') { pendingEngineRef.current = null; onChangedRef.current?.(); return }
    const msg = withToolsHint(o.message)
    if (target) {
      const key = rowKey(target)
      if (engineStarting(target)) {
        clearedStartRef.current[key] = true
        setStarting((s) => s?.key === key ? null : s)
      }
      setErrs((x) => ({ ...x, [key]: msg }))
    }
    // 失败原因已经写进这一行下面（RecoveryPanel 也会显示），不再弹重复的红色 toast。
    if (o.refresh) onChangedRef.current?.()
  })
  // models.updated 推送丢失时的兜底：pending 未清就每 2.5 秒只刷新 models.list，不触发 models.discover / 局域网扫描；
  // 终态清掉 pending 后自动停。
  usePoll(refreshModelsList, 2500, !!pendingState.pending)
  const platformModel = view?.sources?.find((s) => s.id === 'platform')?.model
  const activeSource = view?.sources?.find((s) => s.enabled !== false && sourceIsActive(view, s))
  const serverRec = view?.recovery
  const readyId = serverRec?.state === 'ready' && serverRec.source_id === activeSource?.id ? serverRec.engine_id : null
  const activeEndpoint = engineEndpoint(activeSource?.base_url)
  const serverRunning = recoveryRunning(view)
  /** 这台引擎是否有 Core 正在跑的 recovery 操作（即使 models.recover 的回包还没回来，models.updated 已经带出 operation 阶段）。 */
  const serverHere = (e: Engine) => engineInRecovery(e, view) || (!!serverRunning
    && serverRec?.operation_id === pendingState.pending?.operationId && pendingMatchesEngine(pendingState.pending, e))
  const sameEngine = (x: Engine, s: StartingRef) => s.engine_id
    ? x.engine_id === s.engine_id
    : x.where === s.where && x.kind === s.kind && x.host === s.host && (!s.base_url || x.base_url === s.base_url)
  const startRef = (e: Engine): StartingRef => ({ key: rowKey(e), kind: e.kind, where: e.where, host: e.host, ...(e.engine_id ? { engine_id: e.engine_id } : {}), ...(e.base_url ? { base_url: e.base_url } : {}) })
  /** 探一拍：只绑定本次启动目标的 engine_id / 实例身份，不能被同 kind 的其他端口提前判成功。 */
  const probe = useCallback(async () => {
    if (!starting) return
    try {
      const d = await c.request<DiscoverResult>('models.discover', {}, ENGINE_MS)
      const e = d.engines.find((x) => sameEngine(x, starting))
      if (!e) {
        // 引擎已经从发现结果里消失：再等下去也起不来，清掉等待态交还按钮，别一直 2.5s 轮询锁死这一行。
        clearedStartRef.current[starting.key] = true
        setStarting(null)
        setErrs((x) => ({ ...x, [starting.key]: t('检测结果里没有这个引擎') }))
        onChangedRef.current?.()
        return
      }
      if (e.state === 'running') {
        setStarting(null); setErrs((x) => ({ ...x, [starting.key]: '' }))
        if (e.chat_capable === false) {
          setErrs((x) => ({ ...x, [starting.key]: t('引擎已启动，但缺少可聊天的模型。') }))
          return
        }
        // 新版恢复：发现进程 running 只刷新引擎事实，不能代替指定来源恢复完成，也不提前执行成功回调 / 页面返回。
        if (!hasRecoveryContract(view)) {
          clearErrorToasts()
          recoveryToast(t('「{0}」起来了', engineLabel(e)), 'ok')
          finishStarted(e)
        } else {
          onChangedRef.current?.()
        }
        return
      }
      const failed = startFailure(e)
      if (failed) {
        clearedStartRef.current[starting.key] = true
        setStarting(null); setErrs((x) => ({ ...x, [starting.key]: failed.line }))
        onChangedRef.current?.()
        return
      }
      if (e.state === 'starting' || e.state === 'installing') {
        // 正常冷加载的说明（「正在加载模型…」）由状态行按 status 展示，绝不能塞进红色错误位。
        return
      }
      // 引擎已经停回去 / 起失败了但没有 start_error：清掉等待态，按钮重新出现。
      clearedStartRef.current[starting.key] = true
      setStarting(null)
      if (e.state === 'no_chat_model') setErrs((x) => ({ ...x, [starting.key]: t('引擎已启动，但缺少可聊天的模型。') }))
      else if (e.state === 'failed') setErrs((x) => ({ ...x, [starting.key]: t('启动失败') }))
      else if (e.state === 'stopped') setErrs((x) => ({ ...x, [starting.key]: startBlocked(e) || t('没启动，再试一次') }))
      onChangedRef.current?.()
    } catch {
      // 探测这一拍没成（Core 正忙 / 刚重连）：继续等 Core 的事件或下一拍，不把连接问题改写成引擎不存在。
    }
  }, [c, starting, view, finishStarted])
  usePoll(probe, START_POLL_MS, !!starting)
  useEvents(['models.updated'], (ev) => {
    const p = ev.payload as { engine_start?: { engine_id?: unknown; kind?: unknown; state?: unknown; error?: unknown; fail_text?: unknown; fail_code?: unknown }; recovery?: { state?: unknown } | null } | undefined
    if (p?.recovery) {
      // 阶段推进时父级 models.list 的 useQuery（订阅 models.updated）会刷新恢复面板与阶段，不必全量 discover；
      // 只有终态才刷新引擎事实（避免每个阶段重复扫本机 / 局域网）。
      if (typeof p.recovery.state === 'string' && p.recovery.state !== 'running' && p.recovery.state !== 'idle') onChangedRef.current?.()
    }
    const r = p?.engine_start
    const sameFailTarget = !!starting && (starting.engine_id
      ? r?.engine_id === starting.engine_id
      : typeof r?.kind === 'string' && starting.kind === r.kind)
    if (r && r.state === 'failed' && sameFailTarget) {
      const line = startFailure({ state: 'failed', start_error: { text: typeof r.error === 'string' ? r.error : '', fail_text: typeof r.fail_text === 'string' ? r.fail_text : '', code: typeof r.fail_code === 'string' ? r.fail_code : '' } })
      if (line) {
        clearedStartRef.current[starting.key] = true
        setStarting(null); setErrs((x) => ({ ...x, [starting.key]: line.line })); return
      }
    }
    if (starting) setNudge((n) => n + 1)
  })
  useEffect(() => { if (nudge) void probe() }, [nudge]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (starting) return
    const e = engines.find((x) => engineStarting(x) && !clearedStartRef.current[rowKey(x)])
    if (e) setStarting(startRef(e))
  }, [engines, starting]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    for (const k of Object.keys(clearedStartRef.current)) {
      const e = engines.find((x) => rowKey(x) === k)
      if (!e || !engineStarting(e)) delete clearedStartRef.current[k]
    }
  }, [engines]) // eslint-disable-line react-hooks/exhaustive-deps
  const follow = (e: Engine, p: PendingRecovery | null, message: string) => {
    if (p) {
      pendingEngineRef.current = e
      // 与行内阶段使用同一匹配条件。没有对应行时才需要底部进度。
      pendingState.start(p, pendingMatchesEngine(p, e) ? undefined : message)
    }
    if (!serverHere(e)) onChangedRef.current?.()
  }
  const act = async (e: Engine, how: 'adopt' | 'start' | 'verify' | 'install') => {
    const k = rowKey(e)
    const mode = engineConnectMode(e, view)
    // 新版恢复契约下，运行中引擎的「接上 / 接入并使用」统一走精确 verify_and_use（由 Core 的 recovery operation 推进阶段），
    // 不再走同步 models.adopt 长时间占着「正在接上…」。
    const action = how === 'adopt' && mode === 'verify_and_use' ? 'verify' : how
    setBusy(k); setErrs((x) => ({ ...x, [k]: '' }))
    delete clearedStartRef.current[k]
    const recoveryStart = action === 'start' && engineCanStartAndUse(e)
    if (action === 'start' && !recoveryStart) setStarting(startRef(e))
    if (action === 'verify') {
      const req = engineVerifyRequest(e, view)
      if (!req) {
        setBusy(''); setErrs((x) => ({ ...x, [k]: t('缺少引擎标识，无法定位这次启动；请重新查找本机引擎。') }))
        return
      }
      let res: RecoveryOutcome
      try { res = await recoverModels(c, req, RECOVER_MS) }
      catch (x) { res = { kind: 'error', ok: false, message: userMessage(x), error: x } }
      setBusy('')
      if (res.kind === 'success') { clearErrorToasts(); recoveryToast(res.message, 'ok'); finishStarted(e) }
      else if (res.kind === 'running') {
        const p = pendingFromResponse(res.response, 'verify_and_use', { engineId: e.engine_id, sourceId: e.source_id })
        follow(e, p, res.message)
      } else {
        setErrs((x) => ({ ...x, [k]: withToolsHint(res.message) })); onChangedRef.current?.()
      }
      return
    }
    if (action === 'install') {
      let res: RecoveryOutcome
      try { res = await installAndUse(c, e.model || undefined, recoveryRevision(view), RECOVER_MS) }
      catch (x) { res = { kind: 'error', ok: false, message: userMessage(x), error: x } }
      setBusy('')
      if (res.kind === 'success') { clearErrorToasts(); recoveryToast(res.message, 'ok'); finishStarted(e) }
      else if (res.kind === 'running') {
        const p = pendingFromResponse(res.response, 'install_and_use', { engineId: e.engine_id })
        follow(e, p, res.message)
      } else {
        setErrs((x) => ({ ...x, [k]: withToolsHint(res.message) })); onChangedRef.current?.()
      }
      return
    }
    if (recoveryStart) {
      if (!e.engine_id) {
        setStarting(null); setBusy('')
        setErrs((x) => ({ ...x, [k]: t('缺少引擎标识，无法定位这次启动；请重新查找本机引擎。') }))
        return
      }
      let res: RecoveryOutcome
      try { res = await startAndUse(c, e.engine_id, recoveryRevision(view), RECOVER_MS) }
      catch (x) { res = { kind: 'error', ok: false, message: userMessage(x), error: x } }
      setBusy('')
      if (res.kind === 'success') { setStarting(null); clearErrorToasts(); recoveryToast(res.message, 'ok'); finishStarted(e) }
      else if (res.kind === 'running') {
        const p = pendingFromResponse(res.response, 'start_and_use', { engineId: e.engine_id })
        follow(e, p, res.message)
      } else {
        setStarting(null); setErrs((x) => ({ ...x, [k]: withToolsHint(res.message) })); onChangedRef.current?.()
      }
      return
    }
    let err = ''
    try { err = action === 'start' ? await startEngine(c, e, view, true) : await adoptEngine(c, e) }
    catch (x) { err = userMessage(x) }
    setBusy('')
    if (err) {
      if (action === 'start') setStarting(null)
      setErrs((x) => ({ ...x, [k]: withToolsHint(err) }))
      return
    }
    if (action === 'adopt') { finishAdopted(e); return }
    onChangedRef.current?.()
  }
  const primary = localEngineToConnect(engines, view)
  const localIds = localActionSourceIds({ engines })
  return (
    <>
      {engines.map((engine) => {
        // models.list 先于局域网扫描返回。只补全同一实例、同一型号的接入信息，不改变 Core 允许的操作。
        const sameTarget = readyId && engine.engine_id ? readyId === engine.engine_id
          : !!activeEndpoint && activeEndpoint === engineEndpoint(engine.base_url)
        const ready = engine.state === 'running' && sameTarget && engine.where === 'local' && activeSource && activeSource.where !== 'lan'
          && (!engine.source_id || engine.source_id === activeSource.id)
          && (!engine.model || !activeSource.model || engine.model === activeSource.model) ? activeSource : null
        const e = engineForDiscoveryAction(ready && !engine.registered && !engine.source_id
          ? { ...engine, registered: true, source_id: ready.id, source_enabled: true, availability: ready.availability }
          : engine, view?.active_id, platformModel)
        const k = rowKey(e)
        const hasActions = Array.isArray(e.actions)
        const blocked = startBlocked(e)
        const mode = engineConnectMode(e, view)
        const pending = pendingState.waiting && pendingMatchesEngine(pendingState.pending, e)
        const server = serverHere(e)
        const connecting = busy === k && (mode === 'verify_and_use' || mode === 'start_and_use' || mode === 'install_and_use')
        const action = pending ? pendingState.pending?.action : mode
        const localStage = e.state === 'installing' || action === 'install_and_use' ? 'installing'
          : action === 'verify_and_use' ? 'verifying' : 'starting'
        const staleStart = engineStarting(e) && clearedStartRef.current[k]
        const stage = server ? recoveryStageText(serverRec?.stage) || recoveryStageText(localStage)
          : pending || connecting || starting?.key === k || (!staleStart && (engineStarting(e) || e.state === 'installing' || evaluateWait(e)))
            ? recoveryStageText(localStage) : ''
        const failed = e.state === 'running' || engineStarting(e) ? null : startFailure(e)
        const sub = staleStart ? e.model : engineSub(e)
        const status = e.state === 'running' && e.model ? engineStatus(e).label : ''
        const detail = [status, blocked].filter(Boolean).join(' · ')
        const canStartBtn = (mode === 'start_and_use' || mode === 'start') && (hasActions ? (engineCanStartAndUse(e) || engineCanPlainStart(e)) : canStart(e))
        const canVerify = mode === 'verify_and_use' && !!(e.source_id || e.engine_id)
        const canAdoptBtn = mode === 'adopt' && !ready
        const canInstallBtn = mode === 'install_and_use'
        const src = e.source_id ? view?.sources?.find((s) => s.id === e.source_id) : undefined
        const active = !!view?.active_id && view.active_id === e.source_id
        const srcAv = src ? availabilityOf(src) : null
        const currentReady = active || (!view?.active_id && !!e.source_id && view?.preferred_id === e.source_id && srcAv === 'ready')
        const verifyLabel = !e.source_id ? t('接入并使用') : srcAv === 'disabled' ? t('启用并使用')
          : currentReady ? t('重新验证')
          : (e.where === 'local' && src ? localSwitchLabel(view, src, localIds) : null) ?? t('验证并使用')
        const regAvail = e.availability || (src ? availabilityOf(src) : '')
        const regTone = regAvail === 'ready' && e.state === 'running' ? ' ok' : (regAvail === 'credential_error' || regAvail === 'invalid' || regAvail === 'incompatible') ? ' bad' : regAvail === 'offline' || regAvail === 'limited' ? ' warn' : ''
        const disabledAction = !!busy || pendingState.waiting || recoveryRunning(view)
        const errLine = failed?.line || (errs[k] && (modelMessage(errs[k]) || t('没接上，再试一次')))
        const connectButton = engine === primary ? 'btn primary sm' : 'btn sm'
        return (
          <div key={k} className="set-row dev-row">
            <span className="grow dev-text">
              <span className="t-body">{engineLabel(e)}</span>
              {stage ? (e.model && <span className="t-caption dev-sub">{e.model}</span>) : <>
                <span className="t-caption dev-sub">{sub}</span>
                {detail && <span className="t-caption dev-sub">{detail}</span>}
                {e.source_enabled === false && <span className="t-caption dev-muted">{t('已登记但来源已停用')}</span>}
                {errLine && <span className="t-caption mdl-err-title" role="alert">{withToolsHint(errLine)}</span>}
                {failed?.detail && <FailDetails detail={failed.detail} />}
              </>}
            </span>
            {stage ? <span className="chip" role="status" ref={recoveryStageRef(server ? serverRec?.operation_id : pending ? pendingState.pending?.operationId : null)}>{stage}</span>
              : canStartBtn ? <button className="btn sm" disabled={disabledAction} onClick={() => void act(e, 'start')}>{busy === k ? t('正在处理…') : engineStartButtonLabel(e)}</button>
              : <>
                {canVerify && <button className={connectButton} disabled={disabledAction} onClick={() => void act(e, 'verify')}>{busy === k ? t('正在验证…') : verifyLabel}</button>}
                {canAdoptBtn && <button className={connectButton} disabled={disabledAction} onClick={() => void act(e, 'adopt')}>{busy === k ? t('正在连接…') : t('接入并使用')}</button>}
                {canInstallBtn && <button className="btn sm" disabled={disabledAction} onClick={() => void act(e, 'install')}>{busy === k ? t('正在处理…') : t('确认安装并使用')}</button>}
                {!canVerify && !canAdoptBtn && !canInstallBtn && (e.registered
                  ? <span className={`chip${regTone}`}>{regAvail && regAvail !== 'ready' ? `${t('已登记')} · ${reasonText(String(regAvail)) || availabilityText(src || { id: e.source_id || '' })}` : e.source_enabled === false ? t('已登记，已停用') : t('已登记')}</span>
                  : null)}
              </>}
          </div>
        )
      })}
    </>
  )
}

/** 新 Core 给了 wait 动作且没有 start/verify 可点：这是等待态，不是“可以启动”。 */
function evaluateWait(e: Engine): boolean {
  return engineWaiting(e) && !engineCanStartAndUse(e) && !engineCanVerifyAndUse(e) && !canAdopt(e)
}

/** 进度卡第一行：用户看得懂的「第几步 + 在干什么」。
 *  step_index / step_total 有就写「第 2/4 步」，没有就只写阶段名（准备阶段的脚本给不出精确步数）；
 *  stage 的 6 个原始值折成 4 个用户可见阶段由 engineSetup.stageLabel 定，这里不自己拼阶段名。
 *  老 Core 一个量化字段都没有时退回它自己的 step_label / step（原样用，不翻译、不猜）。 */
export function installStepLine(p: InstallProgress | null | undefined): string {
  if (!p) return ''
  const label = stageLabel(p.stage)
  const step = p.step_index != null && p.step_total != null && p.step_total > 0 ? t('第 {0}/{1} 步', p.step_index, p.step_total) : ''
  const line = [step, label].filter(Boolean).join(' · ')
  return line || p.step_label || p.step || ''
}

/** 进度卡第三行：已下 / 总量、当前速率、还要几分钟，各段有才显示、缺一项就少一段。
 *  为什么逐项判：Core 的日志里这些是可选的，装到装配阶段就没有 mbps；把缺的印成 0.0 GB / NaN 会让人以为没在下。
 *  done 为 0 时只显示总量（「共 12.4 GB」），不印「0 GB / 12.4 GB」这种噪声。 */
export function installMeta(p: InstallProgress | null | undefined): string[] {
  if (!p) return []
  const gb = (v: number) => String(Math.round(v * 10) / 10) // 1.8 / 12.4 / 12：一位小数，整数不拖 .0
  const done = p.done_gb != null && p.done_gb > 0 ? p.done_gb : null
  const total = p.total_gb != null && p.total_gb > 0 ? p.total_gb : null
  const out: string[] = []
  if (done != null && total != null) out.push(`${gb(done)} / ${gb(total)} GB`)
  else if (total != null) out.push(t('共 {0} GB', gb(total)))
  else if (done != null) out.push(`${gb(done)} GB`)
  if (p.mbps != null && p.mbps > 0) out.push(t('{0} MB/s', p.mbps.toFixed(1)))
  if (p.eta_min != null) out.push(p.eta_min < 1 ? t('不到 1 分钟') : t('约 {0} 分钟', Math.round(p.eta_min)))
  return out
}

/** 「安装推理引擎（约 N 分钟、占 X GB）」：点了 Core 在后台装，这里每 2–3 秒读一次进度（engineSetup.INSTALL_POLL_MS）。
 *  装的过程中不再是灰按钮，而是一张进度卡：阶段（第几步）、进度条（有 percent 画精确值，没有就是流动条）、
 *  已下 / 总量、速率、还要多久、取消。旧 Core / 不是 owner / 没显卡：整块不显示。
 *  known：母组件（进聊闸门 ModelGate）已经问过 models.engine_plan 时把那份计划递进来，省一次检测脚本；不传就自己问一次（设置 › 模型 用） */
export function EngineInstall({ onDone, onChanged, known, view }: {
  onDone: () => void; onChanged?: () => void; known?: EnginePlan | null; view?: ModelRecoveryView | null
}) {
  const c = useCore()
  const [plan, setPlan] = useState<EnginePlan | null>(known ?? null)
  const [prog, setProg] = useState<InstallProgress | null>(known?.progress ?? null)
  const [err, setErr] = useState('')
  const [planErr, setPlanErr] = useState('')
  const [msg, setMsg] = useState('')
  const [cancelling, setCancelling] = useState(false)
  const [busy, setBusy] = useState<'' | 'recover' | 'install'>('')
  const [recoverFailed, setRecoverFailed] = useState(false)
  const [, setMiss] = useState(0)
  const [planTick, setPlanTick] = useState(0)
  const [forceFollow, setForceFollow] = useState(false)
  const doneOnce = useRef(false)
  const genRef = useRef(0)
  const opRef = useRef('')
  const forceRef = useRef(false)
  const followBusyRef = useRef(false)
  const followTriesRef = useRef(0)
  const pollErrRef = useRef('')
  const seenInstallRef = useRef(false)
  const progRef = useRef(prog)
  progRef.current = prog
  const targetRef = useRef<{ sourceId?: string; engineId?: string; model?: string }>({})
  const onDoneRef = useRef(onDone)
  onDoneRef.current = onDone
  const onChangedRef = useRef(onChanged)
  onChangedRef.current = onChanged
  const viewRef = useRef(view)
  viewRef.current = view
  const supported = hasRecoveryContract(view)
  const serverRunning = recoveryRunning(view)
  const notifyDone = useCallback(() => {
    if (doneOnce.current) return
    doneOnce.current = true
    const changed = onChangedRef.current
    const done = onDoneRef.current
    if (changed && changed !== done) changed()
    done?.()
  }, [])
  const pending = useRecoveryPending(view, (o, p) => {
    // 只结算安装相关操作；其它组件发起的验证操作由 RecoverPanel 处理，不在这里冒充安装完成。
    const installRelated = p.action === 'install_and_use' || seenInstallRef.current
      || progRef.current?.state === 'running' || progRef.current?.state === 'done'
    if (!installRelated) { if (o.refresh) onChangedRef.current?.(); return }
    const tgt = {
      sourceId: p.sourceId || view?.recovery?.source_id || targetRef.current.sourceId,
      engineId: p.engineId || view?.recovery?.engine_id || targetRef.current.engineId,
    }
    if (tgt.sourceId || tgt.engineId) targetRef.current = { ...targetRef.current, ...tgt }
    if (o.kind === 'ready') {
      setRecoverFailed(false); setErr('')
      setMsg(t('安装完成，模型已可使用。'))
      clearErrorToasts()
      recoveryToast(o.message, 'ok')
      notifyDone()
      return
    }
    if (o.kind === 'replaced') { onChangedRef.current?.(); return }
    if (o.kind === 'idle') {
      setRecoverFailed(false); setErr(o.message)
      if (o.refresh) onChangedRef.current?.()
      return
    }
    if (o.kind === 'cancelled') {
      setRecoverFailed(false); setErr(''); setMsg(o.message)
      if (o.refresh) onChangedRef.current?.()
      return
    }
    if (o.kind === 'failed' || o.kind === 'blocked') {
      const verifyStage = o.stage === 'verifying' || o.stage === 'saving' || o.stage === 'selecting'
      setErr(o.message)
      setRecoverFailed(!!(verifyStage || o.conflicts || progRef.current?.state === 'done'))
      // 安装 / 验证失败的原因已经写在进度卡里（RecoveryPanel 也显示），不再弹重复的红色 toast。
      if (o.refresh) onChangedRef.current?.()
    }
  })
  const waiting = pending.waiting
  const pendingRef = useRef(pending)
  pendingRef.current = pending
  /** 当前全局 recovery 记录是否属于这次安装（不能把无关 verify/start 的失败套到安装卡上）。 */
  const recoveryIsInstall = (r: ModelRecoveryState | null | undefined): boolean => {
    if (!r) return false
    if (r.action === 'install_and_use') return true
    if (r.action) {
      if (opRef.current && r.operation_id === opRef.current) return true
      if (pending.pending && r.operation_id === pending.pending.operationId) return true
      if (targetRef.current.engineId && r.engine_id === targetRef.current.engineId) return true
      if (targetRef.current.sourceId && r.source_id === targetRef.current.sourceId) return true
      return false
    }
    // 旧 Core / 旧记录没有 action 字段：沿用原来的保守口径（视为安装链路的验证失败）。
    return true
  }
  const viewRunning = supported && recoveryIsInstall(view?.recovery) && view?.recovery?.state === 'running'
  useEffect(() => {
    if (known !== undefined) { setPlan(known); setProg(known?.progress ?? null); setPlanErr(''); return }
    let live = true
    setPlanErr('')
    c.request<EnginePlan>('models.engine_plan', {}, 60_000)
      .then((p) => { if (live) { setPlan(p); setProg(p.progress ?? null) } })
      .catch((e) => { if (live) setPlanErr(userMessage(e)) })
    return () => { live = false }
  }, [c, known, planTick])
  const st = prog?.state
  if (st === 'running' || st === 'done') seenInstallRef.current = true
  const applyFollowOutcome = useCallback((out: RecoveryOutcome, action: string, target: { engineId?: string | null; sourceId?: string | null }) => {
    if (out.kind === 'success') { setMsg(out.message); clearErrorToasts(); recoveryToast(out.message, 'ok'); notifyDone(); return }
    if (out.kind === 'running') {
      const p = pendingFromResponse(out.response, action, target)
      if (p) {
        pendingRef.current.start(p)
        opRef.current = p.operationId
        targetRef.current = {
          ...targetRef.current,
          ...(p.engineId ? { engineId: p.engineId } : {}),
          ...(p.sourceId ? { sourceId: p.sourceId } : {}),
        }
      }
      setMsg(out.message); onChangedRef.current?.(); return
    }
    setErr(out.message)
    if (out.kind === 'failed' || out.kind === 'blocked') setRecoverFailed(true)
    onChangedRef.current?.()
  }, [notifyDone])
  // 「仍然安装」走到安装器完成后没有 Core recovery op 可等；发现装好的引擎后立刻用恢复契约
  // 做 verify_and_use / start_and_use，把验证、登记、设为首选一次走完，不再停在「等待验证」。
  const installedFollow = useCallback(async () => {
    if (!forceRef.current || followBusyRef.current) return
    followBusyRef.current = true
    try {
      if (pendingRef.current.waiting || pendingRef.current.pending || recoveryRunning(viewRef.current)) return
      followTriesRef.current += 1
      if (followTriesRef.current > 24) {
        forceRef.current = false; setForceFollow(false)
        setMsg(t('上次安装任务已结束；请重新检查本机引擎是否已可用。'))
        onChangedRef.current?.()
        return
      }
      let d: DiscoverResult
      try { d = await c.request<DiscoverResult>('models.discover', {}, ENGINE_MS) } catch { return }
      const local = (d.engines || []).filter((x) => x.where === 'local')
      const running = local.find((x) => x.state === 'running' && x.chat_capable !== false && (!!x.model || x.chat_capable === true))
      const stopped = local.find((x) => x.state === 'stopped' && engineCanStartAndUse(x) && !!x.engine_id)
      if (!running && !stopped) return
      forceRef.current = false; setForceFollow(false)
      setErr(''); setMsg(t('引擎已安装，正在等待服务器完成验证和接入。'))
      genRef.current += 1; opRef.current = ''
      if (running) {
        const req = engineVerifyRequest(running, viewRef.current)
        if (!req) { setMsg(t('上次安装任务已结束；请重新检查本机引擎是否已可用。')); onChangedRef.current?.(); return }
        targetRef.current = {
          ...(running.engine_id ? { engineId: running.engine_id } : {}),
          ...(running.source_id ? { sourceId: running.source_id } : {}),
          ...(running.model ? { model: running.model } : {}),
        }
        setBusy('recover')
        let out: RecoveryOutcome
        try { out = await recoverModels(c, req) } catch (x) { out = { kind: 'error', ok: false, message: userMessage(x), error: x } }
        setBusy('')
        applyFollowOutcome(out, 'verify_and_use', { engineId: running.engine_id, sourceId: running.source_id })
        return
      }
      if (stopped && stopped.engine_id) {
        targetRef.current = {
          engineId: stopped.engine_id,
          ...(stopped.source_id ? { sourceId: stopped.source_id } : {}),
          ...(stopped.model ? { model: stopped.model } : {}),
        }
        setBusy('recover')
        let out: RecoveryOutcome
        try { out = await startAndUse(c, stopped.engine_id, recoveryRevision(viewRef.current), RECOVER_MS) } catch (x) { out = { kind: 'error', ok: false, message: userMessage(x), error: x } }
        setBusy('')
        applyFollowOutcome(out, 'start_and_use', { engineId: stopped.engine_id, sourceId: stopped.source_id })
      }
    } finally {
      followBusyRef.current = false
    }
  }, [c, notifyDone, applyFollowOutcome])
  const readProgress = useCallback(async () => {
    const myGen = genRef.current
    try {
      const p = normalizeProgress(await c.request<unknown>('models.engine_progress', {}))
      if (myGen !== genRef.current) return null // 取消 / 重试 / 新一轮操作之后的迟到回包不再覆盖当前进度
      setProg(p); setMiss(0)
      if (pollErrRef.current) {
        const pe = pollErrRef.current
        pollErrRef.current = ''
        setErr((cur) => cur === pe ? '' : cur)
      }
      if (p.state === 'done') {
        // 新版恢复：安装进度 done 只表示安装器完成，必须继续等待当前 operation_id 对应 recovery.ready。
        if (supported) setMsg('')
        if (supported) setMsg((m) => m || t('引擎已安装，正在等待服务器完成验证和接入。'))
        else notifyDone()
        if (supported && forceRef.current) { setForceFollow(true); void installedFollow() }
      } else if (p.state === 'failed') {
        forceRef.current = false; setForceFollow(false)
      }
      return p
    } catch (e) {
      const pe = userMessage(e, t('读不到安装进度，正在重试…'))
      pollErrRef.current = pe
      setMiss((n) => n + 1)
      setErr(pe)
      return null
    }
  }, [c, notifyDone, supported, installedFollow])
  usePoll(readProgress, INSTALL_POLL_MS, st === 'running' || waiting || !!viewRunning)
  usePoll(installedFollow, 2500, forceFollow)
  // 等待安装/验证期间只刷新 models.list，不触发 onChanged（设置页的 onChanged 会顺带全量 discover / 扫局域网）。
  usePoll(refreshModelsList, 2500, !!pending.pending)
  useEvents(['models.updated'], (e) => {
    const rec = (e.payload as { recovery?: { operation_id?: unknown; state?: unknown } } | null)?.recovery
    const curOp = opRef.current || pending.pending?.operationId || ''
    // 迟到的旧操作事件不能覆盖当前操作。
    if (curOp && rec && typeof rec.operation_id === 'string' && rec.operation_id && rec.operation_id !== curOp) return
    if (rec) onChangedRef.current?.()
    const p = progressFromEvent(e.payload)
    if (!p) return
    setProg(p); setErr(''); pollErrRef.current = ''; setMiss(0)
    if (p.state === 'done') {
      if (!supported) {
        const failedOrCancelled = !!rec && (rec.state === 'failed' || rec.state === 'cancelled')
        if (!failedOrCancelled) notifyDone()
      } else {
        setMsg(t('引擎已安装，正在等待服务器完成验证和接入。'))
        if (forceRef.current) { setForceFollow(true); void installedFollow() }
      }
    } else if (p.state === 'failed') {
      forceRef.current = false; setForceFollow(false)
    }
  })
  const start = async (force = false) => {
    if (busy) return
    setErr(''); setMsg(''); setRecoverFailed(false)
    doneOnce.current = false
    genRef.current += 1
    opRef.current = ''
    forceRef.current = false
    setForceFollow(false)
    followTriesRef.current = 0
    pollErrRef.current = ''
    if (supported && !force) {
      if (pending.pending || pending.waiting || serverRunning) return
      setBusy('recover')
      const out = await installAndUse(c, enginePlanModel(plan) || undefined, recoveryRevision(view))
      setBusy('')
      if (out.kind === 'success') { setMsg(out.message); clearErrorToasts(); recoveryToast(out.message, 'ok'); notifyDone() }
      else if (out.kind === 'running') {
        setProg((prev) => prev?.state === 'failed' ? null : prev)
        const p = pendingFromResponse(out.response, 'install_and_use')
        if (p) {
          pending.start(p)
          opRef.current = p.operationId
          targetRef.current = { ...(p.engineId ? { engineId: p.engineId } : {}), ...(p.sourceId ? { sourceId: p.sourceId } : {}) }
        }
        setMsg(out.message); onChangedRef.current?.()
      }
      else if (out.kind === 'awaiting') { setMsg(out.message); onChangedRef.current?.() }
      else { setErr(out.message); onChangedRef.current?.() }
      return
    }
    if (supported && force) {
      if (pending.pending || pending.waiting || serverRunning) return
      setBusy('recover')
      const base = installRequest(enginePlanModel(plan) || undefined, recoveryRevision(view))
      const out = await recoverModels(c, { ...base, allow_untested: true })
      setBusy('')
      if (out.kind === 'success') { setMsg(out.message); clearErrorToasts(); recoveryToast(out.message, 'ok'); notifyDone(); return }
      if (out.kind === 'running') {
        setProg((prev) => prev?.state === 'failed' ? null : prev)
        const p = pendingFromResponse(out.response, 'install_and_use')
        if (p) {
          pending.start(p)
          opRef.current = p.operationId
          targetRef.current = { ...(p.engineId ? { engineId: p.engineId } : {}), ...(p.sourceId ? { sourceId: p.sourceId } : {}) }
        }
        setMsg(out.message); onChangedRef.current?.(); return
      }
      if (out.kind === 'awaiting') { setMsg(out.message); onChangedRef.current?.(); return }
      const code = String((out.error as { code?: unknown } | null | undefined)?.code || '')
      const planBlockedUntested = out.kind === 'blocked' && (out.response?.reason_code === 'memory_untested' || out.response?.plan?.fail_code === 'memory_untested')
      const legacyFallback = (out.kind === 'error' && ['bad_request', 'unknown_method', 'method_not_found', 'not_implemented', 'not_supported'].includes(code)) || planBlockedUntested
      if (!legacyFallback) { setErr(out.message); onChangedRef.current?.(); return }
    }
    setBusy('install')
    try {
      const r = await c.request<Partial<InstallProgress> & { started?: boolean; running?: boolean; error?: string }>('models.engine_install', force ? { allow_untested: true } : {})
      if (r.started === false && r.running !== true) { setErr(r.error || t('没开始装，再试一次')); return }
      const np = normalizeProgress(r)
      if (r.started !== true && r.running !== true && np.state !== 'running') { setErr(r.error || t('服务器没有确认开始安装，请重试。')); return }
      setProg(np)
      if (force) { forceRef.current = true; followTriesRef.current = 0 }
      setMsg(t('已开始安装，等待进度更新。'))
      if (supported && force && np.state === 'done') { setForceFollow(true); void installedFollow() }
      onChangedRef.current?.()
    } catch (e) { setErr(userMessage(e)) } finally { setBusy('') }
  }
  const retryVerify = async () => {
    if (busy || pending.waiting || pending.pending || serverRunning) return
    const rec = recoveryIsInstall(view?.recovery) ? view?.recovery : null
    let target = {
      sourceId: rec?.source_id || targetRef.current.sourceId,
      engineId: rec?.engine_id || targetRef.current.engineId,
      model: targetRef.current.model || '',
    }
    // 指定引擎时使用发现结果里被认可的实际聊天模型，不把安装计划名当成 wire model。
    if (target.engineId) {
      try {
        const d = await c.request<DiscoverResult>('models.discover', {}, ENGINE_MS)
        const found = d.engines.find((x) => x.engine_id === target.engineId)
        if (found) target = { ...target, sourceId: target.sourceId || found.source_id || undefined, model: found.model || '' }
      } catch { /* 发现失败时仍保留明确目标，让 Core 返回真实原因 */ }
    }
    const req = targetVerifyRequest({
      sourceId: target.sourceId,
      engineId: target.engineId,
      model: target.model,
      rev: recoveryRevision(view),
    })
    if (!req) { setErr(t('没有找到可验证的目标，请重新查找本机引擎或重新检查。')); return }
    setBusy('recover'); setErr(''); setRecoverFailed(false); setMsg('')
    doneOnce.current = false
    genRef.current += 1
    opRef.current = ''
    const out = await recoverModels(c, req)
    setBusy('')
    if (out.kind === 'success') { setMsg(out.message); clearErrorToasts(); recoveryToast(out.message, 'ok'); notifyDone(); return }
    if (out.kind === 'running') {
      const p = pendingFromResponse(out.response, 'verify_and_use', target)
      if (p) { pending.start(p); opRef.current = p.operationId; targetRef.current = target }
      setMsg(out.message); onChangedRef.current?.(); return
    }
    setErr(out.message)
    if (out.kind === 'failed' || out.kind === 'blocked') setRecoverFailed(true)
    onChangedRef.current?.()
  }
  const cancel = async () => {
    if (cancelling) return
    forceRef.current = false
    setForceFollow(false)
    setErr(''); setCancelling(true)
    try {
      const r = await c.request<Partial<InstallProgress> & { cancelled?: boolean }>('models.engine_cancel', {}, 30_000)
      genRef.current += 1
      pending.clear()
      setProg(normalizeProgress(r))
      if (r.cancelled === false) setErr(t('这次安装已经停了，不用再取消'))
      else { setMsg(t('已取消安装。')); onChangedRef.current?.() }
    } catch (e) { setErr(userMessage(e)) } finally { setCancelling(false) }
  }
  const errorLine = err ? installMessage(err) || t('安装失败，请重试') : ''
  const note = installMessage(msg)
  const cur = plan ? { ...plan, progress: prog ?? undefined } : null
  if (!plan || !cur) {
    if (!planErr) return null
    return (
      <div className="set-row dev-row" role="alert">
        <Icon name="warn" size={24} />
        <span className="grow dev-text"><span className="t-body">{t('读不到本机安装条件')}</span>{installMessage(planErr) && installMessage(planErr) !== t('读不到本机安装条件') && <span className="t-caption mdl-err-title">{installMessage(planErr)}</span>}</span>
        <button className="btn sm" disabled={!!busy} onClick={() => setPlanTick((n) => n + 1)}>{t('重试')}</button>
      </div>
    )
  }
  if (!showInstall(cur) && !(canForceInstall(plan) && (waiting || viewRunning))) {
    if (!showUnavailable(cur) && !canForceInstall(plan)) return null
    const why = unavailableLine(plan)
    const blocked = errorLine || (view?.recovery?.action === 'install_and_use' && view.recovery.state === 'failed'
      ? installMessage(recoveryErrorText(view.recovery)) : '')
    return (
      <>
        <div className="set-row dev-row">
          <Icon name="cpu" size={24} />
          <span className="grow dev-text">
            <span className="t-body">{canForceInstall(plan) ? t('安装推理引擎') : lang === 'en' ? 'The Agent Computer cannot install this engine' : 'Agent Computer 无法安装这个引擎'}</span>
            {why && <span className="t-caption dev-sub">{why}</span>}
            {blocked && <span className="t-caption mdl-err-title" role="alert">{blocked}</span>}
          </span>
        </div>
        {canForceInstall(plan) && <button className="set-row t-body" disabled={!!busy} onClick={() => void start(true)}>{t('仍然安装（官方没在这么小的内存上测过）')}</button>}
      </>
    )
  }
  if (st === 'running') {
    const stage = installStepLine(prog)
    const progressText = installMessage(prog?.text)
    const pct = progressPercent(prog)
    const meta = installMeta(prog)
    return (
      <div className="set-row dev-row inst-card" role="status" aria-live="polite">
        <Icon name="cpu" size={24} />
        <span className="grow dev-text">
          <span className="t-body mdl-add">{installTitle(plan, st)}</span>
          {(err || stage || progressText) && <span className={err ? 't-caption mdl-err-title' : 't-caption dev-sub'}>{errorLine || stage || progressText}</span>}
          {!err && stage && progressText && progressText !== stage && <span className="t-caption dev-sub">{progressText}</span>}
          <span className="inst-bar">
            <span className={pct == null ? 'inst-track indet' : 'inst-track'} role="progressbar" aria-valuemin={0} aria-valuemax={100}
              aria-valuenow={pct} aria-valuetext={pct == null ? (stage || undefined) : `${pct}%`} aria-label={t('安装进度')}>
              <span className="inst-fill" style={pct == null ? undefined : { width: `${pct}%` }} />
            </span>
            {pct != null && <span className="t-caption inst-pct">{pct}%</span>}
          </span>
          {meta.length > 0 && <span className="t-caption dev-sub inst-meta">{meta.join(' · ')}</span>}
        </span>
        <button className="btn sm" disabled={cancelling} onClick={() => void cancel()}>{cancelling ? t('正在取消…') : t('取消安装')}</button>
      </div>
    )
  }
  if ((waiting || viewRunning) && st !== 'failed' && st !== 'done') {
    return (
      <div className="set-row dev-row inst-card" role="status" aria-live="polite">
        <Icon name="cpu" size={24} />
        <span className="grow dev-text">
          <span className="t-body mdl-add">{t('正在安装并接入模型')}</span>
          <span className="t-caption dev-sub">{note || recoveryStageText(view?.recovery?.stage) || t('等待服务器完成安装、验证和接入。')}</span>
          {err && <span className="t-caption mdl-err-title" role="alert">{errorLine}</span>}
        </span>
        <button className="btn sm" disabled={cancelling} onClick={() => void cancel()}>{cancelling ? t('正在取消…') : t('取消安装')}</button>
      </div>
    )
  }
  if ((waiting || viewRunning || forceFollow) && st === 'done') {
    return (
      <div className="set-row dev-row inst-card" role="status" aria-live="polite">
        <Icon name="cpu" size={24} />
        <span className="grow dev-text">
          <span className="t-body mdl-add">{t('引擎已安装，正在等待验证')}</span>
          <span className="t-caption dev-sub">{note || t('正在验证模型')}</span>
        </span>
        <span className="chip">{t('正在处理…')}</span>
      </div>
    )
  }
  if (st === 'failed') {
    const fv = failureView(prog)
    const cancelled = prog?.fail_code === 'cancelled'
    const reason = cancelled ? '' : fv.line || installMessage(err)
    return (
      <div className={`set-row dev-row inst-card${cancelled ? '' : ' inst-failed'}`} role={cancelled ? 'status' : 'alert'}>
        <Icon name="warn" size={24} />
        <span className="grow dev-text">
          <span className={`t-body${cancelled ? '' : ' mdl-err-title'}`}>{cancelled ? t('已取消安装') : t('安装没成功')}</span>
          {reason && <span className="t-caption mdl-err-title">{reason}</span>}
          {fv.detail && <FailDetails detail={fv.detail} />}
        </span>
        <button className="btn sm" disabled={!!busy || pending.waiting || serverRunning} onClick={() => void start(canForceInstall(plan))}>{busy ? t('正在处理…') : installTitle(plan, st)}</button>
      </div>
    )
  }
  const installRec = supported && recoveryIsInstall(view?.recovery) ? view?.recovery : null
  const viewFailed = !!installRec && installRec.state === 'failed'
  const viewCancelled = !!installRec && installRec.state === 'cancelled'
  const viewReason = viewFailed
    ? (recoveryErrorText(installRec) || t('恢复没有成功，请查看原因后重试。'))
    : viewCancelled ? t('操作已取消，没有改动模型配置。') : ''
  if (st === 'done' || recoverFailed || viewFailed) {
    const failedVerify = recoverFailed || !!err || viewFailed
    const shownErr = installMessage(err || viewReason) || (failedVerify ? t('安装失败，请重试') : '')
    const installedOk = st === 'done' || prog?.state === 'done'
    const title = !failedVerify
      ? t('上次安装已完成，正在确认模型是否可用')
      : (installedOk ? t('引擎已安装，但验证没有通过') : t('安装没成功'))
    return (
      <div className={`set-row dev-row inst-card${failedVerify ? ' inst-failed' : ''}`} role={failedVerify ? 'alert' : 'status'}>
        <Icon name={failedVerify ? 'warn' : 'cpu'} size={24} />
        <span className="grow dev-text">
          <span className={`t-body${failedVerify ? ' mdl-err-title' : ''}`}>{title}</span>
          <span className={shownErr ? 't-caption mdl-err-title' : 't-caption dev-sub'} role={shownErr ? 'alert' : undefined}>
            {shownErr || note || (supported ? lang === 'en' ? 'Confirm to connect the model.' : '请确认接入模型。' : t('上次安装任务已结束；请重新检查本机引擎是否已可用。'))}
          </span>
        </span>
        {supported
          ? (failedVerify
            ? (installedOk
              ? <button className="btn sm primary" disabled={!!busy || pending.waiting || !!pending.pending || serverRunning} onClick={() => void retryVerify()}>{busy === 'recover' || serverRunning ? t('正在处理…') : t('重新验证')}</button>
              : <button className="btn sm primary" disabled={!!busy || pending.waiting || !!pending.pending || serverRunning} onClick={() => void start(canForceInstall(plan))}>{busy === 'recover' || serverRunning ? t('正在处理…') : installTitle(plan, 'failed')}</button>)
            : <button className="btn sm primary" disabled={!!busy || pending.waiting || !!pending.pending || serverRunning} onClick={() => void start()}>{busy === 'recover' || serverRunning ? t('正在处理…') : t('确认安装并使用')}</button>)
          : <button className="btn sm" disabled={!!busy} onClick={() => { void readProgress(); notifyDone() }}>{t('重新检查安装状态')}</button>}
      </div>
    )
  }
  const title = supported ? t('确认安装并使用') : installTitle(plan, st)
  const sub = errorLine || note || installPlanLine(plan)
  return (
    <button className="set-row dev-row" disabled={!!busy || pending.waiting || !!pending.pending || serverRunning} onClick={() => void start()}>
      <Icon name="cpu" size={24} />
      <span className="grow dev-text">
        <span className="t-body mdl-add">{busy ? t('正在处理…') : title}</span>
        {sub && <span className={err ? 't-caption mdl-err-title' : 't-caption dev-sub'} role={err ? 'alert' : undefined}>{sub}</span>}
      </span>
    </button>
  )
}

/** 进聊前的硬闸门：没有可用模型时**不进空聊天**（BUG-45 / D4 / D10）。
 *  进屏**并发**问两件事（谁先回来都能定相位，engineSetup.gatePhase）：
 *   - models.engine_plan：这台机器能装什么（能装 = 主按钮「帮我装一个」，走 models.engine_install）；
 *   - models.discover：已经装好什么——**含没在跑的**（在跑的点「接上」走 models.adopt；停着的点「启动」走 models.engine_start，
 *     Core 说 auto_start === false 就把 auto_start_reason 写在那一行下面）。
 *  三个相位：
 *   - checking：还没问完，只摆标题 + 两个常驻次级入口（老 Core 没有 engine_plan 时停在这里，闸门不因此卡死）；
 *   - unsupported：Agent Computer 无法安装引擎，显示检测原因，紧跟着直达填 API Key；
 *   - choose：有得选——引擎列表 +「帮我装一个」。
 *  D4：**无论 showInstall(plan) 真假**，「使用自己的 API Key」与「粘贴朋友的算力链接」两个次级入口都常驻在主按钮下面（不再折进 details）；
 *  已有待确认的算力口令（剪贴板认出来的、点过算力链接的、上一轮暂存的）时先弹 ShareAccept。
 *  这里不调 models.autosetup（那是就绪页 / 聊天条「让 Familiar 帮我配」的事），更不调 onboarding.complete：
 *  模型配没配好只看 models.list，导览不在闸门里收尾。安装进度复用同文件的 EngineInstall（计划由这里递进去，省一次检测脚本）。 */
export function ModelGate() {
  const c = useCore()
  const conn = useConn()
  const v = useQuery<ModelsView & { autosetup?: AutosetupState }>('models.list', {}, ['models.updated'])
  useHealthExpiry(() => void v.refetch(), v.data)
  const [plan, setPlan] = useState<EnginePlan | null>(null)
  const [planErr, setPlanErr] = useState('')
  const [found, setFound] = useState<DiscoverResult | null>(null)
  const [foundErr, setFoundErr] = useState('')
  const [code, setCode] = useState<string | null>(null)
  const [text, setText] = useState('')
  const [msg, setMsg] = useState('')
  const [tick, setTick] = useState(0) // 装完 / 启动完 / 接上后重问一遍两件事（新引擎要自己出现在列表里）
  const { refetch } = v
  useEffect(() => {
    let live = true
    setPlanErr(''); setFoundErr('')
    // 两个请求并发发出：一个挂了不挡另一个（engine_plan 不是 owner 时回 forbidden，discover 照样能用）
    c.request<EnginePlan>('models.engine_plan', {}, 60_000)
      .then((p) => { if (live) setPlan(p) })
      .catch((e) => { if (live) { setPlan(null); setPlanErr(noEngineSetup(e) ? t('当前服务器版本不支持本机引擎安装，请更新 Familiar。') : userMessage(e)) } })
    c.request<DiscoverResult>('models.discover', {}, ENGINE_MS)
      .then((d) => { if (live) setFound(d) })
      .catch((e) => { if (live) { setFound(null); setFoundErr(noEngineSetup(e) ? t('当前服务器版本不支持查找模型引擎，请更新 Familiar。') : userMessage(e)) } })
    return () => { live = false }
  }, [c, tick])
  // 已有待确认的算力口令：先弹「接受算力分享」。拿走时 markAsked —— 同一个口令只问一次，main.tsx 那份全局的就不再重复弹
  //（ShareAccept 里点「稍后再说」会 unhandleCode 把它重新暂存，下次打开再问）
  useEffect(() => { const p = pendingToAsk(); if (p) { markAsked(p); setCode(p) } }, [])
  const recState = v.data?.recovery?.state || ''
  const recSig = `${recState}|${v.data?.recovery?.operation_id || ''}|${v.data?.recovery?.revision ?? ''}|${v.data?.order_rev ?? ''}`
  const lastRecSig = useRef('')
  useEffect(() => {
    if (recState === 'running') { lastRecSig.current = recSig; return }
    if (lastRecSig.current && lastRecSig.current !== recSig) setTick((n) => n + 1)
    lastRecSig.current = recSig
  }, [recSig, recState])
  const online = conn.state === 'connected' || conn.state === 'local'
  const reload = () => { void refetch(); if (!recoveryRunning(v.data)) setTick((n) => n + 1) }
  const installing = installInFocus(plan, v.data)
  const engines = installEngineRows(found?.engines ?? [], installing)
  const connect = localEngineToConnect(engines, v.data)
  // 安装计划只检查自己的端口。等本机发现结束，避免先闪出另装一个模型的按钮。
  const phase = !found && !installing ? 'checking' : gatePhase(plan, found)
  const offerInstall = installing || (!connect && !!found)
  const localIds = localActionSourceIds(found)
  const why = plan ? unavailableLine(plan) : ''
  const paste = () => {
    const p = parseEntryInput(text) // 契约 4：加入链接 / 带前缀口令 / 地址 / 16 位裸口令，按顺序认
    if (p.kind !== 'share') { setMsg(t('没认出算力口令。它是一整条 …/s#… 的算力链接、FAMILIAR- 开头的那串，或 16 位算力口令。')); return }
    setMsg(''); setCode(p.code)
  }
  /** 「用这条」空着的框里点：给一句话，别让它变成一个按不出任何反应的死按钮（V5 现场：「点「用这条」屏幕无变化」）。
   *  按钮不再按 !text.trim() 灰掉 —— 灰掉的按钮点上去本来就没有反馈，用户只能怀疑页面死了。 */
  const pasteOrExplain = () => {
    if (!text.trim()) { setMsg(t('把朋友给你的算力链接粘贴到上面的框里（它是一整条 …/s#… 的链接），再点「用这条」。')); return }
    paste()
  }
  /** 粘贴朋友给的算力链接（D4：不分相位、常驻） */
  const shareBlock = (
    <div className="model-gate-share">
      <label className="t-caption dev-sub" htmlFor="model-gate-share">{lang === 'en' ? 'Paste a compute link from a friend' : '粘贴朋友给的算力链接'}</label>
      <div className="row dev-actions">
        <input id="model-gate-share" className="form-input grow" value={text} placeholder="https://…/s#…"
          autoCapitalize="none" autoCorrect="off" spellCheck={false} aria-label={t('算力链接')}
          onChange={(e) => { setText(e.target.value); setMsg('') }} onKeyDown={(e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) pasteOrExplain() }} />
        <button className={connect ? "btn" : "btn primary"} onClick={pasteOrExplain}>{t('用这条')}</button>
      </div>
      {msg && <p className="t-caption mdl-err-title" role="alert">{msg}</p>}
    </div>
  )
  const openKey = () => go(SETUP_ROUTE.page, SETUP_ROUTE.q)
  /** 填自己的 API Key（D4：不分相位、常驻）。unsupported 时它是最近的一条路，整行摆；其余相位是主按钮下面的次级按钮 */
  const keyEntry = phase === 'unsupported'
    ? (
      <button className="set-row dev-row" onClick={openKey}>
        <Icon name="key" size={24} />
        <span className="grow dev-text">
          <span className="t-body mdl-add">{t('使用自己的 API Key')}</span>
        </span>
        <span className="set-chev"><Icon name="chev" /></span>
      </button>
    )
    : <button className="btn ghost sm" onClick={openKey}><Icon name="key" size={16} />{t('使用自己的 API Key')}<Icon name="chev" size={16} /></button>
  const en = lang === 'en'
  const title = connect && !installing ? (en ? 'Connect to a model running on the Agent Computer' : '接入 Agent Computer 上正在运行的模型')
    : foundErr && !found ? t('检查模型引擎时遇到问题')
    : phase === 'unsupported' && !canForceInstall(plan) ? t('还没有可用的模型')
    : en ? 'The Agent Computer has no model connected yet' : 'Agent Computer 还没接上模型'
  const sub = phase === 'checking' && !found && !foundErr ? searchingLine(false) : ''
  return (
    <div className="model-gate" role="region" aria-label={t('还没有可用的模型')}>
      <div className="model-gate-head row">
        <Icon name="cpu" />
        <span className="grow"><span className="t-body shr-strong">{title}</span>
          {sub && <span className="t-caption muted">{sub}</span>}</span>
      </div>
      {v.error && <p className="t-caption mdl-err-title" role="alert">{v.error}</p>}
      <RecoveryPanel view={v.data} compact localIds={localIds} onChanged={reload} onPoll={() => void refetch()}
        visibleEngines={engines} installFocused={installing}
        onDiscoverResult={(list) => {
          setFound((prev) => ({ engines: list as Engine[], machine: prev?.machine ?? {}, scanned_lan: prev?.scanned_lan ?? false, ms: prev?.ms ?? 0 }))
        }} />
      {((planErr && !connect) || foundErr) && (
        <div className="list-rows sq set-group">
          <div className="set-row dev-row" role="alert">
            <Icon name="warn" size={24} />
            <span className="grow dev-text">
              <span className="t-body">{!online ? t('现在连不上 Familiar') : t('本机引擎检查没有完成')}</span>
              <span className="t-caption mdl-err-title">{foundErr ? t('查找本机引擎失败：{0}', foundErr) : ''}{foundErr && planErr ? ' · ' : ''}{planErr ? t('读取安装条件失败：{0}', planErr) : ''}</span>
            </span>
            <button className="btn sm" onClick={reload}>{t('重试')}</button>
          </div>
        </div>
      )}
      {phase === 'unsupported' && (
        <div className="list-rows sq set-group">
          {/* 直出 Core 写的显卡原因（unavailableLine 已把 reason 与 fail_text 去过重）：标题之外不再重复一句「跑不了」 */}
          {why && !canForceInstall(plan) && (
            <div className="set-row dev-row">
              <Icon name="cpu" size={24} />
              <span className="grow dev-text"><span className="t-body">{why}</span></span>
            </div>
          )}
          {keyEntry}
        </div>
      )}
      {(phase === 'choose' || (phase === 'unsupported' && canForceInstall(plan))) && (
        <div className="list-rows sq set-group">
          {phase === 'choose' && <EngineList engines={engines} view={v.data} onStarted={reload} onAdopted={reload} onChanged={reload} />}
          {phase === 'choose' && engines.length === 0 && !showInstall(plan) && (
            <div className="set-row dev-row" role="status">
              <Icon name="cpu" size={24} />
              <span className="grow dev-text">
                <span className="t-body">{t('还没有从发现结果里确认可用的引擎')}</span>
                <span className="t-caption dev-sub">{t('可以重新检查，或先使用自己的 API Key / 朋友的算力链接。')}</span>
              </span>
              <button className="btn sm" onClick={reload}>{t('重新检查')}</button>
            </div>
          )}
          {/* 「帮我装一个」：Core 在后台装 Strata（models.engine_install）。装不了的机器这里什么都不出 */}
          {offerInstall && <EngineInstall known={plan} view={v.data} onDone={reload} onChanged={reload} />}
        </div>
      )}
      {shareBlock}
      {phase !== 'unsupported' && keyEntry}
      {phase === 'unsupported' && (
        /* D10：空手低配机不能停在闸门上——两样都没有时，把「去哪儿弄」说清 */
        <div className="model-gate-key">
          <p className="t-caption dev-muted">{t('两样都没有？可以这样弄到：')}</p>
          <p className="t-caption dev-muted">{t('· 算力链接：让有 Familiar 的朋友或同事在他们的 Familiar 里打开 设置 › 模型 › 分享我的算力，生成一条发给你。')}</p>
          <p className="t-caption dev-muted">{t('· API Key：在模型来源的后台生成一个（多数要自己充点钱），或者直接用上面那家现成的。')}</p>
        </div>
      )}
      {code && <ShareAccept client={c} code={code} onClose={() => { setCode(null); setText('') }} />}
    </div>
  )
}

/** 主聊天「没有可用模型」的空态下半截：灰着的输入框 + 一句话 + 一下就到设置（和上面的 ModelGate 一起摆）。
 *  为什么要有它（V5 现场 shots/20-chat-main-full.png）：闸门以前把输入框**整个换掉**，页面只剩一张卡 ——
 *  用户既看不到「打字的地方」，也读不到「为什么不能打字」，点了首屏气泡 / 「用这条」看不出任何变化，像页面死了。
 *  这是产品有意的行为（没配模型不让发，见 pages/Chat.tsx 的闸门注释与 lib/modelSetup.ts），所以空态要把话说清：
 *  输入框在、灰着、写着「先配一个模型才能开始聊天」，右边一下就到那一页（真链接，键盘 / 中键也能用）。
 *  提示和链接是两个独立节点（.composer-tip 是 flex）：之前它们首尾相接，渲染成「…配一个模型去设置 › 模型」，
 *  一句话黏成两句、还重复了一遍「设置 › 模型」。提示里不再提设置，去哪儿由链接自己说。
 *  DOM 断言锁在 test/modelGateComposer.test.ts：别把它改回「没有输入框」，也别把两段重新黏回一句。 */
export function GatedComposer() {
  const tip = t('先配一个模型才能开始聊天')
  return (
    <div className="composer-wrap model-gate-composer" data-gate="model">
      <div className="composer-tip t-caption" role="note">
        <span className="composer-tip-text">{tip}</span>
        <a className="link-btn" href={buildHash({ page: SETUP_ROUTE.page, q: SETUP_ROUTE.q })}>{t('去设置 › 模型')}</a>
      </div>
      <div className="composer sq" aria-disabled="true">
        <textarea rows={1} value="" readOnly disabled placeholder={t('消息')} aria-label={t('消息')} />
        <div className="composer-row">
          <span className="send-slot">
            <button className="send" type="button" disabled aria-label={tip} title={tip}><Icon name="send" /></button>
          </span>
        </div>
      </div>
    </div>
  )
}

export function NoModelEntry({ variant }: { variant: 'ready' | 'chat' | 'gate' }) {
  const v = useQuery<ModelsView & { autosetup?: AutosetupState }>('models.list', {}, ['models.updated'])
  const need = needsModel(v.data)
  if (!need) return null
  if (variant === 'gate' || variant === 'ready') return <ModelGate />
  const share = !!v.data?.share?.available
  const open = () => go(SETUP_ROUTE.page, SETUP_ROUTE.q)
  const summary = recoverySummary(v.data)
  return (
    <div className="clip-share-row">
      <div className="clip-share wrap" role="status">
        <Icon name="cpu" />
        <span className="grow"><span className="t-body shr-strong">{t('还没有可用的模型')}</span>
          {summary?.detail && <span className="t-caption muted">{summary.detail}</span>}</span>
        <span className="clip-share-acts">
          <button className="btn primary sm" onClick={() => go('settings', { p: 'model' })}>{t('查看并恢复')}</button>
          <button className="btn sm" onClick={open}>{share ? t('填 key 或算力链接') : t('填 API key')}</button>
        </span>
      </div>
    </div>
  )
}
