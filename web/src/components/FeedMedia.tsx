// 动态卡上的图片 / 视频 / 数据图（feedstream 卡的 attachment）：漫画、每日图点开看大图；B 站视频封面点了在卡内播官方播放器，同一时间只播一个、划走即停
// 外站图一律 no-referrer（B 站封面、IT之家图按 Referer 防盗链，见 feed-stream/compat/results.md）
import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import type { FeedAttachment } from '../lib/types'
import { Icon } from './Icon'
import { locale, t } from '../lib/i18n'
import { useLayer } from '../lib/useLayer'

// 正在播的那一个（bvid）：点另一个就换过去
let playing: string | null = null
const subs = new Set<() => void>()
const setPlaying = (id: string | null) => { playing = id; subs.forEach((f) => f()) }
const usePlaying = () => useSyncExternalStore((f) => { subs.add(f); return () => { subs.delete(f) } }, () => playing)

const dur = (s: number) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`

export function FeedMedia({ a, title, url }: { a: FeedAttachment; title: string; url?: string }) {
  if (a.kind === 'video' && a.provider === 'bilibili') return <Bilibili a={a} title={title} />
  if (a.kind === 'image') return <Picture a={a} title={title} url={url} />
  if (a.kind === 'hero' && a.src) return <Hero src={a.src} />
  if (a.kind === 'chart' && a.series?.length) return <Chart a={a} title={title} />
  return null
}

function Hero({ src }: { src: string }) {
  const [bad, setBad] = useState(false)
  if (bad) return null // 头图挂了就不占位
  return <div className="fm-hero"><img src={src} alt="" loading="lazy" referrerPolicy="no-referrer" onError={() => setBad(true)} /></div>
}

function Picture({ a, title, url }: { a: FeedAttachment; title: string; url?: string }) {
  const [open, setOpen] = useState(false)
  const [st, setSt] = useState<'loading' | 'ok' | 'bad'>('loading')
  if (st === 'bad') return url ? <a className="fm-bad t-caption" href={url} target="_blank" rel="noopener noreferrer">{t('图片加载失败 · 去原站看')}</a> : null
  return (
    <>
      <button type="button" className={`fm-pic ${st}`} onClick={() => setOpen(true)} aria-label={t('看大图：{0}', a.alt || title)}>
        <img src={a.src} alt={a.alt || title} loading="lazy" referrerPolicy="no-referrer" onLoad={() => setSt('ok')} onError={() => setSt('bad')} />
      </button>
      {open && <Viewer a={a} title={title} url={url} onClose={() => setOpen(false)} />}
    </>
  )
}

/** 全屏看图：点图在适应屏幕和原尺寸之间切换；底部署名、许可、在原站看；只有许可允许的才给下载 */
function Viewer({ a, title, url, onClose }: { a: FeedAttachment; title: string; url?: string; onClose: () => void }) {
  const [zoom, setZoom] = useState(false)
  const [src, setSrc] = useState(a.src) // 先显示卡片上已经载好的图，原图载完再换
  // 看大图是浮层栈里的 lightbox（契约 §2）：本组件只在打开时挂载，固定 open=true；Esc 由 LayerManager 统一派发，不再自己听键盘
  const zIndex = useLayer(true, { kind: 'lightbox', onClose })
  useEffect(() => {
    if (!a.full || a.full === a.src) return
    const im = new Image(); im.referrerPolicy = 'no-referrer'; im.onload = () => setSrc(a.full!); im.src = a.full
  }, [a.full, a.src])
  return (
    <div className={`overlay img-viewer fm-viewer ${zoom ? 'zoom' : ''}`} role="dialog" aria-modal="true" aria-label={a.alt || title}
      style={{ zIndex }} onClick={(e) => { if (e.target === e.currentTarget) onClose() }}>
      <div className="img-viewer-bar">
        {a.downloadable && <a className="icon-btn" href={a.full || a.src} download target="_blank" rel="noopener noreferrer" aria-label={t('保存图片')} title={t('保存图片')}><Icon name="down" /></a>}
        <button className="icon-btn" autoFocus onClick={onClose} aria-label={t('关闭')} title={t('关闭')}><Icon name="close" /></button>
      </div>
      <div className="fm-stage" onClick={(e) => { if (e.target === e.currentTarget) onClose() }}>
        <img src={src} alt={a.alt || title} referrerPolicy="no-referrer" onClick={() => setZoom(!zoom)} title={zoom ? t('缩小') : t('放大')} />
      </div>
      <div className="fm-credit">
        {a.alt && a.alt !== title && <p>{a.alt}</p>}
        <span className="t-caption">{[a.author, a.license].filter(Boolean).join(' · ')}</span>
        {url && <a className="link-btn small" href={url} target="_blank" rel="noopener noreferrer">{t('在原站看')}<Icon name="ext" size={12} /></a>}
      </div>
    </div>
  )
}

function Bilibili({ a, title }: { a: FeedAttachment; title: string }) {
  const cur = usePlaying()
  const on = cur === a.bvid
  const ref = useRef<HTMLDivElement>(null)
  // 静音自动播（compat 实测：点击不会穿透进跨域 iframe，带声自动播会被浏览器拦住），声音在播放器里点开
  // 划走（可见 <25%）就停：卸掉 iframe 回到封面
  useEffect(() => {
    if (!on || !ref.current) return
    const io = new IntersectionObserver(([en]) => { if (en.intersectionRatio < 0.25 && playing === a.bvid) setPlaying(null) }, { threshold: [0, 0.25] })
    io.observe(ref.current)
    return () => io.disconnect()
  }, [on, a.bvid])
  const src = `https://player.bilibili.com/player.html?bvid=${a.bvid}&page=1&autoplay=1&muted=1&danmaku=0&high_quality=1`
  return (
    <div ref={ref} className={`fm-video ${a.vertical ? 'vertical' : ''}`}>
      {on
        ? <iframe src={src} title={title} allow="autoplay; fullscreen; encrypted-media; picture-in-picture" allowFullScreen referrerPolicy="no-referrer" />
        : <button type="button" className="fm-cover" onClick={() => setPlaying(a.bvid!)} aria-label={t('播放：{0}', title)}>
          {a.cover && <img src={a.cover} alt="" loading="lazy" referrerPolicy="no-referrer" />}
          <span className="fm-play" aria-hidden="true"><Icon name="play" size={22} /></span>
          {!!a.duration && <span className="fm-dur">{dur(a.duration)}</span>}
        </button>}
    </div>
  )
}

/** 数据卡：柱状 / 折线，SVG 画（不渲染模型写的 HTML）；点数 3–12，数字在 Core 已逐个核对原句 */
function Chart({ a, title }: { a: FeedAttachment; title: string }) {
  const pts = a.series![0].points
  const W = 320, H = 168, L = 8, R = 8, T = 18, B = 26
  const max = Math.max(...pts.map((p) => p.y), 0) || 1
  const min = Math.min(...pts.map((p) => p.y), 0)
  const y = (v: number) => T + (H - T - B) * (1 - (v - min) / (max - min || 1))
  const step = (W - L - R) / pts.length
  const cx = (i: number) => L + step * (i + 0.5)
  const fmt = (v: number) => (Math.abs(v) >= 1e4 ? v.toLocaleString(locale) : String(v))
  const label = `${title}${t('：')}` + pts.map((p) => `${p.x} ${fmt(p.y)}${a.unit ?? ''}`).join(t('，'))
  return (
    <figure className="fm-chart" aria-label={label}>
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-hidden="true">
        <line x1={L} x2={W - R} y1={y(Math.max(min, 0))} y2={y(Math.max(min, 0))} className="axis" />
        {a.type === 'line'
          ? <polyline className="line" points={pts.map((p, i) => `${cx(i)},${y(p.y)}`).join(' ')} />
          : pts.map((p, i) => <rect key={i} className="bar" x={cx(i) - step * 0.3} width={step * 0.6} y={Math.min(y(p.y), y(Math.max(min, 0)))} height={Math.abs(y(Math.max(min, 0)) - y(p.y))} rx={3} />)}
        {pts.map((p, i) => <g key={i}>
          {a.type === 'line' && <circle className="dot" cx={cx(i)} cy={y(p.y)} r={3} />}
          <text className="val" x={cx(i)} y={y(p.y) - 5} textAnchor="middle">{fmt(p.y)}</text>
          <text className="x" x={cx(i)} y={H - 8} textAnchor="middle">{p.x.length > 6 ? p.x.slice(0, 6) + '…' : p.x}</text>
        </g>)}
      </svg>
      {(a.y_label || a.unit) && <figcaption className="t-caption">{[a.y_label, a.unit && `${t('（')}${a.unit}${t('）')}`].filter(Boolean).join('')}</figcaption>}
    </figure>
  )
}
