// 小窝（docs/design/pet/README.md）：功能模块 pupu_avatar 开着时出现在状态面板里。模块 id 是旧名：它原来管「换形象 + 有小窝」，
// 现在只控制互动。里面的角色是 mili（SoulAvatar），能摸、能逗、能拎；下面是熟悉度。
// 手势判定和熟悉度在 ./den.ts（只存本机，不发给 Core）；这里只接指针事件、把结果交给 SoulAvatar 的 face、画气泡。
import { useEffect, useMemo, useRef, useState, type PointerEvent as RPointerEvent, type MouseEvent as RMouseEvent } from 'react'
import { t } from '../../lib/i18n'
import { useModules } from '../../lib/modules'
import { SoulAvatar, type TaskCue } from '../soul/SoulAvatar'
import { Den, bond, bondLevel, denOn, type DenOut, type Gesture, type Lines } from './den'
import './den.css'

/** 气泡台词（每次现取：切语言后是当前语言） */
const lines = (): Lines => ({
  tap: [t('咦？'), t('嗯？'), t('在呢'), t('找我？'), t('嘿')], tapShy: [t('……！'), t('（缩）')], tickle: [t('哈哈痒！'), t('别挠啦'), t('哈哈')],
  pet: [t('呼噜噜…'), t('再摸一下'), t('舒服～')], dizzy: [t('晕了晕了'), '@_@'], lifted: [t('放我下来！'), t('高！')], land: [t('嗯。'), t('落地了')], heart: ['♥'],
})

/** 小窝开没开：只看功能模块表；表还不知道、表里没有这一项时当关着 */
export function useDen() { return denOn(useModules()) }

/** 小窝里的头像：和顶栏那个同一套 mood，另外能摸头、点脸蛋、连点、拎起；互动时临时换表情、冒一句话 */
export function DenAvatar({ size = 100, cue, label }: { size?: number; cue?: TaskCue; label: string }) {
  const [out, setOut] = useState<DenOut>({ face: null, line: null, lift: [0, 0] })
  const den = useMemo(() => new Den(setOut, lines), [])
  useEffect(() => () => den.dispose(), [den])
  const host = useRef<HTMLSpanElement>(null)
  const last = useRef<Gesture | null>(null)
  const at = (e: RPointerEvent): [number, number] => { const b = host.current!.getBoundingClientRect(); return [(e.clientX - b.left) / b.width, (e.clientY - b.top) / b.height] }
  const onDown = (e: RPointerEvent) => { host.current?.setPointerCapture?.(e.pointerId); last.current = null; den.pointerDown(...at(e)) }
  const onMove = (e: RPointerEvent) => den.pointerMove(...at(e))
  const onUp = () => { last.current = den.pointerUp() }
  // 摸完、放下之后浏览器还会补一个 click：吞掉，不然头像再做一次点击反应
  const onClick = (e: RMouseEvent) => {
    if (e.detail === 0) { den.pointerDown(0.5, 0.5); den.pointerUp() }
    else if (last.current !== 'tap') e.stopPropagation()
  }
  const lifted = out.lift[0] !== 0 || out.lift[1] !== 0
  return (
    <span ref={host} className="mili-den-avatar" role="button" tabIndex={0} aria-label={label} style={{ width: size, height: size }}
      onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); if (!e.repeat) e.currentTarget.click() } }}
      onPointerDown={onDown} onPointerMove={onMove} onPointerUp={onUp} onPointerCancel={onUp} onClickCapture={onClick}>
      <span className={`mili-lift${lifted ? ' on' : ''}`} style={{ transform: `translate(${out.lift[0] * size}px, ${out.lift[1] * size}px)` }}>
        <SoulAvatar size={size} live className="avatar" cue={cue} face={out.face ?? undefined} />
      </span>
      {out.line && <span key={out.line.n} className="mili-bubble" aria-hidden="true">{out.line.s}</span>}
    </span>
  )
}

export function MiliDen() {
  const [b, setB] = useState(bond.v)
  useEffect(() => { const i = setInterval(() => setB(bond.v), 800); return () => clearInterval(i) }, [])
  const lv = bondLevel(b)
  const level = lv === 'new' ? t('刚认识，还有点怕生') : lv === 'friend' ? t('混熟了') : t('黏你')
  return (
    <div className="mili-den">
      <div className="t-caption">{t('熟悉度')} · {level}</div>
      <div className="mili-bond" role="progressbar" aria-label={t('熟悉度')} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(b * 100)}><i style={{ width: `${Math.round(b * 100)}%` }} /></div>
    </div>
  )
}
