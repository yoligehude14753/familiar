// 设置 › Agent Computer：三个区——① 当前 Agent Computer（健康检查 / 只在这台设备断开 / 从服务器卸载）、
// ② 配置新主机（让当前 Familiar 操办 / 接入已装好的主机 / 折叠的安装命令）、③ 后台自动搬数据（契约 3：空白新库免口令导入）。
// 换主机的顺序是死的（lib/ownMachine.ts moveData）：旧主机 data.export 把包拿到手上 → 切新主机（新主机 hello_ok 握通前绝不覆写旧会话，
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
import { adopt, browserSelfcheck, carryState, ClaimError, configPrompt, hydrateCarry, installCommand, join, moveDoneText, moveStepText, readiness, resumeCarry, resumeJoin, runCarry, useRunner, runnerSub, runnerTitle, setCarryStep, setCarryTarget, setupErrorText, staged, subscribeCarry, uninstallConfirmed, uninstallDone, waitReady, type CarryTarget, type Join, type Mark, type MoveDeps, type Readiness } from '../lib/ownMachine'
import { installFailure } from '../lib/installFail'
import { findJoinLink, joinWithLink, JoinError } from '../lib/join'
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

type Phase = { k: 'idle' } | { k: 'joining' } | { k: 'waiting'; j: Join; until: number } | { k: 'expired' } | { k: 'error'; msg: string } | { k: 'install_error'; reason: string; detail?: string } | { k: 'done' }

/** 数据操作（导出 / 恢复）可能要几分钟 */
const LONG = 15 * 60_000

const ROWS: [keyof Readiness, string][] = [['online', t('机器在线')], ['connected', t('已连上')], ['models', t('模型')], ['computer', t('浏览器')]]

export function OwnMachine() {
  const c = useCore()
  const conn = useConn()
  const [phase, setPhase] = useState<Phase>(() => ({ k: 'idle' }))
  const [now, setNow] = useState(Date.now())
  const [ready, setReady] = useState<Readiness | null>(null)
  const models = useQuery<ModelsView>('models.list', {}, ['models.updated'])
  useHealthExpiry(() => void models.refetch(), models.data)
  const ac = useRef<AbortController | null>(null)
  /** 区 3：默认勾选——大多数人换主机就是要把记忆和聊天带过去 */
  const [carry, setCarry] = useState(true)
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

  // control 握手和整笔写入完成后，只发布一次。搬数据另等 reader 可用，不能拿旧连接的状态判成功。
  const useNewSession = async (s: StoredSession | null, host: string | undefined) => {
    if (!s || !host || s.host_id !== host) throw new WrongCoreError()
    c.adoptCommitted(s)
  }
  const waitForReader = async () => {
    const target = carryState().target
    const matches = () => target?.k === 'adopt' ? c.session.host_id === target.host_id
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
      : e instanceof WrongCoreError ? t('新主机的身份与登录信息不符，已保留原来的连接。')
      : (e as Error)?.message === 'carry_no_target'
      ? t('这次切主机的信息是从上一次页面留下来的，已经接不上了：重新贴一次新主机的加入链接再切。')
      : e instanceof JoinError ? reconnectFailText(e) : e instanceof ClaimError ? setupErrorText(e) : userMessage(e)

  /** 区 3 的四个动作：全部对着**当前**这条连接说话（切换之后就是新主机） */
  const deps = (switchTo: () => Promise<void>): MoveDeps => ({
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
      const r = await uploadResumable(c, zip, { ...(o.uploadId ? { uploadId: o.uploadId } : {}), onUploadId: o.onUploadId })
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
    if (!s || !s.host_id || (t.k === 'session' && (s.base !== t.url || (t.host_id && s.host_id !== t.host_id)))) throw new Error('carry_no_target')
    const live = c.session.host_id === s.host_id && c.session.base === s.base && (c.info.state === 'connected' || c.info.state === 'local')
    if (live) return
    await useNewSession(s, t.host_id ?? s.host_id)
  }

  /** 把一次换主机跑完：没勾「自动搬数据」就只切；勾了就走 moveData 的死顺序（runCarry 把阶段 / 结果落进模块 store，
   *  页面被换掉也不会丢）。返回 true = 已经在新主机上了（区 1 之后照实画），false = 没切成功（旧主机照常用）。 */
  const switchAndCarry = async (switchTo: () => Promise<void>, target: CarryTarget | null): Promise<boolean> => {
    setCarryTarget(target)
    if (!carry) {
      setCarryStep('switch')
      try { await switchTo(); return true } catch (e) { setPhase({ k: 'error', msg: reasonOf(e) }); return false } finally { setCarryStep(null) }
    }
    const r = await runCarry(deps(switchTo), { reasonOf })
    if (r.k === 'done') toast(moveDoneText(r), { tone: 'ok' }) // 轻提示：手机停在设备页的要重扫一次码
    // 导出 / 取包 / 切主机这三步失败：压根没换过去，旧主机和数据都还在（说清原因，别只留一句「失败」）
    if (r.k === 'failed' && (r.step === 'export' || r.step === 'download' || r.step === 'switch')) {
      const why = carryState().detail
      setPhase({ k: 'error', msg: `${moveDoneText(r)}${why ? t('（') + why + t('）') : ''}` })
      return false
    }
    return true
  }

  /** 一键重试：手上有暂存包就从断点接着来（已传的块不重传、已传完的包不重传），没有就从导出那一步重来。
   *  重挂载以后照样能用（switchTo 按 store 的目标重建）；data.import 只在这一步——人点过——才会再来一次。 */
  const retryMove = async () => {
    if (carryState().running) return
    const r = await runCarry(deps(switchFromStore), { reasonOf })
    if (r.k === 'done') toast(moveDoneText(r), { tone: 'ok' })
  }

  // 换 Core 会让这一页整段重挂，切到一台新装的「local」核时客户端还会因为 hello_ok.reset **整页重刷**：
  // 挂载时先用 hydrateCarry() 把上一轮的阶段 / 结果 / 暂存包捞回来（sessionStorage + IndexedDB），再接上没跑完的那一段。
  // 正在跑的那一轮不会被并跑（resumeCarry 认 running），data.import 试过一次也不会自己再来。
  useEffect(() => { void hydrateCarry().then(() => resumeCarry(deps(switchFromStore), { reasonOf })) }, []) // eslint-disable-line react-hooks/exhaustive-deps

  const start = async () => {
    ac.current?.abort(); const a = new AbortController(); ac.current = a
    setPhase({ k: 'joining' })
    let j: Join
    try { j = await join() } catch (e) { if (!a.signal.aborted) setPhase({ k: 'error', msg: setupErrorText(e) }); return }
    if (a.signal.aborted) return
    await wait(j, Date.now() + j.expires_in * 1000, a)
  }
  const wait = async (j: Join, until: number, a: AbortController) => {
    setNow(Date.now()); setPhase({ k: 'waiting', j, until })
    try {
      const w = await waitReady(j.code, until, undefined, a.signal)
      if (w.status === 'ready') {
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
    readiness({
      health: async () => connected() ? 200 : null,
      connected,
      browser: () => browserSelfcheck(c),
    }).then((r) => { if (live) setReady(r) })
    return () => { live = false }
  }, [conn.state, c, phase.k])

  // 区 1「不再使用这台机器」分两项（DEC-100）：只在这台设备上断开（删本机入口，那台机器上的 Familiar 原样留着）；
  // 从服务器上卸载（确认后 machine.uninstall：删数据、解除转接登记、停服务）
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
  const attach = async () => {
    const raw = paste.trim()
    if (!raw || pasteBusy || carryState().running) return
    ac.current?.abort()
    const a = new AbortController()
    ac.current = a
    setPhase({ k: 'idle' })
    setPasteBusy(true)
    const link = findJoinLink(raw)
    const switchTo = async () => {
      let s: StoredSession
      if (link) {
        s = await joinWithLink(link, undefined, { customEntry: true, stillWanted: () => !a.signal.aborted })
      } else {
        s = await loginCandidate(/^https?:\/\//i.test(raw) ? raw : 'http://' + raw, a.signal)
        if (a.signal.aborted) throw new DOMException('Aborted', 'AbortError')
        await persistSession(s, { url: s.base, host_id: s.host_id, core_pub: s.core_pub, saved_at: s.saved_at })
      }
      setCarryTarget({ k: 'session', url: s.base, host_id: s.host_id })
      await useNewSession(s, s.host_id)
    }
    try { if (await switchAndCarry(switchTo, null)) { setPaste(''); setPhase({ k: 'done' }) } } finally { setPasteBusy(false) }
  }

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
      <div className="list-rows sq set-group">
        <div className="set-row dev-row">
          <Icon name="monitor" size={20} />
          <span className="grow dev-text">
            <span className="t-body">{runnerTitle(runner)}</span>
            <span className="t-caption dev-sub">{runnerSub(runner)}</span>
          </span>
        </div>
        {entry && <>
          <div className="set-row dev-text"><span className="t-caption">{t('地址')}</span><code className="small grow" style={{ wordBreak: 'break-all' }}>{entry.url}</code></div>
          {ROWS.map(([k, label]) => {
            // 「模型」一行消费新 Core 的 chat_state（unknown 保持未验证）；旧 Core 才退回 needsModel/usable。
            const mark = k === 'models' && ready?.connected === 'ok' && models.data ? chatStateMark(models.data) : null
            const own = k === 'models' && ready?.connected === 'ok' && models.data
              ? (mark ?? (needsModel(models.data) ? 'bad' : 'ok'))
              : null
            const m: Mark | 'run' = own ?? (ready ? (ready[k] ?? 'unknown') : 'run')
            return (
              <div key={k} className="set-row dev-row mdl-check">
                <span className={`mdl-mark ${m === 'unknown' ? 'skip' : m}`} aria-hidden>{m === 'ok' ? '✓' : m === 'bad' ? '✕' : '–'}</span>
                <span className="grow t-body">{label}</span>
                <span className="t-caption">{m === 'run' ? t('检查中…') : m === 'ok' ? t('正常') : m === 'bad' ? (own ? (models.data?.chat_state === 'blocked' ? t('需要恢复') : t('还没有')) : t('不可用')) : t('未验证')}</span>
              </div>
            )
          })}
        </>}
      </div>
      {entry && ready?.connected === 'ok' && <NoModelEntry variant="ready" />}
      {entry && <>
        <h2 className="t-section">{t('不再使用这台机器')}</h2>
        <div className="list-rows sq set-group">
          <button className="set-row dev-row" onClick={() => setAsk('change')}>
            <span className="grow dev-text"><span className="t-body">{t('换一台机器')}</span><span className="t-caption dev-sub">{t('退出这台设备上的连接，去别的电脑上装一台新的 Agent Computer。')}</span></span>
            <span className="set-chev"><Icon name="chev" /></span>
          </button>
          <button className="set-row dev-row" onClick={() => void remove()}>
            <span className="grow dev-text"><span className="t-body">{t('只在这台设备上断开')}</span><span className="t-caption dev-sub">{t('这台设备不再连它，那台机器上的 Familiar 和数据都留着，别的设备照常用。')}</span></span>
          </button>
          <button className="set-row dev-row" disabled={ready?.connected !== 'ok'} onClick={() => setAsk('uninstall')}>
            <span className="grow dev-text"><span className="t-body om-bad">{t('从服务器上卸载 Familiar')}</span><span className="t-caption dev-sub">{ready?.connected === 'ok' ? t('删掉那台机器上 Familiar 的全部数据，停掉服务。') : t('连上这台机器后才能卸载。')}</span></span>
          </button>
        </div>
      </>}

      {/* ---- 区 2：配置新主机 ---- */}
      <h2 className="t-section">{t('配置新主机')}</h2>
      <div className="list-rows sq set-group">
        {hasOwnMachineSsh() && (
          <button className="set-row dev-row" onClick={() => {
            if (shellAccepts('ownmachine.ssh.start')) { setSshOpen((v) => !v); return }
            nativePost({ type: 'ownmachine.open' })
          }}>
            <Icon name="monitor" size={20} />
            <span className="grow dev-text"><span className="t-body">{t('帮我装到服务器')}</span><span className="t-caption dev-sub">{t('用本机的 SSH，把 Familiar 装到你的服务器上并接进来。')}</span></span>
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
          <button className="set-row dev-row" disabled={move.running || pasteBusy} onClick={() => nativePost({ type: 'own_familiar' })}>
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
      <p className="t-caption dev-muted">{t('已经装好了？直接贴加入链接或地址接上。切换时「后台自动搬数据」勾着的话，记忆与聊天会一起带过去。')}</p>
      <div className="list-rows sq set-group">
        <div className="set-row dev-text om-command">
          <input className="form-input grow" value={paste} disabled={pasteBusy} placeholder={t('加入链接或 https://地址')} aria-label={t('加入链接或地址')}
            autoCapitalize="none" autoCorrect="off" spellCheck={false} onChange={(e) => setPaste(e.target.value)} />
          <button className="btn" disabled={move.running || pasteBusy || !paste.trim()} onClick={() => void attach()}>{pasteBusy ? t('正在接上…') : t('接上')}</button>
        </div>
      </div>
      {phase.k === 'joining' && <p role="status" className="t-caption">{t('正在生成加入码…')}</p>}
      {phase.k === 'waiting' && (
        <>
          <h2 className="t-section">{t('在你的机器上运行')}</h2>
          <div className="list-rows sq set-group">
            <div className="set-row dev-text om-command">
              <code className="small grow" style={{ wordBreak: 'break-all', userSelect: 'all', textAlign: 'left' }}>{installCommand(phase.j.code)}</code>
              <button className="btn" onClick={() => copy(installCommand(phase.j.code))}>{t('复制')}</button>
            </div>
            <div className="set-row dev-row">
              <span className="grow t-body">{t('加入码 {0}', phase.j.code)}</span>
              <span className="t-caption">{t('{0} 分钟内有效', Math.max(0, Math.ceil((phase.until - now) / 60000)))}</span>
            </div>
          </div>
          <p role="status" className="t-caption">{t('正在等机器上线…')}</p>
          <AgentInstall kind="server" command={installCommand(phase.j.code)} />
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
            <summary>{t('还没有装好的机器？生成一行安装命令')}<Icon name="expand" size={16} /></summary>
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
          <span className="grow t-body">{t('自动把当前记忆与聊天带到新主机')}</span>
          <Switch on={carry} label={t('自动把当前记忆与聊天带到新主机')} disabled={move.running} onChange={setCarry} />
        </div>
      </div>
      <p className="t-caption dev-muted">{t('切换时先把这台主机的记忆与聊天导出来，切过去以后再放到新主机上；新主机上已经有数据就不覆盖，留着它自己的。')}</p>
      {/* 这三行的内容全来自 lib/ownMachine 的模块 store：换 Core 把这一页重挂掉以后照样在（不是组件 state） */}
      {move.step && <p className="t-caption" role="status">{moveStepText(move.step)}</p>}
      {move.result && <p className={move.result.k === 'failed' ? 't-caption om-bad' : 't-caption dev-muted'} role="status">{moveDoneText(move.result)}</p>}
      {move.detail && <FailDetails detail={move.detail} />}
      {!move.running && move.result?.k === 'failed' && staged() && <div className="row mdl-actions"><button className="btn" onClick={() => void retryMove()}>{t('重试搬数据')}</button></div>}

      {ask === 'change' && (
        <Dialog title={t('换一台机器？')} onClose={() => setAsk(null)}>
          <p className="t-body" style={{ margin: '0 0 16px' }}>{t('换过去以后，这台机器上的聊天、记忆和设置不会自己跟过来：下面「后台自动搬数据」勾着时，切换那一刻帮你带过去；也可以在 设置 › 备份与重置 里先下载一份，到新机器上再导入。')}</p>
          <div className="row" style={{ justifyContent: 'flex-end', flexWrap: 'wrap', gap: 8 }}>
            <button className="btn" onClick={() => setAsk(null)}>{t('取消')}</button>
            <button className="btn" onClick={() => go('settings', { p: 'data-controls' })}>{t('先下载数据')}</button>
            <button className="btn primary" onClick={() => { setAsk(null); void start() }}>{t('继续换')}</button>
          </div>
        </Dialog>
      )}
      {ask === 'uninstall' && <UninstallDialog busy={busy} onClose={() => setAsk(null)} onConfirm={(n) => void uninstallNow(n)} />}
    </div>
  )
}

/** 同重置（DataControls ResetDialog）：照着输入服务器名称（machine.uninstall_info，完全一致、区分大小写）才能点「卸载」 */
function UninstallDialog({ busy, onClose, onConfirm }: { busy: boolean; onClose: () => void; onConfirm: (name: string) => void }) {
  const info = useQuery<{ name: string }>('machine.uninstall_info', {})
  const name = info.data?.name ?? ''
  const [v, setV] = useState('')
  const ok = uninstallConfirmed(v, name) && !busy
  return (
    <Dialog title={t('从服务器上卸载 Familiar？')} onClose={() => !busy && onClose()}>
      <p className="t-body">{t('会删掉那台机器上 Familiar 的全部数据（聊天、记忆、设置、上传的文件），把它从 Familiar 通道上摘掉，停掉服务。删了找不回来，别的设备也会连不上它。要留一份，先去 设置 › 备份与重置 下载。')}</p>
      <p className="t-body">{t('从通道上摘掉后，这台服务器的身份就作废了：以后在它上面重装 Familiar，会当成一台新机器，各设备要重新接入。')}</p>
      {name ? <p className="t-body">{t('请在下方输入服务器名称“{0}”以确认。', name)}</p>
        : info.loading ? <p role="status">{t('正在加载…')}</p>
        : <div className="dev-load-error" role="alert"><span>{info.error || t('加载失败')}</span><button className="btn" onClick={info.refetch}>{t('重试@@加载')}</button></div>}
      <form onSubmit={(e) => { e.preventDefault(); if (ok) onConfirm(v) }}>
        <input className="input sq t-body" autoFocus value={v} aria-label={t('服务器名称')} placeholder={name} disabled={busy || !name}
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
