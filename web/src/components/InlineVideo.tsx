// 内嵌视频播放器（docs/design/inline-video.md）：聊天文件卡、主动卡里的视频成果原地播放——首帧海报 + 播放键，点了就在卡片里播，
// 不换页、不先下载整份：<video src=/v1/artifacts/{id}/file?inline=1> 由浏览器按 Range 取（Core 回 206），preload=metadata 只取开头 / moov 拿首帧。
// 舞台：宽 = min(100%, 高上限 × 宽高比)，竖屏 1080×1920 高度封顶、水平居中，横屏撑满气泡，不超出可视区（同预览页 f4b58bfd7 的等比居中）。
// 进入视口才挂 src（长对话里不会一次发一串请求）；同一时间只播一条；解码 / 网络失败给「没播放出来 · 重试」+「下载」。
import { useCallback, useEffect, useRef, useState } from 'react'
import { Icon } from './Icon'
import { useCore } from '../lib/core'
import { useTicketSrc } from '../lib/client'
import { t } from '../lib/i18n'

/** 同一时间只播一条：开始播另一条时前一条暂停 */
let current: HTMLVideoElement | null = null

export function InlineVideo({ url, mtime, title, onPlay, onDownload }: { url: string; mtime?: number; title: string; onPlay?: () => void; onDownload?: () => void }) {
  const c = useCore()
  const box = useRef<HTMLDivElement>(null)
  const vid = useRef<HTMLVideoElement>(null)
  const [near, setNear] = useState(false) // 进过视口（提前 300px）：才挂 src
  const [started, setStarted] = useState(false) // 点过播放：换成原生控制条
  const [want, setWant] = useState(false) // 点了播放但 <video> 还没挂上
  const [ratio, setRatio] = useState(16 / 9) // loadedmetadata 之前按 16:9 占位
  const [err, setErr] = useState(false)
  const [n, setN] = useState(0)
  const fired = useRef(false)
  useEffect(() => {
    const el = box.current
    if (!el || near) return
    if (typeof IntersectionObserver === 'undefined') { setNear(true); return }
    const io = new IntersectionObserver((es) => { if (es.some((e) => e.isIntersecting)) { setNear(true); io.disconnect() } }, { rootMargin: '300px' })
    io.observe(el)
    return () => io.disconnect()
  }, [near])
  useEffect(() => () => { if (current === vid.current) current = null }, [])
  // B8 收尾：地址换票（每次挂载 / 重试各一张，票一次性）；`#t=0.001` 由我们最后拼——httpUrl 会清片段，
  // 以前拿 httpUrl 的地址再拼就成了 `#access_token=…#t=0.001` 双片段。拿不到票（老 Core / 未登录）退回不带令牌的地址。
  const path = `${url}${url.includes('?') ? '&' : '?'}inline=1${mtime ? `&v=${mtime}` : ''}${n ? `&r=${n}` : ''}`
  const ticket = useTicketSrc(c, path, n, true)
  const src = ticket ? ticket + '#t=0.001' : '' // #t：停在第一帧当海报
  const start = useCallback(() => {
    const v = vid.current
    if (!v) return
    if (current && current !== v) current.pause()
    current = v
    v.play().catch((e: unknown) => { if ((e as { name?: string })?.name !== 'AbortError') setErr(true) })
    if (!fired.current) { fired.current = true; onPlay?.() }
  }, [onPlay])
  useEffect(() => { if (want && near && vid.current) { setWant(false); start() } }, [want, near, start])
  const press = () => { setStarted(true); setNear(true); if (vid.current) start(); else setWant(true) }
  if (err) return (
    <div className="iv iv-bad" ref={box} style={{ aspectRatio: '16 / 9', width: 'min(100%, calc(var(--iv-h) * 16 / 9))' }}>
      <div className="iv-err t-caption">
        <button type="button" className="link-btn" onClick={() => { setErr(false); setStarted(false); setNear(true); setN(n + 1) }}>{t('没播放出来 · 重试')}</button>
        {onDownload && <button type="button" className="link-btn" onClick={onDownload}>{t('下载')}</button>}
      </div>
    </div>
  )
  return (
    <div className={`iv${started ? ' on' : ''}`} ref={box} style={{ aspectRatio: String(ratio), width: `min(100%, calc(var(--iv-h) * ${ratio}))` }}>
      {near && (
        <video key={n} ref={vid} src={src || undefined} preload="metadata" playsInline controls={started} aria-label={title}
          onLoadedMetadata={(e) => { const v = e.currentTarget; if (v.videoWidth && v.videoHeight) setRatio(v.videoWidth / v.videoHeight) }}
          onPlay={() => setStarted(true)} onError={() => setErr(true)} />
      )}
      {!started && (
        <button type="button" className="iv-play" onClick={press} aria-label={t('播放 {0}', title)} title={t('播放')}>
          <span><Icon name="play" fill size={24} /></span>
        </button>
      )}
    </div>
  )
}
