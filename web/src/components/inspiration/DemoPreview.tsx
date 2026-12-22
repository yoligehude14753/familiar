import { useEffect, useLayoutEffect, useRef } from 'react'
import { t } from '../../lib/i18n'
import { tsLabel } from '../../lib/clock'
import { Icon } from '../Icon'
import { Dialog } from '../ui'
import './demo-preview.css'

export type DemoMedia = {
  url: string
  kind: 'gif' | 'video'
  recordedAt?: string
  source?: string
  scope?: string
}

export type DemoPreviewProps = {
  name: string
  media: DemoMedia
  onClose: () => void
  floating?: { left: number; top: number; onEnter: () => void; onLeave: () => void }
}

export function DemoPreview({ name, media, onClose, floating }: DemoPreviewProps) {
  const videoRef = useRef<HTMLVideoElement>(null)
  const videoUrl = media.kind === 'video' ? media.url : null
  const title = t('{0} · 演示录屏', name)
  const recorded = media.recordedAt && tsLabel(media.recordedAt)

  useLayoutEffect(() => {
    const video = videoRef.current
    if (!video || !videoUrl) return
    // Restore the source when Strict Mode replays effect setup after cleanup.
    video.setAttribute('src', videoUrl)
    return () => {
      video.pause()
      video.removeAttribute('src')
      video.load()
    }
  }, [videoUrl])

  const content = (
      <div className="demo-preview">
        {videoUrl ? (
          <video ref={videoRef} className="demo-preview-media" src={videoUrl} muted playsInline controls autoPlay />
        ) : (
          <img className="demo-preview-media" src={media.url} alt={title} />
        )}
        {(media.scope || recorded) && (
          <div className="demo-preview-meta t-caption">
            {media.scope && <span>{media.scope}</span>}
            {recorded && <time dateTime={media.recordedAt} aria-label={`${t('录制时间')} ${recorded}`}>{recorded}</time>}
          </div>
        )}
      </div>
  )
  return floating ? <div className="demo-preview-floating" role="region" aria-label={t('演示录屏预览')} style={{ left: floating.left, top: floating.top }} onMouseEnter={floating.onEnter} onMouseLeave={floating.onLeave}><div className="row"><strong className="grow">{name}</strong><button className="icon-btn" onClick={onClose} aria-label={t('关闭')}><Icon name="close" /></button></div>{content}</div> : <Dialog title={title} onClose={onClose} wide>{content}</Dialog>
}

export function useDemoHover(onOpen: () => void, onClose: () => void) {
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const open = useRef(onOpen)
  const close = useRef(onClose)
  open.current = onOpen
  close.current = onClose

  useEffect(() => () => {
    if (timer.current !== null) clearTimeout(timer.current)
  }, [])

  const onMouseEnter = () => {
    if (timer.current !== null) clearTimeout(timer.current)
    timer.current = setTimeout(() => {
      timer.current = null
      open.current()
    }, 300)
  }

  const onMouseLeave = () => {
    if (timer.current !== null) clearTimeout(timer.current)
    timer.current = setTimeout(() => {
      timer.current = null
      close.current()
    }, 150)
  }

  return { onMouseEnter, onMouseLeave }
}
