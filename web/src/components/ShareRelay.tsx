// 分享通道地址（CONTRACT「共享算力 v1」中继地址，share.relay.get / set）：设置 › 模型 › 共享算力（兑换算力链接页）和 分享我的算力 都放这一块。
// 什么都没写时 Core 默认用配置表里的默认通道（source=default）：分享方和兑换方都不用先「采用」、没有确认框；用户可以直接填自己的地址（写进 Core 的 familiar.env 同一行），点「恢复默认」删掉这一行回到默认通道。
// 改完 Core 发 models.updated / share.updated，页面自己重拉。
import { useEffect, useState } from 'react'
import { useCore, useQuery } from '../lib/core'
import { toast } from './ui'
import { errorText, userMessage } from '../lib/errors'
import { siteUrl } from '../lib/endpoints'
import { findCode } from '../lib/shareCode'
import { t } from '../lib/i18n'

export type RelayView = { current: string; relays: string[]; source: 'file' | 'default'; user: string; recommended?: { url: string; name: string } | null; disabled?: boolean }

const host = (u: string) => u.replace(/^https?:\/\//, '')

/** 这一段不是能存的通道地址：不是 http(s):// 开头、没有主机、或带 ? / # */
function badAddr(u: string): boolean {
  if (!/^https?:\/\//i.test(u)) return true
  const hostPart = u.replace(/^https?:\/\//i, '').split(/[/?#]/)[0]
  return !hostPart || /[?#]/.test(u)
}

/** 站点口令页（<站点>/s，口令跟在她后面的 # 里，见 shareCode.sharePageUrl）：站点地址只从 endpoints 取，不硬编码域名 */
const SHARE_PAGE = siteUrl('/s').replace(/\/+$/, '').toLowerCase()

/** 这一段是「分享页地址」本身（口令那段被复制丢了）：`https://<站点>/s`、`/s/`、以及带着档位的 `/s?channel=…`
 *  都算。不拦住的话它会被当合法通道存下去，之后整条通道的流量打到那个落地页。
 *  ?channel= 可能带着也可能丢了（分享方那边生成的链接不一定和本站这一档一样），一律不计较。 */
function isSharePage(u: string): boolean {
  const k = u.trim().replace(/\/+$/, '').replace(/\?channel=[^#]*$/i, '').toLowerCase()
  return !!k && k === SHARE_PAGE
}

/** 填进来的东西不对时，框下要说清是哪一种（不进 Core 发无意义的 RPC，也不让用户以为地址写错在协议上）：
 *  ① 粘的是算力链接（FAMILIAR-… / 邀请链接 …/s#FAMILIAR-…），或者干脆是分享页地址本身（…/s，口令那段丢了）
 *     ——填错框了，指回上面的算力链接输入框；
 *  ② 不是 http(s):// 开头、没有主机、或带 ? / #——通道地址只能是 http(s)://host[:port][/path]
 *     （局域网自己的 http://192.168.x.x:端口 照旧可以，Core 和这里都放行）。
 *  空串（= 没填）返回 null，不算错。纯函数，测试：web/test/shareRelay.test.ts。 */
export function relayInputError(input: string): string | null {
  const parts = String(input || '').split(/\s+/).filter(Boolean)
  if (!parts.length) return null
  for (const u of parts) if (findCode(u) || u.includes('/s#') || isSharePage(u)) return t('这里填的是通道地址，不是算力链接。算力链接请填在上面的输入框。')
  for (const u of parts) if (badAddr(u)) return t('通道地址要以 http:// 或 https:// 开头，不能带 ? 或 #。')
  return null
}

/** 兑换算力链接页和分享我的算力页共用：没写时两边都默认用默认通道（share_relay default），这里照实写「正在用」它 */
export function ShareRelayCard({ need }: { need?: boolean }) {
  const c = useCore()
  const v = useQuery<RelayView>('share.relay.get', {}, ['models.updated', 'share.updated'])
  const d = v.data
  const [url, setUrl] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => { if (d) setUrl(d.source === 'file' ? d.user : '') }, [d])
  if (!d) return v.error ? <p className="t-caption dev-muted mdl-hint">{v.error}</p> : null
  const save = async (u: string) => {
    setBusy(true)
    try {
      v.setData(await c.request<RelayView>('share.relay.set', { url: u }))
      toast(u ? t('已采用通道 {0}', host(u.split(/\s+/)[0])) : t('已恢复默认通道'), { tone: 'ok' })
      // bad_request（Core 也拒了）说清是哪一种错，不给「出了点问题」；严格遵守 C12：不展示 e.raw
    } catch (e) { toast(errorText(e, userMessage(e), { bad_request: t('通道地址格式不对，请填 http:// 或 https:// 开头的地址，不要带 ? 或 #。') }), { tone: 'bad' }) } finally { setBusy(false) }
  }
  const saved = d.source === 'file' ? d.user : ''
  const changed = url.trim() !== saved
  const bad = relayInputError(url)  // 本地就看出不对：框下说清哪一种，保存键灰掉（不发无意义的 RPC）
  return (
    <>
      <h2 className="t-section">{t('Familiar 通道')}</h2>
      {need && !d.current && <p className="t-caption mdl-err-title mdl-hint">{t('还没设置通道，算力链接兑换不了。填你自己的通道地址。')}</p>}
      <div className="list-rows sq set-group">
        <div className="set-row dev-row"><span className="grow dev-text"><span className="t-body">{t('正在用')}</span>
          <span className="t-caption dev-sub">{d.current ? host(d.current) : t('还没设置')}{d.source === 'default' && d.current ? ` · ${t('默认通道')}` : ''}</span></span></div>
        <label className="set-row dev-row shr-channel-field"><span className="grow dev-text"><span className="t-caption dev-sub">{t('自己填通道地址（可空格分隔写多个备用）')}</span>
          <input className="input sq" value={url} inputMode="url" spellCheck={false} placeholder="https://share.example.com" onChange={(e) => setUrl(e.target.value)} /></span></label>
      </div>
      {bad && <p className="t-caption mdl-err-title" role="alert">{bad}</p>}
      {(changed || d.source === 'file') && (
        <div className="row mdl-actions">
          {d.source === 'file' && <button className="btn" disabled={busy} onClick={() => save('')}>{t('恢复默认')}</button>}
          <button className="btn primary" disabled={busy || !changed || !url.trim() || !!bad} onClick={() => save(url.trim())}>{t('保存')}</button>
        </div>
      )}
    </>
  )
}
