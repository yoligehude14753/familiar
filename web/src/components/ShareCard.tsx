// 共享算力的两张分享图（Figma「11 共享算力」v2，文案照 PRD 6.1 E 节）：图 1 算力卡（分享方发出去）、图 2 兑换成功（接收方看到）。
// 页面预览和导出的 2× PNG 使用同一组颜色，导出用 Canvas 绘制。
// 用法：<ShareCard kind="card" mode="quota" who="{署名}" total={1e10} line="10B token · 到 12-31" code="FAMILIAR-…" />；saveCardImage({...同上}, 文件名)
// 对外文案（用户 11-12）：额度一律写 token 数（10M / 100M / 10B），不写「约几次对话」「算力」「随时可能收回」
import { Icon } from './Icon'
import { t } from '../lib/i18n'
import { ccText, useClientConfig } from '../lib/clientConfig'
import { fmtMB, modeLabel, type ShareMode } from '../lib/shareCode'
import { shareFailKind, shareFailText } from '../lib/shareFail'

// pending：兑换页的预览（还没点「加入使用顺序」），不能写「已到账」。total / daily 是 token 数，标题里写多少
export type CardProps = { kind: 'card' | 'ok'; mode: ShareMode | null; who: string; line: string; code: string; total?: number | null; daily?: number | null; used?: string; pending?: boolean; after?: string; noCodeCopy?: boolean }
type Amount = { total?: number | null; daily?: number | null }

/** 不限量和旧的席位对接收方都是「无限 token」 */
const unlimited = (m: ShareMode | null | undefined) => m === 'unlimited' || m === 'seat'

/** 额度行：按量「10B token · 到 12-31」/ 只有每天额度「每天 10M token」/ 不限量、席位「无限 token」 */
export function cardLine(mode: ShareMode | null, o: Amount & { until?: string | null; seats?: number | null }): string {
  if (unlimited(mode)) return t('无限额度')
  return [o.total != null ? t('{0} 额度', fmtMB(o.total)) : o.daily != null ? t('每天 {0} 额度', fmtMB(o.daily)) : t('额度未提供'), o.until ? t('到 {0}', o.until) : ''].filter(Boolean).join(' · ')
}

/** 「Hi，你的朋友{署名}送了你 10B 的 token」/「…给你分享了无限 token」；没署名写「你的朋友」，拿不到额度写「送了你 token」 */
export function giftTitle(who: string | null | undefined, mode: ShareMode | null, o: Amount): string {
  if (unlimited(mode)) return who ? t('Hi，你的朋友{0}给你分享了无限额度', who) : t('Hi，你的朋友给你分享了无限额度')
  if (o.total) return who ? t('Hi，你的朋友{0}送了你 {1} 的额度', who, fmtMB(o.total)) : t('Hi，你的朋友送了你 {0} 的额度', fmtMB(o.total))
  if (o.daily) return who ? t('Hi，你的朋友{0}送了你每天 {1} 的额度', who, fmtMB(o.daily)) : t('Hi，你的朋友送了你每天 {0} 的额度', fmtMB(o.daily))
  return who ? t('Hi，你的朋友{0}送了你额度', who) : t('Hi，你的朋友送了你额度')
}

/** 「接受分享」框标题：成功且有额度才说「送了你 X」；还没查到、查失败时不写「送了你 token」——算力链接没验证就把话说满，失败后更是误导；失败按原因写标题（lib/shareFail.ts） */
export function acceptTitle(res: { ok: true; mode: ShareMode | null } | { ok: false; code: string } | null, from: string | null | undefined, amount: Amount): string {
  if (!res) return t('朋友分享了算力给你')
  if (!res.ok) {
    const k = shareFailKind(res.code)
    return res.code === 'pending' ? t('等朋友确认') : k ? shareFailText(k).title : t('这个算力链接没能用上')
  }
  return unlimited(res.mode) || amount.total || amount.daily ? giftTitle(from, res.mode, amount) : t('朋友分享了算力给你')
}

function arrived(mode: ShareMode | null, o: Amount): string {
  if (unlimited(mode)) return t('无限额度已到账')
  return o.total ? t('{0} 额度已到账', fmtMB(o.total)) : o.daily ? t('每天 {0} 额度已到账', fmtMB(o.daily)) : t('额度已到账')
}

function copyOf(p: CardProps) {
  const who = p.who || ''
  const title = p.kind === 'ok' && !p.pending ? arrived(p.mode, p) : giftTitle(who, p.mode, p)
  const sub = p.kind === 'ok'
    ? (p.pending ? (who ? t('来自你的朋友{0}，加入使用顺序后就可以在 Familiar 里用', who) : t('来自你的朋友，加入使用顺序后就可以在 Familiar 里用'))
      : (who ? t('来自你的朋友{0}，现在就可以在 Familiar 里用', who) : t('来自你的朋友，现在就可以在 Familiar 里用')))
    : ccText('share.gift_sub', t('快点在 Familiar 里使用吧。Familiar 是一个认识你的 AI，替你在手机和网页上把事办了，你不在线时也接着做。'))
  // after：用完之后那句按这个人实际的来源写（shareCode.afterShareLine，T-279）；没给就不写，不笼统说「换回原来的模型」
  const how = p.kind === 'ok' ? (!unlimited(p.mode) && (p.total || p.daily) ? p.after ?? '' : '')
    : t('打开 Familiar › 设置 › 模型 › 添加模型来源 › 共享算力，粘贴算力链接')
  return { title, sub, how, line: p.kind === 'ok' && p.used ? `${p.line} · ${p.used}` : p.line }
}

/** 角标：按量「按 token」，不限量 / 席位「无限 token」 */
const tagOf = (m: ShareMode | null) => (unlimited(m) ? t('无限额度') : modeLabel(m, t))

export function ShareCard(p: CardProps) {
  useClientConfig()  // 下发的文案改了跟着重画
  const c = copyOf(p)
  const tag = tagOf(p.mode)
  // 无限额度时角标与额度行是同一句，只在行里说一次（不重复渲染同一状态）
  const showTag = tag && tag !== c.line
  return (
    <div className="shr-img" role="img" aria-label={`${c.title}${t('。@@sep')}${c.sub}`}>
      <div className="shr-img-top">
        {p.kind === 'ok' && !p.pending ? <span className="shr-img-ok"><Icon name="check" size={18} /></span> : <Icon name="share" size={20} />}
        <span className="t-body shr-strong">Familiar</span>{showTag && <span className="chip">{tag}</span>}
      </div>
      <h3 className="shr-img-title">{c.title}</h3>
      <p className="t-body dev-muted">{c.sub}</p>
      <div className="shr-img-line t-body shr-strong"><Icon name={p.mode === 'seat' ? 'people' : 'clock'} size={16} />{c.line}</div>
      <div className="shr-img-code">
        <span className="t-caption dev-muted">{t('算力链接')}</span>
        {/* noCodeCopy：缩略口令（FAMILIAR-7KQ2-…-R3WB）手选复制下来是残的，截图发出去了也兑不上——这类位置不让选 */}
        <span className="shr-bigcode" style={p.noCodeCopy ? { userSelect: 'none' } : undefined}>{p.code}</span>
      </div>
      {c.how && <p className="t-caption dev-muted">{c.how}</p>}
    </div>
  )
}

/** 绘制 PNG 并下载（Mac 壳里 WKWebView 的 <a download> 存进「下载」） */
export async function saveCardImage(p: CardProps, name: string): Promise<void> {
  const c = copyOf(p)
  const style = getComputedStyle(document.documentElement)
  const ink = style.getPropertyValue('--text-primary').trim()
  const muted = style.getPropertyValue('--text-secondary').trim()
  const W = 400, S = 2, pad = 24, font = style.getPropertyValue('--font') || 'sans-serif'
  const cv = document.createElement('canvas')
  const g = cv.getContext('2d')!
  const wrap = (s: string, size: number, weight = 400) => {
    g.font = `${weight} ${size}px ${font}`
    const out: string[] = []
    let cur = ''
    for (const ch of s) {
      if (g.measureText(cur + ch).width > W - pad * 2 && cur) { out.push(cur); cur = ch } else cur += ch
    }
    if (cur) out.push(cur)
    return out
  }
  const blocks: [string[], number, number, string][] = [
    [wrap(c.title, 22, 600), 22, 600, ink], [wrap(c.sub, 14), 14, 400, muted],
    [wrap(c.line, 14, 600), 14, 600, ink], [[t('算力链接')], 12, 400, muted], [wrap(p.code, 20, 600), 20, 600, ink],
    ...(c.how ? [[wrap(c.how, 12), 12, 400, muted] as [string[], number, number, string]] : []),
  ]
  const H = pad + 32 + 14 + blocks.reduce((h, [ls, sz]) => h + ls.length * Math.round(sz * 1.5) + 12, 0) + pad
  cv.width = W * S; cv.height = H * S; g.scale(S, S)
  g.fillStyle = style.getPropertyValue('--fill-primary').trim(); g.beginPath(); g.roundRect(0, 0, W, H, 20); g.fill()
  g.fillStyle = ink; g.font = `600 15px ${font}`; g.fillText('Familiar', pad, pad + 20)
  const tag = tagOf(p.mode)
  if (tag && tag !== c.line) {
    const x = pad + g.measureText('Familiar').width + 10
    g.font = `500 11px ${font}`
    const w = g.measureText(tag).width + 16
    g.fillStyle = style.getPropertyValue('--fill-secondary').trim()
    g.beginPath(); g.roundRect(x, pad + 6, w, 20, 8); g.fill()
    g.fillStyle = muted; g.fillText(tag, x + 8, pad + 20)
  }
  let y = pad + 32 + 14
  for (const [ls, sz, wt, col] of blocks) {
    g.font = `${wt} ${sz}px ${font}`; g.fillStyle = col
    for (const l of ls) { y += Math.round(sz * 1.5); g.fillText(l, pad, y - Math.round(sz * 0.35)) }
    y += 12
  }
  const blob = await new Promise<Blob | null>((r) => cv.toBlob(r, 'image/png'))
  if (!blob) throw new Error(t('图片生成失败'))
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a'); a.href = url; a.download = name; a.rel = 'noopener'
  document.body.appendChild(a); a.click(); a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 10_000)
}
