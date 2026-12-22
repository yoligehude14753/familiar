// Bot / 群头像：avatar 是图片地址就画图（/v1/files/… 带鉴权取），是 emoji 或短文字就照写，没有就取名字第一个字（多 Bot、群聊共用）。尺寸 sm 20 / md 28 / lg 56
// AvatarPicker：「更换头像」选图 → 端上缩成 512 的 JPEG → POST /v1/files（同输入框附件）→ 把 /v1/files/<id> 存成 avatar；「去掉头像」清空
import { useRef, useState } from 'react'
import { useCore } from '../lib/core'
import { t } from '../lib/i18n'
import { uploadResumable } from '../lib/resumable'
import { useTicketSrc, type CoreClient } from '../lib/client'
import { SoulAvatar } from './soul/SoulAvatar'
import { toast } from './ui'

export function BotAvatar({ name, avatar, botId, size = 'md' }: { name: string; botId?: string; avatar?: string | null; size?: 'sm' | 'md' | 'lg' }) {
  const c = useCore()
  const a = (avatar || '').trim()
  const img = /^(https?:|data:|\/)/.test(a)
  const text = img ? '' : Array.from(a || name.trim())[0] || '?'
  // B8 收尾：Core 上的头像走一次性票据（地址里没有令牌）；外站 / data: 头像原样
  const local = img && a.startsWith('/')
  const src = useTicketSrc(c, local ? a + (a.includes('?') ? '&' : '?') + 'inline=1' : '')
  if (!a && botId === 'bot_main') return <SoulAvatar className={`bot-avatar ${size}`} size={size === 'sm' ? 20 : size === 'md' ? 28 : 56} />
  return <span className={`bot-avatar ${size}`} aria-hidden="true">{img ? <img src={(local ? src : a) || undefined} alt="" /> : text}</span>
}

/** 几个成员的头像叠在一起（抽屉群聊行、群聊标题行），最多 3 个 */
export function StackAvatars({ members, size = 'sm' }: { members: { bot_id: string; name: string; avatar?: string | null }[]; size?: 'sm' | 'md' }) {
  return <span className={`bot-stack ${size}`} aria-hidden="true">{members.slice(0, 3).map((m) => <BotAvatar botId={m.bot_id} key={m.bot_id} name={m.name} avatar={m.avatar} size={size} />)}</span>
}

const EDGE = 512

async function square(f: File): Promise<Blob> {
  const bmp = await createImageBitmap(f)
  const s = Math.min(bmp.width, bmp.height), out = Math.min(EDGE, s)
  const cv = document.createElement('canvas'); cv.width = out; cv.height = out
  cv.getContext('2d')!.drawImage(bmp, (bmp.width - s) / 2, (bmp.height - s) / 2, s, s, 0, 0, out, out); bmp.close()
  const b = await new Promise<Blob | null>((r) => cv.toBlob(r, 'image/jpeg', 0.9))
  if (!b) throw new Error('encode')
  return b
}

/** 上传一张头像，返回 avatar 字段要存的地址 */
export async function uploadAvatar(c: CoreClient, f: File): Promise<string> {
  const blob = await square(f)
  const r = await uploadResumable(c, new File([blob], 'avatar.jpg', { type: 'image/jpeg' })) // 一律走续传会话（整传 POST /v1/files 已删）
  if (!r.ok || !r.att.file_id) throw new Error('upload')
  return '/v1/files/' + r.att.file_id
}

export function AvatarPicker({ name, avatar, botId, onChange }: { name: string; botId?: string; avatar?: string | null; onChange: (avatar: string) => Promise<unknown> | void }) {
  const c = useCore()
  const pick = useRef<HTMLInputElement>(null)
  const [busy, setBusy] = useState(false)
  const choose = async (f: File | undefined) => {
    if (!f) return
    if (!f.type.startsWith('image/')) { toast(t('请选一张图片'), { tone: 'bad' }); return }
    setBusy(true)
    try { await onChange(await uploadAvatar(c, f)) } catch { toast(t('头像没传上去，稍后再试'), { tone: 'bad' }) } finally { setBusy(false) }
  }
  return (
    <div className="avatar-pick">
      <BotAvatar botId={botId} name={name} avatar={avatar} size="lg" />
      <button type="button" className="link-btn t-body" disabled={busy} onClick={() => pick.current?.click()}>{busy ? t('正在上传…') : t('更换头像')}</button>
      {avatar && !busy && <button type="button" className="link-btn t-body muted" onClick={() => onChange('')}>{t('去掉头像')}</button>}
      <input ref={pick} type="file" accept="image/*" hidden onChange={(e) => { choose(e.target.files?.[0]); e.target.value = '' }} />
    </div>
  )
}
