// 灵感卡片（照 Today 灵感行，Figma「10b 灵感入口与弹层」）：左 48×48 图标位放 icon.gif（没有就 demo.gif）的首帧，桌面悬停才播放；
// 右侧标题和可换行的简介，下面并排「直接用」（主操作）和「看演示」（有公开录屏才有）。
// 想用不必先进详情：点「直接用」就开旁聊开始，缺的材料或授权由 Familiar 在旁聊里说；点卡片其余区域进详情（前置条件、运行记录在详情里）
import { useEffect, useRef, useState } from 'react'
import { Icon } from '../Icon'
import { useCanHover } from '../../lib/hover'
import { reducedMotion } from '../ui'
import { t } from '../../lib/i18n'
import './inspiration-card.css'

export interface InspirationCardData {
  id: string
  name: string
  intro: string
  category: string
  tags?: string[]
  iconUrl?: string
  gifUrl?: string
  showAvailable: boolean
  added: boolean
  enabled: boolean
  /** 已添加的状态标：「已下架」「已修改」 */
  mark?: string
}

/** GIF 首帧：图片加载后画到 canvas 上当静态图标；playing 时把原 GIF 叠上来播放。非 GIF（poster.png）直接显示 */
function FirstFrame({ src, playing }: { src: string; playing: boolean }) {
  const canvas = useRef<HTMLCanvasElement>(null)
  const [drawn, setDrawn] = useState(false)
  const isGif = /\.gif(\?|$)/i.test(src)
  useEffect(() => {
    setDrawn(false)
    if (!isGif) return
    const img = new Image()
    img.decoding = 'async'
    img.onload = () => {
      const c = canvas.current; if (!c) return
      const s = Math.min(img.naturalWidth, img.naturalHeight)
      c.width = c.height = Math.min(s, 192)
      c.getContext('2d')?.drawImage(img, (img.naturalWidth - s) / 2, (img.naturalHeight - s) / 2, s, s, 0, 0, c.width, c.height)
      setDrawn(true)
    }
    img.src = src
    return () => { img.onload = null }
  }, [src, isGif])
  if (!isGif) return <img className="insp-card-icon" src={src} alt="" loading="lazy" />
  return <span className="insp-card-icon">
    <canvas ref={canvas} aria-hidden="true" className={drawn ? '' : 'pending'} />
    {playing && <img src={src} alt="" />}
  </span>
}

/** starting：这张卡的「直接用」已点、正在准备（添加 / 启用后跳到旁聊），按钮转圈并禁用 */
export function InspirationCard({ entry, onDetail, onUse, onDemo, starting, useDisabled }: { entry: InspirationCardData; onDetail: () => void; onUse: () => void; onDemo: () => void; starting?: boolean; useDisabled?: boolean }) {
  const { id, name, intro, iconUrl, gifUrl, showAvailable, mark } = entry
  const canHover = useCanHover()
  const [hover, setHover] = useState(false)
  const src = iconUrl ?? gifUrl
  return (
    <article className="insp-card" aria-labelledby={`insp-title-${id}`} onClick={e => { if (!(e.target as Element).closest('button')) onDetail() }}
      onMouseEnter={() => setHover(true)} onMouseLeave={() => setHover(false)}>
      {src ? <FirstFrame src={src} playing={hover && canHover && !reducedMotion()} /> : <span className="insp-card-icon insp-card-icon-fallback" aria-hidden="true"><Icon name="inspiration" size={24} /></span>}
      <div className="insp-card-text">
        <button type="button" className="insp-card-title" id={`insp-title-${id}`} onClick={onDetail}>{name}</button>
        {mark && <span className="chip insp-card-mark">{mark}</span>}
        <p className="insp-card-intro">{intro}</p>
        <div className="insp-card-actions">
          <button type="button" className="btn primary sm" disabled={starting || useDisabled} aria-busy={starting || undefined} onClick={onUse} aria-label={t('直接用：{0}', name)}>{starting && <span className="spin xs" aria-hidden="true" />}{t('直接用')}</button>
          {showAvailable && <button type="button" className="btn sm" onClick={onDemo} aria-label={t('看演示：{0}', name)}><Icon name="play" size={14} />{t('看演示')}</button>}
        </div>
      </div>
    </article>
  )
}
