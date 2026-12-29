// 统一的模型恢复面板：设置 › 模型、进聊模型闸门、就绪页都消费同一份 Core 状态和 models.recover。
// 帮配始终走 Core 原生 inspect；不读聊天 store、不发 chat.stream、不写主聊草稿，也不依赖当前有可用模型。
import { useCallback, useEffect, useRef, useState } from 'react'
import { go, refreshModelsList, useCore } from '../lib/core'
import { lang, t } from '../lib/i18n'
import { userMessage } from '../lib/errors'
import { clearErrorToasts, dismissToast, toast } from './ui'
import { Icon } from './Icon'
import { usePoll } from '../lib/poll'
import { engineInRecovery, installMessage, localEngineToConnect, modelMessage, type Engine } from '../lib/engineSetup'
import {
  adoptAndUse, availabilityOf, choiceDescription, choiceLabel, hasPreciseRecovery, inspectRequest, installRequest,
  localSwitchLabel, nextHealthRetryAt, pendingFromResponse, pendingRecoveryOutcome, recoveryErrorText,
  recoveryRecommended, recoveryRevision, recoveryRunning, recoverySummary, recoverModels,
  sourceRowActions, startRequest, targetVerifyRequest, verifyAndUse, verifyRequest,
  type ModelRecoveryView, type PendingRecovery, type PendingRecoveryOutcome, type RecoveryChoice,
  type RecoveryOutcome, type RecoverySource,
} from '../lib/modelRecovery'

/** choice 提交请求：保留 Core 给出的 engine_id / model，rev 只用生成该选项时的版本。 */
export function choiceRequest(choice: RecoveryChoice, rev?: number): Record<string, unknown> | null {
  if (choice.action === 'start_and_use') return (choice.engine_id || '').trim() ? startRequest(String(choice.engine_id), rev) : null
  if (choice.action === 'verify_and_use') {
    return targetVerifyRequest({
      sourceId: choice.source_id,
      engineId: choice.engine_id,
      model: choice.model,
      rev,
    })
  }
  if (choice.action === 'install_and_use') return installRequest(choice.model || '', rev)
  return null
}

export function choiceReady(choice: RecoveryChoice, rev?: number): boolean {
  if (choice.action === 'adopt') return !!choice.base_url || !!choice.engine_id
  return !!choiceRequest(choice, rev)
}

/** 按钮下方状态行：空串不画；与顶部 summary.detail 归一化空白后相同也不画（同一句报错只出现一次）。 */
export function dedupeStatusLine(line: string | null | undefined, detail: string | null | undefined): string {
  const raw = typeof line === 'string' ? line.trim() : ''
  if (!raw) return ''
  const norm = (s: string) => s.replace(/\s+/g, ' ').trim()
  const d = typeof detail === 'string' ? norm(detail) : ''
  if (d && norm(raw) === d) return ''
  return raw
}

// 同页多个恢复组件（RecoveryPanel / EngineList / EngineInstall / SourceRowActions）可能同时看到同一条 running 操作：
// 本地已受理的操作由受理它的组件持有，RecoveryPanel 只在页面刷新后接管无人持有的运行中操作，避免重复完成回调。
const localPendingOps = new Map<string, number>()
function claimOp(id: string) {
  if (!id) return
  localPendingOps.set(id, (localPendingOps.get(id) || 0) + 1)
}
function releaseOp(id: string) {
  if (!id) return
  const n = (localPendingOps.get(id) || 0) - 1
  if (n > 0) localPendingOps.set(id, n)
  else localPendingOps.delete(id)
}

// 连续切换不同来源时，下一次验证只替换上一次模型提示，保留其他通知和撤销操作。
let lastRecoveryToast: { id: number; operationId?: string } | undefined
export function recoveryToast(message: string, tone?: 'ok' | 'bad', operationId?: string) {
  if (lastRecoveryToast) dismissToast(lastRecoveryToast.id)
  const id = toast(message, { tone, onClose: () => { lastRecoveryToast = undefined } })
  lastRecoveryToast = { id, operationId }
  return id
}

// 来源行可能先收到受理回包，也可能先看到进度推送。只按实际挂载的阶段和同一操作交接提示。
const inlineStages = new Map<HTMLElement, string>()
export function recoveryStageRef(operationId?: string | null) {
  if (!operationId) return
  return (node: HTMLElement | null) => {
    if (!node) return
    inlineStages.set(node, operationId)
    if (lastRecoveryToast?.operationId === operationId) dismissToast(lastRecoveryToast.id)
    return () => { inlineStages.delete(node) }
  }
}

/** 共享的等待身份 Hook：按 operation_id 跟进当前受理操作，终态只结算一次。 */
export function useRecoveryPending(
  view: ModelRecoveryView | null | undefined,
  onOutcome?: (outcome: PendingRecoveryOutcome, pending: PendingRecovery) => void,
  opts?: { adoptRunning?: boolean },
) {
  const [pending, setPendingState] = useState<PendingRecovery | null>(null)
  const pendingRef = useRef<PendingRecovery | null>(null)
  const handledRef = useRef('')
  const claimedRef = useRef('')
  const progressToast = useRef<number | null>(null)
  const viewRef = useRef(view)
  viewRef.current = view
  const acceptedViewRef = useRef<ModelRecoveryView | null | undefined>(undefined)
  const cbRef = useRef(onOutcome)
  cbRef.current = onOutcome

  const claim = useCallback((id: string) => {
    if (claimedRef.current === id) return
    if (claimedRef.current) releaseOp(claimedRef.current)
    claimedRef.current = id
    if (id) claimOp(id)
  }, [])
  const release = useCallback(() => {
    if (progressToast.current !== null) {
      dismissToast(progressToast.current)
      progressToast.current = null
    }
    if (!claimedRef.current) return
    releaseOp(claimedRef.current)
    claimedRef.current = ''
  }, [])
  useEffect(() => () => { release() }, [release])

  const start = useCallback((p: PendingRecovery | null, message?: string) => {
    release()
    handledRef.current = ''
    acceptedViewRef.current = viewRef.current
    claim(p?.operationId || '')
    if (p && message && !Array.from(inlineStages.values()).includes(p.operationId)) {
      progressToast.current = recoveryToast(message, undefined, p.operationId)
    }
    pendingRef.current = p
    setPendingState(p)
  }, [claim, release])
  const clear = useCallback(() => {
    release()
    pendingRef.current = null
    setPendingState(null)
  }, [release])

  // 刚受理时 view 还是受理前的旧快照：先按“已受理等待中”展示，等新快照回来再按 operation_id 结算。
  const stale = !!pending && view === acceptedViewRef.current
  const outcome: PendingRecoveryOutcome | null = pending
    ? (stale
      ? { kind: 'running', waiting: true, clear: false, refresh: false, done: false, conflicts: false, reasonCode: null, stage: null, message: '' }
      : pendingRecoveryOutcome(view, pending))
    : null

  // 刷新页面 / 切换页面后 Core 仍在执行的同一条操作，按 operation_id 重新接上等待（不伪造成功）。
  const adoptRef = useRef('')
  useEffect(() => {
    if (!opts?.adoptRunning || pending) return
    const r = view?.recovery
    if (!r || r.state !== 'running') return
    const opId = typeof r.operation_id === 'string' ? r.operation_id.trim() : ''
    if (!opId || adoptRef.current === opId || localPendingOps.has(opId)) return
    adoptRef.current = opId
    const rawAction = (r as { action?: unknown }).action
    const action: string = typeof rawAction === 'string' && rawAction
      ? rawAction
      : r.stage === 'installing' ? 'install_and_use'
        : (r.stage === 'starting' || r.stage === 'loading') ? 'start_and_use'
          : 'verify_and_use'
    const next: PendingRecovery = {
      operationId: opId,
      action,
      ...(typeof r.engine_id === 'string' && r.engine_id ? { engineId: r.engine_id } : {}),
      ...(typeof r.source_id === 'string' && r.source_id ? { sourceId: r.source_id } : {}),
    }
    handledRef.current = ''
    acceptedViewRef.current = undefined
    claim(opId)
    pendingRef.current = next
    setPendingState(next)
  }, [opts?.adoptRunning, pending, view, claim])

  useEffect(() => {
    if (!pending || !outcome || outcome.waiting) return
    const key = pending.operationId
    if (handledRef.current === key) return
    handledRef.current = key
    if (outcome.clear) {
      release()
      pendingRef.current = null
      setPendingState(null)
    }
    cbRef.current?.(outcome, pending)
  }, [pending, outcome?.kind, outcome?.waiting, outcome?.clear, pending?.operationId, outcome?.done, view, release])

  return { pending, outcome, waiting: outcome?.waiting === true, start, clear }
}

/** 同一份轻量 Hook：按最早有限 retry_at 安排一次 refetch；已过期只刷一次，不形成零延时循环。
 *  来源变化或卸载会取消旧定时器；只让 Core 更新健康状态，Web 不自行把来源改成 healthy。 */
export function useHealthExpiry(
  refetch: (() => void) | undefined,
  view: ModelRecoveryView | null | undefined,
) {
  const fnRef = useRef(refetch)
  fnRef.current = refetch
  const firedRef = useRef('')
  const at = nextHealthRetryAt(view)
  const sig = (view?.sources ?? []).map((s) => `${s.id}:${s.retry_at ?? ''}`).join('|')
  useEffect(() => {
    if (at === null || !fnRef.current) return
    const key = `${at}|${sig}`
    if (firedRef.current === key) return
    let live = true
    const delay = Math.min(2_147_483_647, Math.max(0, at - Date.now()))
    const timer = setTimeout(() => {
      if (!live) return
      firedRef.current = key
      fnRef.current?.()
    }, delay)
    return () => { live = false; clearTimeout(timer) }
  }, [at, sig])
}

function isLegacyAdoptChoice(view: ModelRecoveryView | null | undefined, choice: RecoveryChoice): boolean {
  return choice.action === 'adopt' && !hasPreciseRecovery(view)
}

function sameFn(a: (() => void) | undefined, b: (() => void) | undefined): boolean {
  return !!a && a === b
}

/** 模型恢复主卡：顶部结论来自 recoverySummary；主按钮按 Core 的 recommended_action 选；inspect 返回的选择逐项可点。
 *  旧 Core 明确显示“不支持原生恢复”，并保留页面其它已有入口。 */
export function RecoveryPanel({ view, compact = false, onChanged, onDone, onPoll, onDiscoverResult, localIds, visibleEngines, installFocused = false }: {
  view?: ModelRecoveryView | null
  compact?: boolean
  onChanged?: () => void
  /** 只在本次操作最终成功时执行一次；失败、取消、仅受理都停留在原页面。 */
  onDone?: () => void
  onPoll?: () => void
  onDiscoverResult?: (engines: unknown[]) => void
  visibleEngines?: Engine[]
  installFocused?: boolean
  localIds?: Set<string>
}) {
  const c = useCore()
  const [busy, setBusy] = useState('')
  const [outcome, setOutcome] = useState<RecoveryOutcome | null>(null)
  const [choices, setChoices] = useState<RecoveryChoice[]>([])
  const [paidBusy, setPaidBusy] = useState('')
  const onChangedRef = useRef(onChanged)
  onChangedRef.current = onChanged
  const onDoneRef = useRef(onDone)
  onDoneRef.current = onDone
  const onDiscoverRef = useRef(onDiscoverResult)
  onDiscoverRef.current = onDiscoverResult
  const serverRunning = recoveryRunning(view)
  const summary = recoverySummary(view)
  const rec = recoveryRecommended(view)
  const viewRev = recoveryRevision(view)
  // 模型恢复可用后清掉之前残留的红色报错条（成功回执仍照常显示）。
  useEffect(() => {
    if (summary?.tone === 'ok' && !serverRunning) clearErrorToasts()
  }, [summary?.tone, serverRunning])
  const sources = view?.sources ?? []
  const preferred = (view?.preferred_id && sources.find((s) => s.id === view.preferred_id))
    || sources.find((s) => s.enabled !== false && s.availability === 'unverified')
    || sources.find((s) => s.enabled !== false)
  const src = rec === 'verify_current' ? preferred : undefined

  const finishSuccess = (msg?: string) => {
    clearErrorToasts()
    if (msg) recoveryToast(msg, 'ok')
    const changed = onChangedRef.current
    const done = onDoneRef.current
    changed?.()
    if (done && !sameFn(done, changed)) done()
  }

  const pending = useRecoveryPending(view, (o) => {
    if (o.kind === 'ready') {
      setOutcome({ kind: 'success', ok: true, message: o.message })
      finishSuccess(o.message)
      return
    }
    if (o.kind === 'failed' || o.kind === 'cancelled' || o.kind === 'blocked') {
      if (o.conflicts) setChoices([])
      setOutcome({ kind: o.kind === 'blocked' ? 'blocked' : 'failed', ok: false, message: o.message })
      if (o.refresh) onChangedRef.current?.()
      return
    }
    if (o.kind === 'replaced') {
      setChoices([])
      if (o.refresh) onChangedRef.current?.()
      return
    }
    // 重启后没有活动操作 / 失效的本地等待：清理等待，提示重新检查，绝不冒充成功。
    setChoices([])
    setOutcome({ kind: 'error', ok: false, message: o.message })
    if (o.refresh) onChangedRef.current?.()
  }, { adoptRunning: true })

  // 长任务由 Core 判完成；同一操作已由同页其它组件持有时交给它轮询，避免重复刷新。
  const runningId = typeof view?.recovery?.operation_id === 'string' ? view.recovery.operation_id : ''
  const ownedElsewhere = !pending.pending && !!runningId && localPendingOps.has(runningId)
  usePoll(onPoll || refreshModelsList, 2500, !!pending.pending || (serverRunning && !ownedElsewhere))

  const applyOutcome = (res: RecoveryOutcome, action: string, revAtRequest?: number, fallback?: { engineId?: string | null; sourceId?: string | null }) => {
    setOutcome(res)
    if (Array.isArray(res.response?.engines) && res.response.engines.length > 0) onDiscoverRef.current?.(res.response.engines)
    const raw = res.response
    const choiceRev = typeof raw?.order_rev === 'number' ? raw.order_rev
      : typeof raw?.revision === 'number' ? raw.revision
        : typeof raw?.recovery?.revision === 'number' ? raw.recovery.revision
          : revAtRequest
    // 每个 choice 绑定生成它时的 revision；旧 choices 不会借新的 order_rev 提交。
    const rawChoices = Array.isArray(raw?.choices)
      ? raw!.choices
      : Array.isArray(raw?.recovery?.choices) ? raw!.recovery!.choices : []
    const nextChoices: RecoveryChoice[] = rawChoices.length > 0
      ? rawChoices.map((ch) => ({
        ...ch,
        revision: typeof ch.revision === 'number' ? ch.revision : (typeof choiceRev === 'number' ? choiceRev : null),
      }))
      : []
    // 多模型选择以 failed / blocked 响应回来（Core ambiguous_target）：必须保留可点的模型选项，
    // 不能只在 awaiting_confirmation 时存；成功 / running / 取消时清掉旧选项。
    const keepChoices = res.kind === 'awaiting' || res.kind === 'failed' || res.kind === 'blocked'
    setChoices(keepChoices ? nextChoices : [])
    if (res.kind === 'success') {
      finishSuccess(res.message)
      return
    }
    if (res.kind === 'running') {
      const p = pendingFromResponse(res.response, action, fallback)
      if (p) pending.start(p)
      onChangedRef.current?.()
      return
    }
    if (res.conflict) setChoices([])
    // 失败 / 不确定原因已经由 setOutcome 写在恢复面板里，不再重复弹红色 toast。
    onChangedRef.current?.()
  }
  const running = pending.waiting || serverRunning
  const run = async (payload: Record<string, unknown>, tag: string, revAtRequest?: number, fallback?: { engineId?: string | null; sourceId?: string | null }) => {
    if (busy || running) return
    setBusy(tag); setOutcome(null)
    const res = await recoverModels(c, payload)
    setBusy('')
    applyOutcome(res, String(payload.action || ''), revAtRequest, fallback)
  }

  const inspect = () => run(inspectRequest(), 'inspect', viewRev)
  const verify = (source: RecoverySource) => run(verifyRequest(source.id, viewRev), 'verify', viewRev, { sourceId: source.id })
  const runChoice = async (ch: RecoveryChoice) => {
    if (busy || running) return
    setOutcome(null)
    const tag = `choice:${ch.action}`
    setBusy(tag)
    const choiceRev = typeof ch.revision === 'number' ? ch.revision : undefined
    let res: RecoveryOutcome
    let doneAction = String(ch.action || '')
    if (isLegacyAdoptChoice(view, ch)) {
      res = await adoptAndUse(c, String(ch.base_url || ''), ch.model, choiceRev)
      doneAction = 'verify_and_use'
    } else {
      let req: Record<string, unknown> | null
      if (ch.action === 'adopt' && hasPreciseRecovery(view)) {
        // 新版 Core 绝不走两段式写入：把误带 adopt 动作的选项按精确目标一次验证提交。
        req = targetVerifyRequest({ sourceId: ch.source_id, engineId: ch.engine_id, model: ch.model, rev: choiceRev })
      } else {
        req = choiceRequest(ch, choiceRev)
      }
      if (!req) {
        setBusy('')
        const msg = t('服务器返回的恢复选项不完整，请重新检查。')
        setOutcome({ kind: 'error', ok: false, message: msg })
        return
      }
      doneAction = String(req.action || doneAction)
      res = await recoverModels(c, req)
    }
    setBusy('')
    applyOutcome(res, doneAction, choiceRev, { engineId: ch.engine_id, sourceId: ch.source_id })
  }
  const answerPaid = async (policy: 'allow' | 'never') => {
    if (paidBusy) return
    setPaidBusy(policy)
    try {
      await c.request('models.paid_fallback.set', { policy })
      toast(policy === 'allow' ? t('会自动改用你确认过的付费来源。') : t('主力不可用时不改用付费来源。'))
      onChangedRef.current?.()
    } catch (e) {
      toast(userMessage(e), { tone: 'bad' })
    } finally { setPaidBusy('') }
  }
  const autoRef = useRef('')
  const autoSig = `${view?.recovery?.state || ''}:${view?.recovery?.operation_id || ''}`
  const viewRec = view?.recovery
  const viewChoices: RecoveryChoice[] = viewRec && Array.isArray(viewRec.choices) && viewRec.choices.length > 0
    && (viewRec.state === 'failed' || viewRec.state === 'blocked' || viewRec.state === 'awaiting_confirmation')
    ? viewRec.choices.map((ch) => {
      const rev = typeof viewRec.revision === 'number' ? viewRec.revision : recoveryRevision(view)
      return { ...ch, revision: typeof ch.revision === 'number' ? ch.revision : (typeof rev === 'number' ? rev : null) }
    })
    : []
  const activeReady = summary?.tone === 'ok' && !!view?.active_id
    && sources.some((s) => s.id === view.active_id && s.enabled !== false && availabilityOf(s) === 'ready')
  const superseded = installFocused || serverRunning || activeReady
  // 其它入口接管后，inspect 留下的确认消息和备选操作不再属于当前任务。
  useEffect(() => {
    if (!superseded) return
    setOutcome(null)
    setChoices((old) => old.length ? [] : old)
  }, [superseded])
  const shownChoices = superseded ? [] : choices.length > 0 ? choices : viewChoices
  useEffect(() => {
    if (superseded || outcome || view?.recovery?.state !== 'awaiting_confirmation' || view?.recovery?.reason_code === 'external_in_progress' || shownChoices.length > 0 || busy || autoRef.current === autoSig) return
    autoRef.current = autoSig
    void run(inspectRequest(), 'inspect', recoveryRevision(view))
  }, [autoSig, shownChoices.length, busy, outcome, view?.recovery?.state, superseded]) // eslint-disable-line react-hooks/exhaustive-deps

  if (!summary) return null

  const paidAsked = !!view?.needs_paid_confirmation || view?.chat_reason === 'paid_confirmation_required'
  // 失败原因已在顶部结论（summary.detail）里显示一次；按钮下面不再重复同一句（Wave 1 截图 02_u11a_no_tools_error）
  const rawStatusLine = outcome?.message || (view?.recovery?.state === 'failed' && !summary.detail ? recoveryErrorText(view.recovery) || t('恢复没有成功，请查看原因后重试。') : '')
  const install = viewRec?.action === 'install_and_use' || viewRec?.stage === 'installing'
  const detail = install ? installMessage(summary.detail) : modelMessage(summary.detail)
  const uniqueStatus = dedupeStatusLine(rawStatusLine, summary.detail)
  const statusLine = superseded ? '' : install ? installMessage(uniqueStatus) : modelMessage(uniqueStatus)
  const emptyGate = view?.chat_reason === 'no_source' && (!viewRec?.state || viewRec.state === 'idle')
  const emptyIdle = emptyGate && !paidAsked && !busy && !outcome && !shownChoices.length
  if (emptyIdle && (compact || localEngineToConnect(visibleEngines ?? [], view))) {
    // 同一引擎有多个型号时，仍由 Core 筛选可聊天的型号并生成精确选项。
    return visibleEngines?.some((e) => e.where === 'local' && e.state === 'running' && (e.models?.length ?? 0) > 1)
      ? <button className="btn sm" onClick={inspect}>{lang === 'en' ? 'Choose another model' : '选择其他型号'}</button> : null
  }
  if (!paidAsked && (installFocused || activeReady || visibleEngines?.some((e) => engineInRecovery(e, view)))) return null
  // 模型已可正常使用，且没有进行中的恢复 / 待确认选项 / 付费确认 / 恢复结果需要展示：整块不渲染。
  if (summary.tone === 'ok' && !serverRunning && !paidAsked && shownChoices.length === 0 && (!outcome || outcome.kind === 'success') && !busy && !paidBusy && !pending.pending) return null

  const disabled = !!busy || running
  const primaryLabel = rec === 'retry' ? t('重试检查') : rec === 'none' ? t('让 mili 帮我配模型') : t('让 mili 帮我恢复')
  const verifyLabel = (src && localSwitchLabel(view, src, localIds)) ?? t('验证并使用')

  return (
    <div className={`mdl-status model-recovery ${summary.tone}${compact ? ' compact' : ''}`} role="status" aria-busy={disabled ? 'true' : undefined}>
      <div className="model-recovery-head">
        <Icon name={summary.tone === 'ok' ? 'check' : summary.tone === 'bad' ? 'warn' : 'cpu'} size={18} />
        <span className="grow dev-text">
          <span className="t-body shr-strong" ref={recoveryStageRef(serverRunning ? runningId : null)}>{summary.title}</span>
          {!serverRunning && detail && <span className="t-caption dev-sub">{detail}</span>}
        </span>
      </div>
      {!serverRunning && !activeReady && <div className="row model-recovery-actions">
        {src && <button className="btn primary sm" disabled={disabled} onClick={() => verify(src)}>{busy === 'verify' ? t('正在验证…') : verifyLabel}</button>}
        <button className={src ? 'btn sm' : 'btn primary sm'} disabled={disabled} onClick={inspect}>{busy === 'inspect' ? t('正在检查…') : primaryLabel}</button>
      </div>}
      {paidAsked && (
        <div className="row model-recovery-actions">
          <button className="btn primary sm" disabled={!!paidBusy || disabled} onClick={() => void answerPaid('allow')}>
            {paidBusy === 'allow' ? t('正在保存…') : t('改用付费来源')}
          </button>
          <button className="btn sm" disabled={!!paidBusy || disabled} onClick={() => void answerPaid('never')}>
            {paidBusy === 'never' ? t('正在保存…') : t('不改用付费来源')}
          </button>
        </div>
      )}
      {statusLine && <div className={`t-caption ${outcome && !outcome.ok && outcome.kind !== 'running' && outcome.kind !== 'awaiting' ? 'mdl-err-title' : 'dev-sub'}`} role={outcome && !outcome.ok && outcome.kind !== 'running' && outcome.kind !== 'awaiting' ? 'alert' : 'status'}>{statusLine}</div>}
      {shownChoices.length > 0 && (
        <div className="list-rows sq set-group model-recovery-choices">
          {shownChoices.map((ch, i) => {
            // 旧 choice 必须使用生成它时的 revision，不用视图里更新的 order_rev 顶替。
            const chRev = typeof ch.revision === 'number' ? ch.revision : undefined
            const ready = choiceReady(ch, chRev)
            return (
              <div key={`${ch.action}-${ch.source_id || ''}-${ch.engine_id || ''}-${ch.model || ''}-${i}`} className="set-row dev-row">
                <span className="grow dev-text">
                  <span className="t-caption dev-sub">{choiceDescription(ch)}</span>
                </span>
                <button className="btn primary sm" disabled={disabled || !ready} onClick={() => void runChoice(ch)}>
                  {busy === `choice:${ch.action}` ? t('正在处理…') : choiceLabel(ch)}
                </button>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}

/** 模型来源行上的单步/恢复动作。verify_and_use 是原子操作：Core 验证通过后才启用并设为首选。 */
export function SourceRowActions({ view, source, localIds, onChanged }: {
  view: ModelRecoveryView
  source: RecoverySource & { default_model?: string }
  localIds?: Set<string>
  onChanged?: () => void
}) {
  const c = useCore()
  const [busy, setBusy] = useState('')
  const [err, setErr] = useState('')
  const onChangedRef = useRef(onChanged)
  onChangedRef.current = onChanged
  const acts = sourceRowActions(view, source, localIds)
  const returnToDefault = source.kind === 'platform' && source.default_model && source.default_model !== source.model
    && view.preferred_id === source.id && view.active_id === source.id
  const pending = useRecoveryPending(view, (o) => {
    if (o.kind === 'ready') {
      clearErrorToasts()
      recoveryToast(o.message, 'ok')
      onChangedRef.current?.()
      return
    }
    if (o.kind === 'replaced') {
      onChangedRef.current?.()
      return
    }
    setErr(o.message)
    if (o.refresh) onChangedRef.current?.()
  })
  usePoll(refreshModelsList, 2500, !!pending.pending)
  if (!acts.length) return null

  const act = async (kind: 'verify_and_use' | 'test' | 'refresh_share' | 'edit' | 'enable') => {
    setErr('')
    if (kind === 'edit') {
      if (source.kind === 'share' && (availabilityOf(source) === 'invalid' || availabilityOf(source) === 'credential_error')) go('settings', { p: 'model', s: 'new' })
      else go('settings', { p: 'model', s: source.id })
      return
    }
    setBusy(kind)
    try {
      if (kind === 'verify_and_use') {
        const res = await verifyAndUse(c, source.id, recoveryRevision(view))
        if (res.kind === 'success') { clearErrorToasts(); recoveryToast(res.message, 'ok'); onChangedRef.current?.() }
        else if (res.kind === 'running') {
          const p = pendingFromResponse(res.response, 'verify_and_use', { sourceId: source.id })
          if (p) pending.start(p, res.message)
          onChangedRef.current?.()
        }
        else if (res.kind === 'awaiting') { recoveryToast(res.message); onChangedRef.current?.() }
        else if (res.kind === 'failed' || res.kind === 'error' || res.kind === 'unsupported' || res.kind === 'blocked' || res.kind === 'uncertain') {
          setErr(res.message); onChangedRef.current?.()
        }
      } else if (kind === 'test') {
        const r = await c.request<{ ok?: boolean; error?: string | null; error_detail?: string | null }>('models.test', { id: source.id }, 300_000)
        if (r?.ok === true) toast(t('来源测试通过，可以正常回复。'), { tone: 'ok' })
        else {
          const err = modelMessage(r?.error)
          const msg = err || t('测试没有通过，原配置已保留。')
          setErr(msg)
        }
        onChangedRef.current?.()
      } else if (kind === 'refresh_share') {
        await c.request('models.share_quota', { id: source.id })
        toast(t('已刷新分享状态。'), { tone: 'ok' })
        onChangedRef.current?.()
      } else if (kind === 'enable') {
        const rev = recoveryRevision(view)
        const disabled = (view.sources ?? []).filter((s) => s.id !== source.id && s.enabled === false).map((s) => s.id)
        await c.request('models.order', { ...(disabled.length ? { disabled } : {}), ...(typeof rev === 'number' ? { rev } : {}) })
        toast(t('已启用这条来源。'), { tone: 'ok' })
        onChangedRef.current?.()
      }
    } catch (e) {
      const msg = userMessage(e)
      setErr(msg)
      if ((e as { code?: string } | null)?.code === 'conflict') onChangedRef.current?.()
    } finally {
      setBusy('')
    }
  }

  return (
    <span className="mdl-row-acts">
      {acts.map((a) => (
        <button key={a.kind} className={`btn sm${a.primary ? ' primary' : ''}`} disabled={!!busy || pending.waiting || recoveryRunning(view)} onClick={() => void act(a.kind)}>
          {busy === a.kind ? t('正在处理…') : returnToDefault && a.kind === 'verify_and_use' ? t('切回默认模型') : a.label}
        </button>
      ))}
      {err && <span className="t-caption mdl-err-title" role="alert">{modelMessage(err) || t('测试没有通过，原配置已保留。')}</span>}
    </span>
  )
}

// 保留一个纯辅助：inspect 结果的引擎数组可以更新父级发现列表。
export function applyInspectEngines(prev: { engines: unknown[] } | null, engines: unknown[] | undefined): { engines: unknown[] } | null {
  return Array.isArray(engines) ? { engines } : prev
}
