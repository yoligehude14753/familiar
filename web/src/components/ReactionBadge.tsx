// 心情徽标（B:react-ui RU-E4 RU-E5 RU-E6）：挂在气泡右下角往下 20px
// interactive=true：Familiar 气泡上「我点的」，点了撤销；false：用户气泡上「Familiar 回的」，role=img 不可点
// 用法：<ReactionBadge emoji="❤️" interactive onRemove={…} live={m.reactLive} />（A:chat-messages 放进用户气泡）
import { useEffect, useRef, useState } from 'react'
import { t } from '../lib/i18n'
import type { ReactionTone } from '../lib/types'
import { reducedMotion } from './ui'

export function ReactionBadge({ emoji, interactive, onRemove, live, name = 'mili', tone = 'accent' }: { emoji: string; tone?: ReactionTone; interactive?: boolean; onRemove?: () => void; live?: number; name?: string }) {
  // 换 emoji：旧的往上退、新的从下进（100ms）；live 是实时到达的时间戳，1.5 秒内才播落地动画（加载历史不播）
  const prev = useRef(emoji)
  const [out, setOut] = useState<string | null>(null)
  useEffect(() => {
    if (prev.current === emoji) return
    setOut(prev.current); prev.current = emoji
    const h = setTimeout(() => setOut(null), 110); return () => clearTimeout(h)
  }, [emoji])
  const burst = !!live && Date.now() - live < 1500 && !reducedMotion()
  const body = (
    <>
      {out && <span key={'o' + out} className="rb-emoji rb-out" aria-hidden="true">{out}</span>}
      <span key={emoji} className={`rb-emoji ${out ? 'rb-in' : ''}`} aria-hidden="true">{emoji}</span>
      {burst && <span key={'b' + live} className={`rb-burst tone-${tone}`} aria-hidden="true">{[0, 1, 2, 3, 4, 5].map((i) => <i key={i} style={{ ['--a' as string]: `${i * 60}deg` }} />)}</span>}
    </>
  )
  const cls = `react-badge ${burst ? 'pop' : ''}`
  if (interactive) return <button type="button" className={cls} onClick={onRemove} aria-label={t('移除{0}心情', emoji)} title={t('移除{0}心情', emoji)}>{body}</button>
  return <span className={cls} role="img" aria-label={t('{0} 的心情：{1}', name, emoji)}>{body}</span>
}
