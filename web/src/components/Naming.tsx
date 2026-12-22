// 称呼（Core naming.get / naming.set，proto/CONTRACT.md）。两件事，都在这个文件：
// 1) silentNaming：连上后静默调一次 naming.set({ device, hint, lang })，让 Core 记下「问过了、用默认」。原来那个整屏称呼阻断页
//    阻断页（口令输入 + 恢复码弹窗 + 22 个多选标签）已物理删除：首启直达第一个 token，不再先拦一屏。
// 2) NamingForm / NamingSettings：「设置 › 称呼」里改两个名字（怎么称呼你 / 怎么称呼我 + 随机取名 + 恢复默认），保存写回 USER.md「称呼」、IDENTITY.md「名字」。
// Mac 壳在 __PAM_NATIVE__.account_name 给系统账户全名，作为「怎么称呼你」的默认；其他端默认「你」（不写称呼）。
import { useId, useRef, useState, type Ref } from 'react'
import { useCore, useQuery } from '../lib/core'
import type { CoreClient } from '../lib/client'
import { toast } from './ui'
import { t } from '../lib/i18n'
import { userMessage } from '../lib/errors'
import { markNamingAsked, namingChanged, namingParams, nextPick, silentNamingFor, type NamingPlatform } from '../lib/naming'
export { namingParams } from '../lib/naming'
import { isIosShell, isMacShell, isWindowsShell } from '../lib/bridge'

export type Naming = {
  asked: boolean; user_name: string; assistant_name: string
  defaults: { user: string; assistant: string }; suggestions: { user: string[]; assistant: string[] }
  questions?: unknown[]; entry?: unknown
}
const MAX = 20
/** 报给 Core 的平台口径只有 macos / ios / windows / web 四档（lib/naming.ts 的 NamingPlatform、CONTRACT 的 login 同此）：
 *  Windows 壳报 windows；Linux 壳（NEW-05，isLinuxShell）没有 linux 这一档、也不在 isMacShell 里（Electron 壳一律不是 Mac 壳），按 web 报。 */
const platform = (): NamingPlatform => (isWindowsShell() ? 'windows' : isIosShell() ? 'ios' : isMacShell() ? 'macos' : 'web')

/** 连上后静默标记一次（逻辑在 lib/naming.ts，纯函数可测）：Core 记下 naming_asked，各端都不再问 */
export const silentNaming = (c: CoreClient) => silentNamingFor(c, platform())

function NameField({ label, value, fallback, onChange, onEnter, autoFocus, inputRef }: {
  label: string; value: string; fallback: string
  onChange: (v: string) => void; onEnter: () => void; autoFocus?: boolean; inputRef?: Ref<HTMLInputElement>
}) {
  const id = useId()
  return (
    <div className="nm-field">
      <label className="t-caption nm-label" htmlFor={id}>{label}</label>
      <input id={id} ref={inputRef} className="input nm-input" value={value} maxLength={MAX} autoFocus={autoFocus}
        placeholder={fallback} autoComplete="off" autoCapitalize="none" spellCheck={false}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) { e.preventDefault(); onEnter() } }} />
    </div>
  )
}

/** 「设置 › 称呼」的表单：只有两个名字 + 随机取名 / 恢复默认 + 预览，底部「保存」；没改动时不可点（MC21）。
 *  首次引导第 1 屏（components/FirstRunGuide.tsx）复用同一份表单，只是把底部两个按钮换成引导的「就这样 / 跳过，用默认」，
 *  并且允许不改动就点（用默认称呼本身就是一种回答）。 */
export function NamingForm({ data, onDone, primaryLabel, secondary, requireChange = true }: {
  data: Naming; onDone?: () => void
  /** 主按钮文案：设置页是「保存」，引导第 1 屏是「就这样」 */
  primaryLabel?: string
  /** 次按钮（引导第 1 屏的「跳过，用默认」）：和主按钮同一行，点在引导自己的流程上 */
  secondary?: { label: string; onClick: () => void }
  /** 没改动时主按钮可不可点：设置页不可点，引导里可点（原样用默认） */
  requireChange?: boolean
}) {
  const c = useCore()
  const youDefault = data.defaults.user || t('你的称呼')
  const meDefault = data.defaults.assistant || 'mili'
  const [user, setUser] = useState(data.user_name)
  const [me, setMe] = useState(data.assistant_name !== meDefault ? data.assistant_name : '')
  const [busy, setBusy] = useState(false)
  const used = useRef<{ user: string[]; me: string[] }>({ user: [], me: [] })
  const second = useRef<HTMLInputElement>(null)
  const userVal = user.trim() || data.defaults.user // 空 = 默认：Mac 账户名，没有就不写称呼（模型叫「你」）
  const meVal = me.trim() || meDefault
  const roll = () => {
    const u = nextPick(data.suggestions.user, userVal, used.current.user), m = nextPick(data.suggestions.assistant, meVal, used.current.me)
    used.current = { user: [...used.current.user, u].slice(-Math.max(1, data.suggestions.user.length - 1)), me: [...used.current.me, m].slice(-Math.max(1, data.suggestions.assistant.length - 1)) }
    if (u) setUser(u)
    if (m) setMe(m)
  }
  const reset = () => { setUser(''); setMe('') }
  const save = async () => {
    if (busy) return
    setBusy(true)
    try {
      await c.request('naming.set', { ...namingParams(), user_name: userVal, assistant_name: meVal === meDefault ? '' : meVal })
      markNamingAsked()
      toast(t('已保存'), { tone: 'ok' })
      onDone?.()
    } catch (e) { toast(userMessage(e), { tone: 'bad' }) } finally { setBusy(false) }
  }
  const changed = namingChanged({ user: data.user_name || data.defaults.user, assistant: data.assistant_name || meDefault }, { user: userVal, assistant: meVal })
  return (
    <>
      <div className="nm-names">
        <NameField label={t('怎么称呼你')} value={user} fallback={youDefault} onChange={setUser} onEnter={() => second.current?.focus()} autoFocus />
        <NameField label={t('怎么称呼我')} value={me} fallback={meDefault} onChange={setMe} onEnter={() => { if (!requireChange || changed) void save() }} inputRef={second} />
      </div>
      <div className="nm-name-acts">
        <button type="button" className="link-btn" onClick={roll} disabled={!data.suggestions.user.length && !data.suggestions.assistant.length}>{t('随机取名')}</button>
        <button type="button" className="link-btn" onClick={reset} disabled={!user && !me}>{t('恢复默认')}</button>
      </div>
      <div className="first-run-foot nm-foot">
        {secondary && <button className="btn" disabled={busy} onClick={secondary.onClick}>{secondary.label}</button>}
        <button className="btn primary" disabled={busy || (requireChange && !changed)} onClick={() => void save()}>{primaryLabel ?? t('保存')}</button>
      </div>
    </>
  )
}

/** 设置 › 称呼 */
export function NamingSettings() {
  const q = useQuery<Naming>('naming.get', namingParams(), ['identity.updated', 'memory.files.updated'])
  if (!q.data) return <p className="t-caption dev-muted">{q.error || t('加载中…')}</p>
  // key 带上答案：保存后重拉到新答案，表单按新值重建，「保存」回到不可点
  const key = [q.data.user_name, q.data.assistant_name].join('|')
  return <div className="naming nm-settings"><NamingForm key={key} data={q.data} onDone={q.refetch} /></div>
}

/** 设置根页的一行摘要：你叫「…」· 我叫「…」 */
export function namingSummary(d: Naming | null): string {
  if (!d) return ''
  return d.user_name ? t('我叫你「{0}」，你叫我「{1}」', d.user_name, d.assistant_name) : t('你叫我「{0}」', d.assistant_name)
}
