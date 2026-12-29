// 设置 › Agent Computer：三个区——① 当前 Agent Computer（健康检查 / 只在这台设备断开 / 卸载）、
// ② 配置新的 Agent Computer（让当前 Familiar 操办 / 接入已装好的主机 / 折叠的安装命令）、③ 后台自动搬数据（契约 3：空白新库免口令导入）。
// 换主机的顺序是死的（lib/ownMachine.ts runCarry）：旧主机 data.export 把包拿到手上 → 切新主机（新主机 hello_ok 握通前绝不覆写旧会话，
// 失败零损伤留旧主机）→ 读新主机 core.status.is_empty，只有空库才分块上传 + data.import({file_id, confirm:true}) 并清暂存；
// 非空保留新机已有数据；导入失败保留暂存并给一键重试。样式沿用设置子页（set-group / set-row / mdl-check），不另做视觉。
// 路由 #/settings?p=own-machine。
import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { go, useConn, useCore, useQuery } from '../lib/core'
import { router } from '../lib/router'
import { Icon } from '../components/Icon'
import { Dialog, FailDetails, Switch, toast } from '../components/ui'
import { copyNow } from '../lib/clipboard'
import { customEntry, hasLocalCore, hasOwnMachineSsh, loadSession, nativePost, persistSession, saveCustomEntry, SessionSaveError, shellAccepts, type StoredSession } from '../lib/bridge'
import { adopt, browserSelfcheck, cancelJoin, carryReadFailed, carryState, ClaimError, configPrompt, hydrateCarry, installCommand, join, moveDoneText, moveStepText, packUnsaved, readiness, resetCarry, resumeCarry, resumeJoin, runCarry, useRunner, runnerHost, runnerSub, runnerTitle, setCarryStep, setupErrorText, staged, subscribeCarry, uninstallConfirmed, uninstallDone, waitReady, type CarryTarget, type Join, type Mark, type MoveDeps, type Readiness, type Runner } from '../lib/ownMachine'
import { installFailure } from '../lib/installFail'
import { findJoinLink, joinWithLink, JoinError, parseJoinLink } from '../lib/join'
import { CoreError, loginCandidate, WrongCoreError } from '../lib/client'
import { reconnectFailText } from '../components/ReconnectGate'
import { uploadResumable } from '../lib/resumable'
import { MAIN } from '../lib/chat'
import { t } from '../lib/i18n'
import { userMessage } from '../lib/errors'
import { NoModelEntry } from '../components/NoModelEntry'
import { useHealthExpiry } from '../components/ModelRecovery'
import { chatStateMark } from '../lib/modelRecovery'
import { AgentInstall } from '../components/AgentInstall'
import { OwnMachineSsh } from '../components/OwnMachineSsh'
import { needsModel, type ModelsView } from '../lib/modelSetup'
import './devices.css'

type Phase = { k: 'idle' } | { k: 'joining' } | { k: 'waiting'; j: Join; until: number; command: string } | { k: 'connecting' } | { k: 'expired' } | { k: 'error'; msg: string } | { k: 'install_error'; reason: string; detail?: string } | { k: 'done' }

/** 数据操作（导出 / 恢复）可能要几分钟 */
const LONG = 15 * 60_000

type HostChecks = {
  url: string
  ready: Readiness | null
  modelError: boolean
  reconnect: () => void
  retryModels: () => void
  retryBrowser: () => void
}

export function CurrentHost({ runner, checks }: { runner: Runner; checks?: HostChecks }) {
  const name = runner.k === 'here' ? runnerTitle(runner) : runner.name || runnerHost(runner.url) || t('Agent Computer')
  const address = checks && runnerHost(checks.url)
  const ready = checks?.ready
  const disconnected = ready && (ready.online !== 'ok' || ready.connected !== 'ok')
  let status = runner.k === 'here' ? runnerSub(runner)
    : runner.state === 'online' ? t('在线') : runner.state === 'neterr' ? t('网络错误') : t('离线')
  if (checks) {
    if (!ready) status = t('检查中…')
    else if (disconnected) status = runner.k === 'external' && runner.state === 'neterr'
      ? t('这台设备未联网，请检查网络。') : t('未连接到 Agent Computer，请确认它已开机并联网。')
    else if (ready.models === 'run' || ready.computer === 'run') status = t('检查中…')
    else status = ready.models === 'ok' && ready.computer === 'ok' ? t('已连接，模型和浏览器均可用') : ''
  }
  return (
    <div className="list-rows sq set-group">
      <div className="set-row dev-row">
        <Icon name="monitor" size={20} />
        <span className="grow dev-text">
          <span className="t-body">{name}</span>
          {status && <span className="t-caption dev-sub">{status}</span>}
          {address && address !== name && <span className="t-caption dev-sub">{t('地址')} {address}</span>}
        </span>
        {disconnected && <button className="btn sm" onClick={checks.reconnect}>{t('重新连接')}</button>}
      </div>
      {checks && ready && !disconnected && <>
        {ready.models === 'unknown' && (
          <div className="set-row dev-row">
            <span className="grow t-body">{checks.modelError ? t('未能读取模型状态') : t('模型尚未验证')}</span>
            {checks.modelError ? <button className="btn sm" onClick={checks.retryModels}>{t('重试@@加载')}</button>
              : <button className="btn sm" onClick={() => go('settings', { p: 'model' })}>{t('查看并恢复')}</button>}
          </div>
        )}
        {ready.computer !== 'ok' && ready.computer !== 'run' && (
          <div className="set-row dev-row">
            <span className="grow t-body">{ready.computer === 'bad' ? t('浏览器未通过启动检查') : t('暂时无法确认浏览器状态')}</span>
            <button className="btn sm" onClick={checks.retryBrowser}>{t('重新检查')}</button>
          </div>
        )}
      </>}
    </div>
  )
}

export function OwnMachine() {
  const c = useCore()
  const conn = useConn()
  const [phase, setPhase] = useState<Phase>(() => ({ k: 'idle' }))
  const [now, setNow] = useState(Date.now())
  const [ready, setReady] = useState<Readiness | null>(null)
  const [checkId, setCheckId] = useState(0)
  const models = useQuery<ModelsView>('models.list', {}, ['models.updated'])
  useHealthExpiry(() => void models.refetch(), models.data)
  const ac = useRef<AbortController | null>(null)
  /** 区 3：默认勾选——大多数人换主机就是要把记忆和聊天带过去 */
  const [carry, setCarry] = useState(true)
  const carryOn = useRef(true)
  /** 区 3 的阶段与结果：**不在组件里**（换 Core 会让这一页整段重挂，组件 state 一个不剩 —— P0 FIX-WEB-HANDOFF）。
   *  lib/ownMachine 的模块 store 才是真源：重挂载后照样看得到「正在传到新主机…」、「新主机上已经有数据，没覆盖」
   *  和「重试搬数据」，也从那里接着走（resumeCarry）。 */
  const move = useSyncExternalStore(subscribeCarry, carryState, carryState)
  /** 区 2 ② 接入已装好的主机：粘贴的加入链接或局域网 / 公网地址 */
  const [paste, setPaste] = useState('')
  const [pasteBusy, setPasteBusy] = useState(false)
  /** 区 2 ①：Mac / Android 原生壳声明 ownmachine.ssh.start 时，SSH 代装向导直接画在 React 里（旧的 ownmachine.open 只留给没声明的壳） */
  const [sshOpen, setSshOpen] = useState(false)
  useEffect(() => () => ac.current?.abort(), [])
  useEffect(() => { if (phase.k !== 'waiting') return; const h = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(h) }, [phase.k])

  const entry = customEntry()
  const runner = useRunner(c, conn, entry)
  const modelMark: Mark = models.loading && !models.data ? 'run' : models.error || !models.data ? 'unknown'
    : chatStateMark(models.data) ?? (needsModel(models.data) ? 'bad' : 'ok')

  // control 握手和整笔写入完成后，只发布一次。搬数据另等 reader 可用，不能拿旧连接的状态判成功。
  const useNewSession = async (s: StoredSession | null, host: string | undefined) => {
    if (!s || !host || s.host_id !== host) throw new WrongCoreError()
    c.adoptCommitted(s)
  }
  const waitForReader = async () => {
    const target = carryState().target
    const matches = () => target?.k === 'adopt' || target?.k === 'join' ? c.session.host_id === target.host_id
      : target?.k === 'session' && c.session.base === target.url && (!target.host_id || c.session.host_id === target.host_id)
    if (!matches()) throw new Error('carry_no_target')
    const up = () => c.info.state === 'connected' || c.info.state === 'local'
    if (up()) return
    await new Promise<void>((resolve, reject) => {
      const end = (err?: Error) => { off(); clearTimeout(timer); if (err) reject(err); else resolve() }
      const timer = setTimeout(() => end(new CoreError('timeout')), 15_000)
      let off = () => {}
      off = c.onState(() => {
        if (!matches()) end(new Error('carry_no_target'))
        else if (up()) end()
      })
    })
  }
  /** 失败那一步到底为什么：加入链接 / 首次登录各有专门一句，其余走通用错误文案。
   *  carry_no_target = 重挂载后重建不出那次切换（claim / 链接都用掉了）：照实说重新接一次，别猜一台主机接着写。 */
  const reasonOf = (e: unknown): string =>
    e instanceof SessionSaveError ? e.message
      : e instanceof WrongCoreError ? t('新的 Agent Computer 身份与登录信息不符，已保留原来的连接。')
      : (e as Error)?.message === 'carry_no_target'
      ? t('这次切换设备的信息是从上一次页面留下来的，已经接不上了：重新贴一次新电脑的加入链接再切。')
      : e instanceof JoinError ? reconnectFailText(e) : e instanceof ClaimError ? setupErrorText(e) : userMessage(e)

  /** 区 3 的四个动作：全部对着**当前**这条连接说话（切换之后就是新主机） */
  const deps = (switchTo: () => Promise<void>, target = carryState().target): MoveDeps => ({
    target,
    currentHostId: () => c.session.host_id,
    reload: () => location.reload(),
    exportOld: () => c.request<{ url: string; name?: string }>('data.export', {}, LONG),
    download: async (url, name) => {
      const r = await c.httpFetchAuth(url, { cache: 'no-store' }) // B8：令牌走 Authorization 头，不进地址
      if (!r.ok) throw new Error('export_' + r.status)
      return new File([await r.blob()], name, { type: 'application/zip' })
    },
    switchTo,
    // 契约 3：core.status 透出 is_empty（用户 messages 与 memory_claims 都为 0）；只有明确为空才往里写
    isEmpty: async () => {
      await waitForReader()
      return (await c.request<{ is_empty?: boolean }>('core.status', {})).is_empty === true
    },
    upload: async (zip, o) => {
      const r = await uploadResumable(c, zip, {
        uploadId: o.uploadId, onUploadId: o.onUploadId,
        alive: () => !!target?.host_id && c.session.host_id === target.host_id,
      })
      if (!r.ok) throw new Error('upload_' + r.err)
      return r.att.file_id
    },
    // 空白新库 + owner 设备时不走 10 秒破坏性口令校验，confirm: true 必填（契约 3）
    importZip: (fileId) => c.request('data.import', { file_id: fileId, confirm: true }, LONG),
  })

  /** 页面被换掉（重挂载 / 整页刷新）以后当初那个 switchTo 闭包已经不在了：按 store 里记下的目标重建，**幂等**——
   *  已经连着的就是这次要切的那台，这一步就是做完了（整页刷新的常见样子：会话早换好了，只是还没标记 switched）。
   *  重建不出来就明确报错，让人重新接一次——绝不猜一台主机接着往它里面写。 */
  const switchFromStore = async () => {
    // 读 store 的最新值，不读这一帧的 move：挂载的 effect 闭包拿到的是首帧快照（那时候还没 hydrate，target 是 null）
    const t = carryState().target
    if (!t) throw new Error('carry_no_target')
    let s = await loadSession()
    if (t.k === 'adopt' && s?.host_id !== t.host_id) {
      await adopt(t.host_id, t.core_pub)
      s = await loadSession()
    }
    if (!s || !s.host_id || (t.host_id && s.host_id !== t.host_id) || (t.k === 'session' && s.base !== t.url)) throw new Error('carry_no_target')
    const live = c.session.host_id === s.host_id && c.session.base === s.base && (c.info.state === 'connected' || c.info.state === 'local')
    if (live) return
    await useNewSession(s, t.host_id ?? s.host_id)
  }

  /** 把一次换主机跑完：没勾「自动搬数据」就只切；勾了就按顺序迁移（runCarry 把阶段 / 结果落进模块 store，
   *  页面被换掉也不会丢）。返回 true = 已经在新主机上了（区 1 之后照实画），false = 没切成功（旧主机照常用）。 */
  const switchAndCarry = async (switchTo: () => Promise<void>, target: CarryTarget, retryMoveId?: string): Promise<boolean> => {
    if (carryState().running) return false
    if (!carryOn.current) {
      setCarryStep('switch')
      try { await switchTo(); return true } catch (e) { setPhase({ k: 'error', msg: reasonOf(e) }); return false } finally { setCarryStep(null) }
    }
    const r = await runCarry(deps(switchTo, target), { reasonOf, retryMoveId })
    if (r.k === 'done') toast(moveDoneText(r), { tone: 'ok' }) // 轻提示：手机停在设备页的要重扫一次码
    // 搬家失败只由下方的迁移状态展示，保留输入供重试。
    if (r.k === 'failed' && (r.step === 'export' || r.step === 'download' || r.step === 'switch')) {
      setPhase({ k: 'idle' })
      return false
    }
    return true
  }

  const restore = async () => {
    if (await hydrateCarry()) await resumeCarry(deps(switchFromStore), { reasonOf })
  }
  const retryMove = async () => {
    const current = carryState()
    if (current.running || pasteBusy) return
    if (current.result?.k === 'failed' && carryReadFailed(current.result.err)) return restore()
    if (retryFromInput) return attach(current.move?.moveId)
    const r = await runCarry(deps(switchFromStore), { reasonOf, retryMoveId: current.move?.moveId })
    if (r.k === 'done') toast(moveDoneText(r), { tone: 'ok' })
  }

  useEffect(() => { void restore() }, []) // eslint-disable-line react-hooks/exhaustive-deps

  const start = async () => {
    if (carryState().running || pasteBusy) return
    resetCarry()
    ac.current?.abort(); cancelJoin()
    const a = new AbortController(); ac.current = a
    setPhase({ k: 'joining' })
    let j: Join
    try { j = await join(undefined, a.signal) } catch (e) { if (!a.signal.aborted) setPhase({ k: 'error', msg: setupErrorText(e) }); return }
    if (a.signal.aborted) return
    await wait(j, Date.now() + j.expires_in * 1000, a)
  }
  const wait = async (j: Join, until: number, a: AbortController) => {
    try {
      setNow(Date.now()); setPhase({ k: 'waiting', j, until, command: installCommand(j.code) })
      const w = await waitReady(j.code, until, undefined, a.signal)
      if (a.signal.aborted) return
      if (w.status === 'ready') {
        setPhase({ k: 'connecting' })
        const switchTo = async () => {
          await adopt(w.host_id, w.pubkey, undefined, { signal: a.signal })
          await useNewSession(await loadSession(), w.host_id)
        }
        const target: CarryTarget = { k: 'adopt', host_id: w.host_id, core_pub: w.pubkey }
        if (await switchAndCarry(switchTo, target)) { setPhase({ k: 'done' }); setReady(null) }
      } else if (w.status === 'error') {
        const f = installFailure(w.reason)
        setPhase({ k: 'install_error', reason: f.line, ...(f.detail ? { detail: f.detail } : {}) })
      } else setPhase({ k: 'expired' })
    } catch (e) {
      if (!a.signal.aborted) setPhase({ k: 'error', msg: setupErrorText(e) })
    }
  }
  // 复制命令后刷新了页面：接着等同一个加入码（claim 也恢复，装好照样能登录）
  useEffect(() => {
    const r = resumeJoin(); if (!r) return
    ac.current?.abort(); const a = new AbortController(); ac.current = a
    void wait(r.j, r.until, a)
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  // 区 1：连着一台外部主机时读一次清单；连接状态变了再读
  useEffect(() => {
    const e = customEntry()
    if (!e) { setReady(null); return }
    let live = true
    const connected = () => (conn.state === 'connected' || conn.state === 'local') && c.session.host_id === e.host_id
    // 单独重查浏览器时保留连接与模型恢复表单，避免清空正在输入的算力链接。
    setReady(connected() ? { online: 'ok', connected: 'ok', computer: 'run' } : null)
    readiness({
      health: async () => connected() ? 200 : null,
      connected,
      browser: () => browserSelfcheck(c),
    }).then((r) => { if (live) setReady(r) })
    return () => { live = false }
  }, [conn.state, c, phase.k, checkId])

  // 断开只删本机入口。确认卸载后 machine.uninstall 会删除数据、解除转接登记、停止服务。
  const remove = async () => { await saveCustomEntry(null); setPhase({ k: 'idle' }); setReady(null); setAsk(null); c.retryNow(true) }
  const [ask, setAsk] = useState<null | 'change' | 'uninstall'>(null)
  const [busy, setBusy] = useState(false)
  const uninstallNow = async (name: string) => {
    setBusy(true)
    try {
      const r = await c.request<{ ok: boolean; relay: string }>('machine.uninstall', { confirm: 'uninstall', confirm_name: name }, 30_000)
      toast(uninstallDone(r.relay), { tone: r.relay === 'released' || r.relay === 'none' ? 'ok' : undefined })
      await remove()
    } catch (e) { toast(userMessage(e), { tone: 'bad' }) } finally { setBusy(false) }
  }
  const copy = (s: string) => copyNow(s).then(() => toast(t('已复制'), { tone: 'ok' })).catch(() => toast(t('复制失败'), { tone: 'bad' }))

  /** 区 2 ①「在聊天里让 mili 帮我配」：结构化指引写进主聊天草稿（填好、不发送），由当前这台 mili 自己接着办 */
  const askInChat = () => {
    try { sessionStorage.setItem('pam.draft.' + MAIN, configPrompt()) } catch { /* 存不上就只跳过去 */ }
    go('chat'); setTimeout(() => window.dispatchEvent(new Event('pam:focus-composer')), 80)
  }

  /** 区 2 ② 接入已装好的主机：加入链接照名册去连（不经中继也行），否则当局域网 / 公网地址直连。 */
  const attach = async (retryMoveId?: string) => {
    const raw = paste.trim()
    if (!raw || pasteBusy || carryState().running) return
    ac.current?.abort(); cancelJoin()
    const a = new AbortController()
    ac.current = a
    setPhase({ k: 'idle' })
    setPasteBusy(true)
    const source = c.session.host_id
    const expected = retryMoveId ? carryState().move?.targetHostId : undefined
    if (!retryMoveId) resetCarry()
    try {
      const link = findJoinLink(raw)
      // 直连仅验证候选，写入会话仍在取到旧机的包以后。加入链接在提交前核对链接中的身份。
      const candidate = link ? null : await loginCandidate(/^https?:\/\//i.test(raw) ? raw : 'http://' + raw, a.signal, expected)
      if (a.signal.aborted) return
      const host = candidate?.host_id ?? parseJoinLink(link)?.hostId
      if (!host || (expected && host !== expected) || c.session.host_id !== source) throw new WrongCoreError()
      const target: CarryTarget = candidate ? { k: 'session', url: candidate.base, host_id: host } : { k: 'join', host_id: host }
      const switchTo = async () => {
        let s: StoredSession
        if (link) {
          s = await joinWithLink(link, undefined, { customEntry: true, stillWanted: () => !a.signal.aborted })
        } else if (candidate) {
          s = candidate
          if (a.signal.aborted) throw new DOMException('Aborted', 'AbortError')
          await persistSession(s, { url: s.base, host_id: s.host_id, core_pub: s.core_pub, saved_at: s.saved_at })
        } else throw new WrongCoreError()
        await useNewSession(s, host)
      }
      if (await switchAndCarry(switchTo, target, retryMoveId)) { setPaste(''); setPhase({ k: 'done' }) }
    } catch (e) {
      if (!a.signal.aborted) setPhase({ k: 'error', msg: reasonOf(e) })
    } finally { setPasteBusy(false) }
  }

  const unsaved = move.result?.k === 'failed' && packUnsaved(move.result.err)
  const retryFromInput = carry && (unsaved || staged()?.switched === false) && move.target?.k !== 'adopt' && !!paste.trim()
  const canRetry = (move.result?.k === 'failed' && carryReadFailed(move.result.err))
    || (carry && (staged() || retryFromInput || (unsaved && move.target?.k === 'adopt')))
  const idle = phase.k === 'idle' || phase.k === 'expired' || phase.k === 'error' || phase.k === 'install_error'

  return (
    <div className="page-inner settings">
      <div className="cn-head">
        <button className="set-back" aria-label={t('返回')} title={t('返回')} onClick={() => router.back({ page: 'settings' })}><Icon name="back" /></button>
        <h1 className="t-card-title">{t('Agent Computer')}</h1>
        <span aria-hidden />
      </div>

      {/* ---- 区 1：当前 Agent Computer ---- */}
      <h2 className="t-section">{t('当前 Agent Computer')}</h2>
      <CurrentHost runner={runner} checks={entry ? {
        url: entry.url, ready: ready && { ...ready, models: modelMark }, modelError: !!models.error,
        reconnect: () => c.retryNow(true), retryModels: () => void models.refetch(), retryBrowser: () => setCheckId((n) => n + 1),
      } : undefined} />
      {/* 已阻塞的模型由原有入口展示原因和恢复操作，不再重复一行状态。 */}
      {entry && ready?.connected === 'ok' && modelMark === 'bad' && <NoModelEntry variant="ready" />}
      {entry && <>
        <h2 className="t-section">{t('不再使用这台 Agent Computer')}</h2>
        <div className="list-rows sq set-group">
          <button className="set-row dev-row" disabled={move.running || pasteBusy} onClick={() => setAsk('change')}>
            <span className="grow dev-text"><span className="t-body">{t('切换 Agent Computer')}</span><span className="t-caption dev-sub">{t('退出这台设备上的连接，去别的电脑上装一台新的 Agent Computer。')}</span></span>
            <span className="set-chev"><Icon name="chev" /></span>
          </button>
          <button className="set-row dev-row" onClick={() => void remove()}>
            <span className="grow dev-text"><span className="t-body">{t('只在这台设备上断开')}</span><span className="t-caption dev-sub">{t('只断开本设备，不影响原来的 Agent Computer 上的数据和其他设备。')}</span></span>
          </button>
          <button className="set-row dev-row" disabled={ready?.connected !== 'ok'} onClick={() => setAsk('uninstall')}>
            <span className="grow dev-text"><span className="t-body om-bad">{t('从这台 Agent Computer 卸载 Familiar')}</span><span className="t-caption dev-sub">{ready?.connected === 'ok' ? t('删除这台 Agent Computer 上的全部 Familiar 数据并停止服务。') : t('请先连接 Agent Computer 再卸载。')}</span></span>
          </button>
        </div>
      </>}

      {/* ---- 区 2：配置新的 Agent Computer ---- */}
      <h2 className="t-section">{t('配置新的 Agent Computer')}</h2>
      <div className="list-rows sq set-group">
        {hasOwnMachineSsh() && (
          <button className="set-row dev-row" onClick={() => {
            if (shellAccepts('ownmachine.ssh.start')) { setSshOpen((v) => !v); return }
            nativePost({ type: 'ownmachine.open' })
          }}>
            <Icon name="monitor" size={20} />
            <span className="grow dev-text"><span className="t-body">{t('通过 SSH 配置 Agent Computer')}</span><span className="t-caption dev-sub">{t('在远程电脑上安装 Familiar 并连接。')}</span></span>
            <span className="set-chev"><Icon name="chev" /></span>
          </button>
        )}
        <button className="set-row dev-row" onClick={askInChat}>
          <Icon name="discuss" size={20} />
          <span className="grow dev-text"><span className="t-body">{t('在聊天里让 mili 帮我配')}</span><span className="t-caption dev-sub">{t('把这台的配置步骤发到主聊天，由它问你要地址、装好、上线。')}</span></span>
          <span className="set-chev"><Icon name="chev" /></span>
        </button>
        {/* 桌面端现在连着外部主机：一键切回这台电脑跑（Windows 壳的本机核 / Mac 自己的服务都在本机） */}
        {entry && (hasLocalCore() || hasOwnMachineSsh()) && (
          <button className="set-row dev-row" disabled={move.running || pasteBusy} onClick={() => { ac.current?.abort(); cancelJoin(); resetCarry(); nativePost({ type: 'own_familiar' }) }}>
            <Icon name="back" size={20} />
            <span className="grow dev-text"><span className="t-body">{t('切回这台电脑运行')}</span><span className="t-caption dev-sub">{t('这台设备改连这台电脑上的 Familiar，别处的数据不动。')}</span></span>
          </button>
        )}
      </div>
      {hasOwnMachineSsh() && sshOpen && shellAccepts('ownmachine.ssh.start') && (
        <div className="om-ssh-panel">
          <OwnMachineSsh onClose={() => setSshOpen(false)} />
        </div>
      )}
      <p className="t-caption dev-muted">{t('已有 Agent Computer？粘贴加入链接或地址直接接上。')}</p>
      <div className="list-rows sq set-group">
        <div className="set-row om-attach">
          <input className="form-input grow" value={paste} disabled={pasteBusy} placeholder={t('加入链接或 https://地址')} aria-label={t('加入链接或地址')}
            autoCapitalize="none" autoCorrect="off" spellCheck={false} onChange={(e) => setPaste(e.target.value)} />
          <button className="btn" disabled={move.running || pasteBusy || !paste.trim()} onClick={() => void attach()}>{pasteBusy ? t('正在接上…') : t('接上')}</button>
        </div>
      </div>
      {phase.k === 'joining' && <p role="status" className="t-caption">{t('正在生成加入码…')}</p>}
      {phase.k === 'waiting' && (
        <>
          <h2 className="t-section">{t('在新的 Agent Computer 上运行')}</h2>
          <div className="list-rows sq set-group">
            <div className="set-row om-command">
              <code className="small grow" style={{ wordBreak: 'break-all', userSelect: 'all', textAlign: 'left' }}>{phase.command}</code>
              <button className="btn" onClick={() => copy(phase.command)}>{t('复制')}</button>
            </div>
            <div className="set-row dev-row">
              <span className="grow t-body">{t('加入码 {0}', phase.j.code)}</span>
              <span className="t-caption">{t('{0} 分钟内有效', Math.max(0, Math.ceil((phase.until - now) / 60000)))}</span>
            </div>
          </div>
          <p role="status" className="t-caption">{t('正在等待 Agent Computer 上线…')}</p>
          <AgentInstall kind="server" command={phase.command} />
        </>
      )}
      {idle && (
        <>
          {phase.k === 'expired' && <p className="t-caption om-note">{t('加入码已过期，重新生成一个。')}</p>}
          {phase.k === 'error' && <p className="t-caption om-note" role="alert">{phase.msg}</p>}
          {phase.k === 'install_error' && <p className="t-caption om-note om-bad" role="alert">{phase.detail ? phase.reason : t('安装失败：{0}', phase.reason)}</p>}
          {phase.k === 'install_error' && <FailDetails detail={phase.detail} />}
          {/* ③ 折叠次入口：自托管、没有中继时的标准做法（一行 curl 安装命令 + 复制给 AI 助手） */}
          <details className="dev-steps">
            <summary>{t('生成一行安装命令')}<Icon name="expand" size={16} /></summary>
            <div className="om-act">
              <button className="btn primary" disabled={pasteBusy || move.running} onClick={() => void start()}><Icon name="code" />{t('生成安装命令')}</button>
            </div>
            <AgentInstall kind="server" />
            <p className="t-caption dev-muted" style={{ margin: 0 }}>{t('装好后它会自动加入这台 Familiar。')}</p>
          </details>
        </>
      )}

      {/* ---- 区 3：后台自动搬数据（契约 3） ---- */}
      <h2 className="t-section">{t('后台自动搬数据')}</h2>
      <div className="list-rows sq set-group">
        <div className="set-row">
          <span className="grow t-body">{t('自动把当前记忆与聊天带到新电脑')}</span>
          <Switch on={carry} label={t('自动把当前记忆与聊天带到新电脑')} disabled={move.running || pasteBusy} onChange={(on) => { carryOn.current = on; setCarry(on) }} />
        </div>
      </div>
      <p className="t-caption dev-muted">{t('仅当新的 Agent Computer 上没有数据时才会自动迁入。')}</p>
      {/* 这三行的内容全来自 lib/ownMachine 的模块 store：换 Core 把这一页重挂掉以后照样在（不是组件 state） */}
      {move.step && <p className="t-caption" role="status">{moveStepText(move.step)}</p>}
      {move.result && <p className={move.result.k === 'failed' ? 't-caption om-bad' : 't-caption dev-muted'} role="status">{moveDoneText(move.result)}</p>}
      {move.detail && move.result && move.detail !== moveDoneText(move.result) && <FailDetails detail={move.detail} />}
      {!move.running && move.result?.k === 'failed' && canRetry && <div className="row mdl-actions"><button className="btn" disabled={pasteBusy} onClick={() => void retryMove()}>{t('重试搬数据')}</button></div>}

      {ask === 'change' && (
        <Dialog title={t('切换 Agent Computer？')} onClose={() => setAsk(null)}>
          <p className="t-body" style={{ margin: '0 0 16px' }}>{t('切换前可在「设置 › 备份与重置」下载副本。开启自动搬数据后，数据会迁入空白的新 Agent Computer。')}</p>
          <div className="row" style={{ justifyContent: 'flex-end', flexWrap: 'wrap', gap: 8 }}>
            <button className="btn" onClick={() => setAsk(null)}>{t('取消')}</button>
            <button className="btn" onClick={() => go('settings', { p: 'data-controls' })}>{t('先下载数据')}</button>
            <button className="btn primary" disabled={move.running || pasteBusy} onClick={() => { setAsk(null); void start() }}>{t('继续切换')}</button>
          </div>
        </Dialog>
      )}
      {ask === 'uninstall' && <UninstallDialog busy={busy} onClose={() => setAsk(null)} onConfirm={(n) => void uninstallNow(n)} />}
    </div>
  )
}

/** 同重置（DataControls ResetDialog）：照着输入 Agent Computer 名称（machine.uninstall_info，完全一致、区分大小写）才能点「卸载」 */
function UninstallDialog({ busy, onClose, onConfirm }: { busy: boolean; onClose: () => void; onConfirm: (name: string) => void }) {
  const info = useQuery<{ name: string }>('machine.uninstall_info', {})
  const name = info.data?.name ?? ''
  const [v, setV] = useState('')
  const ok = uninstallConfirmed(v, name) && !busy
  return (
    <Dialog title={t('从这台 Agent Computer 卸载 Familiar？')} onClose={() => !busy && onClose()}>
      <p className="t-body">{t('卸载会删除这台 Agent Computer 上的全部 Familiar 数据并停止服务。数据无法恢复，可先在「设置 › 备份与重置」下载副本。')}</p>
      {name ? <p className="t-body">{t('输入 Agent Computer 名称“{0}”以确认。', name)}</p>
        : info.loading ? <p role="status">{t('正在加载…')}</p>
        : <div className="dev-load-error" role="alert"><span>{info.error || t('加载失败')}</span><button className="btn" onClick={info.refetch}>{t('重试@@加载')}</button></div>}
      <form onSubmit={(e) => { e.preventDefault(); if (ok) onConfirm(v) }}>
        <input className="input sq t-body" autoFocus value={v} aria-label={t('Agent Computer 名称')} placeholder={name} disabled={busy || !name}
          autoComplete="off" autoCapitalize="off" spellCheck={false} onChange={(e) => setV(e.target.value)} />
        <div className="row dev-actions" style={{ flexWrap: 'wrap', gap: 8 }}>
          <button type="button" className="btn" disabled={busy} onClick={onClose}>{t('取消')}</button>
          <button type="button" className="btn" disabled={busy} onClick={() => go('settings', { p: 'data-controls' })}>{t('先下载数据')}</button>
          <button type="submit" className="btn danger" disabled={!ok}>{busy ? t('正在卸载…') : t('卸载')}</button>
        </div>
      </form>
    </Dialog>
  )
}
