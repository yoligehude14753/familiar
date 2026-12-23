// 通知授权跟随本机。称呼（名字）、产出偏好和忙时发送行为由 Core 保存。
import { useEffect, useState, type KeyboardEvent } from 'react'
import { Icon } from '../components/Icon'
import { NamingSettings } from '../components/Naming'
import { RadioMark, Switch, toast } from '../components/ui'
import { useConn, useCore, useEvents } from '../lib/core'
import { router } from '../lib/router'
import { isNative, isWindowsShell } from '../lib/bridge'
import { t } from '../lib/i18n'
import { useModule } from '../lib/modules'
import { busySendLabel, type BusySend } from '../lib/steer'
import { authState, authStateSync, openSystemSettings, requestAuth, useNotifyPrefs, notifyPrefs, type AuthState } from '../lib/notifyPrefs'

/** 组内只保留一个 Tab 停靠点，方向键选择相邻项。 */
function moveRadio(e: KeyboardEvent<HTMLDivElement>) {
  const delta = e.key === 'ArrowDown' || e.key === 'ArrowRight' ? 1 : e.key === 'ArrowUp' || e.key === 'ArrowLeft' ? -1 : 0
  if (!delta) return
  const radios = [...e.currentTarget.querySelectorAll<HTMLButtonElement>('button[role=radio]:not(:disabled)')]
  const i = radios.indexOf(e.target as HTMLButtonElement)
  if (i < 0) return
  e.preventDefault()
  const next = radios[(i + delta + radios.length) % radios.length]
  next.focus()
  next.click()
}

function Head({ title }: { title: string }) {
  return (
    <div className="cn-head">
      <button className="set-back" aria-label={t('返回')} title={t('返回')} onClick={() => router.back({ page: 'settings' })}><Icon name="back" /></button>
      <h1 className="t-card-title">{title}</h1>
      <span aria-hidden />
    </div>
  )
}

export function Notifications() {
  const prefs = useNotifyPrefs()
  const [auth, setAuth] = useState<AuthState | null>(authStateSync)
  useEffect(() => {
    let alive = true
    const check = () => authState().then((a) => alive && setAuth(a))
    check()
    // 去系统设置改完回来时重查
    const f = () => document.visibilityState === 'visible' && check()
    document.addEventListener('visibilitychange', f); window.addEventListener('focus', f)
    return () => { alive = false; document.removeEventListener('visibilitychange', f); window.removeEventListener('focus', f) }
  }, [])
  // 授权还没查回来（只有 macOS 壳会这样）时先按本机偏好显示，不先灰一下再跳
  const granted = auth === 'granted' || auth == null
  const master = prefs.enabled && granted
  const toggleMaster = async (v: boolean) => {
    if (!v) { notifyPrefs.set({ enabled: false }); return }
    if (auth === 'default' || auth === 'request_failed') {
      const a = await requestAuth(); setAuth(a)
      if (a !== 'granted') return
    }
    notifyPrefs.set({ enabled: true })
  }
  const retry = async () => { const a = await requestAuth(); setAuth(a); if (a === 'granted') notifyPrefs.set({ enabled: true }) }
  // 从没申请 / 申请了系统没弹框 / 你拒绝了 / 已允许 分开说（M22）
  const note = auth === 'system_denied' ? t('你之前没有允许 Familiar 发通知。到 系统设置 › 通知 › Familiar 里打开。')
    : auth === 'request_failed' ? t('系统没有弹出允许通知的询问，Familiar 现在发不出通知。把 Familiar 放进「应用程序」文件夹，重新打开后再试一次。')
    : auth === 'default' ? t('还没向系统申请过通知权限。打开开关时，系统会问你是否允许。')
    : auth === 'denied' ? t('浏览器阻止了这个网站的通知，请在浏览器的网站设置里允许')
    : auth === 'insecure' ? t('用 http 地址打开时浏览器不给通知，换成 https 地址打开 Familiar 就能开启')
    : auth === 'unsupported' ? t('当前浏览器或访问地址不支持通知')
    : null
  const label = t('允许通知')
  return (
    <div className="page-inner settings cn sna-notify">
      <Head title={t('通知')} />
      <div className="list-rows sq set-group">
        <div className="set-row sna-row">
          <Icon name="bell" size={20} />
          <span className="grow"><span className="t-body">{label}</span>{note && <span className="t-caption sna-desc">{note}</span>}</span>
          {auth === 'system_denied'
            ? <button className="cn-link sna-link" onClick={openSystemSettings}>{t('去开启')}</button>
            : auth === 'request_failed'
            ? <button className="cn-link sna-link" onClick={retry}>{t('再试一次')}</button>
            : <Switch on={master} label={label} disabled={auth === 'denied' || auth === 'unsupported' || auth === 'insecure'} onChange={toggleMaster} />}
        </div>
      </div>
      {master && <p className="t-caption sna-foot">{isWindowsShell() ? t('退出 Familiar 后就收不到通知了。') : isNative() ? t('只对这台设备生效。') : t('通知要这个网页开着才能收到，关掉网页后就收不到了。')}</p>}
      <PushLevel />
      {/* 主动消息（频率、安静时段、话题）是设置根页「后台与主动」组里单独一行（lib/settingsRows.ts），这页只管推到系统通知的事 */}
    </div>
  )
}

type PushLevelKey = 'all' | 'blocked' | 'off'
const PUSH_LEVELS: { key: PushLevelKey; label: string }[] = [
  { key: 'all', label: t('待办、提醒和重要消息') },
  { key: 'blocked', label: t('仅待处理事项') },
  { key: 'off', label: t('仅在应用内查看') },
]

/** 推到系统通知的事（docs/design/push.md）：Core 统一判定，所有设备共用；其余（做完的结果、动态、后台进展）一律只在 Familiar 里 */
function PushLevel() {
  const c = useCore()
  const conn = useConn()
  const online = conn.state === 'connected' || conn.state === 'local'
  const [level, setLevel] = useState<string | null>(null)
  useEffect(() => {
    if (!online) return
    c.request<{ level: string }>('push.settings', {}).then((s) => setLevel(s.level), () => setLevel(null))
  }, [c, online])
  useEvents(['push.settings.updated'], (e) => { const l = (e.payload as { level?: string } | undefined)?.level; if (l) setLevel(l) })
  if (level == null) return null
  const pick = (k: PushLevelKey) => {
    const prev = level
    setLevel(k)
    c.request<{ level: string }>('push.settings.update', { level: k }).then((s) => setLevel(s.level), () => { setLevel(prev); toast(t('没改成，稍后再试')) })
  }
  return <>
    <h2 className="t-section">{t('通知范围')}</h2>
    <div className="list-rows sq set-group" role="radiogroup" onKeyDown={moveRadio} aria-label={t('通知范围')}>
      {PUSH_LEVELS.map((o) => (
        <button key={o.key} type="button" role="radio" aria-checked={level === o.key} tabIndex={level === o.key ? 0 : -1} className="set-row sna-row" onClick={() => pick(o.key)}>
          <RadioMark on={level === o.key} />
          <span className="grow t-body">{o.label}</span>
        </button>
      ))}
    </div>
    <p className="t-caption sna-foot">{t('所有设备共用')}</p>
  </>
}

type OutputKey = 'cards' | 'documents'
interface OutputPrefs { pref: OutputKey; feed_sync: boolean }
const OUTPUT_PREFS: { key: OutputKey; label: string }[] = [
  { key: 'cards', label: t('长报告用网页') },
  { key: 'documents', label: t('长报告用 Word') },
]

/** 产出偏好（docs/design/output-format.md）：Familiar 做出来的结果默认长什么样，存在主机上、所有设备共用；点名要的格式照做 */
function OutputPref() {
  const c = useCore()
  const conn = useConn()
  const feedOn = useModule('feed')
  const online = conn.state === 'connected' || conn.state === 'local'
  const [s, setS] = useState<OutputPrefs | null>(null)
  useEffect(() => {
    if (!online) return
    c.request<OutputPrefs>('output.prefs.get', {}).then(setS, () => setS(null))
  }, [c, online])
  useEvents(['output.prefs.updated'], (e) => { const v = e.payload as OutputPrefs | undefined; if (v?.pref) setS(v) })
  if (s == null) return null
  const save = (patch: Partial<OutputPrefs>) => {
    const prev = s
    setS({ ...s, ...patch })
    c.request<OutputPrefs>('output.prefs.set', patch).then(setS, () => { setS(prev); toast(t('没改成，稍后再试')) })
  }
  const syncLabel = t('将结果同步到动态')
  return <>
    <h2 className="t-section">{t('产出偏好')}</h2>
    <div className="list-rows sq set-group" role="radiogroup" onKeyDown={moveRadio} aria-label={t('产出偏好')}>
      {OUTPUT_PREFS.map((o) => (
        <button key={o.key} type="button" role="radio" aria-checked={s.pref === o.key} tabIndex={s.pref === o.key ? 0 : -1} className="set-row sna-row" onClick={() => save({ pref: o.key })}>
          <RadioMark on={s.pref === o.key} />
          <span className="grow t-body">{o.label}</span>
        </button>
      ))}
    </div>
    <p className="t-caption sna-foot">{t('简短内容仍用卡片。所有设备共用。')}</p>
    {feedOn && <>
      <div className="list-rows sq set-group">
        <div className="set-row sna-row">
          <Icon name="feed" size={20} />
          <span className="grow t-body">{syncLabel}</span>
          <Switch on={s.feed_sync} label={syncLabel} onChange={(v) => save({ feed_sync: v })} />
        </div>
      </div>
    </>}
  </>
}

const BUSY_SENDS: BusySend[] = ['queue', 'steer']

/** 回复过程中再发消息（CONTRACT reply.prefs.get / update）：排队 = 排在这一轮后面；插入 = 下一步之前交给这一轮。存在主机上、所有设备共用 */
function BusySendPref() {
  const c = useCore()
  const conn = useConn()
  const online = conn.state === 'connected' || conn.state === 'local'
  const [v, setV] = useState<BusySend | null>(null)
  useEffect(() => {
    if (!online) return
    c.request<{ busy_send?: string }>('reply.prefs.get', {}).then((r) => setV(r?.busy_send === 'steer' ? 'steer' : 'queue'), () => setV(null))
  }, [c, online])
  if (v == null) return null
  const pick = (k: BusySend) => {
    const prev = v
    setV(k)
    c.request<{ busy_send?: string }>('reply.prefs.update', { busy_send: k }).then((r) => setV(r?.busy_send === 'steer' ? 'steer' : 'queue'), () => { setV(prev); toast(t('没改成，稍后再试')) })
  }
  return <>
    <h2 className="t-section">{t('回复过程中再发消息')}</h2>
    <div className="list-rows sq set-group" role="radiogroup" onKeyDown={moveRadio} aria-label={t('回复过程中再发消息')}>
      {BUSY_SENDS.map((k) => (
        <button key={k} type="button" role="radio" aria-checked={v === k} tabIndex={v === k ? 0 : -1} className="set-row sna-row" onClick={() => pick(k)}>
          <RadioMark on={v === k} />
          <span className="grow"><span className="t-body">{busySendLabel(k)}</span></span>
        </button>
      ))}
    </div>
  </>
}

export function ReplyPreferences() {
  return (
    <div className="page-inner settings cn">
      <Head title={t('称呼与回复偏好')} />
      <h2 className="t-section">{t('称呼')}</h2>
      <NamingSettings />
      <OutputPref />
      <BusySendPref />
    </div>
  )
}
