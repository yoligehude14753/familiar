// 首次分流页（浏览器 / 壳里打开、当前网址不是 Familiar Core、也没有保存的会话）：1 + N（Agent Computer）首屏，没有四选一。
// WP-2（1+N 首屏重构，修 D3 / D6）：这里只管定「1」——标题「设置你的 Agent Computer」+ 一句人话同位语，**零常驻输入框**：
//   主按钮「将这台电脑设为我的 Agent Computer」；次按钮「连接我已有的 Agent Computer」（点开才出**一个**「粘贴加入链接」框）；
//   底部弱化入口「部署到远程 / 云端主机 ›」。误粘算力链接 / sk-… API Key 都在弹窗里纠偏，一键转本机装。
//   挂载时读一次剪贴板里的算力链接（壳：nativeCall clipboard.share_code，bridge.ts；有分享通道时再问一次 share.check）：
//   有就亮算力欢迎卡，并把主按钮切成「安装并自动接上算力」（D3）。
// 装 Core 之前这里不测硬件、不兑算力；模型是装完 Core 之后 ModelGate 的事（职责分层，见 docs/design/onboarding.md §3）。
// 手机（Android 壳 / 手机浏览器）：[扫码加入] + 一行「粘贴加入链接」（点开才出框；算力链接不在手机上消费，提示回电脑打开）。
// 加入链接 → lib/joinController.ts（Noise 兑换 + 种 Cookie）；算力链接 → 暂存（lib/shareCode.ts），连上后出「接受算力分享」确认框。
// Windows 壳（isShellFirstOpen，页面在 app://familiar）：本机核由壳装（localcore.install）；「部署到远程 / 云端主机」走终端安装命令。
import './onboarding.css'
import { Suspense, lazy, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useJoinController } from '../lib/joinController'
import { JoinError } from '../lib/join'
import { parseEntryInput } from '../lib/engineSetup'
import { Icon } from './Icon'
import { t } from '../lib/i18n'
import { findCode, isDismissed, readClipboardCode, savePendingCode, rememberFrom, shortCode } from '../lib/shareCode'
import { holdForeground } from '../lib/onboarding'
import { finishSetup, installCommand, join, resumeJoin, setupErrorText, forgetDeviceId, deviceIdOwnedByShell, ClaimError, type Join } from '../lib/ownMachine'
import { copyNow } from '../lib/clipboard'
// 扫码取景层按需加载：它带着 jsQR（≈46 KB gz，只给没有 BarcodeDetector 的浏览器用），不进首屏关键路径
const QrLiveScan = lazy(() => import('./QrLiveScan').then((m) => ({ default: m.QrLiveScan })))
import { hasLocalCore, isMacShell, isNative, isShellFirstOpen, nativeCall } from '../lib/bridge'
import { localCoreOffer } from '../lib/noServer'
import { downloadHref, joinLinkTtlText } from '../lib/installHint'
import { LOCAL_STEPS, etaText, failDetail, failLine, resumeLine, stepMarks, type LocalProgress } from '../lib/localInstall'
import { Dialog, FailDetails, toast, useOffline } from './ui'
import { rebaseSite } from '../lib/endpoints'
import { JoinDiagnostics, reconnectFailText } from './ReconnectGate'

/** 「换一个设备标识重试」按钮（P0-3）：壳里 node_id 归原生管，web 换了也没用，那种情况不摆这个按钮 */
const canRotateDeviceId = () => !deviceIdOwnedByShell()
const copy = (s: string) => copyNow(s).then(() => toast(t('已复制'), { tone: 'ok' })).catch(() => toast(t('复制失败'), { tone: 'bad' }))

/** B09-002：手动粘贴的算力链接在暂存 / 开始安装之前先问一次分享通道（壳的 share.check）。
 *  通道**明确**说这条码不能用了 → 原地把这句交回去（调用方什么都不做：不暂存、不复制、不触安装）；
 *  没有这项能力（浏览器 / Mac 壳）、通道没给出确切结论（network / clock / later，clipStateOf = 'unchecked'）都照常往下走——
 *  预检只是提前发现失效，不该在通道连不上的时候把人挡在门外。 */
const clipDeadText = async (code: string): Promise<string> => {
  const ck = await nativeCall<ShareCheckReply>({ type: 'share.check', code })
  return clipStateOf(ck) === 'invalid' ? deadClipText() : ''
}

/** 看起来像模型服务商的 API Key（sk-ant-… / sk-proj-… / sk-…）：粘到加入链接框里时要纠偏，别只说「没认出链接」 */
export const looksLikeApiKey = (text: string | null | undefined): boolean => /^sk-[A-Za-z0-9_-]{8,}$/.test((text ?? '').trim())

/** 一行命令：点一下复制 */
function Cmd({ text }: { text: string }) {
  return (
    <button className="entry-command" type="button" onClick={() => copy(text)} aria-label={t('复制命令')} title={t('复制命令')}>
      <code>{text}</code><Icon name="copy" size={16} />
    </button>
  )
}

/** 粘进来的不是加入链接：算力链接 / API Key 两种误用交给页面弹窗一键转本机装（D6），其余照实说没认出 */
export type EntryMisuse = { kind: 'share'; code: string; text: string } | { kind: 'key' }

/** 次按钮「连接我已有的 Agent Computer」点开后的**唯一一个**粘贴框：只收加入链接（familiar://join#… / https://…#join=…）。
 *  误粘算力链接 / sk-… 都走 onMisuse，不在框下留一句看不出所以然的话（D6）。 */
function JoinBox({ autoFocus, onDone, onMisuse }: {
  autoFocus?: boolean
  onDone: () => void
  onMisuse: (m: EntryMisuse) => void
}) {
  const [link, setLink] = useState('')
  const [msg, setMsg] = useState('')
  /** 失败原因保留原始的 JoinError（P2）：光一句 reconnectFailText 看不出是哪条线路、卡在哪一步，逐条诊断要它 */
  const [err, setErr] = useState<unknown>(null)
  // node_taken：本机标识还占在对方 Core 上，换一个再拿同一条链接加入一次（P0-3）
  const [retry, setRetry] = useState('')
  const { controller, joining: busy } = useJoinController((outcome) => {
    if (outcome.kind === 'done') onDone()
    else {
      setErr(outcome.error)
      setMsg(reconnectFailText(outcome.error))
      setRetry(outcome.error instanceof JoinError && outcome.error.code === 'node_taken' && canRotateDeviceId() ? outcome.link : '')
    }
  })
  const submit = async () => {
    const raw = link.trim()
    const p = parseEntryInput(raw)
    if (p.kind === 'share') {
      setErr(null); setMsg(t('正在校验算力链接…'))
      const dead = await clipDeadText(p.code)
      if (dead) { setMsg(dead); setRetry(''); return } // 失效就地说明，不触安装（B09-002）
      setMsg(''); onMisuse({ kind: 'share', code: p.code, text: raw }); return
    }
    if (looksLikeApiKey(raw)) { setErr(null); setMsg(''); onMisuse({ kind: 'key' }); return }
    if (p.kind !== 'join') { setErr(null); setMsg(t('这不是 Familiar 的加入链接。')); return }
    setErr(null)
    if (controller.request(p.link)) setMsg(t('正在连接…'))
    else setMsg(t('正在加入，请稍候…')) // 已有一次加入在进行 / 已经成功：不静默
  }
  const rotate = () => {
    forgetDeviceId()
    setErr(null)
    if (controller.request(retry)) { setMsg(t('正在连接…')); setRetry('') }
  }
  return (
    <div style={{ display: 'grid', gap: 8 }}>
      <input className="form-input" style={{ width: '100%', boxSizing: 'border-box' }} placeholder={t('粘贴加入链接')} aria-label={t('粘贴加入链接')} value={link} disabled={busy}
        autoFocus={autoFocus} autoComplete="off" autoCapitalize="none" autoCorrect="off" spellCheck={false}
        onChange={(e) => { setLink(e.target.value); setMsg(''); setErr(null); setRetry('') }} onKeyDown={(e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) void submit() }} />
      <button className="btn block" disabled={busy || !link.trim()} onClick={() => void submit()}>{busy ? t('连接中…') : t('用这条链接')}</button>
      {retry && <button className="btn block primary" disabled={busy} onClick={rotate}>{t('换一个设备标识重试')}</button>}
      {msg && <p className="t-body" role="status" style={{ color: err ? 'var(--text-destructive)' : 'var(--text-secondary)', margin: 0 }}>{msg}</p>}
      <JoinDiagnostics error={err} />
    </div>
  )
}

// ---- OwnMachineSetup：进来直接取加入码、出命令，等机器上线（不需要 CoreClient）。只在「部署到远程 / 云端主机 ›」里出现 ----
export type OwnPhase =
  | { k: 'joining' }
  | { k: 'waiting'; j: Join; until: number }
  | { k: 'expired' }
  | { k: 'error'; msg: string; detail?: string; code?: string }

/** 取码 / 等上线的状态机（和 React 解耦，单测可以直接驱动）：
 *  - start()：点「刷新」/ 过期后重新取码时先中止上一轮等待，再向中继要新加入码，更新部署命令与倒计时；
 *  - resume()：刷新页面后接着等原来的加入码；没有可续的就 start()；
 *  - dispose()：离开页面时中止等待（不报错、不存入口）。 */
export class OwnMachineRunner {
  private ac: AbortController | null = null
  private readonly setPhase: (p: OwnPhase) => void
  private readonly onDone: () => void
  constructor(setPhase: (p: OwnPhase) => void, onDone: () => void) {
    this.setPhase = setPhase
    this.onDone = onDone
  }
  dispose() { this.ac?.abort(); this.ac = null }
  start = async () => {
    this.ac?.abort(); const a = new AbortController(); this.ac = a
    this.setPhase({ k: 'joining' })
    let j: Join
    try { j = await join() } catch (e) {
      if (!a.signal.aborted) this.setPhase({ k: 'error', msg: setupErrorText(e), ...(e instanceof ClaimError ? { code: e.code } : {}) })
      return
    }
    if (a.signal.aborted) return
    await this.wait(j, Date.now() + j.expires_in * 1000, a)
  }
  resume = async () => {
    const r = resumeJoin()
    if (!r) { await this.start(); return }
    this.ac?.abort(); const a = new AbortController(); this.ac = a
    await this.wait(r.j, r.until, a)
  }
  private wait = async (j: Join, until: number, a: AbortController) => {
    this.setPhase({ k: 'waiting', j, until })
    const r = await finishSetup(j, until, { signal: a.signal })
    if (!r) return // 离开 / 被刷新中止时不报
    if (r.k === 'done') this.onDone(); else this.setPhase(r)
  }
}

/** 「复制 Prompt 给 Agent」的正文：点击时按当前有效加入码动态生成，绝不写死旧口令。
 *  文案 key 本身不含换行 / 占位符，换行和命令在外面拼（i18n 提取脚本与 en.ts 都能精确对上）。 */
export function agentDeployPrompt(code: string): string {
  return `${t('请帮我在当前这台 Agent Computer 上完成 Familiar 的部署和配置。请直接执行下面的安装命令，完成后确认服务已上线；遇到问题请定位并处理。')}\n\n${installCommand(code)}`
}

/** 生成 Prompt 并写入剪贴板；默认复用本文件的 copyNow（测试可注入 writer）。 */
export function copyAgentDeployPrompt(code: string, write: (text: string) => Promise<void> = copyNow): Promise<string> {
  const text = agentDeployPrompt(code)
  return write(text).then(() => text)
}

export function OwnMachineSetupView({ phase, now, copied, onBack, onRefresh, onRotateRefresh, onCopyPrompt }: {
  phase: OwnPhase
  now: number
  copied: boolean
  onBack: () => void
  /** 刷新 / 重试 / 过期后重新取码：都走 OwnMachineRunner.start() */
  onRefresh: () => void
  /** node_taken：先换本机设备标识，再重新取码（P0-3） */
  onRotateRefresh: () => void
  onCopyPrompt: (code: string) => void
}) {
  return (
    <main className="first-run entry-page">
      <button className="btn ghost sm" style={{ alignSelf: 'flex-start', marginBottom: 8 }} onClick={onBack}>
        <Icon name="back" size={16} />{t('返回')}
      </button>
      <h1 className="t-page-title">{t('部署到远程 / 云端主机')}</h1>
      <p className="t-body" style={{ color: 'var(--text-secondary)', marginBottom: 16 }}>{t('部署到你的 Agent Computer')}</p>
      {phase.k === 'joining' && <p className="t-body" style={{ color: 'var(--text-secondary)' }}>{t('正在获取加入码…')}</p>}
      {phase.k === 'waiting' && (
        <>
          <p className="t-body" style={{ color: 'var(--text-secondary)', marginBottom: 12 }}>
            {t('在这台主机的终端里运行：')}
          </p>
          <Cmd text={installCommand(phase.j.code)} />
          <button className="btn block" type="button" style={{ marginTop: 8 }} onClick={() => onCopyPrompt(phase.j.code)}>
            <Icon name="copy" size={16} />{copied ? t('已复制') : t('复制 Prompt 给 Agent')}
          </button>
          <p className="t-body" role="status" style={{ color: 'var(--text-secondary)', marginTop: 16 }}>
            {t('正在等你的服务器上线，通常 1 分钟内。')}
          </p>
          <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '4px 8px', marginTop: 4 }}>
            <p className="t-caption" style={{ color: 'var(--text-secondary)', margin: 0 }}>
              {t('{0} 分钟内有效', Math.max(1, Math.ceil((phase.until - now) / 60000)))}
            </p>
            <button className="link-btn t-caption" type="button" onClick={onRefresh}>{t('刷新')}</button>
          </div>
        </>
      )}
      {phase.k === 'expired' && (
        <>
          <p className="t-body" role="status" style={{ color: 'var(--text-secondary)', marginBottom: 16 }}>{t('加入码已过期，请重新生成。')}</p>
          <button className="btn primary" type="button" onClick={onRefresh}>{t('刷新')}</button>
        </>
      )}
      {phase.k === 'error' && (
        <>
          <p className="t-body" role="alert" style={{ color: 'var(--text-destructive)', marginBottom: 16 }}>{phase.msg}</p>
          <FailDetails detail={phase.detail} />
          <div style={{ display: 'grid', gap: 8 }}>
            {/* node_taken：本机标识还占在那台 Core 上，换一个设备标识再走一遍（新加入码照样由中继发，P0-3） */}
            {phase.code === 'node_taken' && canRotateDeviceId() && (
              <button className="btn primary" onClick={onRotateRefresh}>{t('换一个设备标识重试')}</button>
            )}
            <button className={phase.code === 'node_taken' && canRotateDeviceId() ? 'btn' : 'btn primary'} onClick={onRefresh}>{t('重试')}</button>
          </div>
        </>
      )}
      {/* 没有自己的机器、也不想租服务器 —— 站点上的「买一台云主机」页（site/public/hosting.html，三端同一个地址） */}
      <button className="btn ghost" onClick={() => window.open(rebaseSite('https://familiar.yoliyoli.uk/hosting'), '_blank')}>
        <Icon name="globe" size={16} />{t('买云主机')}
      </button>
    </main>
  )
}

export function OwnMachineSetup({ onDone, onBack }: { onDone: () => void; onBack: () => void }) {
  const [phase, setPhase] = useState<OwnPhase>({ k: 'joining' })
  const [now, setNow] = useState(Date.now())
  const [copied, setCopied] = useState(false)
  const copyTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const runner = useRef<OwnMachineRunner | null>(null)
  if (!runner.current) runner.current = new OwnMachineRunner(setPhase, onDone)

  useEffect(() => {
    if (phase.k !== 'waiting') return
    setNow(Date.now())
    const h = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(h)
  }, [phase.k])
  // 换码 / 切状态后旧的「已复制」反馈不该挂在新命令上
  useEffect(() => {
    setCopied(false)
    if (copyTimer.current) { clearTimeout(copyTimer.current); copyTimer.current = null }
  }, [phase.k, phase.k === 'waiting' ? phase.j.code : ''])
  useEffect(() => () => { if (copyTimer.current) clearTimeout(copyTimer.current) }, [])

  // 进来就开始（不用先点一下）；刷新过就接着等原来的加入码。放进定时器里，开发模式下 StrictMode 重复挂载也只取一次加入码
  useEffect(() => {
    const r = runner.current!
    const h = setTimeout(() => { void r.resume() }, 0)
    return () => { clearTimeout(h); r.dispose() }
  }, [])

  const refresh = () => { void runner.current?.start() }
  const rotateRefresh = () => { forgetDeviceId(); void runner.current?.start() }
  const copyPrompt = (code: string) => {
    void copyAgentDeployPrompt(code).then(() => {
      setCopied(true)
      if (copyTimer.current) clearTimeout(copyTimer.current)
      copyTimer.current = setTimeout(() => setCopied(false), 1800)
    }).catch(() => toast(t('复制失败'), { tone: 'bad' }))
  }

  return <OwnMachineSetupView phase={phase} now={now} copied={copied} onBack={onBack}
    onRefresh={refresh} onRotateRefresh={rotateRefresh} onCopyPrompt={copyPrompt} />
}

// ---- RunHere：Windows 壳带本机核时「将这台电脑设为我的 Agent Computer」：分步进度和预计时间；装的时候可以离开这一页
// （壳里接着装，装好自己换过去），回来时从壳读进度接着显示；没装成壳发系统通知，回到这一页还留着哪一步、什么原因（lib/localInstall）
// autoStart：刚在本页粘了算力链接 / 点了「一键转本机装」——直接开始本机核安装/连接（对齐 macOS FirstOpenView 粘贴口令即装）。
// computeCode：用户确认的算力链接优先，其次才是剪贴板候选。只在开始安装时交给壳一次。
// （share.pending.set，跨 origin 唯一通道）——装完壳把页面从 app://familiar 换到 Core 源，那个源的 localStorage 读不到这里的暂存。 ----
function RunHere({ autoStart = 0, computeCode = '' }: { autoStart?: number; computeCode?: string }) {
  const [busy, setBusy] = useState(false)
  const [prog, setProg] = useState<LocalProgress | null>(null)
  const [resumed, setResumed] = useState(false) // 上次安装做到一半 Familiar 就没了：这次自动接着装，页面说一声
  // 这台电脑现在有没有网（navigator.onLine）：壳只会说「下载没下完」，断网和「有网但没下下来」是两种处境，
  // 说人话的那一句由这里给的事实来分流（lib/localInstallError.ts 的 offline / download）
  const offline = useOffline()
  const resumeTried = useRef(false)
  useEffect(() => {
    let live = true
    const read = async () => {
      const r = await nativeCall<{ installing: boolean; progress: LocalProgress | null; interrupted?: boolean }>({ type: 'localcore.progress' })
      if (live && r) {
        setBusy(r.installing); setProg(r.progress)
        if (r.interrupted && !resumeTried.current) { resumeTried.current = true; setResumed(true); void install() }
      }
    }
    void read()
    const h = setInterval(() => void read(), 1000)
    return () => { live = false; clearInterval(h) }
  }, [])
  // 续装沿用壳已经保存的选择，轮询闭包里的首帧剪贴板不能再写回去。
  const install = async () => {
    setBusy(true); setProg({ step: 'prepare', state: 'running' })
    await nativeCall<{ ok: boolean }>({ type: 'localcore.install' }) // 成功时壳换到本机核的页面；失败原因从 localcore.progress 读
  }
  const run = async () => {
    stashForShell(computeCode)
    resumeTried.current = true
    await install()
  }
  // 粘贴算力链接后不用再点一次按钮：直接开始装（以前只把那串口令存起来，页面上什么都不发生，看着像坏了）
  const autoRan = useRef(0)
  useEffect(() => {
    if (!autoStart || autoRan.current === autoStart) return
    autoRan.current = autoStart
    if (busy) { stashForShell(computeCode); return }
    void run()
  }, [autoStart]) // eslint-disable-line react-hooks/exhaustive-deps
  const marks = stepMarks(prog)
  const fail = !busy ? failLine(prog, !offline) : null
  const detail = fail ? failDetail(prog) : null
  const idle = computeCode ? t('安装并自动接上算力') : t('将这台电脑设为我的 Agent Computer')
  return (
    <div className="entry-pane">
      <button className="btn block primary" disabled={busy} onClick={() => void run()}>
        <Icon name="monitor" size={16} />{busy ? t('正在这台电脑上安装…') : fail ? t('再试一次') : idle}
      </button>
      {(busy || fail) && (
        <ol className="t-caption" style={{ listStyle: 'none', margin: 0, padding: 0, display: 'grid', gap: 4 }}>
          {LOCAL_STEPS.map((s, i) => (
            <li key={s.id} style={{ display: 'flex', gap: 8, color: marks[i] === 'todo' ? 'var(--text-tertiary)' : 'var(--text-secondary)' }}>
              <span aria-hidden="true">{marks[i] === 'done' ? '✓' : marks[i] === 'bad' ? '✗' : marks[i] === 'run' ? '…' : '•'}</span>
              <span className="grow">{s.label}</span>
              {(marks[i] === 'run' || marks[i] === 'todo') && <span>{etaText(s.id, prog, Date.now())}</span>}
            </li>
          ))}
        </ol>
      )}
      {(busy || fail) && <p className="t-caption" role={fail ? 'alert' : 'status'} style={{ color: fail ? 'var(--text-destructive)' : 'var(--text-secondary)', margin: 0 }}>
        {fail ?? (busy ? resumeLine(resumed) ?? t('装好会自动打开。这期间可以返回看看别的，没装成会发通知告诉你。') : null)}
      </p>}
      <FailDetails detail={detail} />
    </div>
  )
}

/** 手机上（Android 壳没有本机核、手机浏览器）：配不了本机核，扫码或粘贴加入链接进已有的那台 */
function isPhoneOffer(offer: ReturnType<typeof localCoreOffer>): boolean {
  if (offer.k === 'run-here') return false
  // 桌面精简包也可能没有本机核，仍然要保留桌面加入入口。
  return /Android|iPhone|iPad/i.test(navigator.userAgent)
}

/** 扫码加入：对准电脑上「设置 › 设备 › 添加手机或电脑」的二维码；相册选截图、粘贴链接都在取景层里 */
function ScanJoin({ onDone, onNeedPaste }: {
  onDone: () => void
  /** 取景层点「粘贴加入链接」而剪贴板里没有链接：父组件得同时把下面的粘贴框展开。
   *  手机 L1 的粘贴框默认收起（首屏只留 [扫码加入] + 一行「粘贴加入链接」），光把「粘贴到下面」写进 msg，
   *  下面其实什么都没有——提示指向一个不存在的框（终审 P2）。 */
  onNeedPaste: () => void
}) {
  const [msg, setMsg] = useState('')
  /** 失败原因保留原始的 JoinError（P2）：交给下面对面的 JoinDiagnostics 逐条说清是哪条线路、卡在哪一步 */
  const [err, setErr] = useState<unknown>(null)
  const [scanning, setScanning] = useState(false)
  /** node_taken（本机标识还占在对方 Core 上）：把这条加入链接留下，换一个设备标识再走一遍（同 JoinBox，P0-3 / 终审 P1） */
  const [retry, setRetry] = useState('')
  const { controller, joining: busy } = useJoinController((outcome) => {
    if (outcome.kind === 'done') onDone()
    else {
      setErr(outcome.error)
      setMsg(reconnectFailText(outcome.error))
      setRetry(outcome.error instanceof JoinError && outcome.error.code === 'node_taken' && canRotateDeviceId() ? outcome.link : '')
    }
  })
  const rotate = () => {
    forgetDeviceId()
    setErr(null)
    if (controller.request(retry)) { setMsg(t('正在连接…')); setRetry('') }
  }
  return (
    <div style={{ display: 'grid', gap: 8 }}>
      <button className="btn block primary" disabled={busy} onClick={() => { setErr(null); setRetry(''); setMsg(''); setScanning(true) }}>
        <Icon name="phone" size={16} />{t('扫码加入')}
      </button>
      {scanning && (
        <Suspense fallback={<p className="t-caption" role="status">{t('加载中…')}</p>}>
        <QrLiveScan
          controller={controller}
          // 加入已经由取景层自己的 scope.request 发起（实时扫码、相册识图、读剪贴板都走它）：
          // 这里只关掉取景层，绝不再 submit 一次——同一条一次性加入链接兑换两遍，第二遍必被 Core 判「已用过」（P0-5 双击）
          onJoinStarted={() => { setScanning(false); setMsg(t('正在连接电脑上的 Familiar…')) }}
          // 剪贴板里没链接：关掉取景层、说清下一步，并且让父组件立刻把「下面」那个粘贴框展开（onNeedPaste，终审 P2）
          onPasteManually={() => { setScanning(false); setMsg(t('剪贴板里没有加入链接，请把电脑上「复制链接」的内容粘贴到下面。')); onNeedPaste() }}
          onClose={() => setScanning(false)}
        />
        </Suspense>
      )}
      {retry && <button className="btn block primary" disabled={busy} onClick={rotate}>{t('换一个设备标识重试')}</button>}
      {msg && <p className="t-body" role="status" style={{ color: err ? 'var(--text-destructive)' : 'var(--text-secondary)', margin: 0 }}>{msg}</p>}
      <JoinDiagnostics error={err} />
    </div>
  )
}

/** 万能粘贴框（FirstRunGuide 的第二屏还在用它）：加入链接 → 直接加入；算力链接 → 电脑上暂存、连上后出确认框（onCompute 让桌面立刻开始本机安装）；
 *  手机上不消费算力链接，提示回电脑打开。
 *  installsHere：这台电脑上真有本机核（Windows 壳带核）才说「装好自动接上」；浏览器打开的是下载页，
 *  装完是另一个源，那个 origin 的暂存它读不到——所以这里把算力链接**写进系统剪贴板**，装好的 Familiar 首屏从剪贴板接上（D2）。 */
export function PasteAny({ phone, installsHere, onDone, onCompute, autoFocus }: {
  phone: boolean
  installsHere: boolean
  onDone: () => void
  onCompute?: () => void
  /** 手机上的粘贴框是点开才出来的（首屏那行「粘贴加入链接」/ 取景层里「粘贴」而剪贴板是空的）：
   *  展开就聚焦，键盘直接起来，剪贴板里有什么一粘就走（同 ReconnectGate 的 JoinLinkBox autoFocus）。
   *  桌面上一进来粘贴框就摆着，不抢焦点。 */
  autoFocus?: boolean
}) {
  const [text, setText] = useState('')
  const [msg, setMsg] = useState('')
  /** 加入失败时留着原始的 JoinError（P2）：一句话之外还要逐条线路诊断 */
  const [err, setErr] = useState<unknown>(null)
  /** node_taken：本机标识还占在对方 Core 上——同一个「换一个设备标识重试」按钮，和 JoinBox / ScanJoin 一致（终审 P1） */
  const [retry, setRetry] = useState('')
  const { controller, joining } = useJoinController((outcome) => {
    if (outcome.kind === 'done') { setMsg(''); setErr(null); setRetry(''); onDone(); return }
    setErr(outcome.error)
    setMsg(reconnectFailText(outcome.error))
    setRetry(outcome.error instanceof JoinError && outcome.error.code === 'node_taken' && canRotateDeviceId() ? outcome.link : '')
  })
  const rotate = () => {
    forgetDeviceId()
    setErr(null)
    if (controller.request(retry)) { setMsg(t('正在连接…')); setRetry('') }
  }
  const submit = async () => {
    const p = parseEntryInput(text)
    if (p.kind === 'join') {
      setErr(null); setRetry('')
      if (controller.request(p.link)) setMsg(t('正在连接…'))
      else setMsg(t('正在加入，请稍候…')) // 已有一次加入在进行 / 已经成功：不静默
      return
    }
    if (p.kind === 'share') {
      if (phone) { setMsg(t('这是算力链接，请在电脑上打开 Familiar 后再用。')); return }
      setMsg(t('正在校验算力链接…'))
      const dead = await clipDeadText(p.code)
      if (dead) { setErr(null); setRetry(''); setMsg(dead); return } // 失效就地说明：不暂存、不复制、不开始安装（B09-002）
      rememberFrom(text); savePendingCode(p.code)
      nativeCall({ type: 'share.pending.set', code: text }).catch(() => {})
      // D2：下载页是另一个源，localStorage 不通——算力链接写进系统剪贴板，装好的 Familiar 首屏从剪贴板上自动接上
      void copyNow(text).then(() => setMsg(installsHere
        ? t('算力链接已记下，装好 Familiar 后自动接上。')
        : t('算力链接已复制到剪贴板。装好 Familiar 打开后会自动接上；没接上就在首屏粘贴这条链接。'))).catch(() => setMsg(
        installsHere ? t('算力链接已记下，装好 Familiar 后自动接上。') : t('算力链接已记下；装好 Familiar 后回到这条链接继续（刷新页面或换一台电脑就要重新生成）。')))
      onCompute?.()
      return
    }
    setErr(null); setRetry('')
    setMsg(!text.trim() ? t('粘贴加入链接、算力链接或 16 位算力口令') : t('没认出链接。加入链接是一长串 familiar://join#… 或 https://…#join=…；算力链接是 https://familiar.yoliyoli.uk/s#…；也可以是 16 位算力口令。'))
  }
  return (
    <div style={{ display: 'grid', gap: 8 }}>
      <input className="form-input" style={{ width: '100%', boxSizing: 'border-box' }} placeholder={t('粘贴加入链接、算力链接或 16 位算力口令')} aria-label={t('粘贴加入链接、算力链接或 16 位算力口令')}
        value={text} disabled={joining} autoFocus={autoFocus} autoComplete="off" autoCapitalize="none" autoCorrect="off" spellCheck={false}
        onChange={(e) => { setText(e.target.value); setMsg(''); setErr(null); setRetry('') }} onKeyDown={(e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) void submit() }} />
      <button className="btn block" disabled={joining || !text.trim()} onClick={() => void submit()}>{joining ? t('连接中…') : t('用这条链接')}</button>
      {retry && <button className="btn block primary" disabled={joining} onClick={rotate}>{t('换一个设备标识重试')}</button>}
      {msg && <p className="t-body" role="status" style={{ color: err ? 'var(--text-destructive)' : 'var(--text-secondary)', margin: 0 }}>{msg}</p>}
      <JoinDiagnostics error={err} />
    </div>
  )
}

/** 壳侧 share.check 的回包（windows/src/share-check.ts 的 ShareCheck）：成功带署名与分享人在线；失败带原因；
 *  null = 这个壳没有这项能力（普通浏览器）/ 这次没问到 */
export type ShareCheckReply =
  | { ok: true; label?: string; ownerOnline?: boolean; skipped?: boolean; from?: string; status?: number }
  | { ok: false; kind?: string }
/** 剪贴板里那条算力链接的状态（D3 + B09-002，四态 + 没验成）：
 *  online 分享人在线；offline 分享人不在线（暂停，不是失效）；unknown 没预检 / 没问到 / 通道不支持（**不显示在线状态**）；
 *  unchecked 问了但这次没验成（通道连不上 / 本机时间不准 / 太频繁，windows/src/share-check.ts 的 ShareFail 里 network / clock / later）
 *    ——同样不显示在线状态，也**不**当成失效：本地网络抖一下不该把人挡在安装外面；
 *  invalid 通道明确说这条不能用了（格式不对 / 没有这条 / 撤销 / 过期 / 被踢 / 人满 / 额度用完）——不能伪装成「TA 一上线就能用」。 */
export type ClipState = 'online' | 'offline' | 'unknown' | 'unchecked' | 'invalid'
export type ClipCompute = { code: string; label: string; state: ClipState }

export function installComputeCode(chosenCode: string, clip: ClipCompute | null): string {
  return chosenCode || (clip && clip.state !== 'invalid' ? clip.code : '')
}

/** ok:false 的 kind 里，只有这些是「这条码本身不行了」；network / clock / later 是「这次没验成」，留给 unchecked */
const CLIP_DEAD_KINDS = new Set(['format', 'invalid', 'revoked', 'expired', 'kicked', 'full', 'used_up'])

/** share.check 的回包 → 四态。没这项能力（null）/ 通道没验（skipped）都算 unknown，不臆测分享人在不在线；
 *  ok:false 也只有确切失效码算 invalid（B09-002） */
export function clipStateOf(ck: ShareCheckReply | null | undefined): ClipState {
  if (!ck) return 'unknown'
  if (ck.ok === false) return CLIP_DEAD_KINDS.has(ck.kind ?? '') ? 'invalid' : 'unchecked'
  if (ck.skipped) return 'unknown'
  return ck.ownerOnline === true ? 'online' : 'offline'
}

/** 这条算力链接不能用了的那一句：欢迎卡、粘贴时预检（B09-002）共用一份文案 */
export const deadClipText = (): string => t('这条算力链接已经不能用了：对方撤销或过期了，请让对方重新生成一条。')

/** 欢迎卡下面那句：有署名说「来自 X 的算力」，再说一句状态（不在线只是暂停；无效就明说不可用，不再摆安装主路径） */
export function computeWelcomeLine(c: ClipCompute | null): string {
  if (!c) return ''
  if (c.state === 'invalid') return deadClipText()
  const from = c.label ? t('来自 {0} 的算力', c.label) : ''
  const state = c.state === 'online' ? t('分享人在线') : c.state === 'offline' ? t('分享人现在不在线，TA 一上线就能用') : ''
  return [from, state].filter(Boolean).join(' · ')
}

/** 点安装 / 点下载之前把算力链接交给壳（P1-a）：装完壳把页面从 app://familiar 换到 Core 源，那个源的 localStorage
 *  读不到这页的暂存，share.pending.set 是唯一的跨 origin 通道。没有码就什么都不发（返回 false）。 */
export function stashForShell(code: string | null | undefined): boolean {
  if (!code) return false
  void nativeCall({ type: 'share.pending.set', code }).catch(() => {})
  return true
}

/** 会话已经保存。只通知壳完成首启，不再次兑换一次性链接。成功后由壳重载包内页面。
 *  拒绝、桥未响应或确认后仍未换页时，旧文档都必须给用户重试入口。 */
export function finishShellFirstOpen(onFailure: () => void, timeoutMs = 3000): () => void {
  let active = true
  const cancel = () => { active = false; clearTimeout(timer) }
  const fail = () => { if (active) { cancel(); onFailure() } }
  const timer = setTimeout(fail, timeoutMs)
  void nativeCall<{ ok: boolean }>({ type: 'firstopen.done' }).then((reply) => { if (!reply?.ok) fail() })
  return cancel
}

export function joinHelp(expanded: boolean) {
  return expanded
    ? t('已经有 Familiar 了？在它的 设置 › 设备 › 添加手机或电脑 里生成一条加入链接（有效期最长 {0}，只能用一次），粘贴到上面。', joinLinkTtlText())
    : t('已经有 Familiar 了？在它的 设置 › 设备 › 添加手机或电脑 里生成一条加入链接（有效期最长 {0}，只能用一次），点「连接我已有的 Agent Computer」粘贴进来。', joinLinkTtlText())
}

export function FirstOpen({ onDone, onExit }: { onDone: () => void; /** 浏览器里从加入页点进来时给：首屏的「← 返回」回到那一页（没有可回的页不给，不画返回） */ onExit?: () => void }) {
  const offer = localCoreOffer({ native: isNative(), localCore: hasLocalCore(), ua: navigator.userAgent })
  const phone = isPhoneOffer(offer)
  const installsHere = offer.k === 'run-here'
  const [server, setServer] = useState(false)
  // P12 前台互斥：首屏引导整页在跑 = 一个前台主流程在跑，3 步 Spotlight 一律挂起让位（lib/onboarding 的仲裁器）。
  // 声明在组件层（不是某个分支里）：远程主机那一支换成了 OwnMachineSetup，也照样算首屏引导在跑。
  useEffect(() => holdForeground('first_open'), [])
  const serverButton = useRef<HTMLButtonElement>(null)
  const wasServer = useRef(false)
  // 从「部署到远程 / 云端主机」这一页退回来：焦点回到进来的那颗按钮上（别把人扔回首屏开头）
  useLayoutEffect(() => {
    if (wasServer.current && !server) serverButton.current?.focus()
    wasServer.current = server
  }, [server])
  // 桌面上粘贴了算力链接 / 弹窗里点了「转本机装」：立刻走本机核安装/连接，不让用户以为「什么都没发生」
  const [startHere, setStartHere] = useState(0)
  const [chosenCode, setChosenCode] = useState('')
  // 零常驻输入框：次按钮「连接我已有的 Agent Computer」点开才出那唯一一个粘贴框；手机上换成一行的「粘贴加入链接」
  const [joinOpen, setJoinOpen] = useState(false)
  const [pasteOpen, setPasteOpen] = useState(false)
  // 剪贴板识别到的算力链接（D3：llmini 复制算力链接冷启 Windows 壳时自动亮欢迎卡）
  // Mac 在文档开始时已读过剪贴板，null 也是确定结果。首帧就用它，不在挂载后改按钮。
  const initialCode = isMacShell() && isShellFirstOpen() ? (window as any).__PAM_NATIVE__?.first_open_clipboard_code : undefined
  const [clip, setClip] = useState<ClipCompute | null>(() => {
    const code = findCode(initialCode)
    return code && !isDismissed(code) ? { code, label: '', state: 'unknown' } : null
  })
  // 误粘算力链接 / API Key 的纠偏弹窗（D6）
  const [misuse, setMisuse] = useState<EntryMisuse | null>(null)
  /** 手机上误粘时只给一句提示（手机不消费、不暂存算力，docs/design/onboarding.md §手机只读） */
  const [notice, setNotice] = useState('')
  /** 复制失败时把算力链接原样摆出来给用户手动复制（D2 的兜底，同 site/public/s.html 的做法） */
  const [manual, setManual] = useState('')

  // 未提供首屏快照的壳和浏览器在挂载时读一次剪贴板。
  // 读到再问一次分享通道（share.check）拿署名和分享人是否在线；壳没收这条能力 / 浏览器没授权都安静地什么都没有。
  // 回包三种形态要分开（P1 复审 3）：ok:false = 这条码不能用了（不能伪装成「分享人离线」）；null = 没这项能力 / 没问到；
  // ok:true 且 skipped = 通道没验——后两种都不显示在线状态。
  useEffect(() => {
    if (phone) return
    let live = true
    void (async () => {
      const preset = initialCode !== undefined ? findCode(initialCode) : null
      const code = initialCode !== undefined ? (preset && !isDismissed(preset) ? preset : null) : await readClipboardCode()
      if (!live || !code) return
      const ck = await nativeCall<ShareCheckReply>({ type: 'share.check', code })
      if (!live) return
      const ok = ck && ck.ok !== false ? ck : null
      setClip({ code, label: (ok?.label ?? '').trim(), state: clipStateOf(ck) })
    })()
    return () => { live = false }
  }, [phone])

  // 算力链接的落点只有一处：既有待兑换队列（lib/shareCode 的 stashPendingCode）+ 壳那份暂存，绝不另起第二套状态
  const keepCompute = (code: string, text?: string) => {
    if (phone) return // 手机不消费、不暂存（只提示回电脑）
    if (text) rememberFrom(text)
    savePendingCode(code)
    setChosenCode(code)
  }
  /** 复制算力链接给装好的 Familiar 用（D2）：成功说清「装好自动接上」；失败就把链接原样摆出来让用户手动复制，
   *  绝不能吞掉失败还报成功——剪贴板受限时那是唯一的跨域续接手段 */
  const copyForApp = (text: string, okMsg: string) => {
    copyNow(text).then(() => { setManual(''); toast(okMsg, { ms: 6000 }) })
      .catch(() => { setManual(text); toast(t('没能自动复制算力链接。长按或选中下面这条复制下来。'), { tone: 'bad', ms: 8000 }) })
  }
  /** 弹窗里「在这台电脑上装 Familiar 并接上」：本机装得上就直接开始装（autoStart），浏览器里先把算力链接写进剪贴板再开下载页（D2） */
  const installWithCompute = (m: EntryMisuse) => {
    setMisuse(null)
    if (phone) return // 兜底：手机这条路根本不该走到这里
    if (m.kind === 'share') keepCompute(m.code, m.text)
    if (installsHere) { setStartHere(n => n + 1); return }
    const text = m.kind === 'share' ? m.text : ''
    // 先发起复制（同步 execCommand 路径，还在这次点击的激活里），再开下载页；失败由 copyForApp 落到手动复制
    if (text) copyForApp(text, t('算力链接已复制到剪贴板，装好 Familiar 后会自动接上。'))
    else toast(t('装好 Familiar 后，在 设置 › 模型 里填这个 API Key。'), { ms: 6000 })
    window.open(downloadHref(), '_blank')
  }
  /** 主按钮（浏览器）：这台电脑上还没有 Familiar —— 打开下载页；剪贴板有算力链接就顺手写进剪贴板让装好的 App 接上（D2） */
  const download = () => {
    if (installCode) copyForApp(installCode, t('算力链接已复制到剪贴板，装好 Familiar 后会自动接上。'))
    window.open(downloadHref(), '_blank')
  }
  /** 无效的算力链接不进欢迎卡主路径：只说清它不能用了，主按钮回到普通安装（P1 复审 3） */
  const compute = clip && clip.state !== 'invalid' ? clip : null
  const installCode = installComputeCode(chosenCode, clip)
  /** 手机上误粘算力链接 / API Key：只提示，不暂存、不复制、不触发安装（手机不消费算力） */
  const onMisuse = (m: EntryMisuse) => {
    if (!phone) { setNotice(''); setMisuse(m); return }
    setNotice(m.kind === 'share'
      ? t('这是算力链接，请在电脑上打开 Familiar 后再用。')
      : t('API Key 要等装好 Familiar 之后在 设置 › 模型 里填。'))
  }

  if (server) return <OwnMachineSetup onDone={onDone} onBack={() => setServer(false)} />
  const osName = offer.k === 'download' && offer.os === 'mac' ? t('Mac 版') : offer.k === 'download' && offer.os === 'windows' ? t('Windows 版') : ''
  /** 主按钮：剪贴板里已经有一条**能用**的算力链接就说清「装完自动接上」（D3）；知道是哪一档包就把版本写进按钮里 */
  const setupLabel = installCode ? t('在这台电脑上安装并自动接上算力')
    : osName ? `${t('将这台电脑设为我的 Agent Computer')}${t('（')}${osName}${t('）')}` : t('将这台电脑设为我的 Agent Computer')
  return (
    <main className="first-run entry-page">
      {onExit && (
        <button className="btn ghost sm" style={{ alignSelf: 'flex-start', marginBottom: 8 }} onClick={onExit}>
          <Icon name="back" size={16} />{t('返回')}
        </button>
      )}
      <h1 className="t-page-title">{t('设置你的 Agent Computer')}</h1>
      <p className="t-body" style={{ color: 'var(--text-secondary)', marginBottom: 20 }}>
        {/* P1 定稿文案（三端统一，随统一 Web 首屏一次生效；中/英逐字见 lib 里那张表与 i18n/en.ts） */}
        {t('Agent Computer 是 24 小时不间断为你服务的电脑，它帮你运行所有助手服务，并且替你管理各端的设备。')}
      </p>
      {!phone && !chosenCode && compute && (
        <div role="status" style={{ display: 'flex', gap: 8, alignItems: 'flex-start', padding: '10px 12px', marginBottom: 16,
          borderRadius: 10, background: 'var(--fill-secondary)', border: '1px solid var(--fill-divider)' }}>
          <Icon name="cpu" size={16} />
          <span style={{ display: 'grid', gap: 2 }}>
            <span className="t-body">{t('剪贴板里有一条算力链接（{0}）', shortCode(compute.code))}</span>
            <span className="t-caption" style={{ color: 'var(--text-secondary)' }}>{computeWelcomeLine(compute)}</span>
          </span>
        </div>
      )}
      {/* 通道明确说这条码不能用了：不亮欢迎卡、主按钮也不切「自动接上算力」（P1 复审 3） */}
      {!phone && !chosenCode && clip?.state === 'invalid' && (
        <p className="t-caption" role="status" style={{ color: 'var(--text-secondary)', marginBottom: 16 }}>
          {computeWelcomeLine(clip)}
        </p>
      )}
      <div className="entry-actions" style={{ marginBottom: 20 }}>
        {phone
          ? <ScanJoin onDone={onDone} onNeedPaste={() => setPasteOpen(true)} />
          : installsHere
            ? <RunHere autoStart={startHere} computeCode={installCode} />
            : offer.k === 'none' ? null : offer.k === 'linux'
              ? (
                <button ref={serverButton} className="btn block primary" onClick={() => setServer(true)}>
                  <Icon name="code" />{t('部署到远程 / 云端主机')}
                </button>
              )
              : (
                <button className="btn block primary" onClick={download}>
                  <Icon name="monitor" size={16} />
                  {setupLabel}
                </button>
              )}
        {phone
          ? (pasteOpen
              ? <JoinBox autoFocus onDone={onDone} onMisuse={onMisuse} />
              : <button className="btn ghost sm" style={{ alignSelf: 'flex-start' }} onClick={() => setPasteOpen(true)}><Icon name="link" size={16} />{t('粘贴加入链接')}</button>)
          : (joinOpen
              ? <JoinBox onDone={onDone} onMisuse={onMisuse} />
              : <button className={offer.k === 'none' ? 'btn block primary' : 'btn block'} onClick={() => setJoinOpen(true)}>{t('连接我已有的 Agent Computer')}</button>)}
        {phone && notice && <p className="t-body" role="status" style={{ color: 'var(--text-secondary)', margin: 0 }}>{notice}</p>}
      </div>
      {/* 复制失败：把算力链接原样摆出来（长按 / 选中即可复制）——这是跨 origin 续接的唯一手段，不能只吞掉 */}
      {manual && (
        <div style={{ display: 'grid', gap: 4, padding: '10px 12px', marginBottom: 16, borderRadius: 10,
          background: 'var(--fill-secondary)', border: '1px solid var(--fill-divider)' }}>
          <span className="t-caption" style={{ color: 'var(--text-secondary)' }}>{t('把这条算力链接复制下来，装好 Familiar 后在它的首屏粘贴：')}</span>
          <code style={{ userSelect: 'all', wordBreak: 'break-all' }}>{manual}</code>
        </div>
      )}
      {!phone && !installsHere && offer.k === 'linux' && (
        <p className="t-caption" style={{ color: 'var(--text-secondary)', marginBottom: 12 }}>
          {t('这台电脑只能用作 Agent Computer：点上面的「部署到远程 / 云端主机」拿安装命令。')}
        </p>
      )}
      {/* 没有自己的机器、也不想租服务器：站点上的「买一台云主机」页（site/public/hosting.html，三端同一个地址） */}
      {offer.k !== 'linux' && (
        <button ref={serverButton} className="btn ghost sm" style={{ alignSelf: 'flex-start' }} onClick={() => setServer(true)}>{t('部署到远程 / 云端主机')} ›</button>
      )}
      <details className="entry-hint">
        <summary>{phone && !pasteOpen ? t('在哪里找到二维码？') : t('在哪里获取加入链接？')}<Icon name="expand" size={16} /></summary>
        <p className="t-caption">{phone && !pasteOpen
          ? t('在电脑的 Familiar 里打开 设置 › 设备 › 添加手机或电脑，屏幕上会出一个二维码。')
          : joinHelp(joinOpen || pasteOpen)}</p>
      </details>
      {misuse && (
        <Dialog title={misuse.kind === 'share' ? t('这是一条算力链接') : t('这是一个 API Key')} onClose={() => setMisuse(null)}>
          <p className="t-body">
            {misuse.kind === 'share'
              ? t('这个入口只能填加入链接。要使用算力链接，请先点击「将这台电脑设为我的 Agent Computer」完成本机配置，再使用这条算力链接。')
              : t('API Key 要等 Familiar 装好之后再填（设置 › 模型）。先把 Familiar 装到这台电脑上，再回来填它。')}
          </p>
          <div className="row wrap dev-actions">
            <button className="btn" onClick={() => setMisuse(null)}>{t('取消')}</button>
            <button className="btn primary" style={{ whiteSpace: 'normal' }} onClick={() => installWithCompute(misuse)}>
              {misuse.kind === 'share' ? t('将这台电脑设为我的 Agent Computer') : t('在这台电脑上装 Familiar')}
            </button>
          </div>
        </Dialog>
      )}
    </main>
  )
}
