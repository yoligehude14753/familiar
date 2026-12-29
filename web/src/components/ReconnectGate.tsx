// 「接上这台 Familiar」的唯一整屏门（原「这是一台私人的 Familiar」页 + 6 位确认码页统一收口到这里）：
//   公网陌生人从 https://…/h/<host_id> 打开、这台设备被移除、H5 的 localStorage 和 cookie 都清光了——三种情况看到的都是这一页。
// 只有两条出路，都跟口令无关（口令 / 恢复码 / 6 位跨设备确认已物理删除）：
//   - 在已登录的设备上生成一条加入链接（设置 › 设备 › 添加手机或电脑，或终端 pam pair），把 familiar://join#… / https://…#join=… 粘贴进来；
//   - 自己没有 Familiar：去下载页装一个（下载站地址连不到谁的 Familiar，这里直说）。
// 加入本身交给 lib/joinController.ts（两阶段探路 + 单路兑换、终态码各说各的），成功后直接进主界面。
// P1-10：地址栏带来的 #join=（main.tsx 的 hashJoin）失败时，JoinError 原样透传到这里——过期 / 已用 / 设备标识冲突（给换标识重试）/
//   线路全部不可达（逐条列出每条入口探到了哪一步），而不是甩一个没有上下文的重连页。
import { useState } from 'react'
import { SessionSaveError, type StoredSession } from '../lib/bridge'
import { useJoinController } from '../lib/joinController'
import { JoinError, PROBE_FAILED, NOT_TRIED, findJoinLink, joinTried, parseJoinLink, relayRoute, type JoinTried } from '../lib/join'
import { parseEntryInput } from '../lib/engineSetup'
import { deviceIdOwnedByShell, forgetDeviceId } from '../lib/ownMachine'
import { downloadUrl, joinLinkTtlText } from '../lib/installHint'
import { lang, t } from '../lib/i18n'
import { PageState } from './ui'
import { Icon } from './Icon'
import { goOtherEntry } from './OtherEntry'

/** 「换一个设备标识重试」：壳里 node_id 归原生管，web 换了也没用，那种情况不摆这个按钮（同 FirstOpen） */
const canRotateDeviceId = () => !deviceIdOwnedByShell()

/** 加入失败的一句话：终态码各说各的，只有真·连不上才让人再试网络 */
export function reconnectFailText(e: unknown): string {
  if (e instanceof SessionSaveError) return e.message
  const code = e instanceof JoinError ? e.code : null
  if (code === 'node_taken') return canRotateDeviceId() ? t('这台设备已有登录记录。') : t('这台设备已登录。请在已登录的 Familiar 中打开「设置 › 设备」核对。')
  if (code === 'device_removed') return t('这台设备已经被那台 Familiar 移除了。请在那台 Familiar 上重新生成一条加入链接（设置 › 设备 › 添加手机或电脑），再粘贴进来。')
  if (code === 'client_too_old') return t('这个 App 版本太旧，连不上现在的 Familiar。先把 App 升级到最新版，再重新加入。')
  if (code === 'wrong_core') return t('这台设备已经加入了另一台 Familiar（一台设备只能加入一台）。先在那一台上移除它，或者换一台设备加入这一台。')
  if (code === 'rejected') return t('这个加入链接已经过期，或已经被用掉了（有效期最长 {0}、只能用一次），请在已登录的设备上重新生成一个。', joinLinkTtlText())
  return t('没连上。请重试，或在已登录的设备上重新复制加入链接。')
}

/** 线路类型和主机足以区分入口。路径里的主机编号、查询串和凭证不显示。 */
function routeLabel(r: JoinTried) {
  const name = relayRoute(r) ? t('远程连接') : r.kind === 'lan' ? t('同一网络直连')
    : r.kind === 'public' ? t('经互联网') : r.kind === 'tailscale' ? t('经 Tailscale') : r.kind === 'local' ? t('本机') : ''
  let host = ''
  try { host = new URL(r.url).host } catch { /* 地址无效时仅展示线路名 */ }
  return [name, host].filter(Boolean).join(' · ') || t('其他连接方式')
}

/** 一条线路的失败原因 → 一句人话 */
export function triedReasonText(reason: string): string {
  if (reason === PROBE_FAILED) return t('探测不通（这段时间没有任何回应）')
  if (reason === NOT_TRIED) return t('没有轮到它试')
  if (reason === 'unreachable') return t('连不上')
  if (reason === 'rejected') return t('被拒')
  if (reason === 'node_taken') return t('设备标识被占着')
  if (reason === 'device_removed') return t('这台设备已被移除')
  if (reason === 'client_too_old') return t('App 版本太旧')
  if (reason === 'wrong_core') return t('连到了另一台 Familiar')
  return t('连接失败，请稍后重试。')
}

/** 「全部不可达」时的逐条诊断（P1-10）：一条入口一行，告诉用户到底是哪条、卡在哪一步 */
export function JoinDiagnostics({ error }: { error: unknown }) {
  const tried: JoinTried[] = joinTried(error)
  if (!tried.length) return null
  return (
    <details className="reconnect-diag">
      <summary>{t('详情')}<Icon name="expand" size={16} /></summary>
      <ul className="t-caption reconnect-diag-list">
        {tried.map((r) => <li key={r.url}>{routeLabel(r)}{t('：')}{triedReasonText(r.reason)}</li>)}
      </ul>
      {error instanceof JoinError && error.code === 'unreachable' && <p className="t-caption reconnect-diag-hint">{t('请将两台设备连到同一个 Wi-Fi，或检查远程连接。')}</p>}
    </details>
  )
}

/** 粘贴框 + 加入：加入链接（深链 / https 两种写法都认）直接加入；别的文字说清楚要的是加入链接。
 *  initial：地址栏带来的 #join= 已经试过一次并失败——把那条链接和它的 JoinError 带进来，框里预填、原因直接显示、
 *  node_taken 时给「换一个设备标识重试」。 */
export function JoinLinkBox({ onDone, autoFocus, initial }: { onDone: (s: StoredSession) => void; autoFocus?: boolean; initial?: { link: string; error: unknown } }) {
  const [text, setText] = useState(initial?.link ?? '')
  const [note, setNote] = useState('')
  const [err, setErr] = useState<unknown>(initial?.error ?? null)
  const [retry, setRetry] = useState(initial && initial.error instanceof JoinError && initial.error.code === 'node_taken' && canRotateDeviceId() ? initial.link : '')
  const { controller, joining } = useJoinController((outcome) => {
    if (outcome.kind === 'done') { setErr(null); setNote(''); onDone(outcome.session); return }
    setErr(outcome.error)
    setRetry(outcome.error instanceof JoinError && outcome.error.code === 'node_taken' && canRotateDeviceId() ? outcome.link : '')
  })
  const submit = () => {
    const p = parseEntryInput(text)
    const link = p.kind === 'join' ? p.link : findJoinLink(text)
    if (!link || !parseJoinLink(link)) { setErr(null); setNote(!text.trim() ? t('请粘贴加入链接') : t('粘贴的内容里没找到加入链接。请回到已登录的设备，重新复制一次加入链接。')); return }
    setErr(null); setRetry('')
    setNote(controller.request(link) ? t('正在加入…') : t('正在加入，请稍候…'))
  }
  /** node_taken：把本机设备标识换掉，再拿同一条链接加入一次（Core 那边旧标识还占着） */
  const rotate = () => {
    forgetDeviceId()
    setErr(null)
    if (controller.request(retry)) { setNote(t('正在加入…')); setRetry('') }
  }
  return (
    <div className="reconnect-box">
      <input className="form-input reconnect-input" style={{ width: '100%', boxSizing: 'border-box' }}
        placeholder={t('粘贴加入链接')} aria-label={t('粘贴加入链接')} value={text} disabled={joining} autoFocus={autoFocus}
        autoComplete="off" autoCapitalize="none" autoCorrect="off" spellCheck={false}
        onChange={(e) => { setText(e.target.value); setNote(''); setErr(null); setRetry('') }} onKeyDown={(e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) void submit() }} />
      <button className="btn primary page-state-btn" disabled={joining || !text.trim()} onClick={() => void submit()}>{joining ? t('加入中…') : t('用链接加入')}</button>
      {retry && <button className="btn page-state-btn" disabled={joining} onClick={rotate}>{t('换一个设备标识重试')}</button>}
      {(err || note) && <p className={joining ? 't-caption' : 't-caption private-familiar-err'} style={{ textWrap: 'balance' }} role="status">{err ? reconnectFailText(err) : note}</p>}
      <JoinDiagnostics error={err} />
    </div>
  )
}

/** 整屏门：一句话说清这是什么、粘贴框、去下载页。没有「申请登录」这类按钮——那套（6 位确认）已经删了。
 *  failed：从 main.tsx 的 #join= 兑换带过来的失败（链接 + JoinError），有就在框上方把原因和逐条诊断说到这里。 */
export function ReconnectGate({ onDone, failed, removed = false }: { onDone: (s: StoredSession) => void; failed?: { link: string; error: unknown } | null; removed?: boolean }) {
  const wasRemoved = removed || (failed?.error instanceof JoinError && failed.error.code === 'device_removed')
  return (
    <PageState fill="screen" kind="info" alert={wasRemoved} graceMs={0}
      title={wasRemoved ? t('这台设备已被移除') : failed ? t('未能加入 Familiar') : t('接上这台 Familiar')}>
      <JoinLinkBox onDone={onDone} autoFocus initial={failed ?? undefined} />
      <p className="t-caption private-familiar-note">{t('这条加入链接只能使用一次。')}</p>
      <div className="reconnect-actions">
        <button className="btn ghost" onClick={goOtherEntry}>{t('其他连接方式')}</button>
        <a className="btn ghost" href={downloadUrl(lang)} target="_blank" rel="noreferrer">{t('去下载页')}<Icon name="ext" size={16} /></a>
      </div>
    </PageState>
  )
}
