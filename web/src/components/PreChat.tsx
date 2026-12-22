// 还没连上时的聊天页（首次体验「先进聊天，手续后补」）：登录 / 选线路都不再是整屏遮罩。
// 400 ms 宽限后（连得快就不露面）画一个能打字的聊天页：一句开场 + 输入框，输入框上方一行状态
// （正在连接… / 暂时连不上 + 立即重试 / 没有联网）。先发的话排着，连上后主聊天自动发出（lib/firstSend.ts）。
// 连不上时多一个「扫码、粘贴加入链接或换个地址」回分流页（components/OtherEntry.tsx）。
// 6 位确认卡已随口令一起物理删除：要加入链接的是整屏 ReconnectGate（components/ReconnectGate.tsx），不再在输入框上方出码。
// 用法：main.tsx 在会话没建好时渲染 <PreChat onRetry onFail leaving />；不依赖 Core 连接。
import { useEffect, useState } from 'react'
import { useAutoGrow } from '../lib/autoGrow'
import '../pages/chat.css'
import { Icon } from './Icon'
import { SoulAvatar } from './soul/SoulAvatar'
import { useOffline } from './ui'
import { ConnExits, OtherEntry } from './OtherEntry'
import type { ConnError } from '../lib/client'
import { greeting, keepDraft, queueFirst, queuedFirst, savedDraft } from '../lib/firstSend'
import { t } from '../lib/i18n'

const GRACE_MS = 400

export function PreChat({ onRetry, onFail, leaving }: {
  onRetry: () => void; onFail?: (f: (why?: ConnError) => void) => () => void; leaving?: boolean
}) {
  const [shown, setShown] = useState(false)
  useEffect(() => { const h = setTimeout(() => setShown(true), GRACE_MS); return () => clearTimeout(h) }, [])
  if (!shown) return null
  return <PreChatPage onRetry={onRetry} onFail={onFail} leaving={leaving} />
}

function PreChatPage({ onRetry, onFail, leaving }: Parameters<typeof PreChat>[0]) {
  const [text, setTextRaw] = useState(savedDraft)
  const [queued, setQueued] = useState(queuedFirst)
  const ta = useAutoGrow(text)
  const setText = (v: string) => { setTextRaw(v); keepDraft(v) }
  useEffect(() => { ta.current?.focus() }, [])
  const submit = () => { if (!text.trim()) return; setQueued(queueFirst(text)); setText('') }
  return (
    <div className={'prechat' + (leaving ? ' out' : '')}>
      <div className="prechat-side" aria-hidden="true" />
      <main className="prechat-main">
      <div className="prechat-top" aria-hidden="true" />
      <div className="thread">
        <div className="thread-inner">
          <div className="prechat-hello">
            <span className="prechat-fig" aria-hidden="true"><SoulAvatar size={56} idle /></span>
            <h1 className="t-page-title">{greeting(new Date().getHours(), t)}</h1>
            <p className="t-body prechat-lead">{t('有什么能让我帮忙的，直接说就行')}</p>
          </div>
          {queued && (
            <div className="msg user">
              <div className="bubble">{queued}</div>
              <div className="t-caption prechat-queued" role="status">{t('连上后发送')}</div>
            </div>
          )}
        </div>
      </div>
      <div className="composer-wrap">
        {leaving ? null : <ConnLine onRetry={onRetry} onFail={onFail} />}
        <div className="composer sq">
          <textarea ref={ta} rows={1} value={text} aria-label={t('消息')}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229) { e.preventDefault(); submit() } }} />
          <div className="composer-row">
            <span className="send-slot">
              <button className="send" onMouseDown={(e) => e.preventDefault()} onClick={submit} disabled={!text.trim()} aria-label={t('发送')} title={t('连上后发送')}><Icon name="send" /></button>
            </span>
          </div>
        </div>
      </div>
      </main>
    </div>
  )
}

/** 输入框上方一行：正在连接… → 15 s 或连续失败 3 次后「暂时连不上，正在重试」+ 立即重试；没联网另说（阈值同原来的整页遮罩，onboarding-empty §8.1） */
function ConnLine({ onRetry, onFail }: { onRetry: () => void; onFail?: (f: (why?: ConnError) => void) => () => void }) {
  const [slow, setSlow] = useState(false)
  const [why, setWhy] = useState<ConnError | undefined>()
  const [round, setRound] = useState(0)
  const offline = useOffline()
  useEffect(() => {
    setSlow(false); setWhy(undefined)
    let n = 0
    const h = setTimeout(() => setSlow(true), 15000)
    const off = onFail?.((w) => { setWhy(w); if (++n >= 3) setSlow(true) })
    return () => { clearTimeout(h); off?.() }
  }, [round])
  if (offline) return <div className="prechat-line" role="status"><span className="dot warn" />{t('你现在没有联网，联网后会自动重新连接。')}</div>
  // 只允许局域网、尝试太频繁：一失败就照实说（不等 15 s），照常自动重试
  if (why === 'lan_only' || why === 'too_many') return (
    <div className="prechat-line" role="alert"><span className="dot warn" />
      <span className="grow">{why === 'lan_only' ? t('这台 Familiar 只允许局域网连接，回到同一个局域网后会自动重新连接。') : t('登录尝试太频繁，过几分钟会自动再试。')}</span>
      <button className="link-btn" onClick={() => { setRound((n) => n + 1); onRetry() }}>{t('立即重试')}</button><OtherEntry /></div>
  )
  if (slow) return (
    <div className="prechat-line" role="alert"><span className="dot warn" /><span className="grow">{t('暂时连不上 Familiar，正在重试。')}</span>
      <button className="link-btn" onClick={() => { setRound((n) => n + 1); onRetry() }}>{t('立即重试')}</button><OtherEntry /><ConnExits onlyReset /></div>
  )
  return <div className="prechat-line" role="status"><span className="dots" aria-hidden="true"><span /><span /><span /></span>{t('正在连接…')}</div>
}
