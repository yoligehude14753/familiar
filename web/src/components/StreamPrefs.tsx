// 动态无限流的排序与调整面板（feedstream.prefs.get / set，plan §3.1）：展开在「更多动态」分隔条下面，不用模态。
// AI 生成卡占比滑杆（拖动只改本地，松手 / 停 400 ms 才 set）、排序、探索位间隔、屏蔽话题 / 来源的 chip；改动乐观生效，set 失败回滚并提示一句。
// 两项停在默认值（0.4、每 6 张）时 Core 当作他没指定、按他的反应定（D-04），所以那一格写「我来定」而不是比例。
// 偏好只影响之后的批次（已下发的卡不重排）。模块关着（module_disabled）或 Core 没升级（unknown_method）时只显示一句不可用。
// 别的端改了偏好会发 feed.updated {change: stream_prefs}，面板开着就重新 get。
import { useCallback, useEffect, useRef, useState } from 'react'
import { userMessage } from '../lib/errors'
import { useCore, useEvents } from '../lib/core'
import { t } from '../lib/i18n'
import { Skeleton } from './ui'
import { useLayer } from '../lib/useLayer'

export type StreamOrder = 'recommended' | 'newest'
export type ExploreEvery = 0 | 3 | 6 | 12
export interface StreamPrefs { ai_ratio: number; explore_every: ExploreEvery; order: StreamOrder; muted_topics: string[]; muted_sources: string[] }
export interface StreamPrefsPanelData { prefs: StreamPrefs; topics: { name: string; n: number }[]; sources: { name: string; n: number }[] }

export const DEFAULT_STREAM_PREFS: StreamPrefs = { ai_ratio: 0.4, explore_every: 6, order: 'recommended', muted_topics: [], muted_sources: [] }
const EXPLORE_CHOICES: ExploreEvery[] = [0, 3, 6, 12]
const SET_DEBOUNCE_MS = 400

/** 把 0–1 的占比夹到 0.05 一档（与 Core norm_prefs 同式），避免滑杆浮点误差 */
export const snapRatio = (v: number) => Math.round(Math.max(0, Math.min(1, v)) * 20) / 20

/** 名单里切换一项：有就去掉、没有就加上；保持原顺序 */
export const toggleName = (list: string[], name: string) => (list.includes(name) ? list.filter((x) => x !== name) : [...list, name])

/** chip 列表默认只显示接下来有卡（n>0）或已屏蔽的，其余折叠到「更多」 */
export const splitVisible = <T extends { name: string; n: number }>(items: T[], muted: string[]) => {
  const shown: T[] = [], folded: T[] = []
  for (const it of items) (it.n > 0 || muted.includes(it.name) ? shown : folded).push(it)
  return { shown, folded }
}

type Unavail = 'disabled' | 'old_core' | null

export function StreamPrefsPanel({ onClose }: { onClose: () => void }) {
  const c = useCore()
  const [data, setData] = useState<StreamPrefsPanelData | null>(null)
  const [unavail, setUnavail] = useState<Unavail>(null)
  const [err, setErr] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [ratioLocal, setRatioLocal] = useState<number | null>(null) // 拖动中的本地值；null = 用服务端值
  const ratioTimer = useRef<number | undefined>(undefined)
  const panel = useRef<HTMLDivElement>(null)
  const alive = useRef(true)
  // 面板是浮层栈里的一层（契约 §2，只有 prefsOpen 时才挂载，所以固定 open=true）：Esc 由 LayerManager 统一派发，不再自己听 document
  const zIndex = useLayer(true, { kind: 'panel', onClose })
  useEffect(() => { alive.current = true; return () => { alive.current = false; clearTimeout(ratioTimer.current) } }, [])

  const fail = (e: unknown): Unavail => {
    const code = (e as { code?: string })?.code
    return code === 'module_disabled' ? 'disabled' : code === 'unknown_method' ? 'old_core' : null
  }
  const load = useCallback(async () => {
    try {
      const r = await c.request<StreamPrefsPanelData>('feedstream.prefs.get', {})
      if (!alive.current) return
      setData(r); setUnavail(null)
    } catch (e) {
      if (!alive.current) return
      const u = fail(e)
      if (u) setUnavail(u)
      else setErr(userMessage(e))
    }
  }, [c])
  useEffect(() => { load() }, [load])
  useEvents(['feed.updated'], (e) => { if (e.payload?.change === 'stream_prefs') load() })

  /** 只传改的字段；本地先生效，失败回滚到改之前的整份数据 */
  const commit = useCallback(async (patch: Partial<StreamPrefs>) => {
    if (!data) return
    const before = data
    setErr(null)
    setData({ ...data, prefs: { ...data.prefs, ...patch } })
    setSaving(true)
    try {
      const r = await c.request<StreamPrefsPanelData>('feedstream.prefs.set', patch)
      if (alive.current) setData(r)
    } catch (e) {
      if (!alive.current) return
      const u = fail(e)
      if (u) { setUnavail(u); return }
      setData(before)
      setErr(t('没保存上，再试一次。'))
    } finally { if (alive.current) setSaving(false) }
  }, [c, data])

  // 滑杆：拖动只改本地显示，松手或停 400 ms 才 set；值没变就不发
  const ratioShown = ratioLocal ?? data?.prefs.ai_ratio ?? DEFAULT_STREAM_PREFS.ai_ratio
  const ratioRef = useRef<number | null>(null) // 与 ratioLocal 同步，给定时器回调读最新值
  const flushRatio = useCallback(() => {
    clearTimeout(ratioTimer.current)
    const v = ratioRef.current
    ratioRef.current = null
    setRatioLocal(null)
    if (v != null && data && snapRatio(v) !== data.prefs.ai_ratio) void commit({ ai_ratio: snapRatio(v) })
  }, [commit, data])
  const onRatio = (v: number) => {
    ratioRef.current = v
    setRatioLocal(v)
    clearTimeout(ratioTimer.current)
    ratioTimer.current = window.setTimeout(flushRatio, SET_DEBOUNCE_MS)
  }

  if (unavail) {
    return (
      <div ref={panel} className="stream-prefs card sq" role="region" aria-label={t('调整更多动态')} style={{ zIndex }}>
        <p className="small muted" style={{ margin: 0 }}>{unavail === 'disabled' ? t('动态无限流已关闭，打开后才能调整。') : t('这个 Familiar 还不支持调整，升级后再来。')}</p>
      </div>
    )
  }
  if (!data) {
    return (
      <div ref={panel} className="stream-prefs card sq" role="region" aria-label={t('调整更多动态')} aria-busy="true" style={{ zIndex }}>
        {err ? <p className="small muted" style={{ margin: 0 }}>{err} <button className="link-btn small" onClick={() => { setErr(null); load() }}>{t('重试')}</button></p> : <Skeleton n={3} lines={1} />}
      </div>
    )
  }
  const p = data.prefs
  const pct = Math.round(snapRatio(ratioShown) * 100)
  const autoRatio = snapRatio(ratioShown) === DEFAULT_STREAM_PREFS.ai_ratio  // 默认这一格 Core 当作他没指定，按他的反应定
  const ratioText = autoRatio ? t('我来定@@stream') : `${pct}%`
  const isDefault = p.ai_ratio === DEFAULT_STREAM_PREFS.ai_ratio && p.explore_every === DEFAULT_STREAM_PREFS.explore_every && p.order === DEFAULT_STREAM_PREFS.order && p.muted_topics.length === 0 && p.muted_sources.length === 0
  return (
    <div ref={panel} className="stream-prefs card sq" role="region" aria-label={t('调整更多动态')} aria-busy={saving || undefined} style={{ zIndex }}>
      <div className="sp-row">
        <div className="sp-head"><label className="sp-label" htmlFor="sp-ratio">{t('AI 生成卡占比')}</label><span className="sp-val" aria-live="polite">{ratioText}</span></div>
        <input id="sp-ratio" className="sp-range" type="range" min={0} max={100} step={5} value={pct} aria-valuetext={ratioText}
          onChange={(e) => onRatio(+e.target.value / 100)} onPointerUp={flushRatio} onBlur={flushRatio} />
        <p className="xs tertiary sp-hint">{t('我自己写的卡大约占多少，停在默认这一格就由我看你的反应来定')}</p>
      </div>

      <div className="sp-row">
        <div className="sp-head"><span className="sp-label" id="sp-order-l">{t('排序')}</span>
          <div className="seg" role="radiogroup" aria-labelledby="sp-order-l">
            {(['recommended', 'newest'] as StreamOrder[]).map((o) => (
              <button key={o} type="button" role="radio" aria-checked={p.order === o} aria-selected={p.order === o} onClick={() => { if (p.order !== o) commit({ order: o }) }}>{o === 'recommended' ? t('推荐@@stream') : t('最新@@stream')}</button>
            ))}
          </div>
        </div>
      </div>

      <div className="sp-row">
        <div className="sp-head"><span className="sp-label" id="sp-explore-l">{t('换换口味')}</span>
          <div className="seg" role="radiogroup" aria-labelledby="sp-explore-l">
            {EXPLORE_CHOICES.map((n) => (
              <button key={n} type="button" role="radio" aria-checked={p.explore_every === n} aria-selected={p.explore_every === n} onClick={() => { if (p.explore_every !== n) commit({ explore_every: n }) }}>{n === 0 ? t('不要@@stream') : n === DEFAULT_STREAM_PREFS.explore_every ? t('我来定@@stream') : t('每 {0} 张', n)}</button>
            ))}
          </div>
        </div>
        <p className="xs tertiary sp-hint">{t('隔几张插一张不在你关注里的')}</p>
      </div>

      <MuteList label={t('不想看的话题')} items={data.topics} muted={p.muted_topics} onToggle={(name) => commit({ muted_topics: toggleName(p.muted_topics, name) })} />
      <MuteList label={t('不想看的来源')} items={data.sources} muted={p.muted_sources} onToggle={(name) => commit({ muted_sources: toggleName(p.muted_sources, name) })} />

      <div className="sp-foot">
        <span className="xs tertiary">{err ? <span className="sp-err" role="alert">{err}</span> : t('只影响接下来刷到的卡')}</span>
        <button className="link-btn xs" disabled={isDefault || saving} onClick={() => commit({ ...DEFAULT_STREAM_PREFS })}>{t('恢复默认')}</button>
      </div>
    </div>
  )
}

/** 屏蔽名单：chip 点一下切换（aria-pressed），屏蔽态划线淡色；只显示 n>0 和已屏蔽的，其余折叠在「更多」 */
function MuteList({ label, items, muted, onToggle }: { label: string; items: { name: string; n: number }[]; muted: string[]; onToggle: (name: string) => void }) {
  const [more, setMore] = useState(false)
  const { shown, folded } = splitVisible(items, muted)
  const list = more ? items : shown // 展开时保持原顺序，点屏蔽不跳位
  if (items.length === 0) return null
  return (
    <div className="sp-row" role="group" aria-label={label}>
      <div className="sp-head"><span className="sp-label">{label}</span></div>
      <div className="sp-chips">
        {list.length === 0 && !more && <span className="xs tertiary">{t('现在还没有@@stream')}</span>}
        {list.map((it) => {
          const off = muted.includes(it.name)
          return (
            <button key={it.name} type="button" className={`chip sp-chip${off ? ' off' : ''}`} aria-pressed={off} title={off ? t('已屏蔽，点一下恢复') : t('点一下屏蔽')}
              onClick={() => onToggle(it.name)}>{it.name}{it.n > 0 && !off && <span className="sp-n">{it.n}</span>}</button>
          )
        })}
        {folded.length > 0 && <button type="button" className="link-btn xs" aria-expanded={more} onClick={() => setMore(!more)}>{more ? t('收起') : t('更多 {0} 个', folded.length)}</button>}
      </div>
    </div>
  )
}
