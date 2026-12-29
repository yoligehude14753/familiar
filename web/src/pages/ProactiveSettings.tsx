// 「主动消息」设置页（specs/proactive-ui.md §4，PU-01–PU-13；T-205 G57–G63）：总开关、什么算值得说（三个档）、安静时段、主动找你的事（四个还有出口的类别）、从哪些地方主动、你说过不要的事、暂时静音的类、在聊天里调整。
// 读写 Core proactive.settings / proactive.settings.update，事件 proactive.settings.updated 刷新；一改就存，乐观更新，失败回滚。
// 入口：设置根页「后台与主动」组的「主动消息」行，以及 管理 › 主动消息 详情页里的 ProactiveRow；路由 #/settings?p=proactive。
import './personal-settings.css'
import { useCallback, useEffect, useRef, useState } from 'react'
import { MAIN } from '../lib/chat'
import { CoreError } from '../lib/client'
import { go, useConn, useCore, useEvents } from '../lib/core'
import { router } from '../lib/router'
import { isIosShell } from '../lib/bridge'
import { Icon } from '../components/Icon'
import { Skeleton, toast } from '../components/ui'
import { Switch } from '../components/ui'
import { locale, t } from '../lib/i18n'
import { categoryLabel, categoryNote, categorySave, deliveredTodayNote, dontMeta, dontTitle, proactiveSummary, snoozeLabel, sourceLabel, SPEAK_UP, speakUpLabel, visibleCategories, visibleSources, withdrawnToast, type DontRow, type ProactiveSettingsData } from '../lib/proactiveText'
import { useSettingsDirectory } from '../lib/hover'

const PREFILL = t('我想调整你主动找我的方式：')

/** 读设置；Core 太旧（没有这个方法）时 unsupported=true，入口行不显示 */
function useProactive() {
  const c = useCore()
  const conn = useConn()
  const online = conn.state === 'connected' || conn.state === 'local'
  const [data, setData] = useState<ProactiveSettingsData | null>(null)
  const [state, setState] = useState<'loading' | 'ok' | 'error' | 'unsupported'>('loading') // 没连上且没读到过：页面按 online=false 显示离线态（PU-10），不停在骨架
  const load = useCallback(() => {
    setState((s) => (s === 'ok' ? s : 'loading'))
    return c.request<ProactiveSettingsData>('proactive.settings', {})
      .then((d) => { setData(d); setState('ok') })
      .catch((e) => setState(e instanceof CoreError && e.code === 'unknown_method' ? 'unsupported' : 'error'))
  }, [c])
  useEffect(() => { if (online) load() }, [online, load])
  useEvents(['proactive.settings.updated'], (e) => { if (e.payload) { setData(e.payload as ProactiveSettingsData); setState('ok') } })
  return { data, setData, state, load, online }
}

/** 设置 › 通知 里的「主动消息」行：图标 + 名称 + 右侧灰字摘要 + 右箭头 */
export function ProactiveRow() {
  const { data, state } = useProactive()
  if (state === 'unsupported') return null
  return (
    <button type="button" className="set-row pro-row" aria-label={data ? `${t('主动消息')} · ${proactiveSummary(data)}` : t('主动消息')} onClick={() => go('settings', { p: 'proactive' })}>
      <Icon name="chat" size={20} />
      <span className="grow t-body">{t('主动消息')}</span>
      {data && <span className="t-caption">{proactiveSummary(data)}</span>}
      <span className="set-chev"><Icon name="chev" /></span>
    </button>
  )
}

/** Core 时区和设备不同时的说明：只显示本地化时区名，不显示原始 id */
function tzNote(tz: string) {
  const here = Intl.DateTimeFormat().resolvedOptions().timeZone
  if (!tz || tz === here) return null
  if (/^[+-]\d{2}:\d{2}$/.test(tz)) {
    const offMin = -new Date().getTimezoneOffset(), [h, m] = tz.slice(1).split(':').map(Number), core = (tz[0] === '-' ? -1 : 1) * (h * 60 + m)
    if (core === offMin) return null
    return t('按{0}计算', `UTC${tz[0]}${h}${m ? ':' + String(m).padStart(2, '0') : ''}`)
  }
  try {
    const name = new Intl.DateTimeFormat(locale, { timeZone: tz, timeZoneName: 'long' }).formatToParts(new Date()).find((p) => p.type === 'timeZoneName')?.value
    const a = new Intl.DateTimeFormat('en-US', { timeZone: tz, hour: 'numeric', minute: 'numeric', hourCycle: 'h23' }).format(new Date())
    const b = new Intl.DateTimeFormat('en-US', { hour: 'numeric', minute: 'numeric', hourCycle: 'h23' }).format(new Date())
    if (a === b) return null // 名字不同、钟点相同（如 Asia/Shanghai 与 Asia/Hong_Kong）不提示
    return name ? t('按{0}计算', name) : null
  } catch { return null }
}

/** 旧 Core / 已经留在页面 state 里的拒绝项也按到期时间收掉；until 是 Core 返回的毫秒时间戳。 */
export function visibleDont(rows: DontRow[] | undefined, at = Date.now()) {
  return (rows ?? []).filter((r) => r.until === null || r.until > at)
}

/** 页面停留到规则到期时主动重画；snooze 是 ISO，dont.until 是毫秒。 */
export function nextProactiveExpiry(s: Pick<ProactiveSettingsData, 'snooze_until' | 'dont'> | null | undefined, at = Date.now()) {
  const times = [Date.parse(s?.snooze_until ?? ''), ...(s?.dont ?? []).map((r) => r.until ?? 0)].filter((x) => Number.isFinite(x) && x > at)
  return times.length ? Math.min(...times) : null
}

export function ProactiveSettingsPage() {
  const c = useCore()
  const { data, setData, state, load, online } = useProactive()
  const wide = useSettingsDirectory()
  const [expiryTick, setExpiryTick] = useState(0)
  const [qh, setQh] = useState<{ start: string; end: string } | null>(null) // 时间选择器的草稿（相同时不保存）
  const saving = useRef(0)

  useEffect(() => {
    const at = Date.now(), next = nextProactiveExpiry(data, at)
    if (next === null) return
    const id = setTimeout(() => setExpiryTick((n) => n + 1), Math.min(next - at + 1, 2_147_483_647))
    return () => clearTimeout(id)
  }, [data, expiryTick])

  const save = async (patch: Record<string, unknown>, next: ProactiveSettingsData): Promise<boolean> => {
    const before = data
    setData(next)
    const n = ++saving.current
    try {
      const r = await c.request<ProactiveSettingsData>('proactive.settings.update', patch)
      if (n === saving.current) setData(r)
      return true
    } catch {
      if (n === saving.current) setData(before)
      toast(t('没改成，稍后再试。已恢复上一次的设置。'), { tone: 'bad', action: { label: t('重试'), run: () => { save(patch, next) } } })
      return false
    }
  }

  const back = () => router.back({ page: 'settings' })
  const head = (
    <div className="cn-head">
      {wide ? <span aria-hidden /> : <button className="set-back" onClick={back} aria-label={t('返回')} title={t('返回')}><Icon name="back" /></button>}
      <h1 className="t-card-title">{t('主动消息')}</h1>
      <a className="icon-btn" aria-label={t('通知设置')} title={t('通知设置')} href="#/settings?p=notifications" onClick={(e) => {
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return
        e.preventDefault(); go('settings', { p: 'notifications' })
      }}>
        <Icon name="bell" size={20} />
      </a>
    </div>
  )
  // 没连上、也没读到过：页顶写「连上 Familiar 后才能修改」，下面是不动的骨架（PU-10），连上后自动读取
  if (!data && !online && state !== 'unsupported') {
    return <div className="pro-page">{head}<div className="pro-offline t-caption" role="status">{t('连上 Familiar 后才能修改')}</div><div className="pro-dim" aria-disabled><Skeleton n={3} lines={2} /></div></div>
  }
  if (state === 'loading' && !data) return <div className="pro-page">{head}<Skeleton n={3} lines={2} /></div>
  if ((state === 'error' || state === 'unsupported') && !data) {
    return (
      <div className="pro-page">{head}
        <div className="pro-fail" role="alert"><span>{t('暂时加载不出来')}</span><button className="btn sm" onClick={() => load()}><Icon name="refresh" size={14} />{t('重试')}</button></div>
      </div>
    )
  }
  const s = data!
  const off = !online
  const dim = off || !s.enabled
  const draft = qh ?? { start: s.quiet_hours.start, end: s.quiet_hours.end }
  const same = draft.start === draft.end
  // 时间选择器选完才存（PU-11）：输入时只改草稿，离开输入框时再存；相同时不存，没变也不存
  const setTime = (k: 'start' | 'end', v: string) => { if (v) setQh({ ...draft, [k]: v }) }
  const commitTime = () => {
    if (!qh || qh.start === qh.end) return
    setQh(null)
    if (qh.start === s.quiet_hours.start && qh.end === s.quiet_hours.end) return
    save({ quiet_hours: { start: qh.start, end: qh.end } }, { ...s, quiet_hours: { ...s.quiet_hours, ...qh, learned: false } })
  }
  const sources = visibleSources(s.sources, isIosShell())
  const dont = visibleDont(s.dont)
  const withdraw = async (r: DontRow) => {
    if (!await save({ dont_withdraw: [r.id] }, { ...s, dont: dont.filter((y) => y.id !== r.id) })) return
    toast(withdrawnToast(r), { action: { label: t('撤销'), run: () => { c.request<ProactiveSettingsData>('proactive.settings.update', { dont_undo: [r.id] }).then(setData, () => toast(t('没改成，稍后再试'), { tone: 'bad' })) } } })
  }
  const note = tzNote(s.timezone)

  return (
    <div className="pro-page">
      {head}
      {off && <div className="pro-offline t-caption" role="status">{t('连上 Familiar 后才能修改')}</div>}

      <div className="list-rows sq pro-rows">
        <div>
          <span className="grow"><div className="t-card-title">{t('允许主动消息')}</div>
            <div className="t-caption">{s.enabled ? t('所有设备共用') : t('mili 不会主动找你。你让它设的提醒和定时任务照常发。')}</div></span>
          <Sw on={s.enabled} label={t('允许主动消息')} disabled={off} onChange={(v) => save({ enabled: v }, { ...s, enabled: v })} />
        </div>
        {s.enabled && snoozeLabel(s) && <div>
          <span className="grow"><div className="t-card-title">{t('暂停到 {0}', snoozeLabel(s))}</div>
            <div className="t-caption">{t('这段时间 mili 不主动找你。你设的提醒和定时任务照常发。')}</div></span>
          <button className="btn sm" disabled={off} onClick={() => save({ snooze_until: '' }, { ...s, snooze_until: '' })}>{t('取消暂停')}</button>
        </div>}
      </div>

      <section className={dim ? 'pro-dim' : undefined} aria-disabled={dim}>
        <h2 className="t-section">{t('什么时候找你')}</h2>
        <div className="list-rows sq pro-rows">
          {s.speak_up && <div className="pro-cap">
            <span className="grow">
              <span className="t-card-title" id="pro-speak-l">{t('什么算值得说')}</span>
              {deliveredTodayNote(s) && <span className="t-caption">{deliveredTodayNote(s)}</span>}
            </span>
            <div className="seg" role="radiogroup" aria-labelledby="pro-speak-l">
              {SPEAK_UP.map((v) => (
                <button key={v} type="button" role="radio" aria-checked={s.speak_up === v} tabIndex={s.speak_up === v ? 0 : -1} disabled={dim}
                  onKeyDown={(e) => {
                    const step = e.key === 'ArrowRight' || e.key === 'ArrowDown' ? 1 : e.key === 'ArrowLeft' || e.key === 'ArrowUp' ? -1 : 0
                    if (!step) return
                    e.preventDefault()
                    const next = (SPEAK_UP.indexOf(v) + step + SPEAK_UP.length) % SPEAK_UP.length
                    const button = e.currentTarget.parentElement?.querySelectorAll('button')[next]
                    button?.focus(); button?.click()
                  }}
                  onClick={() => s.speak_up !== v && save({ speak_up: v }, { ...s, speak_up: v })}>{speakUpLabel(v)}</button>
              ))}
            </div>
          </div>}
          <div>
            <span className="grow"><div className="t-card-title">{t('安静时段')}</div>
              <div className="t-caption">{t('提醒和待审批事项仍会通知。')}</div></span>
            <Sw on={s.quiet_hours.enabled} label={t('安静时段')} disabled={dim} onChange={(v) => save({ quiet_hours: { enabled: v } }, { ...s, quiet_hours: { ...s.quiet_hours, enabled: v } })} />
          </div>
          {s.quiet_hours.enabled && <>
            <div className="pro-times">
              <label>
                <span className="t-caption">{t('开始')}</span>
                <input className="input sq pro-time" type="time" step={300} value={draft.start} disabled={dim} onChange={(e) => setTime('start', e.target.value)} onBlur={commitTime} />
              </label>
              <label>
                <span className="t-caption">{t('结束')}</span>
                <input className="input sq pro-time" type="time" step={300} value={draft.end} disabled={dim} onChange={(e) => setTime('end', e.target.value)} onBlur={commitTime} />
              </label>
            </div>
            {(same || note) && <div className="pro-note">
              {same && <div className="error-text small" role="alert">{t('开始和结束不能相同')}</div>}
              {note && <div className="t-caption">{note}</div>}
            </div>}
          </>}
        </div>
      </section>

      <CategorySection s={s} dim={dim} save={save} />

      {sources.length > 0 && <section className={dim ? 'pro-dim' : undefined} aria-disabled={dim}>
        <h2 className="t-section">{t('从哪些地方主动')}</h2>
        <div className="list-rows sq pro-rows">
          {sources.map((x) => (
            <div key={x.key}>
              <span className="grow t-card-title">{sourceLabel(x.key)}</span>
              <Sw on={x.enabled} label={sourceLabel(x.key)} disabled={dim}
                onChange={(v) => save({ sources: [{ key: x.key, enabled: v }] }, { ...s, sources: s.sources!.map((y) => (y.key === x.key ? { ...y, enabled: v } : y)) })} />
            </div>
          ))}
        </div>
      </section>}

      {dont.length > 0 && <section className={dim ? 'pro-dim' : undefined} aria-disabled={dim}>
        <h2 className="t-section">{t('你说过不要的事')}</h2>
        <div className="list-rows sq pro-rows">
          {dont.map((r) => {
            const [meta, said] = dontMeta(r)
            return (
              <div key={r.id}>
                <span className="grow"><div className="t-card-title">{dontTitle(r)}</div>
                  <div className="t-caption">{meta}</div>{said && <div className="t-caption">{said}</div>}</span>
                <button className="btn sm" disabled={dim} onClick={() => withdraw(r)}>{t('撤回')}</button>
              </div>
            )
          })}
        </div>
      </section>}

      {(s.off_categories?.length ?? 0) > 0 && <section className={dim ? 'pro-dim' : undefined} aria-disabled={dim}>
        <h2 className="t-section">{t('暂时静音的类')}</h2>
        <div className="list-rows sq pro-rows">
          {(s.off_categories ?? []).map((c) => (
            <div key={'cat.' + c.key}>
              <span className="grow t-card-title">{c.label}</span>
              <button className="btn sm" disabled={dim} onClick={() => save({ categories: [{ key: c.key, enabled: true }] },
                { ...s, off_categories: s.off_categories!.filter((y) => y.key !== c.key), categories: (s.categories ?? []).map((y) => (y.key === c.key ? { ...y, enabled: true } : y)) })}>{t('恢复')}</button>
            </div>
          ))}
        </div>
      </section>}

      <section>
        <div className="list-rows sq pro-rows">
          <button type="button" className="pro-link" onClick={() => {
            sessionStorage.setItem('pam.draft.' + MAIN, PREFILL)
            sessionStorage.setItem('pam.open_agent_panel', '1')
            go('chat')
            setTimeout(() => {
              window.dispatchEvent(new Event('pam:open-agent-panel'))
              window.dispatchEvent(new Event('pam:focus-composer'))
            }, 80)
          }}><span className="grow t-card-title">{t('在聊天里调整')}</span><Icon name="chev" size={16} /></button>
        </div>
      </section>
    </div>
  )
}

/** 「主动找你的事」：11 个类别里真正还有出口的四个开关（目标进展 / 目标简报 / 每日两问 / 定时任务出错）。
 *  关掉即刻生效（Core 的投递收敛点按类别挡下、判断那一步也看这份关掉的清单）；旧 Core 没有 categories 字段时整节不显示，不画空壳。
 *  单独导出给单测服务端渲染。 */
export function CategorySection({ s, dim, save }: { s: ProactiveSettingsData; dim: boolean; save: (patch: Record<string, unknown>, next: ProactiveSettingsData) => unknown }) {
  const rows = visibleCategories(s.categories)
  if (rows.length === 0) return null
  return (
    <section className={dim ? 'pro-dim' : undefined} aria-disabled={dim}>
      <h2 className="t-section">{t('主动找你的事')}</h2>
      <div className="list-rows sq pro-rows">
        {rows.map((r) => {
          const label = categoryLabel(r.key), note = categoryNote(r.key)
          return (
            <div key={'cat.' + r.key}>
              <span className="grow"><div className="t-card-title">{label}</div>
                {note && <div className="t-caption">{note}</div>}</span>
              <Sw on={r.enabled} label={label} disabled={dim}
                onChange={(v) => { const [patch, next] = categorySave(s, r.key, v); save(patch, next) }} />
            </div>
          )
        })}
      </div>
    </section>
  )
}

/** 开关：不可用时变灰不可点 */
function Sw({ on, label, disabled, onChange }: { on: boolean; label: string; disabled?: boolean; onChange: (v: boolean) => void }) {
  return <span className={disabled ? 'pro-sw-off' : undefined} aria-disabled={disabled}><Switch on={on} label={label} disabled={disabled} onChange={onChange} /></span>
}
