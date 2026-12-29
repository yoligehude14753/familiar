// 这台设备加入的不是现在连上的这台 Familiar（docs/design/one-core-per-user.md §3.3）：整屏停住，由用户选，不自动换、不自动重试。
// 固定控件文本，不加解释 / 隐私文案（产品规则）。「继续用原来的 Familiar」= 这条地址不再连、回到原来那台；「换到这个 Familiar」= 重新登录到这条地址，之后绑到它。
// WP-2（修 D7）：清盘重装那台 `1` 之后，原来的设备撞上 wrong_core 就只剩死路——这里补一条一键脱困：
// 「扫码 / 粘贴新加入链接」→ 配对成功后会话已经存好（lib/join），整页重开即可接上新主机。
// P1 复审 4：扫码与粘贴**共用同一个 JoinController 与同一份失败状态**——两个 controller 时，扫码还在兑换、旁边的粘贴框能再发一次，
// 两次都走 joinWithLink 存会话 + 算力码（后到的覆盖先到的），同一条一次性令牌重放还会让对方 Core 作废上一对。
// 失败也不再把界面清空：取景层关掉，失败原因（JoinError 逐条线路诊断）与 node_taken 的「换一个设备标识重试」都留在这一页。
// 不引入旧版审批路径（那套已经物理删除）。
import { Suspense, lazy, useState } from 'react'
import { PageState, toast } from './ui'
import { isRelay, type CoreClient } from '../lib/client'
import { t } from '../lib/i18n'
import { JoinError, parseJoinLink } from '../lib/join'
import { useJoinController } from '../lib/joinController'
import { parseEntryInput } from '../lib/engineSetup'
import { deviceIdOwnedByShell, forgetDeviceId } from '../lib/ownMachine'
import { JoinDiagnostics, reconnectFailText } from '../components/ReconnectGate'
// 扫码取景层按需加载（带 jsQR，≈46 KB gz）：只有真要扫码时才拉
const QrLiveScan = lazy(() => import('./QrLiveScan').then((m) => ({ default: m.QrLiveScan })))

/** 「换一个设备标识重试」：壳里 node_id 归原生管，web 换了也没用，那种情况不摆这个按钮（同 lib/join 的调用方） */
const canRotateDeviceId = () => !deviceIdOwnedByShell()

/** 脱困用的加入流程：一个 controller、一份失败状态，扫码与粘贴两个入口都经它发起。
 *  加入成功 → onJoined（Upper 层 reload 接上新主机）；失败 → 原因 + 逐条诊断 + 重试按钮留在这里，不清空。 */
function JoinFlow({ onJoined }: { onJoined: () => void }) {
  const [text, setText] = useState('')
  const [note, setNote] = useState('')
  const [err, setErr] = useState<unknown>(null)
  const [retry, setRetry] = useState('')
  const [scanning, setScanning] = useState(false)
  const { controller, joining } = useJoinController((outcome) => {
    if (outcome.kind === 'done') { setErr(null); setNote(''); setRetry(''); onJoined(); return }
    // 扫码失败也要把取景层关掉，但失败原因和重试入口留在这一页（以前取景层一关，连「扫码加入」都没了）
    setScanning(false)
    setErr(outcome.error)
    setNote(reconnectFailText(outcome.error))
    setRetry(outcome.error instanceof JoinError && outcome.error.code === 'node_taken' && canRotateDeviceId() ? outcome.link : '')
  })
  const submit = () => {
    const p = parseEntryInput(text)
    if (p.kind !== 'join') {
      setErr(null); setRetry('')
      setNote(!text.trim() ? t('请粘贴加入链接') : t('粘贴的内容里没找到加入链接。请回到已登录的设备，重新复制一次加入链接。'))
      return
    }
    if (!parseJoinLink(p.link)) { setErr(null); setNote(t('粘贴的内容里没找到加入链接。请回到已登录的设备，重新复制一次加入链接。')); return }
    setErr(null); setRetry('')
    setNote(controller.request(p.link) ? t('正在加入…') : t('正在加入，请稍候…')) // 已在加入 / 已成功：不静默、也不重复发起
  }
  /** node_taken：本机标识还占在对方 Core 上，换一个标识再拿同一条链接加入一次 */
  const rotate = () => {
    forgetDeviceId()
    setErr(null)
    if (controller.request(retry)) { setNote(t('正在加入…')); setRetry('') }
  }
  return (
    <div style={{ display: 'grid', gap: 8 }}>
      {scanning
        ? (
          <Suspense fallback={<p className="t-caption" role="status">{t('加载中…')}</p>}>
            <QrLiveScan controller={controller}
              onJoinStarted={() => { setScanning(false); setNote(t('正在连接那台 Familiar…')) }}
              onPasteManually={() => { setScanning(false); setNote(t('剪贴板里没有加入链接，请把电脑上「复制链接」的内容粘贴到下面。')) }}
              onClose={() => setScanning(false)} />
          </Suspense>
        )
        : <button className="btn page-state-btn ghost" disabled={joining} onClick={() => { setNote(''); setErr(null); setScanning(true) }}>{t('扫码加入')}</button>}
      <input className="form-input" style={{ width: '100%', boxSizing: 'border-box' }}
        placeholder={t('粘贴加入链接')} aria-label={t('粘贴加入链接')} value={text} disabled={joining}
        autoComplete="off" autoCapitalize="none" autoCorrect="off" spellCheck={false}
        onChange={(e) => { setText(e.target.value); setNote(''); setErr(null); setRetry('') }}
        onKeyDown={(e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) void submit() }} />
      <button className="btn primary page-state-btn" disabled={joining || !text.trim()} onClick={() => void submit()}>{joining ? t('加入中…') : t('用加入链接加入')}</button>
      {retry && <button className="btn page-state-btn" disabled={joining} onClick={rotate}>{t('换一个设备标识重试')}</button>}
      {note && <p className={err ? 't-caption private-familiar-err' : 't-caption'} role="status">{note}</p>}
      <JoinDiagnostics error={err} />
    </div>
  )
}

export function WrongCore({ client }: { client: CoreClient }) {
  const [busy, setBusy] = useState(false)
  /** 一键脱困面板（D7）：扫码 / 粘贴新加入链接，接上新装的那台 Familiar */
  const [join, setJoin] = useState(false)
  const url = (client.wrong?.url ?? client.connectedUrl ?? client.session?.base ?? '').replace(/\/$/, '')
  const canSwitch = !!url && !isRelay(url) // 中继地址只能走加密连接，没法在上面重新登录
  const swap = async () => {
    setBusy(true)
    try { await client.switchHere() } catch { toast(t('暂时连不上 Familiar，请稍后再试。'), { tone: 'bad' }) } finally { setBusy(false) }
  }
  /** 加入成功：lib/join 的 joinWithLink 已经把新会话存好了（saveSession）——整页重开就接到新主机上 */
  const joined = () => {
    toast(t('已经接上新的 Familiar，正在重开…'), { tone: 'ok' })
    setTimeout(() => location.reload(), 400)
  }
  if (join) {
    return (
      <PageState fill="screen" kind="info" alert graceMs={0} title={t('接上新的 Familiar')}>
        <p className="t-caption private-familiar-note">{t('在已经用着的那台手机上打开 设置 › 设备 › 添加手机或电脑，复制那条加入链接；也可以直接扫它显示的二维码。')}</p>
        <JoinFlow onJoined={joined} />
        <button className="btn page-state-btn ghost" onClick={() => setJoin(false)}>{t('取消')}</button>
      </PageState>
    )
  }
  return (
    <PageState fill="screen" kind="info" alert graceMs={0} title={t('要换到另一个 Familiar 吗？')}>
      <button className="btn page-state-btn" disabled={busy} onClick={() => client.keepBound()}>{t('继续用原来的 Familiar')}</button>
      {canSwitch && <button className="btn page-state-btn" disabled={busy} onClick={swap}>{t('换到这个 Familiar')}</button>}
      {/* D7：重装过那台主机（或者这台设备已经属于别的 Familiar）时，上面两条都不通——这里给出一条真能走完的路 */}
      <button className="btn page-state-btn ghost" disabled={busy} onClick={() => setJoin(true)}>{t('扫码 / 粘贴新加入链接')}</button>
    </PageState>
  )
}
