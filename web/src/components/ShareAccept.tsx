// 「接受算力分享」确认框（剪贴板 / 算力链接链接认出算力链接、Core 连上后弹一次，main.tsx）。
// 先预览（models.share_redeem 不带 add）：框里写是谁分享的、多少额度、到哪天、哪个算力链接，点「加入使用顺序」才 share_add。
// 预览就失败（分享方不在线、算力链接已撤销……）直接在框里说原因，不再关框后悄悄什么都没加上（S29、S30）。
//
// P15（算力分享分阶段诚实提示）：Core 侧一条算力接受要真的走三段——连接中继 → 等待对方主机响应 → 校验额度，
// 而界面过去只有一句「正在查看对方的分享…」，慢的那几秒用户不知道卡在哪、也分不清「还在等」和「已经死了」。
// 现在按**真实耗时**给出当前阶段（shareStageAt），超时说明对齐 Core 真实 24s 窗口（SHARE_WINDOW_MS）：
// 端的 RPC 截止时间 = 24s + 6s 余量（Core 还在等的时候端上先放弃，用户会以为失败但其实成了）。
// 另：本框挂着就是「前台主流程」，holdForeground('compute_accept') 让 3 步引导让位（lib/onboarding 的仲裁器）。
import { useEffect, useState } from 'react'
import { Dialog, toast } from './ui'
import { go } from '../lib/core'
import { acceptTitle, cardLine } from './ShareCard'
import type { CoreClient } from '../lib/client'
import { t } from '../lib/i18n'
import { userMessage } from '../lib/errors'
import { holdForeground } from '../lib/onboarding'
import { addFailure, retryable, shareFailKind, shareFailText } from '../lib/shareFail'
import { deviceName, fmtDate, fmtMB, fromOf, shortCode, unhandleCode, type ShareMode } from '../lib/shareCode'

type Preview = { ok: true; pending_id: string; label: string; mode: ShareMode | null; limits: Record<string, number | null>; today_left: number | null; replaces?: string | null }
  | { ok: false; code: string; error: string }

/** Core 一次算力接受的**真实窗口**（share_receive.py：peek → redeem → quota 共用一条长连接，超时按 24s 记） */
export const SHARE_WINDOW_MS = 24_000
/** 端的 RPC 截止时间：Core 的窗口 + 6s 余量（两边的超时对齐，端上不会比 Core 先放弃） */
export const SHARE_RPC_MS = SHARE_WINDOW_MS + 6_000

/** 链路的三段（顺序即真实耗时顺序）：连接中继 → 等待对方主机响应 → 校验额度 */
export type ShareStage = 'relay' | 'host' | 'quota'
export const SHARE_STAGES: readonly ShareStage[] = ['relay', 'host', 'quota']
/**
 * 已经等了几秒 → 现在在哪一段。分界按 Core 的真实节奏给：中继握手是亚秒级（慢网 2–4s），
 * 对方主机的唤醒 + 选路是耗时大头（几秒），最后一段校验额度是一次很短的往返。
 * 纯函数，`sec` 由调用方给（组件用 useElapsed 的秒数），单测给字面量。
 */
export const shareStageAt = (sec: number): ShareStage => (sec < 4 ? 'relay' : sec < 12 ? 'host' : 'quota')

/** 当前阶段的标题（逐字给用户看；也是「诚实提示」的那一层：说清此刻在等谁） */
export const shareStageText = (s: ShareStage): string =>
  s === 'relay' ? t('正在连接通道…') : s === 'host' ? t('已连上通道，等待对方的 Agent Computer 响应…') : t('对方的 Agent Computer 已响应，正在校验额度…')

const HINT: Record<string, string> = {
  owner_offline: t('对方的 Agent Computer 已离线。上线后，请到设置 › 模型 › 添加模型来源 › 共享算力重新输入链接。'),
  revoked: t('请对方重新生成一个算力链接。'), expired: t('请对方重新生成一个算力链接。'), kicked: t('需要对方重新分享给你。'),
  redeemers_full: t('可以请对方加名额。'), pending: t('对方同意后自动加入使用顺序，不用再点。'),
}

/** 等的这几秒里每秒走一格，给「已等 N 秒」；on=false 时归零 */
function useElapsed(on: boolean): number {
  const [n, setN] = useState(0)
  useEffect(() => {
    if (!on) { setN(0); return }
    const h = setInterval(() => setN((x) => x + 1), 1000)
    return () => clearInterval(h)
  }, [on])
  return n
}

/**
 * 三段进度 + 已等秒数 + 超时说明（预览与「加入使用顺序」共用同一套：
 * 两段走的是同一条链路，只是起点不同，分开写会漂成两套口径）。
 * 超时那句只在真的等满 Core 的 24s 窗口之后出现 —— 之前不吓人，之后必须给下一步。
 */
function StageNote({ waited, stage }: { waited: number; stage: ShareStage }) {
  const idx = SHARE_STAGES.indexOf(stage)
  return <>
    <p className="t-body" role="status">{shareStageText(stage)}</p>
    <ol className="shr-stage" aria-hidden="true">
      {SHARE_STAGES.map((k, i) => <li key={k} className={i < idx ? 'done' : i === idx ? 'now' : ''} />)}
    </ol>
    <p className="t-caption dev-muted">{t('已等 {0} 秒，最多 24 秒。', waited)}</p>
    {waited >= SHARE_WINDOW_MS / 1000
      && <p className="t-caption dev-muted">{t('24 秒了还没等到回应：网络慢时再试一次；一直这样，请对方确认电脑开着 Familiar。')}</p>}
  </>
}

export function ShareAccept({ client, code, onBusy, onClose }: { client: CoreClient; code: string; onBusy?: (b: boolean) => void; onClose: () => void }) {
  const [res, setRes] = useState<Preview | null>(null)
  const [busy, setBusy] = useState(false)
  const [attempt, setAttempt] = useState(0)
  // 点「加入使用顺序」没成：原因写在框里（以前只弹一下提示，框不变、再点也没反应）；预览还留着，「再试一次」直接接着加入
  const [fail, setFail] = useState<(ReturnType<typeof addFailure> & { text: string }) | null>(null)
  const waited = useElapsed(!res || busy)
  const stage = shareStageAt(waited)
  // 这个框开着 = 前台主流程在跑：3 步引导让位（P12 的仲裁器；框关掉自动释放）
  useEffect(() => holdForeground('compute_accept'), [])
  useEffect(() => { onBusy?.(busy) }, [busy, onBusy])
  useEffect(() => {
    let alive = true
    setRes(null); setFail(null)
    client.request<Preview>('models.share_redeem', { code, name: deviceName() }, SHARE_RPC_MS)
      .then((r) => { if (alive) setRes(r) }, (e) => { if (alive) setRes({ ok: false, code: 'error', error: userMessage(e) }) })
    return () => { alive = false }
  }, [client, code, attempt])
  const from = (res?.ok && res.label) || fromOf(code)
  const previewFail = res && !res.ok ? shareFailKind(res.code) : null
  const add = async () => {
    if (!res?.ok) return
    setBusy(true); setFail(null)
    try {
      await client.request('models.share_add', { pending_id: res.pending_id }, SHARE_RPC_MS)
      toast(res.label ? t('已加入 {0} 分享的算力', res.label) : t('已加入朋友分享的算力'), { tone: 'ok' })
      onClose()
    } catch (e) {
      const f = addFailure(e)
      if (f.code === 'preview_expired') { setBusy(false); setAttempt((n) => n + 1); return } // 预览放太久过期了：重新查一遍，不让用户重新粘贴
      setFail({ ...f, text: f.kind ? '' : HINT[f.code] ?? (f.raw || userMessage(e)) }); setBusy(false)
    }
  }
  // 「稍后再说」：网络 / 通道的问题不算这个算力链接处理过，下次打开 Familiar 再问；算力链接本身不能用的才是「关闭」
  const later = () => { unhandleCode(code); onClose() }
  const lim = res?.ok ? res.limits || {} : {}
  const amount = { total: lim.total_tokens || null, daily: lim.daily_tokens || null }
  const line = res?.ok ? [cardLine(res.mode, { ...amount, until: lim.expires_at ? fmtDate(lim.expires_at).slice(0, 5) : null, seats: lim.concurrency }),
    amount.total && amount.daily ? t('每天 {0}@@share', fmtMB(amount.daily)) : ''].filter(Boolean).join(' · ') : ''
  return (
    <Dialog title={acceptTitle(res, from, amount)} onClose={() => { if (!busy) onClose() }}>
      <div className="stack" style={{ gap: '0.5rem' }}>
        {/* 缩短显示的口令带省略号（FAMILIAR-7KQ2-…-R3WB）：整行不许手选复制，免得用户把省略号一起抄走（完整的在输入框 / 剪贴板里） */}
        <p className="t-caption dev-muted" style={{ userSelect: 'none' }}>{t('算力链接 {0}', shortCode(code))}</p>
        {!res && <StageNote waited={waited} stage={stage} />}
        {res?.ok && <>
          <p className="t-body shr-strong">{line}</p>
          {res.replaces && <p className="t-caption dev-muted">{t('这个分享已经在使用顺序里，加入后替换原来那条。')}</p>}
          <p className="t-body">{t('使用这份算力时，你的对话由对方的服务器处理。')}</p>
          {busy && <StageNote waited={waited} stage={stage} />}
          {fail && <>
            <p className="t-body mdl-err-title" role="alert">{fail.kind ? shareFailText(fail.kind).title : t('这次没加进去')}</p>
            <p className="t-caption dev-muted">{fail.kind ? shareFailText(fail.kind).next || (fail.retry ? t('可以马上再试一次，或稍后再说。') : '') : fail.text}</p>
          </>}
        </>}
        {res && !res.ok && <>
          {previewFail
            // 按原因说不同的话和下一步（lib/shareFail.ts）；不把 Core 的原话（可能带 ConnectTimeout 之类内部词）摆给用户
            ? <><p className="t-body mdl-err-title" role="alert">{shareFailText(previewFail).title}</p>
              {shareFailText(previewFail).next && <p className="t-caption dev-muted">{shareFailText(previewFail).next}</p>}</>
            : <><p className={res.code === 'pending' ? 't-body' : 't-body mdl-err-title'} role="alert">{res.error}</p>
              {HINT[res.code] && <p className="t-caption dev-muted">{HINT[res.code]}</p>}</>}
        </>}
      </div>
      <div className="row dev-actions">
        {res?.ok ? (fail ? <>
          {/* 失败后总有出口：能重试的「稍后再说」+「再试一次」（预览还在，直接接着加入）；算力链接本身不能用就关掉或换一个算力链接 */}
          {fail.retry
            ? <><button className="btn" disabled={busy} onClick={later}>{t('稍后再说')}</button>
              <button className="btn primary" disabled={busy} onClick={add}>{t('再试一次')}</button></>
            : <><button className="btn" onClick={onClose}>{t('关闭')}</button>
              <button className="btn primary" onClick={() => { onClose(); go('settings', { p: 'model', s: 'new' }) }}>{t('输入另一个算力链接')}</button></>}
        </> : <>
          <button className="btn" disabled={busy} onClick={onClose}>{t('取消')}</button>
          <button className="btn primary" disabled={busy} onClick={add}>{busy ? t('加入中…') : t('加入使用顺序')}</button>
        </>) : res && !res.ok && previewFail ? <>
          <button className="btn" onClick={retryable(previewFail) ? later : onClose}>{retryable(previewFail) ? t('稍后再说') : t('关闭')}</button>
          {/* 失败后有明确的下一步：网络 / 太频繁 / 时间不准重试；算力链接本身不能用就去输入另一个算力链接（以前只有一个「知道了」，关掉后停在原地） */}
          {retryable(previewFail)
            ? <button className="btn primary" onClick={() => setAttempt((n) => n + 1)}>{t('再试一次')}</button>
            : <button className="btn primary" onClick={() => { onClose(); go('settings', { p: 'model', s: 'new' }) }}>{t('输入另一个算力链接')}</button>}
        </> : <button className="btn" onClick={onClose}>{res ? t('知道了') : t('取消')}</button>}
      </div>
    </Dialog>
  )
}
