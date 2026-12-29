// 设置 › 设备 的登录安全：「退出登录」「退出所有其他设备」两行和「登录记录」（auth.events.list）。
// - 退出登录：auth.logout 作废这台设备的令牌，设备仍留在名册；页面丢掉本地会话后重新载入（本机免登录的照旧自动回来，别的设备要加入链接）
// - 退出所有其他设备：auth.logout_others，除这台外所有令牌作废，名册不动；壳内先做一次系统验证（verify: { device: true }），
//   网页没有系统验证就直接发——口令已经删了，没有「输现在的登录口令」这一步
// 纯逻辑在 lib/loginEvents.ts，单测见 web/test/loginEvents.test.ts
import { useRef, useState } from 'react'
import { useCore, useQuery } from '../lib/core'
import { clearWebSessionStorageForLogout, deviceVerify, hasDeviceVerify, signOutLocal } from '../lib/bridge'
import { bootClear } from '../lib/bootCache'
import { stopBootSaves } from '../lib/chat'
import { stamp } from '../lib/format'
import { secondsForRepeatedMinutes } from '../lib/devices'
import { eventText, visibleEvents, type EventsList } from '../lib/loginEvents'
import { Dialog, toast } from './ui'
import { Icon } from './Icon'
import { t } from '../lib/i18n'

/** 本设备下面两行：退出登录、退出所有其他设备（没有其他设备时第二行不显示） */
export function LogoutRows({ othersCount }: { othersCount: number }) {
  const [out, setOut] = useState(false)
  const [others, setOthers] = useState(false)
  return (
    <>
      <div className="list-rows sq set-group">
        <button className="set-row pp-row" onClick={() => setOut(true)}>
          <span className="grow t-body">{t('退出登录')}</span>
          <span className="set-chev"><Icon name="chev" /></span>
        </button>
        {othersCount > 0 && (
          <button className="set-row pp-row" onClick={() => setOthers(true)}>
            <span className="grow t-body">{t('退出所有其他设备')}</span>
            <span className="set-chev"><Icon name="chev" /></span>
          </button>
        )}
      </div>
      {out && <LogoutDialog onClose={() => setOut(false)} />}
      {others && <LogoutOthersDialog onClose={() => setOthers(false)} />}
    </>
  )
}

function LogoutDialog({ onClose }: { onClose: () => void }) {
  const c = useCore()
  const loggedOut = useRef(false)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const go = async () => {
    setBusy(true); setErr(null)
    try {
      // 退出成功后 auth.logout 只发一次：本机 / 原生清理失败时重试只重做清理，不再重复请求（令牌已作废）。
      if (!loggedOut.current) await c.request('auth.logout', {})
      loggedOut.current = true
      // 立即停掉旧连接，避免等待原生 session.clear 期间它重连 + 自动登录；同时取消 / 禁止聊天首屏缓存的延迟写回。
      c.stop()
      stopBootSaves()
      clearWebSessionStorageForLogout()
      bootClear()
      await signOutLocal()
      // 原生 session.clear 确认成功后再清一次（等待期间可能又有缓存写回），然后才 reload。
      bootClear()
      location.reload()
    } catch {
      setBusy(false)
      setErr(loggedOut.current ? t('本机清理没有完成，再试一次') : t('没退出成功，再试一次'))
    }
  }
  return (
    <Dialog title={t('退出登录')} onClose={() => !busy && onClose()}>
      {err && <p className="t-caption pp-err" role="alert">{err}</p>}
      <div className="row dev-actions">
        <button className="btn" onClick={onClose} disabled={busy}>{t('取消')}</button>
        <button className="btn danger" aria-busy={busy} onClick={() => void go()} disabled={busy}>{t('退出登录')}</button>
      </div>
    </Dialog>
  )
}

/** 退出所有其他设备：口令验证已经删掉，只剩壳内的系统验证（verify: { device: true }）；网页直接发 */
function LogoutOthersDialog({ onClose }: { onClose: () => void }) {
  const c = useCore()
  const native = hasDeviceVerify()
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const go = async () => {
    setBusy(true); setErr(null)
    try {
      let verify: Record<string, unknown> | undefined
      if (native) {
        const r = await deviceVerify().catch(() => null)
        if (!r?.ok) { setBusy(false); return } // 系统验证取消了：留在这里
        verify = { device: true }
      }
      await c.request('auth.logout_others', verify ? { verify } : {})
      toast(t('其他设备已退出登录'), { tone: 'ok' })
      onClose()
    } catch { setErr(t('没做成，再试一次')) } finally { setBusy(false) }
  }
  return (
    <Dialog title={t('退出所有其他设备')} onClose={() => !busy && onClose()}>
      <div className="pp-form">
        <p className="t-body">{t('除这台以外，其他设备都要重新登录。要再进来，得在已经用着的设备上生成一条加入链接。')}</p>
        {err && <p className="t-caption pp-err" role="alert">{err}</p>}
      </div>
      <div className="row dev-actions">
        <button className="btn" onClick={onClose} disabled={busy}>{t('取消')}</button>
        <button className="btn danger" aria-busy={busy} onClick={() => void go()} disabled={busy}>{t('退出其他设备')}</button>
      </div>
    </Dialog>
  )
}

/** 「登录记录」：最近的登录事件（谁 / 什么设备 / 什么路径 / 何时）；老 Core 没有 auth.events.list 时整块不显示 */
export function LoginEvents() {
  const q = useQuery<EventsList>('auth.events.list', { limit: 30 }, ['security.notice', 'devices.updated'])
  const [all, setAll] = useState(false)
  if (!q.data) return null
  const list = visibleEvents(q.data.events)
  const shown = all ? list : list.slice(0, 5)
  const seconds = secondsForRepeatedMinutes(shown.map((e) => e.at))
  return (
    <>
      <h2 className="t-section">{t('登录记录')}</h2>
      <div className="list-rows sq set-group sec-events">
        {shown.length ? shown.map((e, i) => (
          <div key={e.id} className="sec-event">
            <span className="t-body">{eventText(e)}</span>
            <span className="t-caption sec-event-time">{stamp(e.at)}{seconds[i]}</span>
          </div>
        )) : <div className="set-row dev-none t-body">{t('还没有记录')}</div>}
      </div>
      {list.length > 5 && <button className="btn ghost sm" aria-expanded={all} onClick={() => setAll(!all)}>{all ? t('收起') : t('更多（{0}）', list.length - 5)}<span style={{ display: 'inline-flex', transform: all ? 'rotate(180deg)' : undefined }}><Icon name="expand" size={16} /></span></button>}
    </>
  )
}
