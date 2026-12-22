// 引用回复的界面（B:react-ui RU-Q1 RU-Q3 RU-Q4）
// ReplyContext：气泡上方的眉标「你回复了 Familiar」+ 被正式气泡压住下沿的引用条，点引用条跳回原消息
// QuotePreview：输入框上方「正在回复 Familiar」预览卡，✕ / Esc 忽略引用
import { t } from '../lib/i18n'
import { eyebrow, replyingTo, type Quote } from '../lib/reactions'
import { Icon } from './Icon'

export function ReplyContext({ from, quote, name, onJump }: { from: 'user' | 'assistant'; quote: Quote; name: string; onJump?: (id: string) => void }) {
  const brow = eyebrow(from, quote.role, name)
  const id = quote.message_id
  const can = !!id && !!onJump
  return (
    <div className={`reply-ctx from-${from}`}>
      {brow && <div className="reply-brow"><Icon name="reply" size={12} /><span>{brow}</span></div>}
      {can
        ? <button type="button" className="reply-bar can" onClick={() => onJump!(id!)} aria-label={t('跳转到正在回复的消息：{0}', quote.text)}><span className="reply-text">{quote.text}</span></button>
        : <div className={`reply-bar ${quote.missing ? 'gone' : ''}`}><span className="reply-text">{quote.text}</span></div>}
    </div>
  )
}

export function QuotePreview({ role, text, name, onDismiss }: { role: 'user' | 'assistant'; text: string; name: string; onDismiss: () => void }) {
  return (
    <div className="quote-preview">
      <div className="qp-head">
        <span className="qp-to">{replyingTo(role, name)}</span>
        <button type="button" className="icon-btn qp-x" onClick={onDismiss} aria-label={t('忽略引用')} title={t('忽略引用（Esc）')}><Icon name="close" size={20} /></button>
      </div>
      <div className="qp-text">{text}</div>
    </div>
  )
}
