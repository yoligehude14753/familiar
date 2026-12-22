// 设置 > 应用锁（specs/app-lock.md §3.2–3.4、§3.13）：只在声明了 app_lock 能力的原生壳（Mac、iPhone）里出现。
// 照 Muse Android 的 BiometricsSettingsScreen（settings-re/muse-android.md §7）：开关 + 说明；开着时出现「锁定」和 立即 / 1 / 5 / 15 分钟（默认 15）。
// 打开、关闭都由原生先弹系统验证，过了才保存。开关文字按壳报的 biometry 取：Mac 触控 ID / 登录密码，iPhone 面容 ID / 触控 ID / iPhone 密码（Muse macOS 未取证，自定）。
// 「应用锁」模块关着：只能关、不能开（已开着的锁照常生效，别的设备关模块解除不了）。
import { useEffect, useState } from 'react'
import { replaceRoute } from '../lib/core'
import { appLockGet, appLockSet, isIosShell, type AppLockState } from '../lib/bridge'
import { RadioMark, Switch, toast } from '../components/ui'
import { Icon } from '../components/Icon'
import { t } from '../lib/i18n'
import { useModule } from '../lib/modules'

const AFTER = [
  { s: 0, label: t('立即') },
  { s: 60, label: t('1 分钟后') },
  { s: 300, label: t('5 分钟后') },
  { s: 900, label: t('15 分钟后') },
]

export function AppLockPage() {
  const [st, setSt] = useState<AppLockState | null>(null)
  const [busy, setBusy] = useState(false)
  const moduleOn = useModule('app_lock')
  useEffect(() => {
    let live = true
    void appLockGet().then((s) => {
      if (!live) return
      if (!s) { replaceRoute('settings'); return }
      setSt(s)
    }, () => { if (live) replaceRoute('settings') })
    return () => { live = false }
  }, [])
  if (!st) return <p className="t-body" role="status">{t('加载中…')}</p>
  const canOn = moduleOn && !st.module_off
  const touch = st.biometry === 'touch_id'
  const [label, foot]: [string, string | null] = isIosShell()
    ? st.biometry === 'face_id' ? [t('要求使用面容 ID'), t('你需要使用面容 ID 或 iPhone 密码来打开 Familiar 应用。')]
      : touch ? [t('要求使用触控 ID'), t('你需要使用触控 ID 或 iPhone 密码来打开 Familiar 应用。')]
      : [t('要求使用 iPhone 密码'), null]
    : touch ? [t('要求使用触控 ID'), t('你需要使用触控 ID 或 Mac 登录密码来打开 Familiar 应用。')]
    : [t('要求使用 Mac 登录密码'), null]
  const toggle = async () => {
    if (busy) return
    setBusy(true)
    const want = !st.enabled
    if (want && !canOn) { setBusy(false); return }
    try {
      const r = await appLockSet({ enabled: want })
      if (!r) toast(t('没能保存，请再试一次'), { tone: 'bad' })
      if (r?.ok) setSt({ ...st, enabled: want }) // 取消、失败、没设登录密码（原生已弹对话框）：开关不动，不再提示
    } catch { toast(t('没能保存，请再试一次'), { tone: 'bad' }) }
    finally { setBusy(false) }
  }
  const pick = async (s: number) => {
    if (busy || s === st.after_s) return
    setBusy(true)
    try {
      const r = await appLockSet({ after_s: s })
      if (r?.ok) setSt({ ...st, after_s: s })
      else toast(t('没能保存，请再试一次'), { tone: 'bad' })
    } catch { toast(t('没能保存，请再试一次'), { tone: 'bad' }) }
    finally { setBusy(false) }
  }
  const selected = Math.max(0, AFTER.findIndex((a) => a.s === st.after_s))
  return (
    <>
      <div className="list-rows sq set-group">
        <div className="set-row">
          <Icon name="lock" />
          <span className="grow t-body">{label}</span>
          <Switch on={st.enabled} label={label} disabled={busy || (!st.enabled && !canOn)} onChange={toggle} />
        </div>
      </div>
      {canOn && foot && <p className="t-caption al-foot">{foot}</p>}
      {!canOn && <p className="t-caption al-foot">{st.enabled
        ? t('「应用锁」功能已关闭：这台设备上已经开着的锁照常生效，别的设备解除不了。在这里关掉后就不能再打开。')
        : t('「应用锁」功能已关闭，这台设备上不能再打开应用锁。要用的话先到 设置 › 主栏与功能 › 高级 打开它。')}</p>}
      {st.enabled && (
        <>
          <h2 className="t-section">{t('锁定@@applock')}</h2>
          <div className="list-rows sq set-group" role="radiogroup" aria-label={t('锁定@@applock')}>
            {AFTER.map((o, i) => (
              <button key={o.s} type="button" role="radio" aria-disabled={busy} aria-checked={st.after_s === o.s} className="set-row"
                tabIndex={i === selected ? 0 : -1}
                onKeyDown={(e) => {
                  if (busy) return
                  const step = e.key === 'ArrowDown' || e.key === 'ArrowRight' ? 1 : e.key === 'ArrowUp' || e.key === 'ArrowLeft' ? -1 : 0
                  if (!step) return
                  e.preventDefault()
                  const next = (i + step + AFTER.length) % AFTER.length
                  e.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>('button')[next]?.focus()
                  void pick(AFTER[next].s)
                }} onClick={() => pick(o.s)}>
                <RadioMark on={st.after_s === o.s} />
                <span className="grow t-body">{o.label}</span>
              </button>
            ))}
          </div>
        </>
      )}
    </>
  )
}
