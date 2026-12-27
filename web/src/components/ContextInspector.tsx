// 上下文检查器（W3-T5）：可折叠展示 DSH 风格注入上下文块（块名、范围、字符/token、哈希、包含/跳过原因、截断、
// 以及可选的脱敏文本），数据来自 context.inspect；默认不请求 / 不展示任何原文。
import { useCallback, useEffect, useRef, useState } from 'react'
import { useConn, useCoreMaybe, useEvents } from '../lib/core'
import { cacheKey, queryCache } from '../lib/jobs'
import { flight } from '../lib/queryFlight'
import { userError } from '../lib/errors'
import { t as tr } from '../lib/i18n'
import { Icon } from './Icon'
import {
  blockScopeLabel, blockStateLabel, capRedactedText, inspectRequestParams, inspectSummary, redactionNoteText, shortHash,
  type ContextInspectBlock, type ContextInspectResult,
} from '../lib/contextInspect'
import './context-inspector.css'

type InspectState = { key: string; data: ContextInspectResult | null; error: string | null }

export function ContextInspector({ sessionId, messageId, defaultOpen = false, label }: {
  sessionId?: string
  messageId?: string | null
  defaultOpen?: boolean
  label?: string
}) {
  const [open, setOpen] = useState(defaultOpen)
  const [withText, setWithText] = useState(false)
  const params = inspectRequestParams({ sessionId, messageId, includeText: withText })
  const pkey = JSON.stringify(params)
  const key = cacheKey('context.inspect', pkey)
  const core = useCoreMaybe()
  const conn = useConn()
  const online = conn.state === 'connected' || conn.state === 'local'
  const [st, setSt] = useState<InspectState>({ key, data: null, error: null })
  const curKey = useRef(key)
  curKey.current = key
  const seq = useRef(0)
  const run = useCallback((force = true) => {
    if (!core) return
    const k = key
    const mine = ++seq.current
    // 参数 / 打开状态变化都先清空旧数据，绝不把上一条消息或上一次 include_text 的结果当新结果展示
    setSt({ key: k, data: null, error: null })
    queryCache.delete(k)
    flight.forget(k)
    flight.watch(k, ['context.assembled'])
    void flight.fetchResult<ContextInspectResult>(k, () => core.request<ContextInspectResult>('context.inspect', JSON.parse(pkey)), force)
      .then((r) => {
        if (!flight.isCurrent(k, r.token)) return
        queryCache.set(k, r.data)
        if (mine !== seq.current || curKey.current !== k) return
        setSt({ key: k, data: r.data, error: null })
      })
      .catch((e) => {
        if (mine !== seq.current || curKey.current !== k) return
        setSt({ key: k, data: null, error: userError(e) })
      })
  }, [core, key, pkey])
  useEffect(() => {
    if (!open) return
    if (!core || !online) { setSt({ key, data: null, error: null }); return }
    run(true)
    return () => { seq.current += 1 }
  }, [open, online, core, key, run])
  useEvents(open ? ['context.assembled', '_connected'] : ['_none'], () => {
    if (!online || !core) return
    flight.invalidate('context.assembled')
    run(true)
  })
  const cur: InspectState = st.key === key ? st : { key, data: null, error: null }
  const data = cur.data
  const blocks: ContextInspectBlock[] = data?.blocks || []
  const note = redactionNoteText(data?.redaction_note)
  const toggle = () => {
    const next = !open
    seq.current += 1
    setSt({ key, data: null, error: null })
    setOpen(next)
  }
  return (
    <div className={'ctx-insp' + (open ? ' open' : '')}>
      <button type="button" className="ctx-insp-toggle" aria-expanded={open} onClick={toggle}>
        <Icon name="list" size={14} />
        <span>{label || tr('上下文')}</span>
        <Icon name={open ? 'expand' : 'chev'} size={14} />
      </button>
      {open && (
        <div className="ctx-insp-body" role="region" aria-label={tr('上下文装配')}>
          {cur.error && <div className="t-caption ctx-insp-warn" role="status" title={cur.error}>{tr('没加载出来')}</div>}
          {!cur.error && !data && <div className="t-caption" role="status">{tr('正在加载…')}</div>}
          {!cur.error && data && !data.manifest && <div className="t-caption" role="status">{tr('还没有上下文记录')}</div>}
          {!cur.error && data && data.manifest && <>
            <div className="ctx-insp-head">
              <span className="grow">{inspectSummary(data)}</span>
              {data.manifest_sha256 && <span className="ctx-insp-hash">{shortHash(data.manifest_sha256, 12)}</span>}
              <label className="ctx-insp-opt">
                <input type="checkbox" checked={withText} onChange={(e) => setWithText(e.target.checked)} />
                {tr('显示脱敏文本')}
              </label>
            </div>
            {note && <div className="t-caption ctx-insp-warn" role="status">{note}</div>}
            <ul className="ctx-insp-list">
              {blocks.map((b) => (
                <li key={b.name} className={'ctx-insp-block' + (b.included ? '' : ' skipped')}>
                  <div className="ctx-insp-row">
                    <span className="ctx-insp-name">{b.name}</span>
                    <span className="ctx-insp-meta">{blockScopeLabel(b.scope)} · {blockStateLabel(b)}</span>
                    <span className="ctx-insp-meta">{tr('{0} 字 · {1} token', b.chars, b.tokens)}</span>
                    <span className="ctx-insp-meta ctx-insp-hash">{shortHash(b.sha256)}</span>
                    {b.truncated && <span className="t-caption ctx-insp-warn">{tr('已截断')}</span>}
                  </div>
                  {withText && b.text_redacted && b.included && (
                    <pre className="ctx-insp-text">{capRedactedText(b.text_redacted)}</pre>
                  )}
                </li>
              ))}
            </ul>
          </>}
        </div>
      )}
    </div>
  )
}
